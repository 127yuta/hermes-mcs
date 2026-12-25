import assert from "node:assert/strict";
import {execFile} from "node:child_process";
import {createServer} from "node:http";
import {once} from "node:events";
import {fileURLToPath} from "node:url";
import test from "node:test";
import {Undecided} from "./http_check.mjs";
import {classify, exitCode} from "./smoke.mjs";

const program = fileURLToPath(new URL("./smoke.mjs", import.meta.url));
const run = (...args) => new Promise(done => execFile(process.execPath, [program, ...args],
  (error, stdout, stderr) => done({code: error?.code ?? 0, stderr})));

test("a refusal is told apart from a broken screen", () => {
  assert.equal(exitCode(new Undecided("refused")), 75);
  assert.equal(exitCode(new Error("the map has no roads")), 1);
  assert.equal(exitCode(classify(new Error("timeout"), {url: "https://demo.invalid/", seen: {interrupted: true, errors: []}})), 75);
  assert.equal(exitCode(classify(new Error("unexpected browser events"), {
    url: "https://demo.invalid/", seen: {interrupted: true, errors: ["content security policy"]},
  })), 1);
  assert.equal(exitCode(classify(new Error("timeout"), {url: undefined, seen: {interrupted: true, errors: []}})), 1);
});

test("a public address that refuses or disappears is undecided, and one without the demo has failed", async t => {
  const server = createServer((req, res) => {
    res.statusCode = Number(req.url.split("/")[1]);
    res.end("synthetic-body");
  }).listen(0, "127.0.0.1");
  t.after(() => server.close());
  await once(server, "listening");
  const home = `http://127.0.0.1:${server.address().port}/`;
  for (const [status, code] of [[403, 75], [429, 75], [503, 75], [404, 1]]) {
    const result = await run("--url", home + status);
    assert.equal(result.code, code, String(status));
    assert(!result.stderr.includes("synthetic-body") && !result.stderr.includes(home));
  }
  assert.equal((await run("--url", "http://127.0.0.1:1/")).code, 75);
});

test("arguments that contradict each other start nothing", async () => {
  for (const args of [[], ["a", "b"], ["a", "--browser", "other"], ["a", "--server", "other"], ["a", "--unknown"],
    ["--url", "https://demo.invalid/", "--server", "node"], ["a", "--server", "wrangler", "--base-path", "/hermes-mcs/"],
    ["a", "--trials", "2"], ["a", "--measure", "file", "--browser", "webkit"]]) {
    assert.equal((await run(...args)).code, 2, args.join(" "));
  }
});
