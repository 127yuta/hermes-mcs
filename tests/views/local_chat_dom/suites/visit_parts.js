"use strict";
// Keep the actual visit controls before a redraw can replace their row or form.
// The same visit can also have a live list elsewhere on the shared page.
const assert = require("node:assert/strict"), vm = require("node:vm");
const {sandbox} = require("../runtime");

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

module.exports = {visitParts};
