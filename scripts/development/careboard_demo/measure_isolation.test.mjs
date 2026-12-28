import assert from "node:assert/strict";
import test from "node:test";
import {fromFiles, withStyle} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";
import {locate, prepare, respond} from "./site_server.mjs";

const coep = "cross-origin-embedder-policy";

test("private previews cannot contribute traffic samples even with only one preview marker", () => {
  for (const [file, marker] of [["index.html", '<script data-preview="true"></script>'],
    ["_headers", "/*\n  Cache-Control: private, no-store\n"]]) {
    const site = fromFiles(release());
    site.files.set(file, Buffer.concat([site.files.get(file), Buffer.from(marker)]));
    assert.doesNotThrow(() => prepare(site));
    assert.throws(() => prepare(site, {measureMemory: true}), /private preview/);
  }
});

test("only the measurement page and worker entry gain COEP, including on cache validation", () => {
  const original = fromFiles(release({contents: {ui: {"worker.js": "unrelated()"}}}));
  const headers = original.files.get("_headers").toString();
  for (const site of [original, withStyle(original)]) {
    const measured = prepare(site, {measureMemory: true}), ordinary = prepare(site);
    const worker = [...site.assets.keys()].find(name => site.role(name) === "worker" && name.endsWith("/worker.js"));
    assert.equal(measured.measurementWorker, worker);
    for (const base of ["/", "/hermes-mcs/"]) {
      for (const name of site.files.keys()) {
        const target = base + (name === "index.html" ? "" : name) + "?measureMemory=true";
        const place = locate(target, base);
        for (const options of [{method: "GET"}, {method: "HEAD"}, {method: "GET", ifNoneMatch: ordinary.etags.get(name)}]) {
          const request = {...place, ...options}, expected = respond(ordinary, request);
          assert.equal(expected.headers[coep], undefined);
          if (name === "index.html" || name === worker) {
            assert.equal(expected.headers["cross-origin-opener-policy"], "same-origin");
            expected.headers[coep] = "require-corp";
          }
          // Compare all other headers (including the separate worker CSP), status and body.
          assert.deepEqual(respond(measured, request), expected, target);
        }
      }
    }
    for (const [method, path] of [["GET", "/index.html"], ["GET", "/missing"], ["POST", "/"], ["POST", "/" + worker]]) {
      assert.deepEqual(respond(measured, {method, path}), respond(ordinary, {method, path}));
    }
    assert.equal(respond(prepare(measured), {method: "GET", path: "/"}).headers[coep], undefined);
  }
  assert.equal(original.files.get("_headers").toString(), headers);
});

test("a missing or ambiguous worker cannot silently disable memory measurements", () => {
  const site = fromFiles(release());
  const name = [...site.assets.keys()].find(name => name.endsWith("/worker.js"));
  const assets = new Map(site.assets);
  assets.delete(name);
  assert.throws(() => prepare({...site, assets}, {measureMemory: true}), /one measurement worker/);
  assets.set(name, site.assets.get(name));
  assets.set(`assets/worker/${"0".repeat(64)}/worker.js`, site.assets.get(name));
  assert.throws(() => prepare({...site, assets}, {measureMemory: true}), /one measurement worker/);
});
