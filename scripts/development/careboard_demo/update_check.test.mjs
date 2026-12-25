import assert from "node:assert/strict";
import test from "node:test";
import {usage} from "./measure_results.mjs";
import {fromFiles} from "./site.mjs";
import {release} from "./site_fixture.test.mjs";
import {changedRoles, judge} from "./update_check.mjs";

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
