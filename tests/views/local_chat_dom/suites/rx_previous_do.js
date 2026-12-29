"use strict";
// 前回Do chooses a current source. A copy from history binds only the selected version.
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, sandbox, settle} = require("../runtime");
const {rxChecked, rxElectronicLine, rxFillLine, rxPreviousRecord, rxSplitFill, rxWorkspaceHarness} = require("../rx_support");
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
      department: "外科", prescription_kind: "temporary", dispensed_on: null,
      fill_basis: {review: true, paper: rxSplitFill(), same_day: []}};
    const third = {...other, institution: "合成乙医院", prescription_id: 9, effective_source_id: 22, department: "",
      fill_basis: {review: true, paper: {kind: "refill", refill_count: 3}, same_day: [{prescription_id: 10}]}};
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
    const history = h.run("rxHistory")(1, () => true);
    await settle();
    history.querySelector(".rx-open-do").click();
    await settle();
    const choices = content(history.querySelector(".rx-do-menu"));
    assert.match(choices, /直近.*定期.*分割 全2回の1回目.*同日交付のほかの処方1件.*前回の定期を探す/s);
    assert.equal(choices.match(/分割 全2回/g).length, 1);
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

function datedHistory(h, mixed = false) {
  const line = (key, n) => rxElectronicLine("合成薬" + key, {rp_no: n, drug_code: String(690000000 + n),
    timings: ["morning"], days: key === "C" ? 3 : 28, single: "1", daily_quantity: 1, quantity_unit: "錠",
    dose: "1錠", total_quantity: null, total_unit: "", usage_read: "manual", started_on: "2026-12-01"});
  const regular = rxPreviousRecord({issued_on: "2026-12-01", effective_source_id: 21, prep_groups: [], mixes: [],
    lines: [line("C", 1), {...line("A", 2), comment: "合成コメント", portion_codes: ["T1"]}, line("B", 3)],
    rp_numbers: [1, 2, 3], medication_changes: [{role: "temporary", position: 1, relation: "none", confirmation: "confirmed"}]});
  const temp = {...regular, prescription_id: 8, issued_on: "2026-12-15", prescription_kind: "temporary",
    lines: [line("D", 1)], rp_numbers: [1], medication_changes: []};
  const latest = mixed ? regular : temp;
  const read = params => {
    // The selected regular prescription is outside the first page and isn't the comparison partner.
    if (params.part !== "previous-regular") return {items: params.id ? [params.id === 7 ? regular : temp] : [latest],
      previous: [sourceOf(latest)], more: false};
    const issued_on = params.issued_on, [on, through] = params.regular_window?.split(",") || [issued_on, issued_on];
    const item = {...sourceOf(regular), source_key: "source:21", issues: [], positions: []};
    if (issued_on) {
      const rows = regular.lines.map((line, i) => {
        const status = ["excluded", "eligible", "review"][i];
        return {line, issued_on: regular.issued_on, prescription_id: 7, version: 3, position: i + 1, status,
          checks: [{status, timing: "morning", reasons: [["temporary"], [], ["stop", "intervening_change"]][i]}]};
      });
      Object.assign(item, {positions: [2], rows, revision: (params.regular_window ? "d" : "c").repeat(64),
        excluded_count: 1, review_count: 1});
    }
    return {patient_id: 1, issued_on, on, through, items: [item], unresolved: []};
  };
  h.answers[route] = read;
  return {regular, temp, read};
}

async function checkDatedRegularSave() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    datedHistory(h);
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {
      regular_copy: sent.values.regular_copy, previous: {issued_on: "2026-11-04", institution: "合成比較元"},
      regular_references: {patient_id: 1, current: null, unresolved: [], matches: [{position: 1, reasons: [],
        source: {prescription_id: 7, version: 3, position: 2, stored_position: 2}},
      {position: 2, source: null, reasons: ["no_unique_match"]}]}});
    h.writes["pharmacy/prescription.create"] = sent => ({ok: true, data: {record: {...sent.values, prescription_id: 10,
      version: 1, entry_method: "copy", rp_numbers: [1, 2], copy_origin: {kind: "previous_do", source_version: 3}}}});
    let saved;
    const form = h.run("rxForm")(1, null, record => {saved = record;}, {used: [4, "5:2:1", "source:6"]});
    const input = key => form.querySelector(`[name="${key}"]`);
    const area = form.querySelector(".rx-regular-sources");
    await settle();
    assert.match(content(form.querySelector(".rx-do")), /12\/15.*直近.*臨時.*1剤・1薬/s);
    assert.match(content(area), /前回の定期の候補.*12\/1.*3剤・3薬.*今回の処方日/s);
    assert.equal(area.querySelector("button"), null);
    assert.equal(form.dataset.unsaved, undefined);
    h.type(form, "2026-12-25", input("issued_on"));
    await settle();
    assert.match(content(area), /1薬を写す・除外1薬・保留1薬.*元の1行目 合成薬C（臨時薬）.*元の3行目 合成薬B（中止・途中に変更指示あり）/s);
    await area.querySelector(".rx-regular-copy").onclick();
    await settle();
    assert.equal(h.reviews.length, 0, "a date alone requires no replacement confirmation");
    assert.equal(input("issued_on").value, "2026-12-25");
    assert.equal(input("prescription_kind").value, "regular");
    assert.equal(form.grid.rows()[0].loadedPosition, 2);
    const [drug] = form.grid.collect().lines;
    assert.equal(drug.drug_name, "合成薬A");
    assert.ok(!drug.comment && !drug.started_on && !input("note").value);
    assert.match(content(form), /元の2行目のコメント.*合成コメント/s);
    assert.equal(h.posts.length, 0);
    const manual = form.grid.pendingRow();
    h.type(form, "合成新規薬", manual.inputs.drug_name);
    await rxFillLine(h, form, rxElectronicLine("合成新規薬", {drug_code: "690000009"}), manual);
    const start = h.type(form, "2026-12-29", input("start_all"));
    start.listeners.change({target: start});
    await settle();
    await button(form, "写した定期薬を確認").onclick();
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.match(JSON.stringify(h.reviews[0].fields), /前回の定期の写し元.*処方ID 7・第3版.*元の1行目 合成薬C/s);
    assert.ok(h.reads.some(([kind, q]) => kind === route && q.regular_window === "2026-12-29,2026-12-29" && q.used === "4,5:2:1"));
    const proof = h.reviews[0].controls.map(content).join("\n");
    assert.match(proof, /比較元.*合成比較元.*前回の定期との照合.*合成薬A.*処方ID 7・第3版・元の2行目.*合成新規薬.*一致する行を特定できません/s);
    const preview = h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)[1];
    const [[, body]] = h.created();
    assert.deepEqual(preview.regular_references, {});
    assert.ok(!body.regular_references && !body.confirm_periods && body.request_key);
    for (const request of [preview, body]) {
      assert.equal(request.expected_source_version, 3);
      assert.equal(request.expected_previous_key, "source:21");
      assert.equal(request.values.copied_from, 7);
      assert.deepEqual(request.values.lines.map(line => line.drug_name), ["合成薬A", "合成新規薬"]);
      assert.deepEqual(request.values.copy_row_ids, [2, null]);
      assert.deepEqual(request.values.regular_copy, {issued_on: "2026-12-25", on: "2026-12-29", through: "2026-12-29",
        used: "4,5:2:1", positions: [2, null], revision: "d".repeat(64)});
    }
    assert.equal(saved.copied_from, 7);
    assert.match(content(h.run("rxEntryInfo")(saved)), /前回Do.*処方ID 7・第3版/s);
    assert.ok(area.hidden);
  } finally {sandbox.crypto = crypto; h.restore();}
}

