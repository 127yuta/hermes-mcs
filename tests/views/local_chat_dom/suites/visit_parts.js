"use strict";
// Keep the actual visit controls before a redraw can replace their row or form.
// The same visit can also have a live list elsewhere on the shared page.
const assert = require("node:assert/strict"), vm = require("node:vm");
const {sandbox, content} = require("../runtime");

function visitParts() {
  const boxes = new Set(), selector = ".visit-audio, .visit-transcript";
  function keep(root) {
    assert.ok(root, "the visit control or its container is missing");
    if (root.matches(selector)) boxes.add(root);
    for (const box of root.querySelectorAll(selector)) boxes.add(box);
    return root;
  }
  function close() {
    if (!boxes.size) return;
    for (const box of boxes) {
      box.remove();
      // In the fake DOM, a standalone control has no parent and remove() leaves it connected.
      box.isConnected = false;
    }
    sandbox.audioForget();
    const active = vm.runInContext("[...audioRecorders, ...transcriptBoxes]", sandbox);
    assert.ok(active.every(item => !boxes.has(item.box)), "the visit still has a registered control");
  }
  return {keep, close};
}

// The previous save may have succeeded while the person was still composing the next value.
function assertPendingVisitDraft(editor, field, expected) {
  assert.equal(field.value, expected);
  assert.equal(editor.dataset.unsaved, "true");
  assert.ok(sandbox.hasEditors(editor.parentNode), "leaving still protects the unsent input");
  const status = content(editor.querySelector(".record-check-status") || editor.querySelector(".record-result"));
  assert.match(status, /未保存/);
  assert.doesNotMatch(status, /保存しました|保存済み/);
}

module.exports = {visitParts, assertPendingVisitDraft};
