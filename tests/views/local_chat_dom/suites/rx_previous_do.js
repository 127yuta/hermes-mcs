"use strict";
// 前回Do chooses a current source. A copy from history binds only the selected version.
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, sandbox, settle} = require("../runtime");
const {RX_TEST_PRN, rxChecked, rxElectronicLine, rxFillLine, rxPreviousRecord, rxSplitFill,
  rxWorkspaceHarness} = require("../rx_support");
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
    const suggestion = form.querySelector(".rx-start-manual");
    assert.match(content(suggestion), /開始日を指定.*前回内服.*12\/17/s);
    suggestion.click();
    assert.equal(document.activeElement.name, "start_all");
    assert.equal(document.activeElement.value, "");
    h.type(form, "2026-12-18");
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
    assert.equal(h.posts.some(([, sent]) => "next_regular_outlook" in sent), false, "無変更Doで次回の試算を要求しない");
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
    await h.applyBatch(button(form, "日数を反映"));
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
    assert.doesNotMatch(content(form), /分指定の最短間隔を保存できません/);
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
      // The only source was selected implicitly. Even an empty draft must wait for the new list.
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(form.querySelector(".rx-start-manual"), null);
      const checks = h.reads.length;
      h.answers[route] = {...page, items: [previous]};
      document.hidden = false;
      await form.entryVisibility(false);
      assert.equal(h.reads.slice(checks).filter(([name, q]) => name === route && q?.part !== "previous-regular").length, unreadable ? 0 : 1);
      const suggestion = form.querySelector(".rx-start-manual");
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
    const suggested = () => form.querySelector(".rx-start-manual");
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
      assert.equal(document.activeElement.name, "start_all");
      assert.equal(document.activeElement.value, "");
      h.type(form, "2026-12-18");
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
        assert.ok(!form.querySelector(".rx-start-manual"));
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
        assert.ok(form.entryResume.ready() && !form.querySelector(".rx-start-manual").hidden);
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
    const suggestion = form.querySelector(".rx-start-manual");
    assert.equal(Boolean(suggestion.disabled), !allowed);
    assert.equal(Boolean(suggestion.hidden), !allowed);
    assert.equal(h.created().length, 0);
    if (allowed) h.type(form, "2026-12-24", issued);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, Number(allowed));
    if (allowed) assert.equal(h.created()[0][1].values.copied_from, 8);
  });
}

async function checkWorkspaceDisposal() {
  const outer = rxWorkspaceHarness(), forms = [];
  const make = h => {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    forms.push(form);
    return form;
  };
  try {
    const first = make(outer), later = make(outer);
    document.body.append(first);
    await settle();
    const inner = rxWorkspaceHarness();
    let a, b;
    try {
      a = make(inner);
      b = make(inner);
      // Mount an outer editor during the inner check. Mount order does not imply ownership.
      document.body.append(a, later, b);
      await settle();
    } finally {inner.restore();}
    assert.ok(document.body.contains(first) && document.body.contains(later));
    assert.ok(!document.body.contains(a) && !document.body.contains(b));
  } finally {
    outer.restore();
    for (const form of forms) form.remove();
  }
}

