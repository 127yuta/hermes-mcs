"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("./runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("./rx_support");

function comparison(status) {
  const comparable = status !== "uncomparable";
  const axes = Object.fromEntries(["packaging", "dates", "current_quantity", "old_packet_impact"].map(key => [key, {status}]));
  return {ok: true, data: {status, comparable, revision_changed: status === "changed",
    targets: comparable ? {4: {target_id: 4, status, axes}} : {}}};
}

async function checkSplitReturn() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = document.activeElement;
  const rx = rxPreviousRecord({lines: rxPreviousRecord().lines.slice(0, 2), rp_numbers: [1, 1], mixes: []});
  const form = h.run("rxForm")(1, rx, () => assert.fail("return must not save"));
  try {
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const grid = form.grid, [a, b] = grid.rows();
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    // B moves to the first row. The answer still belongs to A (original ordinal 1, stored position 4).
    const split = {inquiry_id: 14, expected_version: 5, days_by_line: [{position: 1, days: 21}]};
    const plan = {lines: [rx.lines[1], {...rx.lines[0], days: 21, ended_on: null, rp_no: 2}],
      trace: [{old_line: 2, line_no: 1, rp_no: 1}, {old_line: 1, line_no: 2, rp_no: 2}]};
    const evidence = grid.splitEvidence = h.run("residualSplitEvidence")(form, rx);
    const route = "pharmacy/prescription.recheck";
    h.writes[route] = () => ({ok: true, data: {status: "captured", recheck_id: "S".repeat(32)}});
    await evidence.capture({positions: [4, 8], revision: "c".repeat(64)}, split, "疑義照会14・第5版", () => true,
      () => grid.applyRpSplit(plan, split, grid.rpOf(a), a.inputs.amount, "疑義照会14"));
    assert.equal(grid.rpOf(a).inputs.days.value, "21");
    assert.equal(grid.rpOf(b).inputs.days.value, "28");

    const control = name => grid.instructionPanel.querySelector(`[name="ix_${name}"]`);
    const openMemo = () => {
      grid.openInstruction("processing", b);
      control("status").value = "confirmed";
      control("status").onchange();
      control("proc_method").value = "crush";
      control("proc_method").onchange?.();
      return h.type(form, "合成の加工メモ", control("proc_note"));
    };
    const memo = openMemo();
    const guide = form.querySelector(".rx-entry-return"), back = button(guide, "編集に戻る");
    const notice = form.querySelector(".rx-evidence-status");
    const resume = () => {form.entryVisibility(true); return form.entryVisibility(false);};
    const leaveField = () => {document.activeElement = document.body; memo.setSelectionRange(0, 0);};
    const state = JSON.stringify(grid.collect());
    for (const status of ["unchanged", "changed", "uncomparable"]) {
      memo.focus();
      memo.setSelectionRange(1, 4);
      form.listeners.compositionstart({target: memo});
      const approval = form.entryResume.approval();
      h.writes[route] = () => comparison(status);
      await resume();
      assert.equal(approval.current(), status === "unchanged");
      assert.equal(notice.hidden, status === "unchanged");
      if (!notice.hidden) assert.match(content(notice), status === "changed" ? /回答・反映先に変更/ : /比較できません/);
      assert.ok(!guide.hidden && !back.hidden);
      assert.match(content(guide), /剤1・1薬目　加工の入力途中（未反映）/);
      assert.ok(form.rxComposing === memo && document.activeElement === memo);
      h.press(form, "Enter", {isComposing: true, keyCode: 229});
      form.listeners.compositionend({target: memo});
      leaveField();
      back.click();
      assert.ok(document.activeElement === memo && guide.hidden);
      assert.deepEqual([memo.value, memo.selectionStart, memo.selectionEnd], ["合成の加工メモ", 1, 4]);
      assert.equal(control("proc_method").value, "crush");
      assert.equal(JSON.stringify(grid.collect()), state);
    }

    // A later interruption owns the comparison. A stale reply cannot hide its warning or revive the old cursor.
    let finish;
    h.writes[route] = () => new Promise(resolve => {finish = resolve;});
    const old = resume();
    await settle();
    assert.equal(typeof finish, "function");
    h.writes[route] = () => comparison("changed");
    leaveField();
    await resume();
    finish(comparison("unchanged"));
    await old;
    await settle();
    assert.match(content(notice), /回答・反映先に変更/);
    assert.ok(!guide.hidden && document.activeElement === document.body);
    const targets = grid.instructionPanel.querySelectorAll('[name="ix_target"]');
    targets[1].checked = true;
    back.click();
    assert.ok(guide.hidden && document.activeElement === document.body);
    memo.focus();
    await resume();
    assert.ok(guide.hidden, "the selection now includes the drug whose answer changed");
    targets[1].checked = false;

    for (const [owner, key, changed] of [[h.model, "patient", 2], [h.model, "actor", 2], [h.model, "readOnly", true],
      [h.model.meta, "write_level", "nonclinical_write"], [rx, "version", 4], [b.dataset, "key", "replacement"]]) {
      const original = owner[key];
      memo.focus();
      await resume();
      assert.ok(!guide.hidden, key);
      leaveField();
      owner[key] = changed;
      back.click();
      assert.ok(guide.hidden && document.activeElement === document.body, key);
      owner[key] = original;
    }
    // Finish the exercise without applying the draft instruction. The normal
    // confirmation still cannot save a split with an unverifiable answer.
    assert.equal(h.reviews.length, 0);
    assert.equal(memo.value, "合成の加工メモ");
    assert.equal(grid.instructions.length, 0);
    button(grid.instructionPanel, "やめる").click();
    h.writes[route] = () => comparison("uncomparable");
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.match(content(notice), /保存前の照合.*比較できません/);

    // A reception edit discards the handle before the next interruption.
    // The warning still belongs with the split, but the old answer does not.
    button(form, "受付・処方元").click();
    const received = form.querySelector('[name="received_at"]');
    assert.equal(received.value, "2026-11-19T10:00");
    const rechecks = () => h.posts.filter(([path]) => path.endsWith(route)).map(([, body]) => body.action);
    const previous = rechecks();
    h.type(form, "2026-11-19T10:10", received);
    assert.deepEqual(rechecks(), [...previous, "discard"]);
    button(form, "処方内容").click();
    const next = openMemo();
    next.focus();
    next.setSelectionRange(1, 4);
    form.listeners.compositionstart({target: next});
    const approval = form.entryResume.approval();
    await resume();
    assert.ok(!approval.current() && !guide.hidden && !back.hidden);
    assert.ok(!notice.hidden && !notice.querySelector("button"));
    assert.match(content(notice), /中断後の照合.*比較できません/);
    assert.doesNotMatch(content(notice), /疑義照会14|分離時/);
    assert.ok(form.rxComposing === next && document.activeElement === next);
    form.listeners.compositionend({target: next});
    document.activeElement = document.body;
    next.setSelectionRange(0, 0);
    back.click();
    assert.ok(document.activeElement === next);
    assert.deepEqual([next.value, next.selectionStart, next.selectionEnd], ["合成の加工メモ", 1, 4]);
    assert.equal(control("proc_method").value, "crush");
    button(grid.instructionPanel, "やめる").click();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 2);
    assert.match(content(notice), /保存前の照合.*比較できません/);
    assert.deepEqual(rechecks(), [...previous, "discard"]);
    b.inputs.amount.focus();
    h.answers["hc/pharmacy/prescriptions"] = {items: [{...rx, version: 4}]};
    await resume();
    assert.ok(back.hidden && !form.entryResume.ready());
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {
    form.remove();
    document.activeElement = prior;
    h.restore();
  }
}

module.exports = checkSplitReturn;
