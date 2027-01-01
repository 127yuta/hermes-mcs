"use strict";
// U06. Measure actual additions and removals, not just the number of rows after entry.
const assert = require("node:assert/strict");
const {button, document, Element, StubEvent, content, settle} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");
const {RX_TEST_AM, RX_TEST_PRN, rxOfficial, rxElectronicLine, rxFillLine, rxPreviousRecord, rxChecked,
  rxWorkspaceHarness} = require("../rx_support");

const keypad = {code: "NumpadEnter", location: 3};
const focused = input => assert.ok(document.activeElement === input,
  "expected " + input.name + ", focused " + document.activeElement?.name);
const product = number => ({name: "合成薬" + number, code: String(690000000 + number), code_system: "mhlw_medicine",
  unit: number === 2 ? "" : "錠", form_code: "1"});

async function enterPrescription(groups, keys) {
  const h = rxWorkspaceHarness();
  const clock = h.run("Date"), now = clock.now;
  try {
    // Both entry methods must start at the same reception time, even across a minute boundary.
    clock.now = () => Date.UTC(2026, 11, 20, 1, 42, 59);
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    const steps = {insertRow: 0, removeRow: 0};
    for (const method of Object.keys(steps)) {
      const run = grid[method];
      grid[method] = (...args) => {steps[method]++; return run(...args);};
    }
    const enter = mods => h.press(form, "Enter", {...keypad, ...mods});
    const numberKey = number => h.press(form, number, {code: "Numpad" + number, location: 3});
    const issued = form.querySelector('[name="issued_on"]');
    issued.focus(); h.type(form, "2026-12-20");
    if (keys) for (let i = 0; i < 5; i++) enter();
    let line = 0;
    for (const [index, length] of groups.entries()) {
      const prn = index === 1;
      const entry = prn ? RX_TEST_PRN : RX_TEST_AM;
      for (let i = 0; i < length; i++) {
        const item = product(++line);
        h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [item]};
        const row = grid.rows()[line - 1] || grid.pendingRow();
        const {drug_name: name, amount, unit, potency} = row.inputs;
        if (keys) focused(name);
        h.type(form, item.name, name);
        h.flush(); await settle();
        if (keys) {h.press(form, "ArrowDown"); enter();}
        else row.querySelector(".rx-choices").firstChild.click();
        focused(amount);
        assert.equal(grid.rpOf(row).inputs.form.value, "", "no dosage form inferred from a product");
        const hint = row.querySelector(".rx-key-next");
        assert.match(content(hint), /Shift\+Enter/);
        assert.ok(!hint.hidden && grid.rows().every(drug => drug === row || drug.querySelector(".rx-key-next").hidden));
        assert.equal(potency.getAttribute("aria-description"), hint.textContent);
        h.type(form, String(line), amount);
        if (keys) enter();
        if (!item.unit) {
          if (keys) focused(unit);
          h.type(form, "包", unit);
          if (keys) enter();
        }
        const more = i + 1 < length;
        if (keys) {
          focused(potency);
          numberKey("1");
          enter({shiftKey: more});
          enter({shiftKey: more, repeat: true});
        } else {
          h.type(form, "1", potency);
          if (more) grid.rpOf(row).addDrug.click();
        }
        assert.equal(grid.rows().length, line + Number(more));
      }
      const rp = grid.rps()[index], {form: kind, usage, days, times} = rp.inputs;
      if (keys) {
        focused(kind); numberKey(prn ? "2" : "1"); enter(); focused(usage);
      } else h.type(form, prn ? "2" : "1", kind);
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
      h.type(form, entry.name, usage);
      h.flush(); await settle();
      if (keys) {h.press(form, "ArrowDown"); enter();}
      else rp.querySelector(".rx-usage-choice").click();
      focused(prn ? times : days);
      h.type(form, "7");
      if (keys) {enter(); focused(grid.pendingRow().inputs.drug_name);}
    }
    assert.deepEqual(steps, {insertRow: line - groups.length, removeRow: 0});
    if (keys) {enter({ctrlKey: true}); enter({ctrlKey: true, repeat: true});}
    else await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 1);
    const request = h.created()[0][1];
    assert.equal(request.values.received_at, "2026-12-20T10:42");
    assert.equal(request.read, undefined);
    assert.equal(request.values.copied_from, undefined);
    const expected = groups.flatMap((n, i) => Array(n).fill(i + 1));
    assert.deepEqual(request.values.lines.map(line => line.rp_no), expected);
    for (const [i, item] of request.values.lines.entries()) {
      const prn = expected[i] === 2;
      assert.deepEqual([item.drug_code, item.dosage.amount, item.dosage.unit, item.dosage.potency, item.direction.form,
        item.direction.code, item.days, item.times], [product(i + 1).code, String(i + 1), i === 1 ? "包" : "錠", "1",
        prn ? "2" : "1", prn ? RX_TEST_PRN.code : RX_TEST_AM.code, prn ? null : 7, prn ? 7 : null]);
    }
    return {values: request.values, review: h.reviews[0].title, reads: h.reads.map(([path]) => path), posts: h.posts.map(([path]) => path)};
  } finally {clock.now = now; h.restore();}
}

