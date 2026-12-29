"use strict";
// 前回Do chooses a current source. A copy from history binds only the selected version.
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, sandbox, settle} = require("../runtime");
const {rxElectronicLine, rxPreviousRecord, rxSplitFill, rxWorkspaceHarness} = require("../rx_support");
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
  let form;
  try {
    const old = rxPreviousRecord({institution: "合成旧館", department: "旧内科", effective_source_id: 20,
      dispensed_on: "2026-11-21", entry_method: "read", read_source_kind: "techo"});
    const source = {...sourceOf(old), merged_institution: "合成甲医院", merged_department: "内科"};
    const other = {...sourceOf(old), prescription_id: 8, effective_source_id: 21, institution: "合成甲医院",
      department: "外科", prescription_kind: "temporary", dispensed_on: null,
      fill_basis: {review: true, paper: rxSplitFill(), same_day: []}};
    const third = {...other, institution: "合成乙医院", prescription_id: 9, effective_source_id: 22, department: "",
      fill_basis: {review: true, paper: {kind: "refill", refill_count: 3}, same_day: [{prescription_id: 10}]}};
    const previous = [source, other, third];
    h.answers["hc/pharmacy/prep-defaults"] = {items: [{revision: 3, effective_on: "2026-11-20",
      values: {packs: [], drugs: [], print: [], crush_all: false, note: "", holder: ""}}]};
    // None of the choices needs to be on the first page. Only the selected version is read in full.
    h.answers[route] = params => ({items: params.id ? [old] : [], more: false, previous});
    form = h.run("rxForm")(1, null, () => {});
    await settle();
    await form.querySelector(".rx-do").onclick();
    const menu = content(form.querySelector(".rx-do-menu"));
    assert.match(menu, /交付日 .*11\/19.*手帳の調剤日 .*11\/21.*合成甲医院 内科.*合成旧館 旧内科.*定期.*2剤・4薬/s);
    assert.match(menu, /合成甲医院 外科.*臨時.*合成乙医院/s);
    const split = /原本.*剤1 今回14日分／全28日分、剤2 今回10日分.*訂正後の指示.*剤1 今回8日分.*剤2 今回10日分.*登録 1行目 7日分、2行目 10日分/;
    assert.match(menu, split);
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
    assert.ok(next.some(item => split.test(content(item))));
    assert.ok(next.some(item => /合成乙医院.*総使用3回.*処方ID 9.*同日交付のほかの処方1件/.test(content(item))));
  } finally {
    form?.remove();
    h.restore();
  }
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

async function checkCopyApprovalAfterUnlock() {
  const hidden = document.hidden;
  for (const mode of ["do", "lost", "voided", "wrong_patient"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const history = mode === "voided" || mode === "wrong_patient";
    const record = rxPreviousRecord({effective_source_id: 17, prep_groups: [], mixes: [], rp_numbers: [1],
      lines: [rxElectronicLine("見本錠A", {days: 28, started_on: "2026-11-20", ended_on: "2026-12-17"})],
      ...history && {void_kind: "entry_error", voided_at: 123}});
    const source = sourceOf(record);
    h.answers[route] = {items: [record], previous: history ? [] : [source], more: false};
    const draft = history ? {...record, issued_on: "", prescription_id: null,
      lines: record.lines.map(line => ({...line, started_on: null, ended_on: null}))} : null;
    const form = h.run("rxForm")(1, draft, () => {}, history ? {copiedFrom: {
      id: record.prescription_id, version: record.version, patient: h.patient}} : {doFrom: source});
    document.body.append(form);
    try {
      await settle();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      h.type(form, "2026-12-21", form.querySelector('[name="start_all"]'));
      await settle();
      if (mode === "wrong_patient") h.answers[route] = {items: [{...record, void_kind: mode}]};
      const interrupt = async () => {
        document.hidden = true;
        form.entryVisibility(true);
        document.hidden = false;
        await form.entryVisibility(false);
      };
      if (history) await interrupt();
      h.review(async options => {
        const choice = options.collect();
        if (!history) {
          assert.equal(choice.confirm, true);
          await interrupt();
        }
        if (mode === "lost") h.model.staff[0].qualifications = [];
        return choice;
      });
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, Number(mode !== "wrong_patient"), mode);
      assert.equal(h.created().length, Number(mode === "do" || mode === "voided"), mode);
      if (mode === "do") assert.equal(h.created()[0][1].confirm_periods, true);
    } finally {
      document.hidden = hidden;
      form.remove();
      h.restore();
    }
  }
}

