"use strict";
// The section runtime alone: which answers are dropped, what is aborted, and where focus goes after a redraw.
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
const kit = fs.readFileSync(path.join(__dirname, "../../mcs/views/local_chat/ui_kit.js"), "utf8");
function extract(name) {
  const start = kit.indexOf("function " + name + "(");
  assert.ok(start >= 0, name);
  return kit.slice(start, kit.indexOf("\n}", start) + 2);
}
const document = {activeElement: null};
const context = vm.createContext({document, AbortController});
for (const name of ["sectionRuntime", "holdFocus"]) vm.runInContext(extract(name), context);

const owner = {request: 0, other: 0};
const section = context.sectionRuntime(owner, "request"), neighbour = context.sectionRuntime(owner, "other");
let selected = true;
const first = section.begin(() => selected), beside = neighbour.begin();
assert.equal(owner.request, 1);
assert.equal(first.current(), true);
selected = false;
assert.equal(first.current(), false, "the read's own condition is asked each time");
selected = true;
// A newer read drops and aborts the older one, and leaves the other section alone.
const second = section.begin();
assert.deepEqual([first.current(), first.signal.aborted, second.current(), second.signal.aborted], [false, true, true, false]);
assert.deepEqual([beside.current(), beside.signal.aborted, owner.other], [true, false, 1]);
// Following starts nothing: the read in flight goes on, and both end together.
const shown = section.follow();
assert.deepEqual([shown(), owner.request, second.signal.aborted], [true, 2, false]);
section.cancel();
assert.deepEqual([shown(), second.current(), second.signal.aborted, owner.request], [false, false, true, 3]);
// Where AbortController does not exist the generation alone drops the answer.
delete context.AbortController;
const plain = section.begin();
assert.equal(plain.signal, null);
section.cancel();
assert.equal(plain.current(), false);

const inside = {}, box = {contains: node => node === inside};
const target = {focused: 0, focus(options) {assert.equal(options.preventScroll, true); ++this.focused;}};
document.activeElement = inside;
const held = context.holdFocus(box);
document.activeElement = null;
held(target);
assert.equal(target.focused, 1, "focus inside the redrawn box moves to its replacement");
held(undefined);
context.holdFocus(box)(target);
context.holdFocus(null)(target);
assert.equal(target.focused, 1, "a reader elsewhere keeps their place");