async function checkPrescriptionKeysAndButtons() {
  for (const groups of [[1], [3], [2, 2, 2]]) {
    assert.deepEqual(await enterPrescription(groups, true), await enterPrescription(groups, false));
  }
}

async function checkLastDrugAndPendingDose() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    const lines = Array.from({length: 60}, (_, i) => rxElectronicLine("合成錠" + i, {drug_code: String(690000001 + i),
      usage: "", direction: null, days: null}));
    grid.load(lines, [], [], lines.map(() => 1));
    const [rp] = grid.rps(), last = grid.rows().at(-1);
    const enter = mods => h.press(form, "Enter", {...keypad, ...mods});
    assert.ok(rp.addDrug.disabled && grid.pendingRow().inputs.drug_name.disabled);
    last.inputs.potency.focus();
    enter({shiftKey: true});
    assert.equal(grid.rows().length, 60);
    focused(last.inputs.potency);
    last.checkAmount("薬品を変更", {product: true});
    last.inputs.amount.focus(); enter();
    focused(last.amountCheck);
    last.amountCheck.click();
    focused(last.inputs.amount);
    enter();
    focused(rp.inputs.usage);
    h.type(form, RX_TEST_AM.code); enter();
    await settle();
    focused(rp.inputs.days);
    h.type(form, "7"); enter();
    assert.equal(document.activeElement.type, "submit");
    assert.equal(h.reviews.length, 0);
    enter({metaKey: true});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created()[0][1].values.lines.length, 60);
  } finally {h.restore();}
}

async function checkCompositionAndUnchosenKeys() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    const row = await rxFillLine(h, form);
    const {drug_name: name, amount, potency} = row.inputs, {usage} = grid.rps()[0].inputs;
    const key = (key, mods) => h.press(form, key, mods);
    const enter = mods => key("Enter", {...keypad, ...mods});
    const quiet = async () => {
      await settle();
      assert.equal(grid.rows().length, 1);
      assert.equal(h.reviews.length, 0);
      assert.equal(h.created().length, 0);
    };
    const note = form.querySelector('[name="note"]');
    for (const field of [name, usage, amount, potency, note]) {
      field.focus();
      for (const flag of [{isComposing: true}, {keyCode: 229}, {defaultPrevented: true}]) {
        for (const mods of [{}, {shiftKey: true}, {ctrlKey: true}, {altKey: true}]) {
          const event = enter({...mods, ...flag});
          assert.equal(event.defaultPrevented, Boolean(flag.defaultPrevented));
          focused(field);
        }
      }
      form.listeners.compositionstart({target: field});
      enter({ctrlKey: true}); enter({shiftKey: true}); enter();
      await form.onsubmit({preventDefault() {}});
      focused(field);
      form.listeners.compositionend({target: field});
      assert.equal(key("c", {ctrlKey: true}).defaultPrevented, false);
      assert.equal(key("z", {metaKey: true}).defaultPrevented, false);
      assert.equal(key("Tab", {shiftKey: true}).defaultPrevented, false);
      await quiet();
    }
    assert.equal(enter().defaultPrevented, false);
    assert.equal(enter({shiftKey: true}).defaultPrevented, false);
    for (const field of [name, usage]) {
      let resolve;
      const path = field === name ? "hc/pharmacy/drug-search" : "hc/pharmacy/usage-candidates";
      h.answers[path] = () => new Promise(done => {resolve = done;});
      field.focus(); key("ArrowDown");
      enter({metaKey: true});
      await quiet();
      resolve(field === name ? {status: "active", items: [product(1)], more: 0} : rxOfficial([RX_TEST_AM]));
      await settle();
      assert.equal(field.getAttribute("aria-expanded"), "true");
      key("ArrowDown");
      enter({repeat: true}); enter({shiftKey: true}); enter({ctrlKey: true});
      await quiet();
      assert.equal(field.getAttribute("aria-expanded"), "true");
      assert.equal(key("Escape").defaultPrevented, true);
      assert.equal(field.getAttribute("aria-expanded"), "false");
      focused(field);
    }
    h.type(form, "", amount);
    for (const field of [name, usage]) {
      h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [product(1)], more: 0};
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_AM]);
      field.focus(); key("ArrowDown"); key("F8");
      focused(field);
      await settle();
      assert.equal(field.getAttribute("aria-expanded"), "true");
      key("F8", {shiftKey: true});
      if (field === usage) {
        for (const [name, mods] of [["Enter", {ctrlKey: true}], ["Enter", {altKey: true}], ["F10", {shiftKey: true}]]) {
          key(name, mods);
          focused(usage);
          assert.equal(form.querySelector(".rx-menu"), null);
          assert.ok(grid.rps()[0].directions.choosing());
        }
      }
      form.querySelector(".rx-read-next").click();
      focused(field);
      assert.equal(field.getAttribute("aria-expanded"), "true");
      key("Escape");
    }
    h.type(form, "1", amount);
    enter({ctrlKey: true, repeat: true});
    await quiet();
    enter({ctrlKey: true}); await settle();
    assert.equal(h.created().length, 1);
  } finally {h.restore();}
}