async function checkFillChoice() {
  const h = rxWorkspaceHarness();
  try {
    const old = rxPreviousRecord({institution: "合成医院", effective_source_id: 17});
    const basis = {paper: {kind: "split", split: {current: 1, total: 2},
      portions: [{current: 14, total: 28, unit: "日分"}], registered: [{days: 7, times: null}]},
    same_day: [{prescription_id: 6}], review: true};
    const source = revision => ({...sourceOf(old), fill_basis: {...basis, revision}});
    let reads = 0;
    h.answers[route] = params => {
      if (params.id) reads++;
      return {items: params.id ? [old] : [], previous: [source(reads ? "updated" : "first")], more: false};
    };
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const copy = form.querySelector(".rx-do");
    await copy.onclick();
    assert.equal(reads, 0);
    const menu = form.querySelector(".rx-do-menu");
    assert.match(content(menu), /分割 全2回の1回目.*今回14日分／全28日分.*登録 7日分.*同日交付のほかの処方1件/);
    h.press(form, "1");
    await settle();
    assert.equal(reads, 1);
    assert.equal(form.grid.collect().lines.length, 0);
    assert.match(content(form), /前回の処方が変わったため写していません/);
    await copy.onclick();
    h.press(form, "1");
    await settle();
    assert.equal(reads, 2);
    assert.equal(form.grid.collect().lines.length, old.lines.length);
    assert.equal(h.created().length + h.updated().length, 0);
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
      // The only source was selected implicitly. Even an empty draft must wait for the new list.
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(form.querySelector(".rx-start-suggestion"), null);
      const checks = h.reads.length;
      h.answers[route] = {...page, items: [previous]};
      document.hidden = false;
      await form.entryVisibility(false);
      assert.equal(h.reads.slice(checks).filter(([name]) => name === route).length, unreadable ? 0 : 1);
      const suggestion = form.querySelector(".rx-start-suggestion");
      if (!unreadable) assert.ok(suggestion && !suggestion.hidden && !suggestion.disabled);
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

async function checkCopyWhileParked() {
  for (const last of ["parked", "list", "source", "patient"]) await copyWhileParked(last);
  await copyWhileParked("parked", "permission");
  await copyWhileParked("patient", "same");
  await copyWhileParked("source", "actor");
}

async function copyWhileParked(last, result = "changed") {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord({effective_source_id: 17});
  const page = {items: [record], previous: [sourceOf(record)], more: false};
  h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
  h.answers[route] = page;
  const card = h.run("rxHistory")(1, () => true, () => {});
  document.body.append(card);
  try {
    await settle();
    let list, detail, patient, verify;
    const checks = [];
    h.answers[route] = params => {
      if (!params.id) return new Promise(resolve => {list = resolve;});
      checks.push(params);
      if (checks.length === 1) return last === "source" ? new Promise(resolve => {detail = resolve;}) : page;
      return new Promise(resolve => {verify = resolve;});
    };
    card.openPrevious(page.previous[0]);
    const form = card.querySelector(".rx-workspace");
    // Keep the parked response distinct from the read that starts as soon as we return.
    if (last === "patient") h.answers["hc/patient"] = () => {
      if (patient) return {patient: {...h.patient, version: 5}};
      return new Promise(resolve => {patient = resolve;});
    };
    button(card, "別の処方をQRで撮る").click();
    const back = card.querySelector(".rx-parked-resume");
    back.focus();
    if (result === "permission") h.model.meta.write_level = "nonclinical_write";
    if (last !== "list") list(page);
    await settle();
    assert.equal(checks.length, last === "list" ? 0 : 1);
    const suggested = () => form.querySelector(".rx-start-suggestion");
    if (last === "parked") assert.ok(suggested().hidden && suggested().disabled);
    else assert.ok(!suggested());
    assert.ok(document.activeElement === back);
    back.click();
    await settle();
    const elsewhere = card.querySelector(".rx-parked-scan-resume");
    elsewhere.focus();
    if (result === "actor") {
      h.model.actor = 9;
      form.refreshActorRead();
      h.model.actor = 1;
      form.refreshActorRead();
    }
    if (last === "list") list(page);
    if (last === "source") detail(page);
    if (last === "patient") {
      assert.equal(form.reviewPatient()?.expected_patient_version, 5, "the old response cannot hold up the return");
      patient({patient: h.patient});
    }
    await settle();
    if (result === "actor") {
      assert.ok(!suggested() && !form.grid.collect().lines.length && document.activeElement === elsewhere);
      return;
    }
    const suggestion = suggested();
    assert.ok(suggestion.hidden && suggestion.disabled && !form.entryResume.ready(), last);
    suggestion.click();
    assert.equal(form.querySelector('[name="start_all"]').value, "");
    if (result === "permission") {
      assert.equal(checks.length, 1, "the new copy keeps the access conditions at interruption");
      assert.ok(suggestion.hidden && suggestion.disabled && !form.entryResume.ready());
      h.model.meta.write_level = "clinical_confirm";
      form.focusEntry();
      await settle();
    }
    assert.deepEqual(checks.map(({id, previous}) => [id, previous]), [[7, "1"], [7, "1"]]);
    const latest = result === "same" ? record : {...record, version: 4};
    verify({items: [latest], previous: [sourceOf(latest)]});
    await settle();
    assert.ok(document.activeElement === elsewhere, last);
    if (result === "same") {
      assert.ok(form.entryResume.ready() && !suggestion.hidden && !suggestion.disabled);
      if (last === "patient") assert.equal(form.reviewPatient().expected_patient_version, 5);
      suggestion.click();
      assert.equal(form.querySelector('[name="start_all"]').value, "2026-12-18");
      return;
    }
    assert.ok(!form.querySelector(".rx-entry-return").hidden);
    assert.ok(suggestion.hidden && suggestion.disabled && !form.entryResume.ready());
    suggestion.click();
    assert.equal(form.querySelector('[name="start_all"]').value, "");
    assert.ok(form.grid.collect().lines.every(line => !line.started_on));
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length + h.created().length, 0);
  } finally {
    card.querySelector(".rx-scan")?.leave();
    card.remove();
    h.restore();
  }
}

async function checkInterruptedReplacement() {
  for (const result of ["changed", "voided", "failed", "same", "edited", "parked"]) {
    const h = rxWorkspaceHarness(), record = rxPreviousRecord({effective_source_id: 17});
    const page = {items: [record], previous: [sourceOf(record)], more: false};
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[route] = page;
    const card = h.run("rxHistory")(1, () => true, () => {});
    document.body.append(card);
    try {
      await settle();
      button(card, "手入力").click();
      await settle();
      const form = card.querySelector(".rx-workspace"), row = form.grid.rows()[0];
      const issued = form.querySelector('[name="issued_on"]');
      h.type(form, "2026-12-23", issued);
      h.type(form, "合成手入力錠", row.inputs.drug_name);
      form.grid.openPrep("group", row);
      const label = form.querySelector('[name="prep_label"]');
      h.type(form, "未反映の合成指示", label);
      const unchanged = () => {
        assert.ok(form.grid.rows()[0] === row && form.contains(label), result);
        assert.equal(issued.value, "2026-12-23");
        assert.equal(row.inputs.drug_name.value, "合成手入力錠");
        assert.equal(label.value, "未反映の合成指示");
        assert.ok(form.draftRestoreBlock());
        assert.ok(!form.querySelector(".rx-start-suggestion"));
      };
      let patient, verify;
      h.answers["hc/patient"] = () => new Promise(resolve => {patient = resolve;});
      const copying = form.querySelector(".rx-do").onclick();
      await settle();
      assert.equal(h.reviews[0].accept, "置き換える");
      // Keep the first patient response delayed; answer the independent return read.
      h.answers["hc/patient"] = {patient: h.patient};
      h.answers[route] = params => params.id ? new Promise(resolve => {verify = resolve;}) : page;
      button(card, "別の処方をQRで撮る").click();
      if (result === "parked") {
        patient({patient: h.patient});
        await settle();
        unchanged();
        assert.equal(verify, undefined);
      }
      card.querySelector(".rx-parked-resume").click();
      const elsewhere = card.querySelector(".rx-parked-scan-resume");
      elsewhere.focus();
      if (result !== "parked") patient({patient: h.patient});
      await settle();
      unchanged();
      assert.equal(typeof verify, "function");
      if (result === "edited") h.type(form, "訂正した指示", label);
      const fresh = {...record, lines: record.lines.map(line => ({...line, drug_name: "再照合後の" + line.drug_name}))};
      if (result === "failed") verify(null);
      else if (result === "changed") verify({...page, items: [{...record, version: 4}]});
      else if (result === "voided") verify({items: [{...record, voided_at: 123}], previous: []});
      else verify({...page, items: [fresh]});
      await copying;
      await settle();
      if (result === "same" || result === "parked") {
        assert.equal(form.grid.collect().lines[0].drug_name, fresh.lines[0].drug_name);
        assert.equal(issued.value, "");
        assert.ok(form.entryResume.ready() && !form.querySelector(".rx-start-suggestion").hidden);
      } else if (result === "edited") {
        assert.ok(form.contains(label) && label.value === "訂正した指示");
      } else {
        unchanged();
        assert.match(content(form.querySelector(".rx-next")), /写していません/);
      }
      assert.ok(form.entryResume.ready() && form.querySelector(".rx-entry-return").hidden, result);
      assert.ok(document.activeElement === elsewhere);
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {
      card.querySelector(".rx-scan")?.leave();
      card.remove();
      h.restore();
    }
  }
}

function replacementRecords() {
  return ["A", "B", "C"].map((name, i) => rxPreviousRecord({
    prescription_id: 7 + i, version: 3 + i, effective_source_id: 17 + i, institution: "合成医院" + name,
    lines: [rxElectronicLine("合成錠" + name, {started_on: "2026-11-20", ended_on: "2026-11-26"})],
    prep_groups: [], mixes: [], rp_numbers: [1],
  }));
}

async function withPendingReplacement(check) {
  const h = rxWorkspaceHarness(), hidden = document.hidden;
  const user = h.model.user;
  h.model.user = h.model.staff[0];
  h.model.meta.write_level = "nonclinical_write";
  const records = replacementRecords(), previous = records.map(sourceOf);
  const page = ({id}) => ({items: records.filter(row => row.prescription_id === id), previous});
  h.answers[route] = page;
  const form = h.run("rxForm")(1, null, () => {}, {doFrom: previous[0]});
  document.body.append(form);
  try {
    await settle();
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-12-23", issued);
    const note = form.querySelector('[name="note"]');
    h.type(form, "残す合成メモ", note);
    const pending = new Map();
    h.answers[route] = params => new Promise(resolve => pending.set(params.id, () => resolve(page(params))));
    document.hidden = true;
    form.entryVisibility(true);
    document.hidden = false;
    form.entryVisibility(false);
    button(form, "受付・処方元").click();
    await form.querySelector(".rx-do").onclick();
    form.querySelector(".rx-do-menu").querySelectorAll("button")[0].click();
    await settle();
    assert.equal(h.reviews[0].accept, "置き換える");
    assert.deepEqual([...pending.keys()], [7, 8]);
    h.answers[route] = page;
    await check({h, form, issued, note, pending, page});
  } finally {
    h.model.user = user;
    document.hidden = hidden;
    form.remove();
    h.restore();
  }
}

async function checkReplacementStaff(change, timing) {
  await withPendingReplacement(async ({h, form, issued, pending}) => {
    if (timing !== "reading") {
      document.hidden = true;
      form.entryVisibility(true);
    }
    if (change === "inactive") h.model.staff[0].active = false;
    if (change === "missing") h.model.staff = [];
    if (change === "unqualified") h.model.staff[0].qualifications = [];
    if (timing === "returned") {
      document.hidden = false;
      await form.entryVisibility(false);
    }
    pending.get(8)();
    await settle();
    if (timing === "hidden") {
      document.hidden = false;
      await form.entryVisibility(false);
    }
    pending.get(7)();
    await settle();
    const allowed = change === "unqualified";
    assert.equal(form.grid.viewSource().prescription_id, allowed ? 8 : 7);
    assert.equal(form.grid.collect().lines[0].drug_name, allowed ? "合成錠B" : "合成錠A");
    assert.equal(issued.value, allowed ? "" : "2026-12-23");
    const suggestion = form.querySelector(".rx-start-suggestion");
    assert.equal(Boolean(suggestion.disabled), !allowed);
    assert.equal(Boolean(suggestion.hidden), !allowed);
    assert.equal(h.created().length, 0);
    if (allowed) h.type(form, "2026-12-24", issued);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, Number(allowed));
    if (allowed) assert.equal(h.created()[0][1].values.copied_from, 8);
  });
}

async function checkReplacementRecovery(change, timing) {
  await withPendingReplacement(async ({h, form, issued, note, pending, page}) => {
    const staff = h.model.staff, install = h.run("installStaff");
    const suggestion = form.querySelector(".rx-start-suggestion");
    const details = [];
    h.answers[route] = params => {details.push(params.id); return page(params);};
    let seen;
    document.hidden = true;
    form.entryVisibility(true);
    const loseStaff = () => install(change === "missing" ? [] : [{...staff[0], active: false}]);
    const restoreStaff = () => {
      assert.ok(suggestion.hidden && suggestion.disabled && !form.entryResume.ready());
      seen = details.length;
      install(staff);
    };
    if (timing === "hidden") {pending.get(8)(); await settle();}
    if (change === "patient") h.answers["hc/patient"] = null;
    else if (timing === "hidden") loseStaff();
    document.hidden = false;
    await form.entryVisibility(false);
    if (timing !== "hidden") {
      if (change === "patient") h.answers["hc/patient"] = {patient: h.patient};
      else {
        assert.ok(!suggestion.hidden && !suggestion.disabled);
        if (timing === "press") {
          // Also guard the handler itself, without the roster refresh notification.
          h.model.staff = [];
          suggestion.click();
        } else loseStaff();
        if (timing === "early") restoreStaff();
      }
      pending.get(8)();
      await settle();
    }
    pending.get(7)();
    await settle();
    assert.equal(form.grid.collect().lines[0].started_on, null);
    assert.equal(h.created().length, 0);
    if (change === "patient") {
      assert.ok(suggestion.hidden && suggestion.disabled && !form.entryResume.ready());
      seen = details.length;
      h.answers["hc/patient"] = {patient: h.patient};
      assert.ok(!form.querySelector(".rx-entry-return").hidden);
      await button(form.querySelector(".rx-entry-return"), "もう一度確認").onclick();
    } else if (timing !== "early") {
      restoreStaff();
      if (timing === "press") {
        button(form, "差分・確認").click();
        button(form, "入力に戻る").click();
      }
    }
    await settle();
    assert.equal(issued.value, "2026-12-23");
    assert.equal(note.value, "残す合成メモ");
    assert.equal(form.grid.viewSource().prescription_id, 7);
    assert.deepEqual(details.slice(seen), [7], "retry checks only the copy still in the editor");
    assert.equal(form.dataset.unsaved, "true");
    assert.ok(form.entryResume.ready() && !suggestion.disabled && !suggestion.hidden);
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 0);
    assert.ok(!h.posts.some(([path]) => path.endsWith("/editor-draft")));
    // Only a new decision can replace A, even for the same operator.
    await form.querySelector(".rx-do").onclick();
    form.querySelector(".rx-do-menu").querySelectorAll("button")[0].click();
    await settle();
    assert.equal(h.reviews.length, 2);
    assert.equal(form.grid.viewSource().prescription_id, 8);
    assert.equal(issued.value, "");
  });
}

