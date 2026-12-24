import assert from "node:assert/strict";
import test from "node:test";
import {summarize, traffic} from "./measure_results.mjs";

const paths = ["office.zip", "kitakyushu.sqlite.gz", "pyodide.asm.wasm", "python_stdlib.zip",
  "pyodide-lock.json", "workspace.css", "index.html"];
const files = paths.map(path => ({path, bytes: 10, sha256: "original"}));
const delivered = name => ({name, method: "GET", status: 200, outcome: "completed", bodyBytes: 10, sha256: "original"});
const hit = name => ({...delivered(name), status: 304, bodyBytes: 0});

test("response counts, sent bytes, revalidation and cache evidence stay distinct", () => {
  const entries = [hit(paths[0]), delivered(paths[2]), hit(paths[2]), {...delivered(paths[5]), bodyBytes: 12, sha256: "changed"},
    {...delivered(paths[6]), method: "HEAD", bodyBytes: 0}];
  const events = [{name: paths[1], disk: true, cached: true}, {name: paths[3], disk: false, cached: true}];
  const {assets, groups, bodyBytes} = traffic(entries, events, files);
  assert.deepEqual(assets.map(asset => asset.cache),
    ["revalidated", "disk", "mixed", "cached", "unobserved", "transferred", "unobserved"]);
  assert.deepEqual(assets[2].statuses, [200, 304]);
  assert.equal(assets[5].sha256, "changed");
  assert.equal(files[5].sha256, "original");
  assert.equal(assets[4].group, "runtime");
  assert.deepEqual(groups, {
    seed: {requests: 1, deliveries: 0, bodyBytes: 0}, map: {requests: 0, deliveries: 0, bodyBytes: 0},
    runtime: {requests: 2, deliveries: 1, bodyBytes: 10}, ui: {requests: 2, deliveries: 1, bodyBytes: 12},
  });
  assert.equal(bodyBytes, 22);
});

test("partial sends invalidate byte totals, but failed responses with measured empty bodies remain zero", () => {
  const incomplete = {...delivered(paths[0]), outcome: "aborted", bodyBytes: null};
  const failed = {...delivered(paths[1]), status: 404, outcome: "failed", bodyBytes: 0, sha256: null};
  const result = traffic([incomplete, failed, delivered(paths[2])], [], files);
  assert.equal(result.bodyBytes, null);
  assert.equal(result.assets[0].cache, "incomplete");
  assert.equal(result.groups.seed.bodyBytes, null);
  assert.equal(result.assets[1].cache, "failed");
  assert.equal(result.groups.map.bodyBytes, 0);
  assert.equal(result.groups.runtime.bodyBytes, 10);
  const unknown = traffic(null, null, files);
  assert.equal(unknown.bodyBytes, null);
  assert.equal(unknown.assets[0].requests, null);
  assert.equal(unknown.groups.map.bodyBytes, null);
  assert.equal(traffic([], [], files).bodyBytes, 0);
});

test("scenario summaries count partial startup separately and omit unavailable values, retaining measured zero", () => {
  const base = {scenario: "first", startup: "ready", map: "ready", workerReadyMs: 10, chatsMs: 13,
    interactiveMs: 14, mapReadyMs: 20, memoryBytes: null, traffic: traffic([delivered(paths[1])], [], files)};
  const {first, reload} = summarize([base, {...base, workerReadyMs: 0, traffic: traffic([hit(paths[1])], [], files)},
    {...base, map: "failed", workerReadyMs: 2, mapReadyMs: null, traffic: null},
    {scenario: "first", startup: "timeout", map: "unobserved", traffic: {bodyBytes: null}},
    {...base, scenario: "reload", interactiveMs: 7}]);
  assert.deepEqual([first.trials, first.startupSuccesses, first.mapSuccesses, first.successes], [4, 3, 2, 2]);
  assert.deepEqual(first.workerReadyMs, {count: 3, median: 2, max: 10});
  assert.deepEqual(first.mapReadyMs, {count: 2, median: 20, max: 20});
  assert.deepEqual(first.memoryBytes, {count: 0, median: null, max: null});
  assert.deepEqual(first.bodyBytes, {count: 2, median: 5, max: 10});
  assert.deepEqual(first.groups.map, first.bodyBytes);
  assert.deepEqual(reload.interactiveMs, {count: 1, median: 7, max: 7});
});

test("a server inventory alone does not confirm a UI update", () => {
  const row = {scenario: "ui-only", startup: "ready", map: "ready", traffic: traffic([], [], files)};
  const result = summarize([row, {...row, uiDownloaded: false},
    {...row, uiDownloaded: true, traffic: traffic([delivered("workspace.css")], [], files)}]);
  assert.equal(result["ui-only"].trials, 3);
  assert.equal(result["ui-only"].successes, 1);
});