async function checkKeyboardLayers() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const row = await rxFillLine(h, form), panel = row.amountRow;
    const key = (key, mods) => h.press(form, key, mods);
    row.openMore();
    const {single, standard_unit: standard, conversion} = row.more;
    focused(single);
    key("Enter", {repeat: true});
    focused(single);
    key("Enter", {altKey: true});
    assert.ok(form.grid.menu.isOpen());
    const item = document.activeElement;
    for (const mods of [{repeat: true}, {shiftKey: true}, {keyCode: 229}, {isComposing: true}, {defaultPrevented: true}]) {
      key("Enter", mods); focused(item);
    }
    key("o", {ctrlKey: true}); key("o", {repeat: true});
    assert.equal(form.grid.rows().length, 1);
    key("Escape"); focused(single);
    assert.ok(!panel.hidden && !form.grid.menu.isOpen());
    const units = panel.querySelector(".rx-units");
    units.open = true; standard.focus();
    key("Enter", keypad); focused(conversion);
    key("Escape"); focused(units.querySelector("summary"));
    assert.ok(!units.open && !panel.hidden);
    key("Escape", {keyCode: 229});
    panel.listeners.keydown({key: "Escape", keyCode: 229});
    assert.ok(!panel.hidden);
    const event = {key: "Escape", target: single, preventDefault() {this.defaultPrevented = true;}};
    panel.listeners.keydown(event);
    form.listeners.keydown(event);
    assert.ok(event.defaultPrevented && panel.hidden);
    focused(row.parts.detail);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkShortcutsWhilePending() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({lines: [rxElectronicLine()], rp_numbers: [1], prep_groups: [], mixes: []});
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    await form.querySelector(".rx-do").onclick();
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    button(form, "日数だけ違う").click();
    const input = form.grid.bulkDays;
    focused(input);
    h.type(form, "14");
    const confirm = () => h.press(form, "Enter", {...keypad, ctrlKey: true});
    confirm(); await settle();
    assert.equal(form.grid.rps()[0].inputs.days.value, "7");
    assert.equal(input.value, "14");
    assert.equal(h.reviews.length, 0);
    assert.match(content(form.querySelector(".form-problems")), /日数を反映/);
    input.focus();
    h.press(form, "F8");
    form.querySelector(".rx-read-prev").click();
    focused(input);
    await h.applyBatch(button(form, "日数を反映"));
    const trials = h.posts.filter(([, body]) => body.schedule_preview);
    assert.equal(trials.length, 2);
    assert.equal(trials[1][1].schedule_preview.expected_revision, "a".repeat(64));
    let release;
    h.writes["pharmacy/prescription.preview"] = sent => new Promise(resolve => {release = () => resolve(rxChecked(sent));});
    confirm(); await settle();
    confirm(); await settle();
    assert.equal(h.posts.filter(([path, body]) => path.endsWith("prescription.preview") && !body.schedule_preview).length, 1);
    assert.equal(h.reviews.length, 0);
    assert.equal(h.created().length, 0);
    release(); await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 1);
    assert.equal(h.created()[0][1].values.lines[0].days, 14);
  } finally {h.restore();}
}