async function checkStaffSources(change, late) {
  const h = rxWorkspaceHarness(), {user, staff} = h.model, hidden = document.hidden;
  h.model.user = staff[0];
  const install = h.run("installStaff"), [old, next] = replacementRecords();
  const picker = "hc/pharmacy/sources";
  const choices = name => ({items: [{source_id: 22, name}], institutions: [name]});
  let release;
  h.answers[picker] = choices("合成の旧医院");
  h.answers[route] = () => new Promise(resolve => {release = () => resolve({previous: [sourceOf(old)]});});
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    const buttonDo = form.querySelector(".rx-do"), area = form.querySelector(".rx-source-picker");
    assert.match(content(area), /合成の旧医院/);
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-12-23", issued);
    install(change === "missing" ? [] : [{...staff[0], active: false}]);
    if (!late) {release(); await settle();}
    assert.ok(area.hidden && buttonDo.disabled);
    assert.equal(form.reviewPatient(), null);
    const reads = h.reads.length;
    h.answers[picker] = choices("合成の新医院");
    h.answers[route] = {items: [next], previous: [sourceOf(next)]};
    if (late) {
      document.hidden = true;
      h.answers["hc/patient"] = null;
    }
    install(staff);
    install(staff);
    if (late) {
      assert.equal(h.reads.length, reads, "wait until the entry is visible");
      document.hidden = false;
      await form.entryVisibility(false);
      release();
      assert.ok(!form.entryResume.ready() && !form.reviewPatient());
      h.answers["hc/patient"] = {patient: h.patient};
      await button(form.querySelector(".rx-entry-return"), "もう一度確認").onclick();
    }
    await settle();
    assert.equal(h.reads.slice(reads).filter(([path]) => path === "hc/patient").length, late ? 2 : 1);
    for (const name of [route, picker]) {
      assert.equal(h.reads.slice(reads).filter(([path]) => path === name).length, 1, name);
    }
    assert.ok(form.entryResume.ready() && form.reviewPatient());
    assert.ok(!area.hidden && !buttonDo.disabled && !buttonDo.hidden);
    assert.match(content(area), /合成の新医院/);
    assert.match(content(buttonDo), /合成医院B/);
    assert.equal(issued.value, "2026-12-23");
    assert.equal(h.reviews.length, 0);
    await buttonDo.onclick();
    assert.equal(h.reviews[0].accept, "置き換える");
    assert.equal(form.grid.viewSource().prescription_id, 8);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    form.remove();
    h.model.user = user;
    document.hidden = hidden;
    h.restore();
  }
}

