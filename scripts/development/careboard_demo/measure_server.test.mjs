import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {linkSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync} from "node:fs";
import {request, ServerResponse} from "node:http";
import {tmpdir} from "node:os";
import {dirname, join} from "node:path";
import test from "node:test";
import {gzipSync} from "node:zlib";
import {assetName, assetTypes, stagedSite} from "./asset_types.mjs";
import {startServer} from "./measure_server.mjs";

function fixture(t, files = {}) {
  const dir = mkdtempSync(join(tmpdir(), "measure-site-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  for (const [name, data] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, name)), {recursive: true});
    writeFileSync(join(dir, name), data);
  }
  return dir;
}

const legacy = JSON.parse(readFileSync(new URL("./artifact_files.json", import.meta.url)));
const fixed = {...legacy};
for (const key of ["workspace.js", "workspace.css", "mcs-reactions.png"]) delete fixed[key];
const ui = {"workspace.js": "text/javascript", "workspace.css": "text/css", "visit_audio.js": "text/javascript",
  "theme/compact.css": "text/css", "theme/fonts/text.woff2": "font/woff2", "img/icon.PNG": "image/png"};
const split = {"workspace.js": "text/javascript", "theme/page.css": "text/css", "modules/view.mjs": "text/javascript"};
const hashes = Object.fromEntries(["application", "seed", "map", "map_metadata", "runtime", "shell"].map(key => [key, "a".repeat(64)]));
const bundle = {format: "office-v1", ui, hashes};
function officeFiles(assets = ui) {
  const files = Object.fromEntries(Object.keys({...fixed, ...assets}).map(name => [name, "合成 " + name]));
  return {...files, "version.json": JSON.stringify({bundle: {...bundle, ui: assets}})};
}

async function open(t, site, options) {
  const server = await startServer(site, options);
  t.after(() => server.close());
  return server;
}

function read(server, name = "", options = {}) {
  const {hostname, port, pathname} = new URL(server.home);
  return new Promise((resolve, reject) => {
    const req = request({hostname, port, path: pathname + name, agent: false, ...options}, res => {
      const parts = [];
      res.on("data", bytes => parts.push(bytes));
      res.on("error", reject);
      res.on("end", () => resolve({status: res.statusCode, headers: res.headers, body: Buffer.concat(parts)}));
    });
    req.on("error", reject);
    req.end();
  });
}

test("loopback serves raw representations and measures GET, HEAD and revalidation independently", async t => {
  const index = Buffer.from("合成の画面");
  const files = {"index.html": index, "kitakyushu.sqlite.gz": gzipSync("synthetic roads"),
    "office.zip": Buffer.from("PK\x03\x04"), "worker.js": Buffer.from("postMessage(1)"),
    "pyodide.asm.wasm": Buffer.from([0, 97, 115, 109, 1, 0, 0, 0])};
  const server = await open(t, fixture(t, files));
  assert.match(server.home, /^http:\/\/127\.0\.0\.1:\d+\/hermes-mcs\/$/);
  const first = await read(server);
  assert.deepEqual(first.body, index);
  assert.equal(first.status, 200);
  const sha256 = createHash("sha256").update(index).digest("hex");
  assert.deepEqual(server.entries[0], {
    name: "index.html", method: "GET", mime: "text/html;charset=utf-8", sha256, status: 200,
    bodyBytes: index.length, outcome: "completed", cacheControl: server.cacheControl,
    ifNoneMatch: false, matched: false,
  });
  assert.equal(first.headers["cache-control"], "public, max-age=0, must-revalidate");
  assert.equal(first.headers.etag, '"' + sha256 + '"');
  for (const [name, mime] of [["kitakyushu.sqlite.gz", "application/gzip"], ["office.zip", "application/zip"],
    ["worker.js", "text/javascript"], ["pyodide.asm.wasm", "application/wasm"]]) {
    const result = await read(server, name);
    assert.equal(result.headers["content-type"], mime);
    assert.equal(result.headers["content-encoding"], undefined);
    assert.deepEqual(result.body, files[name]);
  }
  const head = await read(server, "index.html", {method: "HEAD"});
  assert.equal(head.status, 200);
  assert.equal(head.headers["content-length"], String(index.length));
  assert.equal(head.body.length, 0);
  assert.equal(server.entries.at(-1).bodyBytes, 0);
  for (const tag of [first.headers.etag, '"other", W/' + first.headers.etag, "*"]) {
    const hit = await read(server, "", {headers: {"If-None-Match": tag}});
    assert.equal(hit.status, 304);
    assert.equal(hit.body.length, 0);
    assert.deepEqual(server.entries.at(-1), {...server.entries[0], ifNoneMatch: true, matched: true,
      status: 304, bodyBytes: 0});
  }
});

test("changing only the stylesheet is reversible, also across a same-port restart", async t => {
  const site = fixture(t, {"index.html": "demo", "workspace.css": "body {}", "office.zip": "seed"});
  const server = await open(t, site);
  const initial = await read(server, "workspace.css");
  const seed = await read(server, "office.zip");
  const options = {headers: {"If-None-Match": initial.headers.etag}};
  assert.equal(server.updateUI(), true);
  const changed = await read(server, "workspace.css", options);
  assert.equal(changed.status, 200);
  assert.equal(server.entries.at(-1).ifNoneMatch, true);
  assert.equal(server.entries.at(-1).matched, false);
  assert.notEqual(changed.headers.etag, initial.headers.etag);
  assert.match(changed.body.toString(), /^body \{\}\s*\/\*/);
  assert.deepEqual(readFileSync(join(site, "workspace.css")), initial.body);
  assert.equal((await read(server, "office.zip", {headers: {"If-None-Match": seed.headers.etag}})).status, 304);
  assert.equal(server.updateUI(), false);
  assert.equal((await read(server, "workspace.css", options)).status, 304);
  await server.close();
  const next = await open(t, site, {port: Number(new URL(server.home).port)});
  assert.equal(next.home, server.home);
  assert.equal((await read(next, "workspace.css", options)).status, 304);
});

test("ui-only verifies the updated declared stylesheet, preferring workspace.css over split styles", async t => {
  for (const [assets, path] of [[split, "theme/page.css"], [{...split, "workspace.css": "text/css"}, "workspace.css"]]) {
    const server = await open(t, fixture(t, officeFiles(assets)));
    const original = server.files;
    const first = await read(server, path);
    assert.equal(server.updateUI(), true);
    assert.deepEqual(server.files.filter((file, i) => file.sha256 !== original[i].sha256).map(file => file.path), [path]);
    await read(server, "demo.css");
    await read(server, path, {method: "HEAD"});
    assert.equal(server.uiDownloaded(server.entries), false);
    const changed = await read(server, path, {headers: {"If-None-Match": first.headers.etag}});
    assert.equal(changed.status, 200);
    assert.equal(server.uiDownloaded(server.entries.slice(-1)), true);
    assert.equal(server.updateUI(), false);
    assert.deepEqual(server.files, original);
  }
  const scriptOnly = await open(t, fixture(t, officeFiles({"workspace.js": "text/javascript"})));
  assert.throws(() => scriptOnly.updateUI(), /Missing workspace stylesheet/);
});

test("the journal distinguishes unavailable files and never includes raw URL or header values", async t => {
  const server = await open(t, fixture(t, {"index.html": "demo"}));
  const held = "synthetic-unlogged";
  const known = await read(server, "index.html?token=" + held, {headers: {"If-None-Match": '"' + held + '"'}});
  assert.equal(known.status, 200);
  assert.equal(server.entries[0].name, "index.html");
  for (const [name, options, status] of [
    ["kitakyushu.sqlite.gz", {}, 404], [held, {}, 404], ["", {path: "/index.html"}, 404],
    ["", {method: "POST"}, 405], ["", {headers: {host: "other.invalid"}}, 421],
  ]) {
    const result = await read(server, name, options);
    assert.equal(result.status, status);
    assert.equal(result.headers["cache-control"], "no-store");
    assert.equal(server.entries.at(-1).outcome, "failed");
    assert.equal(server.entries.at(-1).bodyBytes, 0);
  }
  assert.equal(server.entries[1].name, "kitakyushu.sqlite.gz");
  assert.equal(server.entries[2].name, null);
  assert.ok(!JSON.stringify(server.entries).includes(held));
});

test("a partial server send has no known complete body count", {timeout: 5000}, async t => {
  const bytes = Buffer.from("synthetic archive");
  const server = await open(t, fixture(t, {"index.html": "demo", "office.zip": bytes}));
  // A large body can reach the socket before the client reads anything. Hold back
  // the rest of this one response so disconnecting must precede its finish event.
  t.mock.method(ServerResponse.prototype, "end", function(body) {
    this.write(body.subarray(0, 1));
    return this;
  }, {times: 1});
  const fragment = await new Promise((resolve, reject) => {
    const req = request(server.home + "office.zip", {agent: false}, res => {
      res.once("error", reject);
      res.once("data", part => {res.destroy(); resolve({part, length: res.headers["content-length"]});});
    });
    req.on("error", reject);
    req.end();
  });
  await server.close();
  assert.deepEqual(fragment, {part: bytes.subarray(0, 1), length: String(bytes.length)});
  assert.equal(server.entries[0].outcome, "aborted");
  assert.equal(server.entries[0].bodyBytes, null);
});

test("unversioned fixtures only accept a flat regular site", async t => {
  await assert.rejects(startServer(fixture(t)), /Missing site index/);
  await assert.rejects(startServer(fixture(t, {"index.html": ""})), /Empty site file/);
  await assert.rejects(startServer(fixture(t, {"index.html": "ok", "other.txt": "skip"})), /Unexpected site entry/);
  const site = fixture(t, {"index.html": "ok"});
  const links = fixture(t);
  symlinkSync(site, join(links, "site"));
  await assert.rejects(startServer(join(links, "site")), /regular site directory/);
  const aliased = fixture(t);
  symlinkSync(join(site, "index.html"), join(aliased, "index.html"));
  await assert.rejects(startServer(aliased), /Unexpected site entry/);
  mkdirSync(join(site, "nested"));
  await assert.rejects(startServer(site), /Unexpected site entry/);
  await assert.rejects(startServer(site, {port: "1234"}), /Invalid HTTP port/);
});

test("a legacy site keeps all 17 original names and types", async t => {
  const files = Object.fromEntries(Object.keys(legacy).map(name => [name, "legacy " + name]));
  files["version.json"] = JSON.stringify({tag: "v1.5.1"});
  const server = await open(t, fixture(t, files));
  assert.equal(server.files.length, 17);
  for (const [name, mime] of Object.entries(legacy)) assert.equal((await read(server, name)).headers["content-type"], mime);
  await assert.rejects(startServer(fixture(t, {...files, "visit_audio.js": "not declared"})), /Unexpected site entry/);
});

test("office-v1 replaces only the three old UI entries and keeps all fixed MIME types", () => {
  assert.deepEqual(Object.fromEntries(assetTypes({bundle: {...bundle, ui: split}})), {...fixed, ...split});
  for (const value of [null, {}, {...bundle, other: true}, {...bundle, format: "office-v2"}, {...bundle, ui: []}, {...bundle, ui: {}},
    {...bundle, hashes: {...hashes, map: "invalid"}}, {...bundle, hashes: {}}]) {
    assert.throws(() => assetTypes({bundle: value}), /Invalid site bundle/);
  }
});

test("the UI cannot declare private files, other origins, path aliases, conflicting names or incorrect types", () => {
  const types = extra => assetTypes({bundle: {...bundle, ui: {...ui, ...extra}}});
  for (const name of ["https://example.invalid/a.js", "//example.invalid/a.js", "/a.js", "../a.js", "lib/../a.js",
    "lib/./a.js", "lib//a.js", "lib\\a.js", "%2e%2e/a.js", "a?x.js", "a#x.js", ".hidden/a.js",
    "Developer-ui.js", "lib/admin.js", "ENROLL/form.js", "lib/enroll_test.js", "a.txt", "index.html",
    "Demo.js", "worker.js", "PYODIDE.MJS", "visit_AUDIO.js", "demo.css/a.js", "office.zip/a.js"]) {
    assert.throws(() => types({[name]: "text/javascript"}), /UI asset/, name);
  }
  for (const extra of [{"x.js": "text/css"}, {"x.css": "text/css;charset=utf-8"}, {"x.png": null},
    {"x.js": "text/javascript", "X.js/y.js": "text/javascript"}, {"x.js/y.js": "text/javascript", "X.js": "text/javascript"}]) {
    assert.throws(() => types(extra), /UI asset/);
  }
});

test("both static and HTTP checks use the staged bytes and only the selected base path", async t => {
  for (const basePath of ["/", "/hermes-mcs/"]) {
    const site = fixture(t, officeFiles()), {types, snapshot} = stagedSite(site);
    const files = snapshot(), home = "https://demo.invalid" + basePath;
    const server = await open(t, site, {basePath});
    assert.equal(new URL(server.home).pathname, basePath);
    assert.equal(assetName(home, home, types), "index.html");
    assert.equal(assetName("https://other.invalid" + basePath + "workspace.js", home, types), null);
    assert.equal((await read(server)).status, 200);
    writeFileSync(join(site, "img/icon.PNG"), "changed after startup");
    for (const [path, mime] of Object.entries(ui)) {
      const name = assetName(home + path + "?v=1", home, types);
      assert.equal(name, path);
      const result = await read(server, path + "?v=1");
      assert.equal(result.status, 200);
      assert.equal(result.headers["content-type"], mime);
      assert.deepEqual(result.body, files.get(name));
      assert.equal(result.body.toString(), "合成 " + path);
      assert.equal(server.entries.at(-1).name, path);
    }
    for (const path of ["mcs-reactions.png", "img/../workspace.js", "%2e%2e/worker.js", "theme/", "img/unknown.png"]) {
      assert.equal(assetName(home + path, home, types), null);
      assert.equal((await read(server, path)).status, 404);
      assert.equal(server.entries.at(-1).name, null);
    }
    const other = basePath === "/" ? "/hermes-mcs/" : "/";
    assert.equal((await read(server, "", {path: other})).status, 404);
  }
  await assert.rejects(startServer(fixture(t), {basePath: "/other/"}), /Invalid site base path/);
});

test("missing, unlisted or linked bundle inputs fail before serving any file", async t => {
  const files = officeFiles();
  const missing = {...files};
  delete missing["theme/compact.css"];
  await assert.rejects(startServer(fixture(t, missing)), /Missing site file/);
  for (const path of ["mcs-reactions.png", "theme/unlisted.css"]) {
    await assert.rejects(startServer(fixture(t, {...files, [path]: "extra"})), /Unexpected site entry/);
  }
  const outside = fixture(t, files);
  for (const [name, link] of [["version.json", symlinkSync], ["img", symlinkSync],
    ["theme/fonts/text.woff2", symlinkSync], ["img/icon.PNG", linkSync]]) {
    const site = fixture(t, files);
    rmSync(join(site, name), {recursive: true});
    link(join(outside, name), join(site, name));
    await assert.rejects(startServer(site), /Unexpected site entry/);
  }
});
