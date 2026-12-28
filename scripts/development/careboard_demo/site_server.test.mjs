import assert from "node:assert/strict";
import {request, ServerResponse} from "node:http";
import test from "node:test";
import {fromFiles, withStyle} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";
import {applyHeaders, parseHeaders, startServer} from "./site_server.mjs";

const apply = (text, path, defaults = {}) => applyHeaders(parseHeaders(text), path, defaults);
const name = (site, end) => [...site.files.keys()].find(name => name.endsWith(end));

async function open(t, options, files = release()) {
  const server = await startServer(fromFiles(files), options);
  t.after(() => server.close());
  return server;
}

// fetch() would normalize the path and follow what is tested here.
function read(server, path, options = {}) {
  const {hostname, port} = new URL(server.home);
  return new Promise((resolve, reject) => {
    const req = request({hostname, port, path, agent: false, ...options}, res => {
      const parts = [];
      res.on("data", bytes => parts.push(bytes));
      res.on("error", reject);
      res.on("end", () => resolve({status: res.statusCode, headers: res.headers, body: Buffer.concat(parts)}));
    });
    req.on("error", reject);
    req.end();
  });
}

test("rules that match together join their values, and a single rule replaces the default", () => {
  const text = "/*\n  X-Demo: wide\n/a/*\n  X-Demo: narrow\n  Cache-Control: immutable\n";
  const defaults = {"cache-control": "max-age=0"};
  assert.deepEqual(apply(text, "/a/x", defaults), {"cache-control": "immutable", "x-demo": "wide, narrow"});
  assert.deepEqual(apply(text, "/b", defaults), {"cache-control": "max-age=0", "x-demo": "wide"});
});

test("a removal drops earlier values and the default, then its own rule may set a new one", () => {
  const wide = "/*\n  X-Demo: wide\n";
  assert.deepEqual(apply(wide + "/a/*\n  X-Demo: narrow\n  ! X-Demo\n", "/a/x"), {"x-demo": "narrow"});
  assert.deepEqual(apply(wide + "/a/*\n  ! x-demo\n  ! Cache-Control\n", "/a/x", {"cache-control": "max-age=0"}), {});
});

test("the narrow rule is applied last, wherever it stands in the file", () => {
  assert.deepEqual(apply("/a/*\n  ! X-Demo\n  X-Demo: narrow\n/*\n  X-Demo: wide\n", "/a/x"), {"x-demo": "narrow"});
});

test("a rule for one address does not reach others", () => {
  const text = "/\n  X-Demo: home\n/a/*.js\n  X-Demo: script\n";
  assert.deepEqual(["/", "/a", "/a/b/c.js", "/a/c.css"].map(path => apply(text, path)["x-demo"]), ["home", undefined, "script", undefined]);
});

test("rules that Cloudflare would drop or that are not supported here are refused", () => {
  for (const text of ["/*\n  !X-Demo\n", "/*\n  X-Demo\n", "/*\n  X-Demo:\n", "X-Demo: 1\n", "/a/*/b/*\n  X-Demo: 1\n", "/:id\n  X-Demo: 1\n",
    "/*\n  X-Demo: " + "a".repeat(2000), Array.from({length: 101}, (_, i) => `/${i}\n  X-Demo: 1`).join("\n")]) {
    assert.throws(() => parseHeaders(text), undefined, text.slice(0, 20));
  }
});