function regularScenario(h, change) {
  const {read, regular} = datedHistory(h);
  h.answers[route] = q => {
    const data = read(q);
    if (q.part === "previous-regular") change(data.items[0], q);
    return data;
  };
  h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {regular_copy: sent.values.regular_copy});
  h.writes["pharmacy/prescription.create"] = sent => ({ok: true, data: {record: {...sent.values, prescription_id: 10,
    version: 1, entry_method: "copy", rp_numbers: sent.values.lines.map(line => line.rp_no),
    copy_origin: {kind: "previous_do", source_version: 3}}}});
  const form = h.run("rxForm")(1, null, () => {}, {used: [4, "5:2:1"]});
  const area = form.querySelector(".rx-regular-sources");
  const input = key => form.querySelector(`[name="${key}"]`);
  const choose = async () => {await area.querySelector(".rx-regular-copy").onclick(); await settle();};
  const date = async () => {await settle(); h.type(form, "2026-12-25", input("issued_on")); await settle();};
  const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
  return {form, area, input, choose, date, submit, regular};
}

async function checkRegularReasonAtStart() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000002"};
    const {form, area, input, choose, date, submit} = regularScenario(h, (item, q) => {
      if (item.rows && !q.regular_window?.endsWith("2026-12-29")) item.rows[2].checks[0].reasons = ["hold"];
    });
    await date();
    assert.match(content(area), /合成薬B（休止）/);
    await choose();
    const read = h.answers[route];
    let finish;
    h.answers[route] = q => q.regular_window?.endsWith("2026-12-27") ?
      new Promise(resolve => {finish = () => resolve(read(q));}) : read(q);
    h.type(form, "2026-12-27", input("start_all"));
    await settle();
    assert.equal(area.querySelector(".rx-regular-copy"), null);
    h.type(form, "2026-12-29", input("start_all"));
    await settle();
    finish();
    await settle();
    const updated = content(area);
    await submit();
    assert.equal(h.reviews.length, 1);
    const summary = JSON.stringify(h.reviews[0].fields);
    for (const text of [summary, updated]) {
      assert.match(text, /元の3行目 合成薬B（中止・途中に変更指示あり）/);
      assert.doesNotMatch(text, /休止/);
    }
    assert.equal(h.created().length, 1);
    assert.equal(h.created()[0][1].values.regular_copy.revision, "d".repeat(64));
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkRegularReselection() {
  const crypto = sandbox.crypto;
  for (const first of ["2026-12-29", "2026-12-26"]) {
    const h = rxWorkspaceHarness();
    try {
      sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000003"};
      const {form, area, input, choose, date, submit} = regularScenario(h, (item, q) => {
        if (!item.rows) return;
        const row = item.rows[2];
        if (q.regular_window?.endsWith("2026-12-29")) row.checks[0].reasons = ["bridge_overlap"];
        else {
          row.status = row.checks[0].status = "eligible";
          row.checks[0].reasons = [];
          item.positions.push(3);
          item.review_count = 0;
        }
      });
      await date();
      await choose();
      const stale = area.querySelector(".rx-regular-copy");
      h.type(form, "2026-12-29", input("start_all"));
      if (first !== "2026-12-29") h.type(form, first, form.grid.rps()[0].inputs.started_on);
      await settle();
      await stale.onclick();
      await submit();
      assert.equal(h.reviews.length + h.posts.length, 0);
      assert.match(content(area), /1薬を写す・除外1薬・保留1薬.*開始日.*元の3行目 合成薬B（つなぎと重複）/s);
      const before = form.grid.collect();
      assert.deepEqual(Array.from(before.lines, line => line.started_on), [first, "2026-12-29"]);
      h.review(() => false);
      await choose();
      assert.deepEqual(form.grid.collect(), before, "declining keeps both rows and their dates");
      const details = JSON.stringify(h.reviews[0].fields);
      assert.ok(details.includes(first));
      assert.match(details, /開始日を残す薬.*元の2行目 合成薬A.*対象から外す薬.*元の3行目 合成薬B.*2026-12-29.*つなぎと重複/);
      h.review(options => options.collect ? options.collect() : true);
      await choose();
      assert.equal(h.created().length, 0);
      assert.equal(form.grid.rows()[0].loadedPosition, 2);
      assert.deepEqual(Array.from(form.grid.collect().lines, line => [line.drug_name, line.started_on]), [["合成薬A", first]]);
      const bulk = first === "2026-12-29";
      assert.equal(form.grid.rps()[0].startFromBand, bulk);
      assert.equal(input("start_all").value, bulk ? first : "");
      assert.equal(input("issued_on").value, "2026-12-25");
      assert.match(content(area), /つなぎと重複/);
      await submit();
      assert.equal(h.created().length, 1);
      const [[, body]] = h.created();
      assert.deepEqual(body.values.regular_copy, {issued_on: "2026-12-25", on: first, through: "2026-12-29",
        used: "4,5:2:1", positions: [2], revision: "d".repeat(64)});
      assert.deepEqual(body.values.copy_row_ids, [2]);
      assert.equal(body.values.lines[0].started_on, first);
      assert.equal(body.values.lines[0].ended_on, first === "2026-12-29" ? "2027-01-25" : "2027-01-22");
      assert.match(JSON.stringify(h.reviews.at(-1).fields), /つなぎと重複/);
    } finally {sandbox.crypto = crypto; h.restore();}
  }
}

