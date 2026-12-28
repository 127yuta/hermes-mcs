import assert from "node:assert/strict";
import test from "node:test";
import {usage} from "./measure_results.mjs";
import {fromFiles} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";
import {changedRoles, judge, judgeKept} from "./update_check.mjs";

const base = fromFiles(release());
const sent = (site, role) => [...site.assets].filter(([, asset]) => asset.role === role)
  .map(([name, asset]) => ({name, method: "GET", status: 200, outcome: "completed", bodyBytes: asset.bytes}));

test("an update names the roles whose files are new, and going back needs nothing new", () => {
  for (const [contents, expected] of [[{map: "new roads"}, ["manifest", "map"]], [{seed: "new ledger"}, ["manifest", "seed"]],
    [{ui: {"workspace.js": "ui(2)"}}, ["manifest", "ui"]]]) {
    assert.deepEqual(changedRoles(base, fromFiles(release({contents}))), expected);
  }
  assert.deepEqual(changedRoles(base, fromFiles(release({tag: "v1.5.1"}))), []);
});

test("an unchanged large file may not be sent, and a changed one must be", () => {
  judge(usage([], base), []);
  judge(usage(sent(base, "map"), base), ["map"]);
  judge(usage(sent(base, "ui"), base), []);
  assert.throws(() => judge(usage(sent(base, "map"), base), []), /map was downloaded again/);
  assert.throws(() => judge(usage(sent(base, "runtime"), base), ["map"]), /map was not downloaded again/);
  assert.throws(() => judge(usage([], base), ["seed"]), /seed was not downloaded again/);
  judge(usage(sent(base, "map"), base), [], ["seed", "runtime"]);
  // An unfinished transfer proves nothing.
  assert.throws(() => judge(usage([{...sent(base, "map")[0], outcome: "aborted", bodyBytes: null}], base), []));
});

test("each missing public file must arrive once, completely, including on a cold visit", () => {
  const [map] = sent(base, "map"), [seed] = sent(base, "seed");
  judgeKept([seed, map], null, base);
  judgeKept([{...map, status: 304, bodyBytes: 0}], base, base);
  judgeKept([map], base, base, ["seed", "runtime"]);  // Damaged map, recovery may use the HTTP cache.
  assert.throws(() => judgeKept([seed], null, base), /not delivered/);
  assert.throws(() => judgeKept([seed, map, map], null, base), /downloaded again/);
  assert.throws(() => judgeKept([seed, {...map, bodyBytes: 1}], null, base), /in full/);
  assert.throws(() => judgeKept([{...map, outcome: "aborted", bodyBytes: null}], base, base), /incomplete/);
});

test("file accounting distinguishes partial map reuse from a complete repack", () => {
  // Synthetic inventories only. The site-v2 generator still publishes one file per map.
  const map = text => [...fromFiles(release({contents: {map: text}})).assets].find(([, asset]) => asset.role === "map");
  const [a, b, c, d] = ["north", "south", "east!", "west!"].map(map);
  const retained = {assets: new Map([a, b])};
  const partial = {assets: new Map([a, c])}, repacked = {assets: new Map([c, d])};
  const [same, changed] = sent(partial, "map");
  judgeKept([changed], retained, partial);
  judgeKept([changed, {...same, status: 304, bodyBytes: 0}], retained, partial);
  assert.throws(() => judgeKept([same], retained, partial), /downloaded again/);
  assert.throws(() => judgeKept([same, changed], retained, partial), /downloaded again/);
  assert.throws(() => judgeKept([{...changed, status: 304, bodyBytes: 0}], retained, partial), /not delivered/);
  judgeKept(sent(repacked, "map"), retained, repacked);
  assert.throws(() => judgeKept([changed], retained, repacked), /not delivered/);
  const unopened = {assets: new Map()};
  judgeKept([same, changed], unopened, partial);
  assert.throws(() => judgeKept([changed], unopened, partial), /not delivered/);
});