async function checkStaffDraft() {
  const h = rxWorkspaceHarness(), {user, staff, editorDrafts} = h.model, crypto = sandbox.crypto;
  const install = h.run("installStaff"), record = rxPreviousRecord();
  h.model.user = staff[0];
  h.model.editorDrafts = true;
  sandbox.crypto = {subtle: {digest: async () => new Uint8Array(32)}};
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    h.answers[route] = {items: [record]};
    const drafts = [];
    h.writes["editor-draft"] = ({op, value}) => {
      drafts.push(op);
      return {ok: true, data: {value: value ?? null, version: "a".repeat(64)}};
    };
    // The synthetic DOM does not handle the draft field selector or attribute presence.
    const note = form.querySelector('[name="note"]'), query = form.querySelectorAll.bind(form), matches = form.matches.bind(form);
    form.querySelectorAll = selector => selector.includes("select:not([multiple])") ? [note] : query(selector);
    form.matches = selector => selector === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : matches(selector);
    note.hasAttribute = name => note.getAttribute(name) !== null;
    note.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    await settle();
    h.type(form, "残す合成メモ", note);
    install([]);
    h.flush();
    await settle();
    assert.deepEqual(drafts, ["read"]);
    install(staff);
    form.focusEntry();
    await settle();
    h.flush();
    await settle();
    assert.deepEqual(drafts, ["read", "save"]);
    assert.equal(note.value, "残す合成メモ");
    assert.equal(h.updated().length, 0);
  } finally {
    form.remove();
    Object.assign(h.model, {user, editorDrafts});
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function checkReplaceUnverifiedCopy(result, timing = "settled") {
  const h = rxWorkspaceHarness(), hidden = document.hidden;
  const records = replacementRecords(), [first, next] = records;
  const previous = records.map(sourceOf);
  h.answers[route] = {items: [first], previous};
  const form = h.run("rxForm")(1, null, () => {}, {doFrom: previous[0]});
  document.body.append(form);
  try {
    await settle();
    const day = form.querySelector('[name="issued_on"]'), suggestion = form.querySelector(".rx-start-suggestion");
    h.type(form, "2026-12-23", day);
    const submit = () => form.onsubmit({preventDefault() {}});
    const details = [];
    let release, decide, deliver;
    const delay = data => new Promise(resolve => {release = () => resolve(data);});
    h.answers[route] = ({id}) => {
      details.push(id);
      if (id === first.prescription_id) {
        const data = result === "failed" ? null : {items: [{...first, version: 4}], previous};
        return ["pending", "prompt", "reading"].includes(timing) ? delay(data) : data;
      }
      const data = {items: [result === "stale" ? {...next, version: 5} : next], previous};
      return timing === "reading" ? new Promise(resolve => {deliver = () => resolve(data);}) : data;
    };
    if (timing === "patient") h.answers["hc/patient"] = () => delay({patient: h.patient});
    document.hidden = true;
    form.entryVisibility(true);
    document.hidden = false;
    const returning = form.entryVisibility(false);
    if (timing === "settled") await returning;
    else await settle();
    await submit();
    assert.equal(h.reviews.length, 0);
    assert.ok(suggestion.disabled && suggestion.hidden && !form.entryResume.ready());
    const patient = {...h.patient, version: 5, allergies_digest: "e".repeat(64)};
    h.answers["hc/patient"] = result === "patient" ? null : {patient};
    h.review(options => {
      if (options.accept !== "置き換える") return options.collect();
      if (timing === "prompt") return new Promise(resolve => {decide = resolve;});
      return result !== "cancel";
    });
    button(form, "受付・処方元").click();
    await form.querySelector(".rx-do").onclick();
    form.querySelector(".rx-do-menu").querySelectorAll("button")[0].click();
    await settle();
    assert.equal(h.reviews[0].accept, "置き換える");
    if (timing === "prompt") {
      release();
      await settle();
      assert.ok(!h.reviews[0].signal.aborted, "the old source cannot dismiss the new decision");
      decide(result !== "cancel");
      await settle();
    } else if (timing === "reading") {
      assert.deepEqual(details, [7, 8]);
      release();
      await settle();
      await submit();
      assert.equal(h.reviews.length, 1, "the retained draft cannot be submitted while the new source loads");
      assert.equal(h.created().length, 0);
      deliver();
      await settle();
    } else if (timing !== "settled") {
      if (result !== "cancel") assert.deepEqual(details, [7, 8], "the new choice does not wait for the retained source");
      if (["newer", "failed"].includes(result)) assert.equal(form.grid.viewSource().prescription_id, next.prescription_id);
      release();
      await settle();
    }
    await returning;
    assert.deepEqual(details, result === "cancel" ? [7] : [7, 8]);
    assert.equal(h.created().length, 0);
    if (["cancel", "stale", "patient"].includes(result)) {
      assert.equal(form.grid.viewSource().prescription_id, first.prescription_id);
      assert.equal(day.value, "2026-12-23");
      assert.ok(suggestion.disabled && suggestion.hidden && !form.entryResume.ready());
      await submit();
      assert.equal(h.created().length, 0);
      return;
    }
    assert.ok(form.entryResume.ready());
    assert.equal(form.grid.viewSource().prescription_id, next.prescription_id);
    assert.equal(form.grid.collect().lines[0].drug_name, "合成錠B");
    h.type(form, "2026-12-24", day);
    await submit();
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.equal(body.values.copied_from, next.prescription_id);
    assert.equal(body.expected_source_version, next.version);
    assert.equal(body.expected_previous_key, "source:18");
    assert.equal(body.expected_patient_version, patient.version);
    assert.equal(body.expected_allergies_digest, patient.allergies_digest);
  } finally {
    document.hidden = hidden;
    form.remove();
    h.restore();
  }
}

async function checkNewerChoice(order) {
  const h = rxWorkspaceHarness(), retained = order === "retained";
  const [first, second, kept] = ["A", "B", "C"].map((key, i) => rxPreviousRecord({
    prescription_id: 7 + i, version: 3 + i, effective_source_id: 17 + i, institution: "合成医院" + key,
    lines: [rxElectronicLine("合成錠" + key)], prep_groups: [], mixes: [], rp_numbers: [1],
  }));
  const previous = (retained ? [first, second, kept] : [first, second]).map(sourceOf);
  const page = record => ({items: [record], previous});
  h.answers[route] = page(kept);
  const form = h.run("rxForm")(1, null, () => {}, retained ? {doFrom: previous[2]} : {});
  document.body.append(form);
  try {
    await settle();
    if (!retained) form.grid.load([rxElectronicLine("手入力の合成錠")], [], [], [1]);
    const date = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-12-23", date);
    const choose = async index => {
      await form.querySelector(".rx-do").onclick();
      form.querySelector(".rx-do-menu").querySelectorAll("button")[index].click();
      await settle();
    };
    let initial, old, next, decide;
    h.answers[route] = ({id}) => {
      if (id === kept.prescription_id) return page(kept);
      if (id === second.prescription_id) return next ? page(second) : new Promise(resolve => {next = resolve;});
      return new Promise(resolve => {if (initial) old = resolve; else initial = resolve;});
    };
    await choose(0);
    form.entryResume.park();
    form.hidden = true;
    initial(page(first));
    await settle();
    let retired = false;
    form.hidden = false;
    form.entryVisibility(false).then(() => {retired = true;});
    await settle();
    assert.equal(typeof old, "function");
    h.review(() => new Promise(resolve => {decide = resolve;}));
    await choose(1);
    assert.equal(h.reviews.length, 2);
    assert.ok(retired, "the first verification is retired as soon as the next choice is made");
    if (order === "review") {
      old(page(first));
      await settle();
      assert.equal(date.value, "2026-12-23", "the first choice cannot replace the draft under the new prompt");
    }
    const cancel = order === "cancel" || retained;
    decide(!cancel);
    await settle();
    if (order === "actor") {
      h.model.actor = 9;
      form.refreshActorRead();
      h.model.actor = 1;
      form.refreshActorRead();
      assert.ok(!form.querySelector(".rx-do").disabled, "a different operator does not wait for a retired read");
      h.review(() => false);
      await choose(0);
      assert.equal(h.reviews.length, 3);
    }
    if (order === "edit") {
      h.type(form, "2026-12-24", date);
      h.type(form, "2026-12-23", date);
    }
    if (order === "again") {
      form.entryResume.park();
      await form.entryVisibility(false);
    }
    const note = content(form.querySelector(".rx-next"));
    if (!["last", "review", "never"].includes(order)) {
      old(page(first));
      await settle();
    }
    if (!cancel) {
      next(order === "failed" ? null : page(second));
      await settle();
    }
    if (order === "last") {old(page(first)); await settle();}
    if (order === "actor") assert.equal(content(form.querySelector(".rx-next")), note);
    assert.ok(form.entryResume.ready(), "a retired lookup cannot hold the current draft");
    const useSecond = !cancel && !["failed", "actor", "edit"].includes(order);
    const source = useSecond ? second : retained ? kept : null;
    assert.equal(date.value, useSecond ? "" : "2026-12-23");
    if (useSecond) h.type(form, "2026-12-25", date);
    h.review(options => options.collect());
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.equal(body.values.lines[0].drug_name, source?.lines[0].drug_name ?? "手入力の合成錠");
    assert.equal(body.values.copied_from, source?.prescription_id);
    assert.equal(body.expected_source_version, source?.version);
    assert.equal(body.expected_previous_key, source ? "source:" + source.effective_source_id : undefined);
  } finally {
    form.remove();
    h.restore();
  }
}

async function checkPendingTargets(change) {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord({effective_source_id: 17});
  const page = {items: [record], previous: [sourceOf(record)]};
  h.answers[route] = page;
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid;
    grid.load([rxElectronicLine("手入力の合成錠１"), rxElectronicLine("手入力の合成錠２", {drug_code: "690000002"})], [], [], [1, 1]);
    const rows = grid.rows(), issued = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-12-23", issued);
    grid.openInstruction("schedule", rows[0]);
    const editor = grid.instructionPanel, pending = grid.instructionInput;
    const checks = editor.querySelectorAll('[name="ix_target"]');
    assert.deepEqual(checks.map(input => input.checked), [true, false]);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const copy = form.querySelector(".rx-do").onclick();
    await settle();
    assert.equal(h.reviews[0].accept, "置き換える");
    if (change !== "initial") {
      form.entryResume.park();
      finish(page);
      await copy;
      form.entryVisibility(false);
      await settle();
      assert.ok(!form.entryResume.ready());
    }
    if (change === "bulk") button(editor, "表示中の2薬を選ぶ").click();
    else if (change === "scope") {
      const scope = editor.querySelector('[name="ix_scope"]');
      scope.value = "prescription";
      scope.onchange();
      scope.dispatchEvent(new StubEvent("change", {bubbles: true}));
    } else {
      checks[1].checked = true;
      for (const type of ["input", "change"]) checks[1].dispatchEvent(new StubEvent(type, {bubbles: true}));
    }
    assert.equal(pending.rxTargets().length, 2);
    finish(page);
    await copy;
    await settle();
    assert.ok(grid.instructionInput === pending && form.draftRestoreBlock());
    assert.ok(grid.rows().every((row, index) => rows[index] === row));
    assert.equal(pending.rxTargets().length, 2);
    assert.equal(issued.value, "2026-12-23");
    assert.match(content(form.querySelector(".rx-next")), /写していません/);
    assert.ok(form.entryResume.ready());
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    form.remove();
    h.restore();
  }
}

