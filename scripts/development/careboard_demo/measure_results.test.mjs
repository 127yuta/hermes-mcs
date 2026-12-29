import assert from "node:assert/strict";
import test from "node:test";
import {summarize, traffic, usage} from "./measure_results.mjs";
import {fromFiles} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";

const site = fromFiles(release());
const file = end => [...site.files.keys()].find(name => name.endsWith(end));
const wasm = file(".wasm"), style = file("workspace.css"), stdlib = file("python_stdlib.zip");
const [office, seed, map] = ["office", "seed", "map"].map(role => [...site.assets.keys()].find(name => site.role(name) === role));
const delivered = name => ({name, method: "GET", status: 200, outcome: "completed", bodyBytes: 10});
const hit = name => ({...delivered(name), status: 304, bodyBytes: 0});

test("response counts, sent bytes, revalidation and cache evidence stay distinct", () => {
  const entries = [hit(seed), delivered(wasm), hit(wasm), {...delivered(style), bodyBytes: 12},
    {...delivered("index.html"), method: "HEAD", bodyBytes: 0}];
  const events = [{name: map, disk: true, cached: true}, {name: stdlib, disk: false, cached: true}];
  const {assets, roles, bodyBytes} = traffic(entries, events, site);
  const asset = name => assets.find(asset => asset.name === name);
  assert.deepEqual([seed, map, wasm, stdlib, office, style, "index.html"].map(name => asset(name).cache),
    ["revalidated", "disk", "mixed", "cached", "unobserved", "transferred", "unobserved"]);
  assert.deepEqual(asset(wasm).statuses, [200, 304]);
  assert.equal(asset("_headers"), undefined);
  assert.deepEqual(roles.seed, {requests: 1, deliveries: 0, bodyBytes: 0});
  assert.deepEqual(roles.map, {requests: 0, deliveries: 0, bodyBytes: 0});
  assert.deepEqual(roles.runtime, {requests: 2, deliveries: 1, bodyBytes: 10});
  assert.deepEqual(roles.ui, {requests: 1, deliveries: 1, bodyBytes: 12});
  assert.equal(bodyBytes, 22);
});

test("the cost of a visit separates sent files, unchanged answers and files that were not requested", () => {
  const cost = usage([delivered(map), hit("index.html"), hit(wasm)], site);
  assert.deepEqual(cost.map, {bodyBytes: 10, sent: 1, unchanged: 0, reused: 0});
  assert.deepEqual(cost.seed, {bodyBytes: 0, sent: 0, unchanged: 0, reused: 1});
  assert.deepEqual(cost.runtime, {bodyBytes: 0, sent: 0, unchanged: 1, reused: 2});
  assert.deepEqual(cost.page, {bodyBytes: 0, sent: 0, unchanged: 1, reused: 3});
});

test("partial sends invalidate byte totals, but failed responses with measured empty bodies remain zero", () => {
  const incomplete = {...delivered(seed), outcome: "aborted", bodyBytes: null};
  const failed = {...delivered(map), status: 404, outcome: "failed", bodyBytes: 0};
  const result = traffic([incomplete, failed, delivered(wasm)], [], site);
  const asset = name => result.assets.find(asset => asset.name === name);
  assert.equal(result.bodyBytes, null);
  assert.equal(asset(seed).cache, "incomplete");
  assert.equal(result.roles.seed.bodyBytes, null);
  assert.equal(asset(map).cache, "failed");
  assert.equal(result.roles.map.bodyBytes, 0);
  assert.equal(result.roles.runtime.bodyBytes, 10);
  const unknown = traffic(null, null, site);
  assert.equal(unknown.bodyBytes, null);
  assert.equal(unknown.assets[0].requests, null);
  assert.equal(unknown.roles.map.bodyBytes, null);
  assert.equal(traffic([], [], site).bodyBytes, 0);
});

test("scenario summaries count partial startup separately and omit unavailable values, retaining measured zero", () => {
  const base = {scenario: "first", startup: "ready", map: "ready", workerReadyMs: 10, chatsMs: 13,
    interactiveMs: 14, mapMs: 20, memoryBytes: null, traffic: traffic([delivered(map)], [], site)};
  const {first, reload} = summarize([{...base, mapPeakMemoryBytes: 500},
    {...base, workerReadyMs: 0, mapPeakMemoryBytes: 300, traffic: traffic([hit(map)], [], site)},
    {...base, map: "failed", workerReadyMs: 2, mapMs: null, traffic: null},
    {scenario: "first", startup: "timeout", map: "unobserved", traffic: {bodyBytes: null}},
    {...base, scenario: "reload", interactiveMs: 7}]);
  assert.deepEqual([first.trials, first.startupSuccesses, first.mapSuccesses, first.successes], [4, 3, 2, 2]);
  assert.deepEqual(first.workerReadyMs, {count: 3, median: 2, max: 10});
  assert.deepEqual(first.mapMs, {count: 2, median: 20, max: 20});
  assert.deepEqual(first.memoryBytes, {count: 0, median: null, max: null});
  assert.deepEqual(first.mapPeakMemoryBytes, {count: 2, median: 400, max: 500});
  assert.deepEqual(reload.mapPeakMemoryBytes, {count: 0, median: null, max: null});
  assert.deepEqual(first.bodyBytes, {count: 2, median: 5, max: 10});
  assert.deepEqual(first.roles.map, first.bodyBytes);
  assert.deepEqual(reload.interactiveMs, {count: 1, median: 7, max: 7});
});

test("a server inventory alone does not confirm a UI update", () => {
  const row = {scenario: "ui-only", startup: "ready", map: "ready", traffic: traffic([], [], site)};
  const result = summarize([row, {...row, uiDownloaded: false},
    {...row, uiDownloaded: true, traffic: traffic([delivered(style)], [], site)}]);
  assert.equal(result["ui-only"].trials, 3);
  assert.equal(result["ui-only"].successes, 1);
});
