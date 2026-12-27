import assert from "node:assert/strict";
import {execFile} from "node:child_process";
import test from "node:test";
import {fileURLToPath} from "node:url";
import {check, exitCode} from "./http_check.mjs";
import {fromFiles, withStyle} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";
import {startServer} from "./site_server.mjs";

const program = fileURLToPath(new URL("./http_check.mjs", import.meta.url));
const run = (...args) => new Promise(done => execFile(process.execPath, [program, ...args],
  (error, stdout, stderr) => done({code: error?.code ?? 0, stdout, stderr})));

async function live(t, options) {
  const site = fromFiles(release());
  const server = await startServer(site, options);
  t.after(() => server.close());
  return {site, home: server.home};
}
// Change one kind of answer on the way back, as a wrong configuration or a proxy would.
const altered = (match, change) => async (url, options) => {
  const reply = await fetch(url, options);
  if (!match.test(new URL(url).pathname)) return reply;
  const body = Buffer.from(await reply.arrayBuffer());
  return change({status: reply.status, headers: new Headers(reply.headers), body});
};
const answer = ({status, headers, body}) => new Response([204, 304].includes(status) ? null : body, {status, headers});
const codes = result => [...new Set(result.failures.map(failure => failure.code))].sort();

test("a faithful server passes at both base paths, with and without the staged site", async t => {
  for (const basePath of ["/", "/hermes-mcs/"]) {
    const {site, home} = await live(t, {basePath});
    for (const options of [{}, {site}]) {
      const result = await check(home, options);
      assert.deepEqual([result.state, result.failures], ["passed", []]);
      assert.deepEqual(result.version, {tag: "HEAD", commit: "a".repeat(40), manifest: site.version.manifest});
      assert(result.requests > 2 * site.assets.size);
      assert(!JSON.stringify(result).includes(home));
    }
  }
});

test("each wrong answer has its own code", async t => {
  const {home} = await live(t);
  const set = (key, value) => reply => { reply.headers.set(key, value); return answer(reply); };
  for (const [match, change, expected] of [
    [/\/seed\//, reply => answer({...reply, body: Buffer.from("other")}), ["content"]],
    [/\.wasm$/, set("content-type", "text/plain"), ["type"]],
    [/\.sqlite\.gz$/, set("content-encoding", "gzip"), ["content_encoding"]],
    [/\/worker\//, set("content-security-policy", "frame-ancestors 'none'"), ["content_security_policy"]],
    [/\/map\//, set("cache-control", "public, max-age=0"), ["cache_control"]],
    [/version\.json$/, set("cache-control", "public, max-age=31536000, immutable"), ["cache_control"]],
    [/NOTICE\.txt$/, reply => { reply.headers.delete("x-content-type-options"); return answer(reply); }, ["x_content_type_options"]],
    [/\/office\//, reply => answer({...reply, status: 200}), ["not_modified"]],
    [/api\/x$/, reply => new Response("<!doctype html>", {status: 200, headers: reply.headers}), ["html", "status"]],
    [/none\.js$/, set("cache-control", "public, max-age=31536000, immutable"), ["cache_control"]],
    [/_headers$/, () => new Response("/*", {status: 200}), ["status"]],
    [/\/index\.html$/, reply => { reply.headers.delete("location"); return answer(reply); }, ["redirect"]],
    [/\/index\.html$/, set("location", ""), ["redirect"]],
  ]) {
    const result = await check(home, {fetcher: altered(match, change)});
    assert.deepEqual([result.state, codes(result)], ["failed", expected], String(match));
  }
});

test("weak validators and reordered cache directives are accepted", async t => {
  const {home} = await live(t);
  const result = await check(home, {fetcher: altered(/./, reply => {
    const {headers} = reply;
    if (headers.has("etag")) headers.set("etag", "W/" + headers.get("etag"));
    headers.set("cache-control", (headers.get("cache-control") ?? "").split(", ").reverse().join(", "));
    headers.delete("content-length");
    return answer(reply);
  })});
  assert.deepEqual([result.state, result.failures], ["passed", []]);
});

test("another release, a page instead of version.json, or no version is a failure", async t => {
  const {home} = await live(t);
  const other = fromFiles(release({contents: {map: "other roads"}}));
  assert.deepEqual(codes(await check(home, {site: other})), ["different_version"]);
  for (const reply of [() => new Response("<html></html>"), () => new Response(null, {status: 404})]) {
    const result = await check(home, {fetcher: altered(/version\.json$/, reply)});
    assert.deepEqual([result.state, codes(result), result.version], ["failed", ["invalid"], null]);
  }
});

test("a refusal or lost connection is undecided, unless a real mismatch was also seen", async t => {
  const {home} = await live(t);
  for (const status of [403, 429, 500, 503]) {
    const result = await check(home, {fetcher: async () => new Response("error code: 1010", {status})});
    assert.deepEqual([result.state, result.failures], ["unknown", []]);
  }
  assert.equal((await check(home, {fetcher: async () => { throw new TypeError("fetch failed"); }})).state, "unknown");
  const partial = altered(/\/map\/|\/seed\//, reply => reply.body.toString() === "roads" ? new Response(null, {status: 503})
    : answer({...reply, body: Buffer.from("other")}));
  assert.equal((await check(home, {fetcher: partial})).state, "failed");
  assert.equal((await check(home, {fetcher: altered(/\/map\//, () => new Response(null, {status: 503}))})).state, "unknown");
  assert.deepEqual(["passed", "failed", "unknown"].map(exitCode), [0, 1, 75]);
});

test("bad CLI arguments exit with code 2 rather than undecided", async () => {
  for (const args of [
    [],
    ["--unknown"],
    ["not-a-url"],
    ["https://demo.invalid/", "--base-path", "/hermes-mcs/"],
    ["--server", "node", "--site", "x", "--base-path", "/bad/"],
    ["--server", "cf", "--site", "x", "--base-path", "/hermes-mcs/"],
    ["--server", "cf", "--site", "x", "--base-path", "/bad/"],
    ["--server", "other", "--site", "x"],
  ]) {
    assert.equal((await run(...args)).code, 2, args.join(" "));
  }
});

test("after switching releases, old validators get 200 on changed entries and 304 on unchanged assets", async t => {
  const before = fromFiles(release()), after = withStyle(before);
  const server = await startServer(before);
  t.after(() => server.close());
  const firstPage = await fetch(server.home);
  const mapPath = [...before.assets.keys()].find(path => path.endsWith(".sqlite.gz"));
  const firstMap = await fetch(server.home + mapPath);

  server.switchTo(after);
  const updatedPage = await fetch(server.home, {headers: {"If-None-Match": firstPage.headers.get("etag")}});
  assert.equal(updatedPage.status, 200);
  const keptMap = await fetch(server.home + mapPath, {headers: {"If-None-Match": firstMap.headers.get("etag")}});
  assert.equal(keptMap.status, 304);

  const result = await check(server.home, {site: after});
  assert.deepEqual([result.state, result.failures], ["passed", []]);
});