async function checkRetainedCopy(changed) {
  const h = rxWorkspaceHarness();
  const kept = rxPreviousRecord({effective_source_id: 17, lines: [rxElectronicLine("最初の合成錠", {
    started_on: "2026-11-20", ended_on: "2026-11-26"})], prep_groups: [], mixes: [], rp_numbers: [1]});
  const other = rxPreviousRecord({prescription_id: 8, effective_source_id: 18, institution: "合成別院"});
  const previous = [sourceOf(kept), sourceOf(other)];
  const page = record => ({items: [record], previous});
  h.answers[route] = () => page(kept);
  const form = h.run("rxForm")(1, null, () => {}, {doFrom: previous[0]});
  document.body.append(form);
  try {
    await settle();
    const issued = form.querySelector('[name="issued_on"]'), suggestion = form.querySelector(".rx-start-suggestion");
    h.type(form, "2026-12-23", issued);
    let receive, recheck;
    h.answers[route] = () => new Promise(resolve => {receive = resolve;});
    const copying = form.querySelector(".rx-do").onclick();
    await settle();
    form.entryResume.park();
    form.hidden = true;
    receive(page(other));
    await copying;
    const ids = [];
    h.answers[route] = ({id}) => {
      ids.push(id);
      if (id === other.prescription_id) return page({...other, version: 4});
      return new Promise(resolve => {recheck = resolve;});
    };
    form.hidden = false;
    await form.entryVisibility(false);
    await settle();
    assert.deepEqual(ids, [8, 7], "after abandoning the replacement only the retained source needs verification");
    assert.ok(suggestion.hidden && suggestion.disabled && !form.entryResume.ready());
    assert.equal(form.grid.collect().lines[0].drug_name, "最初の合成錠");
    assert.equal(issued.value, "2026-12-23");
    recheck(page(changed ? {...kept, version: 4} : kept));
    await settle();
    assert.equal(form.entryResume.ready(), !changed);
    assert.equal(suggestion.hidden, changed);
    assert.equal(suggestion.disabled, changed);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, changed ? 0 : 1);
    if (changed) assert.ok(!form.querySelector(".rx-entry-return").hidden);
    else {
      const body = h.created()[0][1];
      assert.equal(body.values.copied_from, 7);
      assert.equal(body.expected_source_version, 3);
      assert.equal(body.expected_previous_key, "source:17");
    }
  } finally {
    form.remove();
    h.restore();
  }
}