async function checkCommittedCompositionPreview() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({lines: [rxElectronicLine()], rp_numbers: [1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, source, () => {});
    const previews = () => h.posts.filter(([path]) => path.endsWith("prescription.preview"));
    await settle(); h.flush(); await settle();
    const field = form.querySelector('[name="institution"]');
    field.focus();
    for (const [value, finalInput] of [["合成甲", false], ["合成乙", true]]) {
      const before = previews().length;
      form.listeners.compositionstart({target: field});
      field.value = value;
      form.listeners.input({target: field, isComposing: true});
      h.flush(); await settle();  // the 600 ms debounce elapsed before the IME committed
      assert.equal(previews().length, before);
      form.listeners.compositionend({target: field});
      if (finalInput) h.type(form, value);
      h.flush(); await settle();
      assert.equal(previews().length, before + 1);
      assert.equal(previews().at(-1)[1].entry_summary, true);
      assert.equal(previews().at(-1)[1].values.institution, value);
      assert.ok(document.activeElement === field);
      assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /計算し直しています/);
    }
    assert.equal(h.reviews.length, 0);
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkMenuAfterDoseEdit() {
  const h = rxWorkspaceHarness(), focus = Element.prototype.focus;
  try {
    for (const key of [" ", "g", "i"]) {
      const source = rxPreviousRecord({lines: [rxElectronicLine()], rp_numbers: [1], prep_groups: [], mixes: []});
      const form = h.run("rxForm")(1, source, () => {}), {grid} = form;
      await settle();
      const row = grid.rows()[0], {amount} = row.inputs;
      amount.focus();
      h.type(form, "2");
      // A real text input commits its pending change as focus leaves it.
      Element.prototype.focus = function() {
        if (this !== amount && document.activeElement === amount) amount.dispatchEvent(new StubEvent("change", {bubbles: true}));
        focus.call(this);
      };
      h.press(form, "F10", {shiftKey: true});
      Element.prototype.focus = focus;
      h.press(form, key);
      assert.equal(amount.value, "2");
      if (key === " ") {
        assert.equal(row.getAttribute("aria-selected"), "true");
        focused(amount);
      } else {
        const input = key === "g" ? grid.prepInput : grid.instructionInput;
        assert.ok(input && input.rxTargets().length === 1 && input.rxTargets()[0] === row);
      }
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {Element.prototype.focus = focus; h.restore();}
}

async function checkMenuScope() {
  const h = rxWorkspaceHarness();
  try {
    for (const [where, key, change] of [
      ["row", "Delete", "permission"], ["row", "o", "patient"], ["row", "O", "prescription"],
      ["row", "Delete", "name"], ["row", "g", "selection"], ["row", "s", "permission"],
      ["move", "n", "permission"], ["move", "1", "destination"], ["rp", "o", "permission"],
      ["rp", "j", "patient"], ["rp", "o", "selection"],
    ]) {
      h.model.readOnly = false;
      const source = rxPreviousRecord(), form = h.run("rxForm")(1, source, () => {}), {grid} = form;
      await settle();
      const [other, row] = grid.rows(), rp = grid.rps()[1];
      grid.toggleSelection(other);
      const back = where === "rp" ? rp.inputs.usage : row.inputs.amount;
      back.focus();
      h.press(form, "ContextMenu");
      if (where === "move") h.press(form, "m");
      const menu = form.querySelector(".rx-menu"), label = content(menu.querySelector(".rx-menu-target"));
      assert.equal(menu.getAttribute("aria-label"), label);
      if (where === "rp") assert.match(label, /剤2全体・2薬.*見本軟膏/);
      else {
        assert.match(label, /この薬.*見本錠B.*選択中 1薬.*この薬は未選択/);
        if (where === "row") {
          assert.match(content(menu), /調剤をまとめる（この薬を含む2薬）/);
          assert.match(content(menu), /一包化から外す（この薬のみ）/);
          assert.match(content(menu), /追加指示（複雑処方）（この薬のみ）/);
          assert.equal(document.activeElement.querySelector("kbd").textContent, "Space");
        }
      }
      if (change === "permission") h.model.readOnly = true;
      if (change === "patient") h.model.patientIdentity.version = (h.model.patientIdentity.version || 0) + 1;
      if (change === "prescription") source.version++;
      if (change === "name") row.inputs.drug_name.value = "合成差替薬";
      if (change === "selection") grid.toggleSelection(row);
      if (change === "destination") rp.inputs.days.value = "9";
      const before = JSON.stringify(grid.collect());
      h.press(form, key);
      assert.equal(form.querySelector(".rx-menu"), null);
      assert.equal(JSON.stringify(grid.collect()), before, [where, key, change].join("/"));
      assert.equal(grid.rows().length, 4);
      assert.equal(grid.rps().length, 2);
      assert.ok(!grid.prepInput && !grid.instructionInput);
      focused(back);
      if (change === "permission") {
        h.press(form, "ContextMenu");
        assert.equal(form.querySelector(".rx-menu"), null);
      }
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkSelectionOnly() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({period_confirmed_at: null});
    const form = h.run("rxForm")(1, source, () => {}), {grid} = form;
    await settle(); h.flush(); await settle();
    const row = grid.rows()[0], field = row.inputs.drug_name;
    const toggle = keyboard => {
      if (keyboard) {
        field.focus();
        h.press(form, "F10", {shiftKey: true});
        h.press(form, " ");
      } else {
        row.op.click();
        form.querySelector(".rx-menu-item").click();
      }
      focused(field);
    };
    const unchanged = form.drugSearchScope(), view = grid.displayScope(), previous = grid.readSelection();
    const requests = () => [h.reads.length, h.posts.length, h.reviews.length];
    const before = requests(), values = JSON.stringify(grid.collect());
    for (let i = 0; i < 100; i++) {
      toggle(i % 2 === 0);
      assert.equal(row.getAttribute("aria-selected"), String(i % 2 === 0));
      assert.equal(grid.readSelection().revision, previous.revision + i + 1);
      if (i === 0) assert.match(content(grid.count), /選択 1薬/);
    }
    h.flush(); await settle();
    assert.ok(!previous.current() && unchanged() && view(), "selection has its own generation even after returning to zero");
    assert.equal(form.dataset.unsaved, undefined);
    assert.equal(JSON.stringify(grid.collect()), values);
    assert.deepEqual(requests(), before);
    grid.split(grid.rows()[1]);
    const undo = button(form, "行の操作を戻す");
    assert.ok(undo && !unchanged() && !view() && form.dataset.unsaved === "true");
    toggle(false);
    assert.ok(button(form, "行の操作を戻す") === undo);
    undo.click();
    assert.equal(JSON.stringify(grid.collect()), values);
    grid.removeRow(grid.rows()[1]);
    const removed = grid.undoBar.querySelector("button");
    toggle(true);
    assert.ok(removed && removed === grid.undoBar.querySelector("button"));
    removed.click();
    assert.equal(JSON.stringify(grid.collect()), values);
    h.type(form, "合成医療機関", form.querySelector('[name="institution"]'));
    h.flush(); await settle();
    assert.ok(h.posts.slice(before[1]).some(([path]) => path.endsWith("prescription.preview")));
    assert.equal(h.created().length + h.updated().length, 0);
    const spare = grid.insertRow(grid.rps()[0]), count = grid.rows().length;
    spare.inputs.drug_name.focus();
    h.press(form, "ContextMenu");
    assert.equal(document.activeElement.getAttribute("aria-disabled"), "true");
    h.press(form, " ");
    assert.ok(!grid.readSelection().rows.includes(spare) && grid.rows().length === count);
    h.press(form, "Escape");
  } finally {h.restore();}
}

async function checkSelectionKeepsDoSource() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord();
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const form = h.run("rxForm")(1, null, () => {}), {grid} = form;
    await settle();
    await form.querySelector(".rx-do").onclick();
    await settle(); h.flush(); await settle();
    const scope = form.drugSearchScope(), before = [h.posts.length, h.reads.length];
    grid.rows()[0].op.click();
    form.querySelector(".rx-menu-item").click();
    h.flush(); await settle();
    assert.ok(scope() && grid.readSelection().selected.length === 1);
    assert.deepEqual([h.posts.length, h.reads.length], before);
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    await button(form, "同じ内容").onclick();
    await settle();
    assert.equal(h.created().length, 1);
    assert.equal(h.created()[0][1].values.copied_from, source.prescription_id);
  } finally {h.restore();}
}

module.exports = [checkMenuScope, checkMenuAfterDoseEdit, checkSelectionOnly, checkSelectionKeepsDoSource, checkCommittedCompositionPreview, checkPrescriptionKeysAndButtons, checkLastDrugAndPendingDose, checkCompositionAndUnchosenKeys, checkShortcutsWhilePending,
  checkKeyboardLayers].map(check => whenPharmacy(collected(check.name, check)));