async function checkRegularBridgeEnd() {
  const crypto = sandbox.crypto;
  for (const sameRp of [true, false]) for (const remove of [false, true]) {
    const h = rxWorkspaceHarness();
    try {
      sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000005"};
      const start = "2026-12-29";
      const {form, area, input, choose, date, submit, regular} = regularScenario(h, (item, q) => {
        if (!item.rows) return;
        const b = item.rows[2];
        if (q.regular_window === [start, start].join(",")) {
          b.status = b.checks[0].status = "eligible";
          b.checks[0].reasons = [];
          item.positions.push(3);
          item.review_count = 0;
        } else b.checks[0].reasons = ["bridge_overlap"];
      });
      if (sameRp) regular.rp_numbers[2] = regular.lines[2].rp_no = 2;
      await date();
      assert.match(content(area), /合成薬B（つなぎと重複）/);
      await choose();
      h.type(form, start, input("start_all"));
      await settle();
      await submit();
      assert.equal(h.posts.length + h.reviews.length, 0);
      assert.match(content(area), /2薬を写す/);
      h.review(() => false);
      await choose();
      const addition = h.reviews[0].fields.find(([key]) => key === "追加する薬")[1];
      assert.equal(addition, "元の3行目 合成薬B（" + (sameRp ? "同じ剤の開始日 " + start : "開始日未入力") + "）");
      assert.deepEqual(Array.from(form.grid.collect().lines, l => [l.drug_name, l.started_on]), [["合成薬A", start]]);
      h.review(options => options.collect ? options.collect() : true);
      await choose();
      assert.equal(h.created().length, 0);
      const starts = () => Array.from(form.grid.collect().lines, l => [l.rp_no, l.started_on]);
      const expected = [[1, start], sameRp ? [1, start] : [2, null]];
      assert.deepEqual(starts(), expected);
      assert.ok(form.grid.rps()[0].startFromBand);
      if (remove) {
        // B was in the last selection, but is no longer on the form.
        form.grid.removeRow(form.grid.rows()[1]);
        await settle();
        h.review(() => false);
        await choose();
        assert.equal(h.reviews.at(-1).fields.find(([key]) => key === "追加する薬")[1], addition);
        assert.deepEqual(Array.from(form.grid.collect().lines, l => [l.drug_name, l.started_on]), [["合成薬A", start]]);
        h.review(options => options.collect ? options.collect() : true);
        await choose();
        assert.deepEqual(Array.from(form.grid.rows(), row => row.loadedPosition), [2, 3]);
        assert.deepEqual(starts(), expected);
        assert.ok(form.grid.rps()[0].startFromBand);
      }
      if (!sameRp) h.type(form, start, form.grid.rps()[1].inputs.started_on);
      await settle();
      await submit();
      const [[, body]] = h.created();
      assert.deepEqual(body.values.regular_copy.positions, [2, 3]);
      assert.deepEqual(body.values.copy_row_ids, [2, 3]);
      assert.deepEqual(body.values.lines.map(l => [l.started_on, l.ended_on]), [[start, "2027-01-25"], [start, "2027-01-25"]]);
      assert.equal(body.values.regular_copy.on, start);
      assert.equal(body.values.regular_copy.through, start);
      assert.equal(body.confirm_periods, undefined);
    } finally {sandbox.crypto = crypto; h.restore();}
  }
}