async function checkPendingCopy(result) {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord({effective_source_id: 17});
  const source = sourceOf(record), page = {items: [record], previous: [source]};
  const other = {...source, prescription_id: 8, effective_source_id: 18, institution: "合成別院"};
  const fresh = {...h.patient, version: result === "clinical" ? 2 : 3, allergies_digest: "c".repeat(64),
    caution_note: "合成の最新の注意事項", allergies: {items: [{kind: "allergy", cause: "更新後の合成原因"}], none: {}}};
  const empty = result === "empty", choosing = ["added", "omitted", "empty"].includes(result);
  h.answers[route] = page;
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    const buttonDo = form.querySelector(".rx-do"), issued = form.querySelector('[name="issued_on"]');
    if (!empty) {
      form.grid.load([rxElectronicLine("合成手入力錠")], [], [], [1]);
      h.type(form, "2026-12-23", issued);
    }
    let patient, verify;
    h.answers["hc/patient"] = () => new Promise(resolve => {patient = resolve;});
    if (result === "approval") h.review(options => {
      if (options.accept === "置き換える") {
        h.type(form, "2026-12-25", issued);
        return true;
      }
      return options.collect();
    });
    const copying = buttonDo.onclick();
    await settle();
    h.answers["hc/patient"] = {patient: h.patient};
    h.answers[route] = () => new Promise(resolve => {verify = resolve;});
    form.entryResume.park();
    await form.entryVisibility(false);
    if (result === "early") form.querySelector(".rx-allergies").updatePatient(fresh);
    patient({patient: h.patient});
    await copying;
    const editing = ["approval", "edited", "failed"].includes(result);
    const keepManual = editing || ["changed", "voided", "missing", "unavailable"].includes(result);
    if (result === "approval") assert.equal(verify, undefined);
    else {
      assert.ok(!form.entryResume.ready());
      if (editing) h.type(form, "2026-12-25", issued);
      if (["patient", "clinical"].includes(result)) form.querySelector(".rx-allergies").updatePatient(fresh);
      if (result === "omitted") verify({...page, previous_omitted: "latest"});
      else if (choosing) verify({...page, previous: [source, other]});
      else if (["failed", "unavailable"].includes(result)) verify(null);
      else if (result === "voided") verify({...page, items: [{...record, voided_at: 123}]});
      else if (result === "missing") verify({...page, previous: [other]});
      else if (keepManual) verify({previous: [{...source, version: 4}], items: [{...record, version: 4}]});
      else verify(page);
    }
    await settle();
    assert.ok(form.entryResume.ready(), "an abandoned copy must not block the original input");
    if (choosing) {
      assert.equal(issued.value, empty ? "" : "2026-12-23");
      assert.equal(form.grid.collect().lines.length, empty ? 0 : 1);
      assert.ok(!form.querySelector(".rx-start-suggestion"));
      assert.match(content(form), /処方元を選び直/);
      await buttonDo.onclick();
      const menu = form.querySelector(".rx-do-menu");
      assert.match(content(menu), /合成クリニック/);
      if (result !== "omitted") assert.match(content(menu), /合成別院/);
      assert.equal(h.created().length, 0);
      return;
    }
    if (keepManual) {
      assert.equal(issued.value, editing ? "2026-12-25" : "2026-12-23");
      assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成手入力錠");
      assert.ok(!form.querySelector(".rx-start-suggestion"));
      assert.ok(form.querySelector(".rx-entry-return").hidden);
    } else {
      assert.equal(form.reviewPatient().expected_patient_version, fresh.version);
      assert.equal(form.reviewPatient().expected_allergies_digest, fresh.allergies_digest);
      assert.match(content(form), /合成の最新の注意事項/);
      h.type(form, "2026-12-24", issued);
    }
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    const sent = h.created()[0][1];
    if (keepManual) {
      assert.equal(sent.values.lines[0].drug_name, "合成手入力錠");
      assert.equal(sent.values.copied_from, undefined);
      assert.equal(sent.expected_source_version, undefined);
      assert.equal(sent.expected_previous_key, undefined);
    } else {
      const fields = JSON.stringify(h.reviews.at(-1).fields);
      assert.match(fields, /更新後の合成原因/);
      assert.match(fields, /合成の最新の注意事項/);
      assert.equal(sent.expected_patient_version, fresh.version);
      assert.equal(sent.expected_allergies_digest, fresh.allergies_digest);
    }
  } finally {
    form.remove();
    h.restore();
  }
}

