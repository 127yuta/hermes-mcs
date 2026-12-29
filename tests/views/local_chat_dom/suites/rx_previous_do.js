"use strict";
// 前回Do chooses a current source. A copy from history binds only the selected version.
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, settle} = require("../runtime");
const {RX_TEST_PRN, rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const route = "hc/pharmacy/prescriptions";
function sourceOf(record) {
  const {patient_id, prescription_id, version, issued_on, dispensed_on, institution, department,
    effective_source_id, prescription_kind} = record;
  return {patient_id, prescription_id, version, issued_on, dispensed_on, institution, department, effective_source_id,
    prescription_kind, drug_count: record.lines.length, rp_count: new Set(record.rp_numbers).size};
}

async function checkPreviousChoice() {
  const h = rxWorkspaceHarness();
  try {
    const old = rxPreviousRecord({institution: "合成旧館", department: "旧内科", effective_source_id: 20,
      dispensed_on: "2026-11-21", entry_method: "read", read_source_kind: "techo"});
    const source = {...sourceOf(old), merged_institution: "合成甲医院", merged_department: "内科"};
    const other = {...sourceOf(old), prescription_id: 8, effective_source_id: 21, institution: "合成甲医院",
      department: "外科", prescription_kind: "temporary", dispensed_on: null};
    const third = {...other, institution: "合成乙医院", prescription_id: 9, effective_source_id: 22, department: ""};
    const previous = [source, other, third];
    h.answers["hc/pharmacy/prep-defaults"] = {items: [{revision: 3, effective_on: "2026-11-20",
      values: {packs: [], drugs: [], print: [], crush_all: false, note: "", holder: ""}}]};
    // None of the choices needs to be on the first page. Only the selected version is read in full.
    h.answers[route] = params => ({items: params.id ? [old] : [], more: false, previous});
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    await form.querySelector(".rx-do").onclick();
    const menu = content(form.querySelector(".rx-do-menu"));
    assert.match(menu, /交付日 .*11\/19.*手帳の調剤日 .*11\/21.*合成甲医院 内科.*合成旧館 旧内科.*定期.*2剤・4薬/s);
    assert.match(menu, /合成甲医院 外科.*臨時.*合成乙医院/s);
    assert.equal(form.grid.collect().lines.length, 0);
    h.press(form, "1");
    await settle();
    assert.equal(form.querySelector('[name="institution"]').value, "合成旧館");
    assert.equal(form.querySelector('[name="issued_on"]').value, "");
    assert.equal(document.activeElement.name, "issued_on");
    assert.equal(form.querySelector('[name="start_all"]').value, "");
    assert.ok(form.grid.collect().lines.every(line => !line.started_on && !line.ended_on));
    const suggestion = form.querySelector(".rx-start-suggestion");
    assert.match(content(suggestion), /12\/18.*前回内服.*12\/17.*翌日/s);
    suggestion.click();
    await settle();
    // U08 (#1655): 「変わった所を直す」 opens the finder dialog (openFinder) when mounted in a modal-capable DOM.
    document.body.append(form);
    const ElementProto = Object.getPrototypeOf(form);
    const savedShow = ElementProto.showModal, savedClose = ElementProto.close;
    let openedDialog = null;
    ElementProto.showModal = function() {openedDialog = this; this.open = true;};
    ElementProto.close = function() {this.open = false; this.onclose?.();};
    try {
      button(form, "変わった所を直す").click();
      assert.ok(openedDialog && openedDialog.open, "変わった所を直す opens 剤・薬を探す dialog");
      assert.match(content(openedDialog), /剤・薬を探す/);
      const choices = openedDialog.querySelector(".rx-batch-choices");
      choices.value = "2";
      button(openedDialog, "移動").click();
      assert.equal(document.activeElement, form.grid.rows()[2].inputs.drug_name, "finder jumps directly to chosen drug");
    } finally {
      if (savedShow) ElementProto.showModal = savedShow; else delete ElementProto.showModal;
      if (savedClose) ElementProto.close = savedClose; else delete ElementProto.close;
    }
    const line = form.grid.collect().lines[0];
    assert.equal(line.started_on, "2026-12-18");
    assert.equal(line.ended_on, "2027-01-14");
    button(form, "開始日を戻す").click();
    await settle();
    assert.equal(form.querySelector('[name="start_all"]').value, "");
    assert.ok(form.grid.collect().lines.every(line => !line.started_on && !line.ended_on));
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    assert.doesNotMatch(content(form.querySelector(".rx-next")), /処方日を入力してください/);
    await button(form, "同じ内容").onclick();
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.match(JSON.stringify(h.reviews[0].fields), /前回Doの写し元.*手帳の調剤日.*加工可否/s);
    assert.equal(h.created().length, 1);
    const [[, body]] = h.created();
    assert.equal(body.expected_previous_key, "source:20");
    assert.equal(body.expected_source_version, 3);
    assert.equal(body.values.copied_from, 7);
    assert.ok(!body.read && !body.confirm_periods);
    assert.match(JSON.stringify(h.reviews[0].fields), /前回の参考情報.*合成のメモ/);
    assert.ok(!body.values.note);
    assert.equal(body.values.prep_groups[0].label, "包A");
    assert.deepEqual(Array.from(body.values.prep_groups[0].positions), [1, 2]);
    assert.equal(body.values.mixes.length, 1);
    assert.equal(form.grid.collect().prep_groups[0].label, "包A");
    assert.equal(form.grid.collect().lines[0].one_pack, true);
    for (const key of ["period_confirmed_at", "period_confirmed_by", "dispensed_on", "prescription_id", "read_source_kind"]) {
      assert.equal(body.values[key], undefined);
    }
    const next = form.querySelectorAll(".rx-do-next");
    assert.equal(next.length, 2);
    assert.ok(next.every(item => !content(item).includes("旧館")));
  } finally {h.restore();}
}

async function checkPreviousDates() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const lines = Array.from({length: 12}, (_, i) => rxElectronicLine("合成錠" + (i + 1), {
      rp_no: Math.floor(i / 2) + 1, drug_code: String(690000001 + i), started_on: "2026-12-13", ended_on: "2026-12-19"}));
    const record = rxPreviousRecord({lines, rp_numbers: lines.map(x => x.rp_no), prep_groups: [], mixes: []});
    const source = sourceOf(record);
    h.answers[route] = {items: [record], previous: [source], more: false};
    const form = h.run("rxForm")(1, null, () => {}, {doFrom: source});
    await settle();
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    button(form, "日数だけ違う").click();
    h.type(form, "14", form.grid.bulkDays);
    button(form, "日数を反映").click();
    await settle();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 1);
    const [[, body]] = h.created();
    assert.ok(!body.confirm_periods, "the previous period confirmation isn't a new one");
    assert.equal(body.values.lines.length, 12);
    for (const [i, next] of body.values.lines.entries()) {
      assert.equal(next.days, 14);
      assert.equal(next.drug_name, "合成錠" + (i + 1));
      assert.equal(next.drug_code, String(690000001 + i));
      assert.equal(next.rp_no, Math.floor(i / 2) + 1);
      assert.ok(!next.started_on && !next.ended_on);
      assert.equal(next.direction.code, "1011000400000000");
    }
  } finally {h.restore();}
}