test("files, missing files, redirects and other methods are answered like Workers static assets", async t => {
  for (const basePath of ["/", "/hermes-mcs/"]) {
    const server = await open(t, {basePath}), {files} = server.site;
    const style = name(server.site, "workspace.css"), worker = name(server.site, "worker.js"), map = name(server.site, ".sqlite.gz");
    assert.equal(new URL(server.home).pathname, basePath);
    const page = await read(server, basePath);
    assert.equal(page.status, 200);
    assert.deepEqual(page.body, files.get("index.html"));
    assert.equal(page.headers["content-type"], "text/html; charset=utf-8");
    assert.equal(page.headers["cache-control"], "public, max-age=0, must-revalidate, no-transform");
    assert.equal((await read(server, basePath + "version.json")).headers["cache-control"], "public, max-age=0, must-revalidate");
    assert.equal((await read(server, basePath + style + "?x=1")).headers["cache-control"], "public, max-age=31536000, immutable");
    assert.match((await read(server, basePath + worker)).headers["content-security-policy"], /^default-src 'none'; script-src/);
    const packed = await read(server, basePath + map);
    assert.equal(packed.headers["content-type"], "application/gzip");
    assert.equal(packed.headers["content-encoding"], undefined);

    const {etag} = page.headers;
    for (const validator of [etag, "W/" + etag]) {
      const same = await read(server, basePath, {headers: {"If-None-Match": validator}});
      assert.deepEqual([same.status, same.body.length, same.headers["cache-control"]], [304, 0, page.headers["cache-control"]]);
    }
    for (const validator of ['"other"', `"other", ${etag}`, "*"]) {
      assert.equal((await read(server, basePath, {headers: {"If-None-Match": validator}})).status, 200);
    }
    const folders = new Set([...files.keys()].filter(path => path.split("/").length >= 4)
      .map(path => path.slice(0, path.lastIndexOf("/") + 1)));
    for (const path of ["api/x", "_headers", "assets/ui/" + "0".repeat(64) + "/none.js", "%2e%2e/version.json", "%", "assets/",
      ...[...folders].map(folder => folder + "none.js")]) {
      const missing = await read(server, basePath + path);
      assert.deepEqual([missing.status, missing.body.length, missing.headers["content-type"], missing.headers["cache-control"]],
        [404, 0, undefined, undefined], path);
      assert.equal(missing.headers["x-content-type-options"], "nosniff");
    }
    for (const [path, target] of [["index.html?x=1", "?x=1"], ["index", ""], ["%6eotice.txt", null], ["%4eOTICE.txt", "NOTICE.txt"]]) {
      const moved = await read(server, basePath + path);
      if (target === null) assert.equal(moved.status, 404);
      else assert.deepEqual([moved.status, moved.headers.location], [307, basePath + target]);
    }
    assert.equal((await read(server, basePath, {method: "POST"})).status, 405);
    assert.equal((await read(server, basePath + "none", {method: "POST"})).status, 404);
    const head = await read(server, basePath, {method: "HEAD"});
    assert.deepEqual([head.status, head.body.length, head.headers["content-length"]], [200, 0, undefined]);
  }
  const project = await open(t, {basePath: "/hermes-mcs/"});
  assert.equal((await read(project, "/hermes-mcs")).headers.location, "/hermes-mcs/");
  assert.equal((await read(project, "/")).status, 404);
});

test("switching keeps the address and changes only what differs", async t => {
  const server = await open(t), {home, site} = server, next = withStyle(site);
  const style = name(site, "workspace.css"), map = name(site, ".sqlite.gz");
  const before = await read(server, "/"), roads = await read(server, "/" + map), version = await read(server, "/version.json");
  server.switchTo(next);
  assert.equal(server.home, home);
  const removed = await read(server, "/" + style);
  assert.deepEqual([removed.status, removed.headers["cache-control"], removed.headers.location], [404, undefined, undefined]);
  assert.match((await read(server, "/" + name(next, "workspace.css"))).body.toString(), /UI update/);
  assert.equal((await read(server, "/", {headers: {"If-None-Match": before.headers.etag}})).status, 200);
  const updated = await read(server, "/version.json", {headers: {"If-None-Match": version.headers.etag}});
  assert.deepEqual([updated.status, updated.body, updated.headers["cache-control"]],
    [200, next.files.get("version.json"), "public, max-age=0, must-revalidate"]);
  assert.equal((await read(server, "/" + map, {headers: {"If-None-Match": roads.headers.etag}})).status, 304);
  server.switchTo(site);
  assert.equal((await read(server, "/", {headers: {"If-None-Match": before.headers.etag}})).status, 304);
  assert.equal((await read(server, "/version.json", {headers: {"If-None-Match": version.headers.etag}})).status, 304);
});

test("the journal has names, roles and sizes, and never raw addresses or header values", async t => {
  const server = await open(t), held = "synthetic-unlogged";
  await read(server, "/?token=" + held, {headers: {"If-None-Match": `"${held}"`}});
  await read(server, "/" + held);
  await read(server, "/", {method: "HEAD"});
  assert.deepEqual(server.entries, [
    {name: "index.html", role: "page", method: "GET", status: 200, outcome: "completed", bodyBytes: server.site.files.get("index.html").length},
    {name: null, role: null, method: "GET", status: 404, outcome: "failed", bodyBytes: 0},
    {name: "index.html", role: "page", method: "HEAD", status: 200, outcome: "completed", bodyBytes: 0},
  ]);
});

test("a partial server send has no known complete body count", {timeout: 5000}, async t => {
  const server = await open(t), map = name(server.site, ".sqlite.gz");
  // A large body can reach the socket before the client reads anything. Hold back
  // the rest of this one response so disconnecting must precede its finish event.
  t.mock.method(ServerResponse.prototype, "end", function(body) {
    this.write(body.subarray(0, 1));
    return this;
  }, {times: 1});
  await new Promise((resolve, reject) => {
    const req = request(server.home + map, {agent: false}, res => {
      res.once("error", reject);
      res.once("data", () => { res.destroy(); resolve(); });
    });
    req.on("error", reject);
    req.end();
  });
  await server.close();
  assert.equal(server.entries[0].outcome, "aborted");
  assert.equal(server.entries[0].bodyBytes, null);
});

test("an invalid port or base path never opens a server", async () => {
  const site = fromFiles(release());
  await assert.rejects(startServer(site, {port: "1234"}), /Invalid HTTP port/);
  await assert.rejects(startServer(site, {basePath: "/other/"}), /Invalid site base path/);
});