async function checkReplacementRecovery(change, timing) {
  await withPendingReplacement(async ({h, form, issued, note, pending, page}) => {
    const staff = h.model.staff, install = h.run("installStaff");
    const suggestion = form.querySelector(".rx-start-manual");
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
      assert.equal(h.reads.slice(reads).filter(([path, q]) => path === name && q?.part !== "previous-regular").length, 1, name);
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
    const day = form.querySelector('[name="issued_on"]'), suggestion = form.querySelector(".rx-start-manual");
    h.type(form, "2026-12-23", day);
    const submit = () => form.onsubmit({preventDefault() {}});
    const details = [];
    let release, decide, deliver;
    const delay = data => new Promise(resolve => {release = () => resolve(data);});
    h.answers[route] = params => {
      if (params?.part === "previous-regular") return {items: [], unresolved: []};
      const {id} = params;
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
    const issued = form.querySelector('[name="issued_on"]'), suggestion = form.querySelector(".rx-start-manual");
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
    h.answers[route] = params => params?.part === "previous-regular" ? {items: [], unresolved: []} : new Promise(resolve => {verify = resolve;});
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
      assert.ok(!form.querySelector(".rx-start-manual"));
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
      assert.ok(!form.querySelector(".rx-start-manual"));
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
      assert.equal(form.querySelector(".rx-start-manual"), null);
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
      if (!mixed) {
        item.skipped = temp.lines.map((line, index) => ({line, position: index + 1, reason: "temporary_prescription",
          prescription_id: temp.prescription_id, version: temp.version, issued_on: temp.issued_on}));
        item.skipped_count = item.skipped.length;
      }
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
    assert.match(content(area), /間にある別処方 1行.*12\/15.*処方ID 8・第3版.*臨時.*1行目 合成薬D/s);
    const skipped = {prescription_id: 8, version: 3, issued_on: "2026-12-15", reason: "kind_unknown"};
    const notices = h.run("rxRegularExceptions")({rows: [], issues: [skipped], skipped_count: 3, skipped: [
      {...skipped, position: 1, line: {drug_name: "合成薬A"}},
      {...skipped, position: 2, line: {drug_name: "合成薬B"}},
      {...skipped, prescription_id: 9, reason: "temporary_prescription", position: 1, line: {drug_name: "合成薬A"}},
    ]}).join(" ");
    assert.match(notices, /間にある別処方 3行.*処方ID 8・第3版.*区分未入力.*1行目 合成薬A.*2行目 合成薬B.*処方ID 9・第3版.*臨時.*1行目 合成薬A/s);
    assert.equal(notices.match(/処方ID 8/g).length, 1, "the same reason is not repeated as a second issue");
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
    assert.match(JSON.stringify(h.reviews[0].fields), /間にある別処方 1行.*処方ID 8・第3版.*1行目 合成薬D/s);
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

// 定期薬だけの写しで行番号が繰り上がっても、持続注射・麻薬PCAは参考を示し、不明か新しい確定入力で送る。
async function checkRegularInfusions(entered) {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    const {form, area, date, choose, submit, regular} = regularScenario(h, item => {
      if (!item.rows) return;
      item.positions = [2, 3];
      item.review_count = 0;
      item.rows[2] = {...item.rows[2], status: "eligible", checks: [{status: "eligible", timing: "morning", reasons: []}]};
    });
    const order = (kind, number, value) => ({kind, status: "confirmed", targets: [{scope: "line", number}],
      origin: {kind: "manual"}, value: {route: "continuous_sc", applied_at: "2026-12-01T09:00", ...value}});
    for (const [index, key] of [[1, "A"], [2, "B"]]) regular.lines[index] = rxElectronicLine("合成薬" + key, {
      rp_no: index + 1, form: "5", drug_code: String(690000001 + index), amount: "8", unit: "管", route: "continuous_sc",
      administration: "合成指示", entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1}, started_on: "2026-12-01"});
    const rate = {amount: "0.5", numerator_unit: "mL", time_unit: "hour"};
    regular.instructions = [order("continuous_infusion", 2, {rate}), order("narcotic_pca", 3,
      {narcotic_status: "narcotic", basal_rate: rate, confirmation: {status: "unconfirmed"}})];
    await date();
    await choose();
    assert.ok(area.isConnected);
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const set = (name, value) => {
      field(name).value = value;
      field(name).onchange?.();
    };
    assert.match(content(form), /前回の指示（参考）.*持続注射.*前回の指示（参考）.*PCA/s);
    for (const number of [1, 2]) {
      grid.instructionTarget(number).click();
      const prior = content(editor.querySelector(".rx-prior-infusion"));
      assert.match(prior, number === 1 ? /合成薬A/ : /合成薬B/);
      assert.doesNotMatch(prior, /合成薬C/);
      assert.equal(field("status").value, "", "the pharmacist chooses the status again");
      set("status", entered && number === 1 ? "confirmed" : "unknown");
      if (entered && number === 1) {
        assert.equal(field("rate_amount").value, "");
        assert.equal(field("cont_applied_at").value, "");
        set("cont_route", "continuous_sc");
        set("rate_amount", "2");
        set("rate_numerator_unit", "mL");
        set("rate_time_unit", "hour");
        set("cont_applied_at", "2026-12-26T09:00");
      }
      button(editor, "指示を反映").click();
      assert.ok(editor.hidden, content(editor).slice(-200));
    }
    await submit();
    const [[, body]] = h.created();
    assert.deepEqual(body.values.regular_copy.positions, [2, 3]);
    const unknown = (kind, number) => ({kind, status: "unknown", targets: [{scope: "line", number}],
      origin: {kind: "prescription", id: 7, version: 3}});
    const [first, second] = JSON.parse(JSON.stringify(body.values.instructions));
    assert.deepEqual(second, unknown("narcotic_pca", 2));
    if (!entered) return assert.deepEqual(first, unknown("continuous_infusion", 1));
    assert.deepEqual(first.origin, {kind: "corrected"});
    assert.deepEqual(first.targets, [{scope: "line", number: 1}]);
    assert.equal(first.status, "confirmed");
    assert.equal(first.value.rate.amount, "2");
    assert.match(first.value.applied_at, /^2026-12-26T09:00/);
  } finally {sandbox.crypto = crypto; h.restore();}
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
    h.flush();
    await settle();
    assert.equal(form.grid.rps()[0].inputs.started_on.value, "2026-12-27");
    assert.ok(button(form, "開始日を反映").disabled);
    finish();
    await settle();
    await h.applyBatch(button(form, "開始日を反映"));
    assert.equal(form.grid.rps()[0].inputs.started_on.value, "2026-12-29");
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

async function checkInterruptedRegularReplacement() {
  for (const latestKind of ["regular", "temporary"]) {
    const h = rxWorkspaceHarness(), originalHidden = document.hidden;
    let form;
    try {
      const {regular, read} = datedHistory(h, latestKind === "regular");
      // Make regular have no medication_changes so needsChoice does not mask a fallback to whole-row copy.
      regular.medication_changes = [];
      let releaseDetail;
      h.answers[route] = q => {
        if (q.part === "previous-regular") return read(q);
        if (q.id && !releaseDetail) return new Promise(resolve => {releaseDetail = () => resolve(read(q));});
        return read(q);
      };
      form = h.run("rxForm")(1, null, () => {});
      document.body.append(form);
      await settle();
      const issued = form.querySelector('[name="issued_on"]');
      h.type(form, "2026-12-25", issued);
      form.grid.load([rxElectronicLine("手入力の合成錠")], [], [], [1]);
      await settle();
      const copying = form.querySelector(".rx-regular-copy").onclick();
      await settle();
      assert.equal(h.reviews.length, 1);
      assert.equal(h.reviews[0].accept, "置き換える");
      document.hidden = true;
      form.entryVisibility(true);
      releaseDetail();
      await copying;
      // Still hidden: manual draft must remain untouched until return verification.
      assert.equal(form.grid.collect().lines[0].drug_name, "手入力の合成錠");
      document.hidden = false;
      await form.entryVisibility(false);
      await settle();
      // Only eligible drug A from regular copy is applied; excluded C & review B must NOT leak, and issued_on stays 2026-12-25.
      const lines = form.grid.collect().lines;
      assert.equal(lines.length, 1, latestKind);
      assert.equal(lines[0].drug_name, "合成薬A", latestKind);
      assert.equal(issued.value, "2026-12-25", latestKind);
      assert.match(content(form), /前回の定期/);
      assert.doesNotMatch(content(form), /全行・第3版/);
      assert.equal(h.posts.length, 0);
    } finally {
      form?.remove();
      document.hidden = originalHidden;
      h.restore();
    }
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

async function checkRegularSharedHold() {
  const h = rxWorkspaceHarness();
  try {
    let held;
    const {form, area, date} = regularScenario(h, (item, query) => {
      if (!query.issued_on) return;
      held = item;
      item.issues = [{reason: "fill_review", prescription_id: 7, version: 3, issued_on: item.issued_on}];
      item.positions = [];
      item.excluded_count = 0;
      item.review_count = item.drug_count;
      item.rows.forEach((row, i) => {
        row.stored_position = [4, 4, 9][i];
        row.status = "review";
        row.checks = [{status: "review", timing: "morning", reasons: ["fill_review"]}];
      });
    });
    document.body.append(form);
    await date();
    const reason = "別紙・分割調剤・リフィルなどの確認が必要です";
    assert.equal(content(area).split(reason).length, 2);
    assert.match(content(area), /写せる薬なし.*保留3薬.*保留　元の3行目 合成薬B/s);
    assert.doesNotMatch(content(area), /（）/);
    assert.equal(area.querySelector(".rx-regular-copy"), null);
    const review = h.run("rxRegularExceptions")(held).join(" ");
    assert.equal(review.split(reason).length, 2);
    assert.doesNotMatch(review, /保留　元の/);
    const checks = area.querySelectorAll("summary").filter(node => node.textContent.startsWith("この薬の継続を確認"));
    assert.equal(checks.length, 1, "neither duplicate stored position may be used");
    assert.match(checks[0].textContent, /合成薬B/);
    const path = "hc/pharmacy/discharge";
    assert.ok(!h.reads.some(([kind]) => kind === path));
    h.answers[path] = {patient_id: 1, prescription_id: 7, version: 3, position: 9, drug_name: "合成薬B",
      through: null, revision: "r1", items: []};
    const panel = checks[0].parentNode;
    panel.open = true;
    await panel.ontoggle();
    assert.deepEqual(h.reads.filter(([kind]) => kind === path),
      [[path, {patient: 1, part: "care-transitions", prescription: 7, version: 3, position: 9}]]);
    assert.match(content(panel), /第3版 ・ 9行目　合成薬B/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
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

async function checkTransferAndExplicitCopies() {
  for (const mixed of [false, true]) {
    const h = rxWorkspaceHarness();
    try {
      const {regular} = datedHistory(h, true);
      if (!mixed) regular.medication_changes.length = 0;
      regular.medication_changes.push({position: 2, relation: "care_transfer", starts_on: "2027-01-20",
        confirmation: "confirmed", evidence: "pharmacist", timings: []});
      const entry = h.run("rxForm")(1, null, () => {}, {doFrom: sourceOf(regular), fromList: true});
      await settle();
      const warning = entry.querySelectorAll(".rx-regular-option").find(node => content(node).includes("全行を写す"));
      assert.equal(entry.grid.collect().lines.length, 0);
      const pattern = /転院.*次回要確認.*元の2行目.*合成薬A.*発効日 2027-01-20/s;
      assert.match(content(warning), pattern);
      assert.doesNotMatch(content(warning), /合成薬[BC]|中止/);
      assert.equal(content(warning).includes("臨時薬"), mixed);
      await warning.querySelector("button").onclick();
      await settle();
      assert.equal(entry.grid.collect().lines.length, 3);
      assert.equal(entry.grid.medication.collect().medication_changes, undefined);
      assert.equal(entry.querySelector('[name="prescription_kind"]').value, mixed ? "" : "regular");
      assert.match(content(entry.querySelector(".rx-lines")), pattern);
      const source = h.run("rxDraftFrom")(regular, async () => {});
      assert.match(content(source), pattern);
      await button(source, "下書きを作る").onclick();
      await settle();
      const history = source.querySelector(".rx-form");
      assert.match(content(history.querySelector(".rx-lines")), pattern);
      assert.equal(history.grid.medication.collect().medication_changes, undefined);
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
    const guide = form.querySelector(".rx-entry-return"), suggestion = form.querySelector(".rx-start-manual");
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
  checkCopyApprovalAfterUnlock, checkCopyWhileParked, checkInterruptedReplacement, checkMinuteCopy, checkMinuteCopyRecovery].map(test =>
  whenPharmacy(collected("1655 " + test.name, test))).concat(
  [checkDatedRegularSave, checkMixedAndExplicitCopies, checkTransferAndExplicitCopies, checkRegularMedicationChanges,
    checkRegularReadGuards, checkRegularDraftGuards,
    checkRegularReasonAtStart, checkRegularReselection, checkRegularBridgeEnd, checkRegularUnresolvedReview,
    checkRegularSpelling, checkMergedRegularSource, checkRegularOldName, checkRegularHoldsBySource, checkRegularSharedHold,
    checkRegularCorrection, checkRegularMergedDepartments, checkRegularListDepartments, checkLatePreviousDuringRegularCopy,
    checkInterruptedRegularReplacement, checkTemporaryRegularContinuation].map(test =>
    whenPharmacy(collected("1748 " + test.name, test))),
  pendingCopies, retainedCopies, unverifiedCopies, newerChoices, pendingTargets,
  [false, true].map(entered => whenPharmacy(collected("1728 regular infusions " + (entered ? "entered" : "unknown"),
    () => checkRegularInfusions(entered)))),
  whenPharmacy(collected("1720 職員情報の更新前に終了したテストの処方だけを外す", checkWorkspaceDisposal)),
  replacementStaff, recovery, staffSources, whenPharmacy(collected("1720 recovery draft", checkStaffDraft)), interruptedPatients, interruptedLists,
  ["retry", "failed", "replace"].map(step =>
    whenPharmacy(collected("1720 before detail " + step, () => checkPreviousBeforeDetail(step)))));
for (const phase of ["sources", "start", "review", "read"]) {
  module.exports.push(whenPharmacy(collected("1733 前回Doの入力権限を失っても編集中の処方を保つ " + phase,
    () => checkMinuteCopyRecovery(phase))));
}

async function checkOnetimeDo(restore, edit, joined = false) {
  const h = rxWorkspaceHarness({pharmacist: joined}), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000001867"};
    const normal = rxPreviousRecord(), [first, second] = normal.lines;
    const source = rxPreviousRecord({entry_method: "copy", effective_source_id: 20, copied_from: 5,
      instructions: [], mixes: [], rp_numbers: [1, 1], prep_groups: [{...normal.prep_groups[0], positions: [1]}],
      lines: [first, {...second, one_pack: null, pack_exclusion: "preference"}],
      onetime: {prescription_id: 7, version: 3, binding: "a".repeat(64), digest: "b".repeat(64), targets: [],
        normal: {prescription_id: 5, version: 1, digest: "c".repeat(64), positions: [1, 2]},
        exclusions: [{position: 2, timings: ["morning"], reason: "preference", source: "line", instruction: null}]}});
    h.answers[route] = params => ({previous: [sourceOf(source)], items: params.id ? [source] : [], more: false});
    const proposal = {action: "restore", prep_groups: normal.prep_groups, one_pack: [true, true]};
    const link = {read_source_id: 81, expected_version: 4};
    const pairs = [1, 2].map(n => ({source_position: n, prescription_position: n}));
    const book = {read_source_id: 81, version: 4, state: "pending", read_source_kind: "techo", dispensed_on: "2026-12-22",
      lines: source.lines.map(({drug_name}, i) => ({position: i + 1, drug_name}))};
    let carry, accepted, change;
    h.writes["pharmacy/prescription.preview"] = sent => {
      const chosen = sent.dispensing_link?.pairs;
      const result = rxChecked(sent, {onetime_carry: carry, ...(joined && {
        digest: chosen ? "c".repeat(64) : null,
        dispensing_link: {source: book, proposals: chosen ? [] : pairs, pairs: chosen || [], unmatched: [], comparisons: []},
        three_layer: {layers: {dispensed: {present: true}}},
      })});
      if (accepted) change?.(result.data);
      return result;
    };
    const form = h.run("rxForm")(1, null, () => {}, joined ? {dispensingLink: link} : {});
    await settle();
    await form.querySelector(".rx-do").onclick();
    await settle();
    const {legend} = form.grid;
    const date = form.querySelector('[name="issued_on"]');
    const submit = async () => {await button(form, "同じ内容").onclick(); await settle();};
    h.type(form, "2026-12-20", date);
    await submit();
    assert.equal(h.reviews.length, 0);
    assert.doesNotMatch(content(legend), /通常の包装案を反映/);
    carry = {...proposal, clear_exclusion_positions: [2]};
    await submit();
    assert.equal(h.reviews.length, 0);
    assert.equal(h.created().length, 0);
    const old = button(legend, "通常の包装案を反映");
    h.type(form, "2026-12-21", date);
    old.click();
    assert.equal(form.grid.collect().lines[1].pack_exclusion, "preference");
    h.flush();
    await settle();
    button(legend, "通常の包装案を反映").click();
    assert.equal(form.grid.collect().lines[1].one_pack, true);
    if (edit) h.run("rxApplyPrep")(form.grid, {type: "exclude", row: form.grid.rows()[0], reason: "light"});
    carry = edit ? {...proposal, clear_exclusion_positions: []} : {action: "unset"};
    await submit();
    assert.equal(h.reviews.length, 0);
    assert.equal(h.created().length, 0);
    if (restore) carry = {...proposal, clear_exclusion_positions: []};
    else {
      button(legend, "通常の包装案を取り消す").click();
      // Even a matching offer from the server must not reapply the cancelled proposal.
      carry = {...proposal, clear_exclusion_positions: []};
    }
    h.review(async options => {
      const root = document.createElement("div"), send = document.createElement("button");
      try {
        if (joined) {
          root.append(...options.decision.evidence, options.decision.field, send);
          document.body.append(root);
          options.decision.bind(send);
          await settle();
          if (send.disabled) return null;
        }
        const choice = options.collect();
        if (choice) accepted = h.posts.length;
        return choice;
      } finally {root.remove();}
    });
    if (restore) {
      // A fresh digest cannot replace the agreed proposal, even in a tab with unchanged recovery metadata.
      const refused = async update => {
        accepted = null;
        change = update;
        await submit();
        assert.ok(accepted);
        assert.deepEqual(h.posts.slice(accepted).map(([path]) => path), ["api/hc/pharmacy/prescription.preview"]);
        assert.equal(h.created().length, 0);
        assert.equal(form.grid.collect().lines[1].one_pack, true);
      };
      for (const next of [{action: "unset"}, undefined, proposal, {...carry, clear_exclusion_positions: [2]},
        {...carry, prep_groups: []}, {...carry, one_pack: [true, null]}]) {
        await refused(data => {data.onetime_carry = next;});
        assert.match(content(form), /通常の包装を照合できません/);
      }
      await refused(data => {data.digest = "f".repeat(64);});
      await refused(data => {data.period_review.digest = "7".repeat(64);});
      for (const [target, key, changed] of [[h.model, "patient", 2], [h.model.meta, "write_level", "read"],
        [source, "version", 4], [h.model.meta, "module_recovery", {pharmacy: ["onetime"]}]]) {
        const original = target[key];
        await refused(() => {target[key] = changed;});
        target[key] = original;
      }
      accepted = change = null;
      if (joined) h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
    }
    await submit();
    assert.equal(h.created().length, 1);
    const [[, sent]] = h.created();
    assert.equal(h.posts.slice(accepted).filter(([path]) => path.endsWith(".preview")).length, restore ? 1 : 0);
    if (joined) {
      const [, checked] = h.posts[accepted];
      assert.deepEqual(checked.dispensing_link, {...link, pairs});
      assert.equal(checked.confirm_periods, sent.confirm_periods);
      assert.equal(checked.expected_digest, undefined);
      assert.equal(checked.expected_period_digest, undefined);
      assert.equal(sent.expected_digest, "c".repeat(64));
    }
    assert.deepEqual(sent.onetime, {source_binding: source.onetime.binding});
    assert.equal(sent.expected_previous_key, "source:20");
    assert.equal(sent.values.lines[1].pack_exclusion, "");
    assert.equal(sent.values.lines[1].one_pack, restore ? true : null);
    assert.deepEqual(sent.values.prep_groups, restore ? normal.prep_groups : edit ? [] : source.prep_groups);
    assert.equal(sent.values.lines[0].pack_exclusion, edit ? "light" : "");
    assert.equal(source.lines[1].pack_exclusion, "preference");
    if (joined) {
      assert.ok(sent.request_key);
      const before = h.posts.length;
      await form.querySelector(".rx-resend").onclick();
      assert.deepEqual(h.posts.slice(before), [["api/hc/pharmacy/prescription.create", sent]]);
    }
  } finally {sandbox.crypto = crypto; h.restore();}
}
for (const [label, restore, edit] of [["反映", true, false], ["取消", false, false], ["別の薬の編集後に取消", false, true]]) {
  module.exports.push(whenPharmacy(collected("1867 前回Doの通常案を" + label, () => checkOnetimeDo(restore, edit))));
}
module.exports.push(whenPharmacy(collected("1867 調剤資料と同時に登録する直前の通常案", () => checkOnetimeDo(true, false, true))));

async function checkPriorPacking() {
  for (const limited of [true, false]) {
    const h = rxWorkspaceHarness();
    try {
      const source = rxPreviousRecord({effective_source_id: 20, prep_groups: [], instructions: [{
        kind: "packing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 2}],
        timings: ["morning"], value: {method: "separate", group_label: "合成別包"},
        ...(limited && {starts_on: "2026-11-20", ends_on: "2026-11-27"}),
      }]});
      const previous = [sourceOf(source)];
      h.answers[route] = () => ({previous, items: [source], more: false});
      const form = h.run("rxForm")(1, null, () => {}, {doFrom: previous[0]});
      await settle();
      const grid = form.grid;
      grid.instructionTarget(1).click();
      const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
      const note = content(editor.querySelector(".rx-prior-infusion"));
      assert.match(note, /前回の指示（参考）.*第3版.*見本錠B 10mg.*合成別包.*朝.*原本/s);
      if (limited) assert.match(note, /適用開始 2026-11-20.*適用終了 2026-11-27/s);
      assert.equal(editor.querySelector('[name="ix_status"]').value, "");
      assert.ok(grid.instructions[0]._needsReconfirm);
      assert.doesNotMatch(JSON.stringify(grid.collectInstructions()), /priorPacking|2026-11-27/);
      button(editor, "やめる").click();
      assert.ok(h.run("rxProblems")(form).some(issue => issue.text.includes("前回Doから引き継いだ指示")));
      assert.equal(h.created().length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}
module.exports.push(whenPharmacy(collected("1876 前回の包装対象と期間を原本と再確認", checkPriorPacking)));