async function checkSwitchRetainsPreviousInstructionDetails() {
  const h = rxWorkspaceHarness();
  try {
    const first = rxPreviousRecord({effective_source_id: 20, note: "合成の旧メモ"});
    const dates = ["2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11"];
    const next = rxPreviousRecord({prescription_id: 8, version: 4, effective_source_id: 21,
      institution: "合成乙医院", note: "合成の新メモ", instructions: [{
        kind: "schedule", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 2}],
        starts_on: dates[0], ends_on: dates[3], value: {pattern: "specific_dates", dates,
          quantity: {meaning: "single", basis: "product", amount: "0.5", unit: "錠"}},
      }]});
    next.lines[1].drug_name = "合成の指定薬 10mg";
    const previous = [sourceOf(first), sourceOf(next)];
    h.answers[route] = params => ({previous, items: params.id ? [params.id === 8 ? next : first] : [], more: false});
    const form = h.run("rxForm")(1, null, () => {}, {doFrom: previous[0]});
    await settle();
    assert.match(content(form), /合成の旧メモ/);
    await form.querySelector(".rx-do").onclick();
    await settle();
    assert.equal(form.grid.viewSource().prescription_id, 8);
    assert.equal(form.grid.viewSource().version, 4);
    const check = text => {
      assert.doesNotMatch(text, /合成の旧メモ/);
      assert.match(text, /合成の新メモ/);
      assert.match(text, /合成の指定薬 10mg/);
      assert.match(text, /適用開始 2026-11-20.*適用終了 2026-12-11/s);
      assert.match(text, /1回 製剤量 0\.5\s*錠/);
      assert.ok(text.includes(dates.join("・")), text.slice(-300));
    };
    const note = [...form.querySelectorAll("details")].find(node => content(node).includes("前回のメモ・期間指定"));
    check(content(note));
    assert.ok(h.run("rxProblems")(form).some(issue => issue.text.includes("前回Doから引き継いだ指示")));
    form.grid.instructionPanel.querySelector(".rx-ix-chip").click();
    const editor = form.grid.instructionPanel.querySelector(".rx-instruction-editor");
    const status = editor.querySelector('[name="ix_status"]');
    status.value = "unknown";
    status.onchange();
    button(editor, "指示を反映").click();
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    await button(form, "同じ内容").onclick();
    await settle();
    check(JSON.stringify(h.reviews.at(-1).fields));
    assert.equal(h.created().length, 1);
    const [[, body]] = h.created();
    assert.equal(body.expected_previous_key, "source:21");
    assert.equal(body.expected_source_version, 4);
    assert.equal(body.values.copied_from, 8);
    const [order] = body.values.instructions;
    assert.equal(order.status, "unknown");
    assert.ok(!order.starts_on && !order.ends_on && !order.value);
    assert.deepEqual({...order.origin}, {kind: "prescription", id: 8, version: 4});
  } finally {h.restore();}
}