async function checkRegularUnresolvedReview() {
  for (const [recorded, department, reason] of [
    ["内科", "内科", "unreadable"], ["内科", "外科", "no_previous_regular"], ["外科", "内科", "no_previous_regular"],
  ]) {
    const h = rxWorkspaceHarness();
    try {
      const unresolved = reason === "unreadable" ?
        [{reason, prescription_id: 7, version: 3, issued_on: "2026-12-01"}] : [];
      const {read} = datedHistory(h);
      h.answers[route] = q => q.part === "previous-regular" ? {...read(q), items: [], omitted: "latest",
        unresolved: [{reason: "unreadable", prescription_id: 7, version: 3, issued_on: "2026-12-01",
          institution: "合成旧院", department: recorded, merged_institution: "合成　診療所", merged_department: "内科",
          effective_source_id: 21}]} : read(q);
      h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {regular_references: {
        patient_id: 1, current: null, unresolved, matches: [{position: 1, source: null, reasons: [reason]}]}});
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      h.type(form, "合成旧院", form.querySelector('[name="institution"]'));
      h.type(form, recorded, form.querySelector('[name="department"]'));
      assert.match(content(form.querySelector(".rx-regular-sources")), /合成旧院.*処方を読み取れません/s);
      for (const [key, value] of Object.entries({issued_on: "2026-12-25", institution: "合成診療所", department, prescription_kind: "regular"})) {
        h.type(form, value, form.querySelector(`[name="${key}"]`));
      }
      await rxFillLine(h, form);
      const area = content(form.querySelector(".rx-regular-sources"));
      if (unresolved.length) assert.match(area, /合成旧院.*処方ID 7・第3版.*処方を読み取れません/s);
      else assert.match(area, /条件に合う前回の定期はありません/);
      h.review(() => false);
      await form.onsubmit({preventDefault() {}});
      const review = h.reviews[0].controls.map(content).join("\n");
      if (unresolved.length) {
        assert.match(review, /前回の定期との照合.*12\/1.*処方ID 7・第3版.*処方を読み取れません.*合成錠.*照合を保留/s);
        assert.doesNotMatch(review, /該当する定期処方なし/);
      } else {
        assert.match(review, /合成錠.*該当する定期処方なし/s);
        assert.doesNotMatch(review, /処方を読み取れません/);
      }
      assert.equal(h.created().length, 0);
    } finally {h.restore();}
  }
}

