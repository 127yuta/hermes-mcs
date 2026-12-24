import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync} from "node:fs";
import {request, ServerResponse} from "node:http";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {gzipSync} from "node:zlib";
import {startServer} from "./measure_server.mjs";

function fixture(t, files = {}) {
  const dir = mkdtempSync(join(tmpdir(), "measure-site-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  for (const [name, data] of Object.entries(files)) writeFileSync(join(dir, name), data);
  return dir;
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

test("only a flat regular site can start", async t => {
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