async function checkInterruptedList(outcome, timing) {
  const h = rxWorkspaceHarness(), hidden = document.hidden;
  const record = rxPreviousRecord({effective_source_id: 17}), source = sourceOf(record);
  const page = {items: [record], previous: [source], more: false};
  const fresh = {...h.patient, version: timing === "after" ? 5 : 2, allergies_digest: "e".repeat(64),
    caution_note: "合成の更新後の注意", allergies: {items: [{kind: "allergy", cause: "合成の新しい原因"}], none: {}}};
  h.answers[route] = page;
  const card = h.run("rxHistory")(1, () => true, () => {});
  document.body.append(card);
  try {
    await settle();
    let list, detail, late, refresh;
    h.answers[route] = ({id}) => new Promise((resolve, reject) => {
      if (id) detail = () => {
        if (outcome === "unavailable") reject(new Error("synthetic"));
        else resolve(outcome === "edition" ? {...page, items: [{...record, version: 4}]} : page);
      };
      else list = () => {
        if (["failed", "late", "retry"].includes(outcome)) reject(new Error("synthetic"));
        else if (outcome === "newer") resolve({...page, previous: [{...source, version: 4}]});
        else if (outcome === "multiple") resolve({...page, previous: [source, {...source, prescription_id: 8}]});
        else resolve(page);
      };
    });
    if (outcome === "late") h.answers["hc/patient"] = () => new Promise(resolve => {late = resolve;});
    card.querySelector(".rx-open-do").click();
    await settle();
    const form = card.querySelector(".rx-workspace"), day = form.querySelector('[name="issued_on"]');
    const manual = () => {
      form.grid.load([rxElectronicLine("合成の手入力錠")], [], [], [1]);
      h.type(form, "2026-12-24", day);
    };
    document.hidden = true;
    form.entryVisibility(true);
    if (timing === "during") {list(); await settle();}
    const reads = h.reads.length;
    h.answers["hc/patient"] = outcome === "retry" ? null : {patient: fresh};
    if (timing === "overlap") h.answers["hc/patient"] = () => new Promise(resolve => {refresh = resolve;});
    document.hidden = false;
    const returning = form.entryVisibility(false);
    if (timing !== "overlap") await returning;
    if (outcome === "manual") manual();
    if (timing !== "during") {list(); await settle();}
    if (outcome === "edited") manual();
    if (detail) {detail(); await settle();}
    if (timing === "overlap") {
      assert.equal(form.reviewPatient(), null);
      assert.equal(h.reads.slice(reads).filter(([name]) => name === "hc/patient").length, 1);
      refresh({patient: fresh});
      await returning;
      await settle();
    }
    if (late) {late({patient: h.patient}); await settle();}
    if (!["manual", "edited"].includes(outcome)) manual();
    if (outcome === "retry") {
      assert.equal(form.reviewPatient(), null);
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.created().length, 0);
      h.answers["hc/patient"] = {patient: fresh};
      await button(form.querySelector(".rx-entry-return"), "もう一度確認").onclick();
    }
    assert.ok(h.reads.slice(reads).some(([name]) => name === "hc/patient"), "return must refresh even an abandoned copy");
    assert.ok(form.entryResume.ready());
    assert.doesNotMatch(content(form.querySelector(".rx-allergies")), /確認しています/);
    assert.match(content(form), /合成の更新後の注意/);
    assert.equal(h.created().length, 0);
    h.answers[route] = page;
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.equal(body.expected_patient_version, fresh.version);
    assert.equal(body.expected_allergies_digest, fresh.allergies_digest);
    assert.equal(body.values.lines[0].drug_name, "合成の手入力錠");
    assert.equal(body.values.copied_from, undefined);
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /合成の新しい原因.*合成の更新後の注意/);
  } finally {
    card.remove();
    document.hidden = hidden;
    h.restore();
  }
}

async function checkPreviousBeforeDetail(step) {
  const h = rxWorkspaceHarness(), hidden = document.hidden, record = rxPreviousRecord();
  const page = {items: [record], previous: [sourceOf(record)]};
  const prompt = step === "replace";
  h.answers[route] = prompt ? page : null;
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    form.grid.load([rxElectronicLine("合成の手入力錠")], [], [], [1]);
    h.type(form, "2026-12-24", form.querySelector('[name="issued_on"]'));
    let finish;
    if (prompt) h.review(() => new Promise(resolve => {finish = () => resolve(false);}));
    else h.answers[route] = () => new Promise(resolve => {finish = () => resolve(step === "failed" ? null : page);});
    const copying = form.querySelector(".rx-do").onclick();
    await settle();
    assert.equal(typeof finish, "function");
    const fresh = {...h.patient, allergies_digest: "e".repeat(64),
      allergies: {items: [{kind: "allergy", cause: "更新後の合成原因"}], none: {}}};
    const start = h.reads.length;
    document.hidden = true;
    form.entryVisibility(true);
    h.answers["hc/patient"] = {patient: fresh};
    document.hidden = false;
    await form.entryVisibility(false);
    finish();
    await copying;
    assert.equal(h.created().length, 0);
    h.review(options => options.collect());
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.equal(body.values.lines[0].drug_name, "合成の手入力錠");
    assert.equal(body.expected_allergies_digest, fresh.allergies_digest);
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /更新後の合成原因/);
    assert.equal(h.reads.slice(start).filter(([name]) => name === "hc/patient").length, 1);
  } finally {
    document.hidden = hidden;
    form.remove();
    h.restore();
  }
}