async function checkChangedSource() {
  const h = rxWorkspaceHarness();
  try {
    const old = rxPreviousRecord({effective_source_id: 17});
    const source = sourceOf(old);
    for (const changes of [{patient_id: 2}, {version: 4}, {voided_at: 1770000000}]) {
      h.answers[route] = params => ({items: params.id ? [{...old, ...changes}] : [old], previous: [source], more: false});
      const form = h.run("rxForm")(1, null, () => {}, {doFrom: source});
      await settle();
      assert.equal(form.grid.collect().lines.length, 0);
      assert.match(content(form), /前回の処方が変わったため写していません/);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkOmittedSourceRequiresChoice() {
  const h = rxWorkspaceHarness();
  try {
    const other = rxPreviousRecord({institution: "合成別院", effective_source_id: 17});
    const source = sourceOf(other);
    for (const mode of ["latest", "other", "initial", "pending", "added"]) {
      let reads = 0;
      h.answers[route] = params => {
        if (params.id) reads++;
        const page = {items: params.id ? [other] : [], previous: [source], more: false};
        if (mode === "added") {
          if (params.id) page.previous.push({...source, effective_source_id: 18, prescription_id: 8});
        } else if (mode !== "pending" || params.id) {
          page.previous_omitted = mode === "other" ? "other" : "latest";
        }
        return page;
      };
      const direct = ["initial", "pending", "added"].includes(mode);
      const form = h.run("rxForm")(1, null, () => {}, direct ? {doFrom: source, onlyPrevious: true} : {});
      await settle();
      const copy = form.querySelector(".rx-do");
      if (direct) assert.match(content(form), /前回の処方が変わ/);
      await copy.onclick();
      assert.equal(reads, ["pending", "added"].includes(mode) ? 1 : 0, mode);
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(form.querySelector('[name="institution"]').value, "");
      assert.match(content(form.querySelector(".rx-do-menu")), /合成別院/);
      h.press(form, "Escape");
      assert.equal(form.grid.collect().lines.length, 0);
      await copy.onclick();
      h.press(form, "1");
      await settle();
      assert.equal(form.querySelector('[name="institution"]').value, "合成別院");
      assert.equal(form.grid.collect().lines.length, 4);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function minuteRecord(minutes) {
  return rxPreviousRecord({effective_source_id: 17, lines: [rxElectronicLine("合成頓用薬", {form: "2"})],
    rp_numbers: [1], prep_groups: [], mixes: [], direction_masters: {[RX_TEST_PRN.code]: RX_TEST_PRN},
    instructions: [{kind: "schedule", status: "confirmed",
      origin: {kind: "manual"}, targets: [{scope: "line", number: 1}],
      value: {pattern: "prn_conditional", condition: "合成条件", min_interval_minutes: minutes}}]});
}

async function checkMinuteCopyRecovery(revokeAt = null) {
  const h = rxWorkspaceHarness(), previous = minuteRecord(30), source = "hc/pharmacy/sources";
  const page = params => ({items: params.id ? [previous] : [], previous: [sourceOf(previous)], more: false});
  h.answers[route] = page;
  h.answers[source] = () => {throw new Error("合成の取得失敗");};
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    const copy = form.querySelector(".rx-do"), issued = form.querySelector('[name="issued_on"]');
    await copy.onclick();
    assert.match(content(form), /分指定の最短間隔を保存できません.*写していません/s);
    h.type(form, "2026-12-20", issued);
    const note = h.type(form, "合成の入力メモ", form.querySelector('[name="note"]'));
    const revoke = () => {h.model.meta.write_level = "read_only";};
    const notice = () => content(form.querySelector(".rx-next"));
    const reads = () => h.reads.filter(([path, params]) => path === route && params.id).length;
    h.answers[source] = {prn_interval_minutes: true};
    const loading = button(form.querySelector(".rx-source-picker"), "もう一度読み込む").onclick();
    if (revokeAt === "sources") {issued.focus(); revoke();}
    await loading;
    assert.doesNotMatch(content(form), /保存できません/);
    if (revokeAt === "sources") {
      assert.doesNotMatch(notice(), /もう一度/);
      assert.match(notice(), /入力権限/);
      assert.equal(copy.disabled, true);
    } else assert.match(notice(), /写していません.*もう一度.*前回Do/s);
    assert.equal(issued.value, "2026-12-20");
    assert.equal(note.value, "合成の入力メモ");
    assert.equal(form.grid.collect().lines.length, 0);
    assert.equal(h.reviews.length, 0);
    assert.equal(reads(), 1);
    if (revokeAt !== "sources") copy.focus();
    if (revokeAt === "start") revoke();
    if (revokeAt === "review") h.review(() => {revoke(); return true;});
    if (revokeAt === "read") h.answers[route] = params => {revoke(); return page(params);};
    await copy.onclick();
    if (revokeAt) {
      assert.equal(h.run("rxCanEnter")(1), false);
      assert.equal(issued.value, "2026-12-20");
      assert.equal(note.value, "合成の入力メモ");
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(form.grid.viewSource(), null);
      assert.ok(h.run("hasEditors")(form));
      assert.equal(copy.disabled, true);
      assert.ok(document.activeElement === (revokeAt === "sources" ? issued : form.querySelector(".rx-next")));
      assert.equal(h.reviews.length, ["review", "read"].includes(revokeAt) ? 1 : 0);
      assert.equal(reads(), revokeAt === "read" ? 2 : 1);
      assert.equal(h.posts.length, 0);
      assert.match(notice(), /権限|閲覧専用/);
      assert.doesNotMatch(notice(), /もう一度/);
      return;
    }
    assert.equal(h.reviews.length, 1);
    assert.equal(issued.value, "");
    assert.equal(note.value, "");
    assert.match(content(form.grid.instructionTarget(1)), /前回の最短間隔 30分/);
    assert.doesNotMatch(content(form.querySelector(".rx-next")), /写していません/);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkMinuteCopy() {
  const h = rxWorkspaceHarness();
  try {
    const previous = minuteRecord(60);
    h.answers[route] = params => ({items: params.id ? [previous] : [], previous: [sourceOf(previous)], more: false});
    for (const enabled of [false, true]) {
      h.answers["hc/pharmacy/sources"] = {prn_interval_minutes: enabled};
      const form = h.run("rxForm")(1, null, () => {});
      document.body.append(form);
      await settle();
      await form.querySelector(".rx-do").onclick();
      const grid = form.grid;
      if (!enabled) {
        assert.equal(grid.collect().lines.length, 0);
        assert.match(content(form), /分指定の最短間隔を保存できません.*写していません/s);
      } else {
        assert.match(content(grid.instructionTarget(1)), /前回の最短間隔 60分/);
        assert.ok(h.run("rxProblems")(form).some(p => p.text.includes("前回Doから引き継いだ指示")));
        grid.instructionTarget(1).click();
        const state = form.querySelector('[name="ix_status"]');
        assert.equal(state.value, "");
        state.value = "confirmed";
        state.onchange();
        const field = form.querySelector('[name="ix_min_interval_minutes"]');
        assert.equal(field.value, "60");
        field.value = "";
        button(grid.instructionPanel, "指示を反映").click();
        const [current] = grid.collectInstructions();
        assert.ok(!Object.hasOwn(current.value, "min_interval_minutes") && !Object.hasOwn(current.value, "min_interval_hours"));
        assert.match(content(grid.instructionTarget(1)), /最短間隔 未記載/);
        assert.equal(previous.instructions[0].value.min_interval_minutes, 60);
        h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
        await form.onsubmit({preventDefault() {}});
        await settle();
        const [[, body]] = h.created();
        assert.equal(body.values.prn_interval_minutes, true);
        assert.deepEqual(body.values.instructions[0].value, {pattern: "prn_conditional", condition: "合成条件"});
        assert.equal(body.expected_source_version, previous.version);
      }
      form.remove();
    }
  } finally {h.restore();}
}

async function checkInterruptedCopy() {
  const h = rxWorkspaceHarness(), originalHidden = document.hidden;
  const drafts = h.model.editorDrafts;
  try {
    h.model.editorDrafts = false;
    for (const unreadable of [false, true]) for (const field of ["issued_on", "institution"]) {
      const previous = rxPreviousRecord({effective_source_id: 17, unreadable_targets: unreadable});
      const page = {previous: [sourceOf(previous)], more: false};
      let finish;
      h.answers[route] = params => params.id
        ? new Promise(resolve => {finish = () => resolve({...page, items: [previous]});})
        : {...page, items: []};
      const form = h.run("rxForm")(1, null, () => {});
      document.body.append(form);
      await settle();
      const copying = form.querySelector(".rx-do").onclick();
      await settle();
      button(form, field === "institution" ? "受付・処方元" : "処方内容").click();
      const input = form.querySelector(`[name="${field}"]`);
      input.focus();
      input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      document.hidden = true;
      form.entryVisibility(true);
      document.activeElement = document.body;
      finish();
      await copying;
      document.hidden = false;
      form.entryVisibility(false);
      assert.equal(form.grid.collect().lines.length, unreadable ? 0 : 4);
      assert.equal(form.querySelector(".rx-entry-return").hidden, !unreadable);
      assert.ok(document.activeElement === document.body);
      button(form, "差分・確認").click();
      button(form, "入力に戻る").click();
      if (field === "institution") assert.equal(document.activeElement === input, unreadable);
      else assert.ok(document.activeElement === input, "the new prescription requires an issue date");
      form.remove();
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    document.hidden = originalHidden;
    h.model.editorDrafts = drafts;
    h.restore();
  }
}

async function checkUnreadableTargets() {
  const h = rxWorkspaceHarness();
  try {
    const old = rxPreviousRecord({effective_source_id: 17, unreadable_targets: true});
    const source = sourceOf(old);
    h.answers[route] = params => ({items: params.id ? [old] : [], previous: [source], more: false});
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const institution = form.querySelector('[name="institution"]'), row = form.grid.rows()[0];
    h.type(form, "入力中の合成医院", institution);
    h.type(form, "入力中の合成薬", row.inputs.drug_name);
    await form.querySelector(".rx-do").onclick();
    const warning = "指示の対象の薬を特定できないため写していません。原本を確認してください。";
    assert.ok(content(form).includes(warning));
    assert.equal(institution.value, "入力中の合成医院");
    assert.ok(form.grid.rows()[0] === row);
    assert.equal(row.inputs.drug_name.value, "入力中の合成薬");
    old.lines[0].unreadable_direction = true;
    const direct = h.run("rxForm")(1, null, () => {}, {doFrom: source});
    await settle();
    assert.ok(content(direct).includes(warning));
    assert.equal(direct.grid.collect().lines.length, 0);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

module.exports = [checkPreviousChoice, checkPreviousDates, checkChangedSource, checkOmittedSourceRequiresChoice,
  checkUnreadableTargets, checkSwitchRetainsPreviousInstructionDetails, checkMinuteCopy, checkMinuteCopyRecovery, checkInterruptedCopy].map(test =>
  whenPharmacy(collected("1655 " + test.name, test)));
for (const phase of ["sources", "start", "review", "read"]) {
  module.exports.push(whenPharmacy(collected("1733 前回Doの入力権限を失っても編集中の処方を保つ " + phase,
    () => checkMinuteCopyRecovery(phase))));
}