async function checkRegularSpelling() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    const fold = h.run("rxSourceFold");
    assert.equal(fold("合成　ＡＢＣ ｸﾘﾆｯｸ"), fold("合成abcクリニック"));
    assert.equal(fold("合成Straße"), fold("合成STRASSE"));
    assert.notEqual(fold("合成か"), fold("合成カ"));
    assert.notEqual(fold("合成ı"), fold("合成i"));
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000006"};
    h.answers["hc/pharmacy/sources"] = {patient_items: [{source_id: 21, name: "合成診療所", department: "内科"}]};
    const {form, area, input, choose, date, submit, regular} = regularScenario(h, () => {});
    regular.institution = "合成　診療所";
    await date();
    const picker = form.querySelector(".rx-source-picker"), select = picker.querySelector("select");
    select.value = "21";
    select.onchange();
    button(picker, "処方元を入力").click();
    assert.ok(area.querySelector(".rx-regular-copy"));
    await choose();
    assert.equal(input("institution").value, "合成診療所");
    h.type(form, "外科", input("department"));
    assert.equal(h.run("rxProblems")(form)[0].input, input("department"));
    await submit();
    assert.equal(h.posts.length, 0);
    h.type(form, "内 科", input("department"));
    await submit();
    const [[, body]] = h.created();
    assert.equal(body.values.institution, "合成診療所");
    assert.equal(body.values.department, "内 科");
    assert.equal(body.expected_previous_key, "source:21");
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkMergedRegularSource() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000004"};
    const {form, area, input, choose, date, submit} = regularScenario(h, item => {
      Object.assign(item, {merged_institution: "合成新院", merged_department: "内科"});
    });
    await date();
    h.type(form, "合成新院", input("institution"));
    h.type(form, "内科", input("department"));
    assert.match(content(area), /合成新院 内科.*合成クリニック 内科/);
    await choose();
    assert.equal(input("institution").value, "合成新院");
    h.type(form, "合成　新院", input("institution"));
    assert.ok(area.querySelector(".rx-regular-copy"));
    assert.equal(h.run("rxProblems")(form).length, 0);
    await choose();
    assert.equal(input("institution").value, "合成　新院");
    for (const name of ["合成クリニック", "合成新院"]) {
      h.type(form, name, input("institution"));
      h.type(form, "外科", input("department"));
      assert.equal(area.querySelector(".rx-regular-copy"), null);
      await submit();
      assert.equal(h.posts.length, 0);
      h.type(form, "内科", input("department"));
      assert.equal(h.run("rxProblems")(form).length, 0);
    }
    await submit();
    assert.equal(h.created().length, 1);
    const [[, body]] = h.created();
    assert.equal(body.expected_previous_key, "source:21");
    assert.equal(body.values.institution, "合成新院");
    assert.equal(body.values.department, "内科");
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkRegularOldName() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000005"};
    const {form, area, input, choose, date, submit} = regularScenario(h, item => {
      item.source_aliases = ["合成旧院"];
    });
    await date();
    h.type(form, "合成　旧院", input("institution"));
    h.type(form, "外科", input("department"));
    assert.equal(area.querySelector(".rx-regular-copy"), null);
    h.type(form, "内科", input("department"));
    assert.match(content(area), /合成クリニック 内科.*処方ID 7・第3版/);
    await choose();
    assert.equal(input("institution").value, "合成　旧院");
    assert.deepEqual(Array.from(form.grid.collect().lines, row => row.drug_name), ["合成薬A"]);
    await submit();
    const [[, body]] = h.created();
    assert.equal(body.expected_previous_key, "source:21");
    assert.equal(body.values.copied_from, 7);
    assert.equal(body.values.institution, "合成　旧院");
    assert.equal(body.values.department, "内科");
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkRegularMergedDepartments() {
  const h = rxWorkspaceHarness();
  try {
    const {read} = datedHistory(h);
    let department = "外科", id = 9;
    h.answers[route] = q => {
      const data = read(q);
      if (q.part !== "previous-regular") return data;
      const original = data.items[0];
      const other = {...original, prescription_id: id, issued_on: "2026-12-15", department, merged_department: "内科",
        merged_institution: original.institution, issues: [{reason: "department_changed"}], positions: []};
      if (q.issued_on) {
        other.rows = original.rows.map(row => ({...row, prescription_id: id, issued_on: other.issued_on, status: "review",
          checks: [{status: "review", timing: "morning", reasons: ["department_changed"]}]}));
        other.excluded_count = 0;
        other.review_count = other.rows.length;
      }
      return {...data, items: [other, original]};
    };
    const form = h.run("rxForm")(1, null, () => {});
    const area = form.querySelector(".rx-regular-sources");
    const type = (name, value) => h.type(form, value, form.querySelector('[name="' + name + '"]'));
    await settle();
    assert.match(content(area), /処方ID 9.*処方ID 7/s);
    type("issued_on", "2026-12-25");
    type("department", "内 科");
    await settle();
    assert.match(content(area), /12\/1.*処方ID 7/s);
    assert.doesNotMatch(content(area), /診療科が異なります|処方ID 9/);
    assert.ok(area.querySelector(".rx-regular-copy"));
    type("department", "外科");
    assert.equal(area.querySelector(".rx-regular-copy"), null);
    assert.match(content(area), /処方ID 9.*診療科が異なります/s);
    department = "内　科";
    type("issued_on", "2026-12-26");
    await settle();
    assert.match(content(area), /取得できません/);
    department = "外科";
    id = 7;
    type("issued_on", "2026-12-27");
    await settle();
    assert.match(content(area), /取得できません/);
    assert.equal(area.querySelector(".rx-regular-copy"), null);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkRegularListDepartments() {
  for (const mode of ["latest", "older", "onlyOther", "same"]) {
    const h = rxWorkspaceHarness();
    try {
      const {regular, temp, read} = datedHistory(h, true);
      regular.medication_changes = [];
      const other = {...temp, prescription_kind: "regular", department: "外科",
        issued_on: mode === "older" ? "2026-11-18" : temp.issued_on};
      const merged = {merged_institution: regular.institution, merged_department: "内　科"};
      const latest = mode === "older" || mode === "same" ? regular : other;
      const header = {...sourceOf(latest), ...(mode === "older" ? {} : merged)};
      h.answers[route] = q => {
        // 通常Doでは統合先ごとに1件。診療科別の定期は一覧の表示範囲外にもある。
        if (!q.part) return {items: [q.id === other.prescription_id ? other : q.id ? regular : latest],
          previous: [header], more: !q.id};
        const data = read(q);
        if (mode === "same") return data;
        const held = {...sourceOf(other), ...merged, source_key: "source:21", positions: [],
          issues: [{reason: "department_changed"}]};
        if (q.issued_on) Object.assign(held, {revision: "b".repeat(64), excluded_count: 0, review_count: 1,
          rows: [{...data.items[0].rows[0], line: other.lines[0], prescription_id: other.prescription_id,
            issued_on: other.issued_on, status: "review", checks: [{status: "review", reasons: ["department_changed"]}]}]});
        if (mode === "onlyOther") data.items.length = 0;
        data.items.push(held);
        return data;
      };
      const card = h.run("rxHistory")(1, () => true);
      await card.registerReady;
      card.querySelector(".rx-open-do").click();
      await settle();
      const form = card.querySelector(".rx-form");
      const department = form.querySelector('[name="department"]');
      assert.equal(h.reviews.length, 0);
      if (mode === "same") {
        assert.equal(form.grid.collect().lines.length, regular.lines.length);
        assert.equal(department.value, regular.department);
        continue;
      }
      assert.equal(form.grid.collect().lines.length, 0, mode);
      assert.equal(department.value, "");
      assert.equal(form.dataset.stage, "reception");
      assert.match(content(form.querySelector(".rx-do")), /直近.*定期/);
      if (mode === "onlyOther") {
        await form.querySelector(".rx-do").onclick();
        assert.equal(department.value, other.department, "全行の前回Doは明示して選べる");
        continue;
      }
      h.type(form, "2026-12-25", form.querySelector('[name="issued_on"]'));
      await settle();
      assert.match(content(form.querySelector(".rx-regular-sources")), /診療科が異なります/);
      await form.querySelector(".rx-regular-copy").onclick();
      assert.equal(department.value, regular.department);
      assert.equal(form.grid.collect().lines[0].drug_name, "合成薬A");
      assert.equal(h.reviews.length + h.posts.length, 0);
    } finally {h.restore();}
  }
}

async function checkLatePreviousDuringRegularCopy() {
  for (const order of ["beforeDetail", "afterDetail", "edited"]) {
    const h = rxWorkspaceHarness();
    try {
      const {read} = datedHistory(h);
      let initial, detail;
      h.answers[route] = q => {
        if (q.part) return read(q);
        if (q.id) return new Promise(resolve => {detail = () => resolve(read(q));});
        return new Promise(resolve => {initial = () => resolve(order === "afterDetail" ?
          {items: [], previous: [], more: false} : read(q));});
      };
      const form = h.run("rxForm")(1, null, () => {});
      const issued = form.querySelector('[name="issued_on"]');
      h.type(form, "2026-12-25", issued);
      await settle();
      const copying = form.querySelector(".rx-regular-copy").onclick();
      if (order !== "afterDetail") initial();
      if (order === "edited") h.type(form, "2026-12-26", issued);
      await settle();
      detail();
      await copying;
      if (order === "afterDetail") initial();
      await settle();
      if (order === "edited") {
        assert.equal(form.grid.collect().lines.length, 0);
        assert.equal(issued.value, "2026-12-26");
        assert.match(content(form), /入力が変わった/);
      } else {
        assert.equal(form.grid.collect().lines.length, 1);
        assert.equal(form.grid.collect().lines[0].drug_name, "合成薬A");
        assert.equal(issued.value, "2026-12-25");
        assert.doesNotMatch(content(form), /入力が変わった/);
        assert.equal(form.querySelector(".rx-do").hidden, false);
        assert.ok(form.querySelector(".rx-regular-copy"));
        assert.equal(h.reads.filter(([, q]) => q.part === "previous-regular").length, 2, "候補照会と選択時の再照合");
      }
      assert.equal(h.posts.length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}

async function checkRegularCorrection() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const record = (prescription_id, issued_on) => rxPreviousRecord({prescription_id, issued_on, rp_numbers: [1],
    prep_groups: [], mixes: [], lines: [rxElectronicLine("合成薬A", {timings: ["morning"]})]});
  const current = record(9, "2026-12-25"), middle = record(8, "2026-12-15"), old = record(7, "2026-12-01");
  const selected = {prescription_id: 7, version: 3, position: 1};
  const refs = {patient_id: 1, current: 9, current_version: 3, unresolved: [],
    matches: [{position: 1, source: null, reasons: ["conflict"]}]};
  let response = refs, form;
  try {
    h.answers[route] = q => ({items: q.id ? [middle] : [current, middle, old], more: false});
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous: middle,
      medication_changes: sent.values.medication_changes, ...(sent.regular_references && {regular_references: response})});
    form = h.run("rxForm")(1, current, () => {}, {used: [9, "8:3:1"]});
    document.body.append(form);
    await settle();
    const med = form.grid.medication;
    med.open(form.grid.rows()[0]);
    await button(form, "履歴から選ぶ").onclick();
    for (const [key, value] of Object.entries({previous: JSON.stringify(selected), role: "continue", relation: "none",
      starts_on: current.issued_on, evidence: "prescription", confirmation: "confirmed"})) {
      const field = med.panel.querySelector('[name="med_' + key + '"]');
      field.value = value;
      field.onchange?.();
    }
    button(form, "変更を反映").click();
    assert.ok(!med.editing);
    const preview = async override => {
      response = {...refs, ...override};
      const count = h.posts.length;
      h.type(form, "合成訂正" + count, form.querySelector('[name="prescriber"]'));
      h.flush();
      await settle();
      assert.equal(h.posts.length, count + 1);
      const sent = h.posts.at(-1)[1];
      assert.equal(sent.id, current.prescription_id);
      assert.equal(sent.expected_version, current.version);
      assert.deepEqual(sent.regular_references, {on: current.issued_on, through: current.issued_on});
      assert.deepEqual(sent.values.medication_changes[0].previous, selected);
      return form.querySelector(".rx-outlook");
    };
    const outlook = await preview({});
    assert.match(content(outlook), /比較元.*処方ID 8.*前回の定期との照合.*合成薬A.*指示の競合/s);
    assert.ok(outlook.querySelector(".rx-regular-references").open);
    for (const invalid of [{patient_id: 2}, {current: 7}, {current_version: 2}, {current: null, current_version: null}]) {
      assert.match(content(await preview(invalid)), /計算できません/);
      assert.equal(outlook.querySelector(".rx-regular-references"), null);
    }
    await preview({});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.match(h.reviews[0].controls.map(content).join("\n"), /前回の定期との照合.*指示の競合/s);
    const [[, saved]] = h.updated();
    assert.deepEqual(saved.values.medication_changes[0].previous, selected);
    assert.ok(!saved.regular_references && !saved.confirm_periods);
  } finally {form?.remove(); h.restore();}
}

async function checkRegularHoldsBySource() {
  const h = rxWorkspaceHarness();
  try {
    const {read} = datedHistory(h);
    const issue = {reason: "unreadable", version: 1, issued_on: "2026-12-15"};
    h.answers[route] = q => q.part !== "previous-regular" ? read(q) : {...read(q), unresolved: [
      {...issue, prescription_id: 11, institution: "合成新院", department: "内科", effective_source_id: 22,
        source_aliases: ["合成旧院"]},
      {...issue, prescription_id: 12, institution: "", department: "外科", effective_source_id: null},
      {reason: "kind_unknown"},
    ]};
    const form = h.run("rxForm")(1, null, () => {});
    const area = form.querySelector(".rx-regular-sources");
    const type = (key, value) => h.type(form, value, form.querySelector(`[name="${key}"]`));
    await settle();
    type("issued_on", "2026-12-25");
    type("department", "内科");
    type("institution", "合成クリニック");
    await settle();
    assert.ok(area.querySelector(".rx-regular-copy"));
    assert.doesNotMatch(content(area), /処方を読み取れません/);
    assert.match(content(area), /区分が未入力/);
    type("institution", "合成旧院");
    assert.match(content(area), /合成新院 内科.*処方ID 11・第1版.*処方を読み取れません/s);
    assert.doesNotMatch(content(area), /処方ID 12/);
    type("department", "外科");
    assert.doesNotMatch(content(area), /処方を読み取れません/);
    type("institution", "");
    assert.match(content(area), /処方元未登録 外科.*処方ID 12・第1版.*区分が未入力/s);
    assert.doesNotMatch(content(area), /処方ID 11/);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkTemporaryRegularContinuation() {
  for (const state of ["pending", "failed", "empty", "denied", "other", "otherDepartment", "unnamed"]) {
    const h = rxWorkspaceHarness();
    try {
      const {read} = datedHistory(h);
      const holder = document.createElement("div");
      const form = h.run("rxForm")(1, null, () => {}, {used: ["5:2:1"]});
      holder.append(form);
      await settle();
      await form.querySelector(".rx-do").onclick();
      let finish;
      h.answers[route] = q => {
        if (q.part !== "previous-regular" || !q.issued_on) return read(q);
        if (state === "pending") return new Promise(resolve => {finish = () => resolve(read(q));});
        if (state === "empty") return {...read(q), items: []};
        if (state === "other") return {...read(q), items: [], omitted: "latest",
          unresolved: [{reason: "unreadable", institution: "合成別院", department: "内科", effective_source_id: 33}]};
        if (state === "otherDepartment") return {...read(q), items: [], omitted: "latest",
          unresolved: [{reason: "unreadable", institution: "合成旧院", department: "外科", effective_source_id: 21}]};
        if (state === "unnamed") return {...read(q), items: [], omitted: "latest",
          unresolved: [{reason: "unreadable", prescription_id: 12, institution: "", department: "外科", effective_source_id: null}]};
        throw Object.assign(new Error(), {status: state === "denied" ? 403 : 503});
      };
      h.type(form, "2026-12-25", form.querySelector('[name="issued_on"]'));
      await settle();
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().length, 1);
      const next = form.querySelector(".rx-do-next");
      if (["empty", "denied", "other", "otherDepartment", "unnamed"].includes(state)) {assert.equal(next, null); continue;}
      assert.match(content(next), /前回の定期を探す/);
      h.model.patient = 2;
      await next.onclick();
      assert.equal(holder.querySelector(".rx-form"), form);
      h.model.patient = 1;
      h.answers[route] = read;
      await next.onclick();
      await settle();
      const fresh = holder.querySelector(".rx-form");
      assert.notEqual(fresh, form);
      h.type(fresh, "2026-12-26", fresh.querySelector('[name="issued_on"]'));
      finish?.();
      await settle();
      const [, q] = h.reads.filter(([, q]) => q.part === "previous-regular").at(-1);
      assert.equal(q.used, "5:2:1,50,8");
      assert.equal(q.issued_on, "2026-12-26");
      assert.equal(fresh.grid.collect().lines.length, 0);
      assert.ok(fresh.querySelector(".rx-regular-copy"));
      assert.ok(form.querySelector(".rx-regular-sources").hidden);
    } finally {h.restore();}
  }
}

async function checkMixedAndExplicitCopies() {
  const h = rxWorkspaceHarness();
  try {
    const {regular} = datedHistory(h, true);
    const entry = h.run("rxForm")(1, null, () => {}, {doFrom: sourceOf(regular), fromList: true});
    await settle();
    assert.equal(entry.grid.collect().lines.length, 0);
    assert.match(content(entry), /定期処方に臨時薬/);
    const whole = button(entry, "処方ID 7・第3版 の全行を写す（区分は空欄）");
    await whole.onclick();
    await settle();
    assert.equal(entry.grid.collect().lines.length, 3);
    assert.equal(entry.grid.medication.collect().medication_changes, undefined);
    assert.equal(entry.querySelector('[name="prescription_kind"]').value, "");
    assert.doesNotMatch(content(entry.querySelector(".rx-starts")), /同じ内容/);
    assert.ok(h.run("rxProblems")(entry).some(issue => issue.text.includes("今回の区分")));
    const history = h.run("rxDraftFrom")(regular, async () => {});
    assert.match(content(history), /履歴で選んだ処方ID 7・第3版の全行/);
    await button(history, "下書きを作る").onclick();
    await settle();
    const explicit = history.querySelector(".rx-form");
    assert.equal(explicit.grid.collect().lines.length, 3);
    assert.equal(explicit.grid.medication.collect().medication_changes, undefined);
    assert.equal(explicit.querySelector(".rx-regular-sources"), null);
    assert.match(content(explicit.querySelector(".rx-origin-note")), /履歴指定/);
    const {temp} = datedHistory(h);
    const card = h.run("rxHistory")(1, () => true);
    await settle();
    card.querySelector(".rx-open-do").click();
    await settle();
    const form = card.querySelector(".rx-form");
    assert.equal(form.grid.collect().lines.length, 0);
    await form.querySelector(".rx-do").onclick();
    assert.equal(form.grid.collect().lines[0].drug_name, temp.lines[0].drug_name);
    assert.equal(form.querySelector('[name="prescription_kind"]').value, "temporary");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkRegularMedicationChanges() {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    const {form, date, choose, submit} = regularScenario(h, () => {});
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {
      regular_copy: sent.values.regular_copy, medication_changes: sent.values.medication_changes,
      regular_references: {patient_id: 1, current: null, unresolved: [],
        matches: [{position: 1, source: null, reasons: ["temporary"]}]}});
    await date();
    const med = form.grid.medication;
    button(form, "中止・休止を指定").click();
    const editing = med.editing;
    assert.ok(editing);
    h.review(() => false);
    await choose();
    assert.equal(h.reviews.length, 1);
    assert.equal(med.editing, editing);
    assert.equal(form.grid.collect().lines.length, 0);
    h.review(options => options.collect ? options.collect() : true);
    await choose();
    assert.equal(med.editing, undefined);
    assert.equal(med.collect().medication_changes, undefined);
    med.open(form.grid.rows()[0]);
    const change = {role: "temporary", relation: "none", evidence: "prescription", starts_on: "2026-12-25",
      ends_on: "2026-12-27", confirmation: "confirmed"};
    for (const [key, value] of Object.entries(change)) {
      const field = med.panel.querySelector(`[name="med_${key}"]`);
      field.value = value;
      field.onchange?.();
    }
    button(form, "変更を反映").click();
    await settle();
    await submit();
    assert.equal(h.created().length, 1);
    const preview = h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)[1];
    for (const body of [preview, h.created()[0][1]]) {
      assert.deepEqual(body.values.regular_copy.positions, [2]);
      assert.equal(body.values.lines[0].drug_name, "合成薬A");
      assert.deepEqual(body.values.medication_changes, [{...change, position: 1, timings: []}]);
      assert.ok(!body.confirm_periods);
    }
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkRegularReadGuards() {
  const h = rxWorkspaceHarness();
  try {
    const {read} = datedHistory(h);
    const form = h.run("rxForm")(1, null, () => {});
    const area = form.querySelector(".rx-regular-sources");
    const choose = () => area.querySelector(".rx-regular-copy");
    const type = (value, name = "issued_on") => h.type(form, value, form.querySelector(`[name="${name}"]`));
    await settle();
    let finish;
    h.answers[route] = q => q.issued_on === "2026-12-24" ? new Promise(resolve => {finish = () => resolve(read(q));}) : read(q);
    type("2026-12-24");
    type("");
    await settle();
    finish();
    await settle();
    assert.equal(choose(), null);
    for (const failure of ["missing", "denied", "different", "ambiguous"]) {
      h.answers[route] = q => {
        if (!q.part) return read(q);
        if (failure === "missing") throw new Error("failed");
        if (failure === "denied") throw Object.assign(new Error(), {status: 403});
        if (failure === "different") return {...read(q), patient_id: 2};
        return {...read(q), items: [], unresolved: [{reason: "same_day"}, {reason: "kind_unknown"}]};
      };
      type("2026-12-25");
      await settle();
      assert.equal(choose(), null);
      assert.match(content(area), failure === "denied" ? /閲覧範囲と権限/ :
        failure === "ambiguous" ? /同じ処方日.*区分が未入力/s : /取得できませんでした/);
      type("");
      await settle();
    }
    h.answers[route] = read;
    type("2026-12-25");
    await settle();
    const stale = choose();
    type("外科", "department");
    assert.equal(choose(), null);
    await stale.onclick();
    type("", "department");
    h.answers[route] = q => q.id ? {...read(q), items: [{...read(q).items[0], version: 4}]} : read(q);
    await choose().onclick();
    await settle();
    assert.equal(form.grid.collect().lines.length, 0);
    assert.match(content(form), /前回の定期を選び直して/);
    h.answers[route] = q => q.id ? new Promise(resolve => {finish = () => resolve(read(q));}) : read(q);
    const loading = choose().onclick();
    h.model.patient = 2;
    finish();
    await loading;
    assert.equal(form.grid.collect().lines.length, 0);
    h.model.patient = 1;
    h.answers[route] = read;
    type("2026-12-26");
    await settle();
    h.model.scopeResolved = {patients: [1]};
    const reads = h.reads.length;
    await choose().onclick();
    assert.equal(h.reads.length, reads);
    assert.equal(form.grid.collect().lines.length, 0);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkRegularDraftGuards() {
  const h = rxWorkspaceHarness();
  try {
    const {regular} = datedHistory(h);
    const form = h.run("rxForm")(1, null, () => {});
    const issued = form.querySelector('[name="issued_on"]');
    const choose = () => form.querySelector(".rx-regular-copy").onclick();
    await settle();
    h.type(form, "2026-12-25", issued);
    await settle();
    regular.prep_groups = [{group_no: 1, positions: [1, 2], kind: "one_pack", label: "合成包", timings: []}];
    await choose();
    assert.match(content(form), /除外・保留の薬と同じ調製グループ/);
    assert.equal(form.grid.collect().lines.length, 0);
    regular.prep_groups = [];
    await choose();
    assert.equal(form.grid.collect().lines.length, 1);
    h.type(form, "2026-12-26", issued);
    await settle();
    await form.onsubmit({preventDefault() {}});
    assert.ok(h.run("rxProblems")(form).some(issue => issue.text.includes("処方日が変わりました")));
    const row = form.grid.rows()[0];
    h.type(form, "合成の追記", row.more.comment);
    h.review(() => false);
    await choose();
    assert.equal(h.reviews.length, 1);
    assert.equal(row.more.comment.value, "合成の追記");
    assert.equal(form.grid.rows()[0], row);
    h.type(form, "2026-12-25", issued);
    h.model.actor = 2;
    form.refreshActorRead();
    h.model.actor = 1;
    form.refreshActorRead();
    await form.onsubmit({preventDefault() {}});
    assert.ok(h.run("rxProblems")(form).some(issue => issue.text.includes("閲覧範囲")));
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

module.exports = [checkPreviousChoice, checkPreviousDates, checkChangedSource, checkOmittedSourceRequiresChoice,
  checkUnreadableTargets, checkFillChoice, checkSwitchRetainsPreviousInstructionDetails, checkInterruptedCopy].map(test =>
  whenPharmacy(collected("1655 " + test.name, test))).concat(
  [checkDatedRegularSave, checkMixedAndExplicitCopies, checkRegularMedicationChanges, checkRegularReadGuards, checkRegularDraftGuards,
    checkRegularReasonAtStart, checkRegularReselection, checkRegularBridgeEnd, checkRegularUnresolvedReview,
    checkRegularSpelling, checkMergedRegularSource, checkRegularOldName, checkRegularHoldsBySource,
    checkRegularCorrection, checkRegularMergedDepartments, checkRegularListDepartments, checkLatePreviousDuringRegularCopy,
    checkTemporaryRegularContinuation].map(test =>
    whenPharmacy(collected("1748 " + test.name, test))));