async function checkInterruptedPatient(order, change) {
  const h = rxWorkspaceHarness(), hidden = document.hidden;
  const record = rxPreviousRecord({effective_source_id: 17});
  const page = {items: [record], previous: [sourceOf(record)]};
  const fresh = {...h.patient, version: change === "allergy" ? h.patient.version : 5, allergies_digest: "e".repeat(64),
    caution_note: "合成の再取得した注意", allergies: {items: [{kind: "allergy", cause: "合成の再取得した原因"}], none: {}}};
  h.model.patientIdentity = {...h.patient, caution_note: "合成の古い注意"};
  h.answers[route] = page;
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    const day = form.querySelector('[name="issued_on"]');
    form.grid.load([rxElectronicLine("合成手入力錠")], [], [], [1]);
    h.type(form, "2026-12-23", day);
    const note = form.querySelector('[name="note"]');
    if (change === "failed") {
      h.type(form, "合成のメモ", note);
      form.grid.openPrep("group", form.grid.rows()[0]);
      h.type(form, "未反映の合成指示", form.querySelector('[name="prep_label"]'));
    }
    const patients = [], sources = [];
    h.answers["hc/patient"] = () => new Promise(resolve => patients.push(resolve));
    h.answers[route] = () => new Promise(resolve => sources.push(resolve));
    const copying = form.querySelector(".rx-do").onclick();
    await settle();
    let returns = 0;
    for (const step of order) {
      if (step === "hide" || step === "return") {
        document.hidden = step === "hide";
        if (!document.hidden) returns++;
        form.entryVisibility(document.hidden);
      } else if (step === "patient") patients[0]({patient: h.patient});
      else sources[0](page);
      await settle();
      assert.equal(day.value, "2026-12-23");
      if (document.hidden) assert.deepEqual([patients.length, sources.length], [returns + 1, 1]);
    }
    assert.deepEqual([patients.length, sources.length], [returns + 1, 2], "recheck both the patient and the selected prescription");
    const hold = () => {
      assert.ok(!form.entryResume.ready());
      assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成手入力錠");
      assert.equal(day.value, "2026-12-23");
      assert.equal(form.querySelector(".rx-start-suggestion"), null);
    };
    if (change === "allergy") {patients[returns]({patient: fresh}); await settle(); hold();}
    sources[1](page);
    await settle();
    if (change !== "allergy") {
      hold();
      patients[returns](change === "failed" ? null : {patient: fresh});
      await settle();
    }
    if (change === "failed") {
      hold();
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.created().length, 0);
      h.answers["hc/patient"] = {patient: fresh};
      h.answers[route] = page;
      await button(form.querySelector(".rx-entry-return"), "もう一度確認").onclick();
      assert.ok(form.entryResume.ready());
      assert.equal(day.value, "2026-12-23");
      assert.equal(note.value, "合成のメモ");
      assert.equal(form.querySelector('[name="prep_label"]').value, "未反映の合成指示");
      assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成手入力錠");
      assert.equal(h.reviews.length, 1);
      assert.equal(h.created().length, 0);
      await form.querySelector(".rx-do").onclick();
      assert.equal(h.reviews[1].accept, "置き換える");
    }
    if (returns > 1) {patients[1]({patient: h.patient}); await settle();}
    if (!order.includes("patient")) {patients[0]({patient: h.patient}); await settle();}
    await copying;
    assert.ok(form.entryResume.ready());
    assert.equal(day.value, "");
    assert.equal(h.created().length, 0);
    assert.doesNotMatch(content(form), /合成の古い注意/);
    h.type(form, "2026-12-24", day);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.equal(body.expected_patient_version, fresh.version);
    assert.equal(body.expected_allergies_digest, fresh.allergies_digest);
    assert.equal(body.expected_source_version, record.version);
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /再取得した原因.*再取得した注意/);
  } finally {
    document.hidden = hidden;
    form.remove();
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

async function checkRecheckAfterInterruption() {
  const h = rxWorkspaceHarness(), originalHidden = document.hidden;
  const record = rxPreviousRecord({effective_source_id: 23}), source = sourceOf(record);
  let read = () => ({items: [record], previous: [source]});
  h.answers[route] = params => params.id ? read(params) : {items: [], previous: [source]};
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  const hide = () => {
    document.hidden = true;
    form.entryVisibility(true);
    document.activeElement = document.body;
  };
  const show = () => {
    document.hidden = false;
    form.entryVisibility(false);
  };
  try {
    await settle();
    await form.querySelector(".rx-do").onclick();
    await settle();
    const field = form.grid.rows()[1].inputs.amount, start = form.querySelector('[name="start_all"]');
    const guide = form.querySelector(".rx-entry-return"), suggestion = form.querySelector(".rx-start-suggestion");
    assert.ok(suggestion);
    h.type(form, "1.75", field);
    field.focus();
    hide();
    const reads = [];
    read = params => new Promise(resolve => {reads.push({params, resolve});});
    show();
    show();
    assert.equal(reads.length, 1);
    assert.ok(suggestion.hidden && suggestion.disabled);
    assert.equal(reads[0].params.id, source.prescription_id);
    assert.equal(reads[0].params.previous, "1");
    suggestion.click();
    assert.equal(start.value, "");
    hide();
    show();
    assert.equal(reads.length, 2);
    reads[1].resolve({items: [record], previous: [{...source, prescription_id: 100}]});
    await settle();
    assert.ok(!guide.hidden);
    assert.match(content(guide), /変わ|更新/);
    reads[0].resolve({items: [record], previous: [source]});
    await settle();
    suggestion.click();
    assert.equal(start.value, "");
    assert.equal(field.value, "1.75");
    assert.ok(suggestion.hidden && suggestion.disabled);
    assert.ok(form.dataset.unsaved);
    assert.ok(document.activeElement === document.body);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    form.remove();
    document.hidden = originalHidden;
    h.restore();
  }
}

const interruptedLists = ["after", "during", "overlap"].flatMap(timing => [
  "failed", "newer", "multiple", ...(timing === "after" ? ["manual", "late", "retry"] : ["edition", "unavailable", "edited"]),
].map(outcome => whenPharmacy(collected("1720 interrupted list " + timing + " " + outcome,
  () => checkInterruptedList(outcome, timing)))));
const interruptedPatients = [
  "patient hide source return", "patient hide return source", "source hide patient return",
  "source hide return patient", "hide patient source return", "hide patient return source",
  "hide source patient return", "hide source return patient", "hide return source patient",
  "hide return patient source", "source hide return", "hide return hide return source",
].flatMap(order => ["basic", "allergy", ...(order === "source hide return" || order === "hide return hide return source" ? ["failed"] : [])].map(change =>
  whenPharmacy(collected("1720 interrupted patient " + order + " " + change,
    () => checkInterruptedPatient(order.split(" "), change)))));
const pendingCopies = ["patient", "clinical", "early", "added", "omitted", "empty", "edited", "failed",
  "changed", "voided", "missing", "unavailable", "approval"].map(result =>
  whenPharmacy(collected("1720 pending copy " + result, () => checkPendingCopy(result))));
const retainedCopies = [true, false].map(changed =>
  whenPharmacy(collected("1720 retained copy " + (changed ? "changed" : "same"), () => checkRetainedCopy(changed))));
const recovery = ["inactive", "missing"].flatMap(change =>
  ["hidden", "first", "early"].map(timing => [change, timing])).concat([["missing", "press"], ["patient", "hidden"], ["patient", "first"]])
  .map(([change, timing]) => whenPharmacy(collected("1720 recovery " + change + " " + timing,
    () => checkReplacementRecovery(change, timing))));
const staffSources = ["inactive", "missing"].flatMap(change => [false, true].map(late =>
  whenPharmacy(collected("1720 staff sources " + change + (late ? " late" : " early"), () => checkStaffSources(change, late)))));
const replacementStaff = ["reading", "hidden", "returned"].flatMap(timing =>
  ["inactive", "missing", "unqualified"].map(change =>
    whenPharmacy(collected("1720 replacement staff " + timing + " " + change, () => checkReplacementStaff(change, timing)))));
const unverifiedCopies = ["settled", "pending", "prompt", "patient", "reading"].flatMap(timing =>
  (timing === "reading" ? ["newer", "failed", "stale"] : ["newer", "failed", "cancel", "stale", "patient"]).map(result =>
    whenPharmacy(collected("1720 replace unverified copy " + timing + " " + result, () => checkReplaceUnverifiedCopy(result, timing)))));
const newerChoices = ["first", "last", "never", "review", "cancel", "failed", "retained", "again", "actor", "edit"].map(order =>
  whenPharmacy(collected("1720 newer choice " + order, () => checkNewerChoice(order))));
const pendingTargets = ["initial", "check", "scope", "bulk"].map(change =>
  whenPharmacy(collected("1720 pending targets " + change, () => checkPendingTargets(change))));
module.exports = [checkPreviousChoice, checkPreviousDates, checkChangedSource, checkOmittedSourceRequiresChoice,
  checkUnreadableTargets, checkFillChoice, checkSwitchRetainsPreviousInstructionDetails, checkInterruptedCopy, checkRecheckAfterInterruption,
  checkCopyApprovalAfterUnlock, checkCopyWhileParked, checkInterruptedReplacement].map(test =>
  whenPharmacy(collected("1655 " + test.name, test))).concat(pendingCopies, retainedCopies, unverifiedCopies, newerChoices, pendingTargets,
    replacementStaff, recovery, staffSources, whenPharmacy(collected("1720 recovery draft", checkStaffDraft)), interruptedPatients, interruptedLists,
    ["retry", "failed", "replace"].map(step =>
      whenPharmacy(collected("1720 before detail " + step, () => checkPreviousBeforeDetail(step)))));
