"use strict";
const assert = require("node:assert/strict");
const {document} = require("../runtime");
const {rxWorkspaceHarness} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxEntryStats() {
  const h = rxWorkspaceHarness(), hidden = document.hidden;
  try {
    const form = document.createElement("form");
    let clock = 0;
    const counter = h.run("rxEntryCounter")(form, "blank", () => clock);
    form.listeners.click({});
    clock = 2500;
    form.listeners.keydown({key: "合成"});
    form.listeners.keydown({key: "Shift"});
    form.listeners.keydown({key: "A", repeat: true});
    document.hidden = true;
    form.listeners.keydown({key: "B"});
    document.hidden = false;
    clock = 93000;
    counter.previous(true);
    counter.choose("days");
    assert.deepEqual({...counter.review()}, {origin: "list", mode: "days", seconds: 63, keys: 1});
    clock += 50000;
    form.listeners.keydown({key: "Enter"});
    assert.equal(counter.review().seconds, 63);
  } finally {document.hidden = hidden; h.restore();}
}
module.exports = [whenPharmacy(collected("1423 checkRxEntryStats", checkRxEntryStats))];
