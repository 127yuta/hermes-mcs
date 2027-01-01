"use strict";
// Prescription entry (pharmacy): 前回Do, history, usage lookup and presets, instructions and imports.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, find, button, settle} = require("../runtime");
const {RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN, rxOfficial, rxElectronicLine, rxFillLine, rxWorkspaceHarness,
  rxRps, rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

function checkElectronicHistory() {
  const run = code => vm.runInContext(code, sandbox);
  const table = run("rxTable"), label = run("rxLineLabel");
  const line = {drug_name: "合成薬甲", drug_code: "690000001", code_system: "mhlw_medicine", rp_no: 1,
    days: 7, usage: "１日３回朝昼夕食後　服用", per_day: 3, line_kind: "regular", daily_quantity: 1, quantity_unit: "錠",
    direction: {form: "1", code: "1013044400000000", supplements: [{kind: "6", text: "合成部位"}]},
    dosage: {amount: "1", unit: "錠", potency: "2", single: "1/3", conversion: "10", standard_unit: "mg"},
    comment: "合成コメント"};
  const next = {...line, drug_name: "合成薬乙", drug_code: "690000002",
    dosage: {amount: "5", unit: "10g包", portions: ["1", "3", "1"], potency: "1"}};
  const prep = {unverified_products: [2]};
  const rows = table([line, next], prep).querySelectorAll("tr").slice(-2);
  assert.match(content(rows[0]), /合成薬甲.*1日量 1錠.*力価.*1回量 1\/3錠.*換算 1錠＝10mg.*部位 合成部位/s);
  assert.doesNotMatch(content(rows[0]), /未照合|内訳|690000001|レセ電/);
  assert.equal(content(rows[0]).match(/1日量/g).length, 1);
  assert.match(content(rows[1]), /合成薬乙.*薬品未照合.*1日量 5 10g包.*不均等 1 10g包・3 10g包・1 10g包/s);
  assert.doesNotMatch(content(rows[1]), /690000002|レセ電/);
  assert.doesNotMatch(content(table([{...line, code_system: "mhlw_material", drug_code: "790000001"}])), /790000001/);
  assert.match(content(table([{...line, code_system: "yj", drug_code: "1234567A0001"}])), /YJ 1234567A0001/);
  assert.equal(run("rxLineCount")({...line, direction: {form: "3"}}), "7日間");
  assert.equal(run("rxLineCount")({...line, line_kind: "topical", direction: null}), "7日分");
  assert.equal(rows[1].querySelectorAll(".rx-rp-repeat").length, 4);
  assert.equal(table([line, {...next, days: 10}]).querySelectorAll(".rx-rp-repeat").length, 0);
  for (const text of [label(line, 0, prep), content(table([line, next], prep, "full"))]) {
    assert.match(text, /1回量 1\/3錠.*部位 合成部位/s);
    assert.doesNotMatch(text, /69000000|合成コメント|未照合/);
  }
  const other = (form, dosage) => ({drug_name: "合成薬丙", direction: {form}, dosage});
  const prn = {...other("2", {amount: "0.25", unit: "g"}), times: 3, total_quantity: 0.75, total_unit: "g"};
  assert.match(label(prn, 0), /1回量 0\.25g.*総量 0\.75g.*頓服.*3回分/);
  assert.match(label(other("4", {amount: "3", unit: "mL"}), 0), /全量 3mL.*内服滴剤/);
  assert.match(label(other("6", {amount: "2", unit: "本"}), 0), /全量 2本.*医療材料/);
  assert.doesNotMatch(content(table([other("1", {}), other("2", null)])), /undefined|NaN|null/);
}

async function checkUnreadableDirection() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({effective_source_id: 31, period_confirmed_at: null});
    source.lines[1] = {...source.lines[1], direction: null, unreadable_direction: true};
    h.answers["hc/pharmacy/prescriptions"] = () => ({items: [source], previous: [source], more: false});
    const entry = h.run("rxEntry")(source, () => {});
    entry.open = true;
    entry.ontoggle();
    assert.match(content(entry), /用法を読み取れません/);
    assert.match(content(entry), /直す/);
    assert.doesNotMatch(content(entry), /写す|この処方から作る|服用期間を確定/);
    const edit = h.run("rxForm")(1, source, () => {});
    assert.match(content(edit), /2行目の用法/);
    assert.equal(rxRps(edit)[0].inputs.usage.value, "", "do not reuse an unreadable shared instruction");
    assert.ok(rxRps(edit)[1].inputs.usage.value);
    const draft = h.run("rxForm")(1, null, () => {});
    await settle();
    await draft.querySelector(".rx-do").onclick();
    await settle();
    assert.match(content(draft), /用法を読み取れないため写していません/);
    assert.equal(draft.grid.rows()[0].inputs.drug_name.value, "");
  } finally {h.restore();}
}

async function checkUnreadableTimings() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const open = source => {
    const entry = h.run("rxEntry")(source, () => {});
    entry.open = true;
    entry.ontoggle();
    return entry;
  };
  try {
    for (const timings of [null, ["morning", "BAD"], ["morning", "morning"], [["morning"]]]) {
      const source = rxPreviousRecord({period_confirmed_at: null});
      // The second drug shares the first drug's Rp. A valid first row must not supply its schedule.
      source.lines[1].timings = timings;
      if (timings === null) {
        source.lines[1].unreadable_direction = true;
        source.unreadable_targets = ["lines.2.timings"];
      }
      const entry = open(source);
      assert.match(content(entry), /服用時点を読み取れません。原本を確認してください/);
      assert.doesNotMatch(content(entry), /対象の薬を特定|服用期間を確定|BAD|false/);
      const row = entry.querySelector(".rx-table").querySelector("tbody").children[1];
      assert.match(content(row.children[1]), /見本錠B/);
      assert.equal(content(row.children[3]), "服用時点を読み取れません");
      assert.equal(entry.querySelector(".rx-dose-table"), null);
      for (const label of ["直す", "この処方から作る", "写す", "この処方で調剤"]) assert.equal(button(entry, label), null);
      assert.ok(button(entry, "取り消す"));
      if (source.unreadable_targets) {
        const blocked = h.run("rxForm")(1, source, () => {});
        assert.match(content(blocked), /原本を確認/);
        assert.ok(!blocked.grid);
      }
      // A legacy response without the server's warning must still suppress the broken RP's usage.
      const legacy = {...source, unreadable_targets: undefined};
      const [first, second] = rxRps(h.run("rxForm")(1, legacy, () => {}));
      assert.equal(first.inputs.usage.value, "");
      assert.deepEqual([...first.values().timings], []);
      assert.ok(second.inputs.usage.value);
    }
    const valid = open(rxPreviousRecord({lines: [rxElectronicLine("合成頓服", {form: "2", times: 4, timings: []})],
      rp_numbers: [1], prep_groups: [], mixes: []}));
    assert.ok(button(valid, "この処方から作る") && button(valid, "直す") && valid.querySelector(".rx-dose-table"));
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkUnreadableTargets() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const instructions = [{kind: "processing", status: "confirmed", targets: [{scope: "line", number: 1}],
    value: {method: "crush"}}];
  const source = rxPreviousRecord({instructions, period_confirmed_at: null, period_confirmed_by: null,
    unreadable_targets: ["instructions.1.targets"], instruction_changes: {items: [{summary: "合成の旧対象"}]}});
  const valid = rxPreviousRecord({prescription_id: 8, institution: "合成病院", instructions});
  const voided = {...source, prescription_id: 9, void_kind: "entry_error", voided_at: 123};
  const warning = /指示の対象の薬を特定できません。原本を確認してください/;
  const header = {patient_id: source.patient_id, prescription_id: source.prescription_id, version: source.version};
  h.answers["hc/pharmacy/prescriptions"] = {items: [source, valid, voided], previous: [header], more: false};
  const history = h.run("rxHistory")(1, () => true);
  document.body.append(history);
  const open = entry => {entry.open = true; entry.ontoggle(); return entry;};
  try {
    await history.registerReady;
    const [broken, normal, cancelled] = history.querySelectorAll(".rx-record").map(open);
    for (const view of [broken, cancelled, h.run("rxSummary")(source), h.run("rxSheetEntry")(source, true)]) {
      assert.match(content(view), warning);
      assert.match(content(view), /見本錠A/);
      assert.doesNotMatch(content(view), /粉砕|合成の旧対象|instructions\.1|服用期間を確定|この処方で調剤|取消しを戻す/);
      for (const label of ["直す", "写す", "この処方から作る", "訪問候補"]) assert.equal(button(view, label), null);
    }
    assert.equal(history.rxStart.hasPrevious(), false);
    history.openPrevious(header);
    assert.ok(!history.querySelector(".rx-workspace"));
    history.rxStart.sources([source, valid]);
    history.querySelector(".rx-open-do").click();
    const menu = history.querySelector(".rx-do-menu");
    assert.ok(menu && !menu.hidden && !history.querySelector(".rx-workspace"));
    assert.match(content(menu), /合成病院/);
    assert.doesNotMatch(content(menu), /合成クリニック/);
    history.rxStart.sources([]);
    assert.match(content(cancelled), /取消し済み/);
    assert.equal(button(cancelled, "取り消す"), null);
    assert.match(content(normal), /1行目 見本錠A.*粉砕/);
    assert.ok(button(normal, "写す") && button(normal, "直す") && button(normal, "この処方で調剤"));
    assert.equal(h.posts.length, 0);
    h.writes["pharmacy/prescription.void"] = () => ({ok: true, data: {record: {...voided,
      prescription_id: source.prescription_id, version: source.version + 1, voided_by: 1, void_note: "", superseded_by: null}}});
    await button(broken, "取り消す").onclick();
    const form = broken.querySelector(".rx-reason");
    form.querySelector("select").value = "entry_error";
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 1);
    const [[path, body]] = h.posts;
    assert.equal(path, "api/hc/pharmacy/prescription.void");
    assert.equal(body.id, source.prescription_id);
    assert.equal(body.expected_version, source.version);
    assert.equal(body.expected_patient_version, h.patient.version);
    const latest = {...source, lines: [{...source.lines[0], unreadable_direction: true}]};
    const reopened = open(h.run("rxEntry")(latest, () => {}, "edit"));
    assert.match(content(reopened), /一部の用法を読み取れません/);
    assert.match(content(reopened), warning);
    assert.doesNotMatch(content(reopened), /「直す」|取消しを戻す/);
    assert.equal(reopened.querySelector(".rx-workspace"), null);
    h.model.readOnly = true;
    assert.equal(button(open(h.run("rxEntry")(source, () => {})), "取り消す"), null);
    h.model.readOnly = false;
    h.model.meta.transitions = {"pharmacy.prescription": {effective: []}};
    assert.equal(button(open(h.run("rxEntry")(source, () => {})), "取り消す"), null);
  } finally {history.remove(); h.restore();}
}

async function checkOmittedPreviousSource() {
  const h = rxWorkspaceHarness();
  const makeForm = sandbox.rxForm;
  const source = rxPreviousRecord({prescription_id: 6, institution: "合成別院"});
  const header = {patient_id: 1, prescription_id: 6, institution: source.institution, department: source.department,
    issued_on: source.issued_on, version: source.version};
  const route = "hc/pharmacy/prescriptions";
  try {
    for (const omitted of ["latest", "other", null]) {
      let opening;
      sandbox.rxForm = (patient, record, saved, options) => {
        opening = options;
        return makeForm(patient, record, saved, options);
      };
      const page = {items: [source], previous: [header], more: false};
      if (omitted) {
        page.previous_omitted = omitted;
        const missing = rxPreviousRecord({unreadable_targets: ["instructions.1.targets"],
          issued_on: omitted === "latest" ? "2026-11-20" : "2026-11-18"});
        page.items = omitted === "latest" ? [missing, source] : [source, missing];
      }
      h.answers[route] = ({id}) => id ? {...page, items: [source]} : page;
      const history = h.run("rxHistory")(1, () => true);
      document.body.append(history);
      try {
        await history.registerReady;
        const launch = history.querySelector(".rx-open-do");
        const reads = h.reads.length;
        launch.click();
        if (omitted) {
          assert.ok(!opening && !history.querySelector(".rx-workspace"), "a surviving hospital needs an explicit choice");
          assert.equal(h.reads.length, reads);
          assert.equal(launch.getAttribute("aria-haspopup"), "menu");
          const menu = history.querySelector(".rx-do-menu");
          assert.match(content(menu), /合成別院/);
          menu.querySelector(".rx-menu-item").click();
        }
        await settle();
        assert.equal(opening.doFrom.prescription_id, source.prescription_id);
        assert.equal(opening.onlyPrevious, omitted ? undefined : true);
        assert.equal(history.querySelector('[name="institution"]').value, source.institution);
      } finally {history.remove();}
    }
    assert.deepEqual(h.posts, []);
  } finally {sandbox.rxForm = makeForm; h.restore();}
}

async function checkPrescriptionLatestDo() {
  const h = rxWorkspaceHarness();
  try {
    const original = rxPreviousRecord({effective_source_id: 31});
    let latest = original;
    let unavailable = false;
    const pick = () => form.querySelector(".rx-do").onclick();
    h.answers["hc/pharmacy/prescriptions"] = params => {
      if (unavailable) throw new Error("synthetic refresh failure");
      assert.equal(params.previous, "1");
      const selected = params.id === original.prescription_id ? original : latest;
      return {items: [selected], previous: [latest], more: false};
    };
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const note = form.querySelector('[name="note"]');
    h.type(form, "入力したメモ", note);
    latest = rxPreviousRecord({prescription_id: 8, issued_on: "2026-12-01", effective_source_id: 31});
    latest.direction_masters = {[RX_TEST_AM.code]: RX_TEST_AM};
    latest.lines[0].per_day = null;
    latest.lines[0].drug_name = "合成新薬";
    latest.lines[0].drug_code = "690000008";
    await pick(); await settle();
    assert.match(content(form), /前回の処方が変わったため写していません/);
    assert.equal(note.value, "入力したメモ");
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "");
    assert.match(content(form.querySelector(".rx-do")), /12\/1/);
    latest = {...latest, effective_source_id: 35};
    await pick(); await settle();
    assert.equal(note.value, "入力したメモ", "a merge can change the source without changing the prescription");
    await pick(); await settle();
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成新薬");
    const copied = rxRps(form)[0];
    assert.equal(copied.inputs.per_day.readOnly, true);
    assert.equal(copied.values().per_day, 1);
    assert.equal(copied.directions.selected().forms.includes("2"), false);
    assert.ok(!("direction_master" in form.grid.collect().lines[0]));
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    h.type(form, "競合時のメモ", note);
    h.writes["pharmacy/prescription.create"] = () => {
      latest = rxPreviousRecord({prescription_id: 9, issued_on: "2026-12-15", effective_source_id: 35});
      latest.lines[0].drug_name = "合成薬C";
      latest.lines[0].drug_code = "690000009";
      unavailable = true;
      return {ok: false, status: 409, data: {error: "version_conflict"}};
    };
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.created()[0][1].expected_previous_key, "source:35");
    assert.equal(h.created()[0][1].values.copied_from, 8);
    assert.equal(h.created()[0][1].values.lines[0].drug_code, "690000008");
    assert.equal(note.value, "競合時のメモ");
    assert.match(content(form), /登録していません/);
    assert.match(content(form.querySelector(".rx-do")), /もう一度読み込む/);
    unavailable = false;
    await pick(); await settle();
    assert.match(content(form.querySelector(".rx-do")), /12\/15/);
    assert.equal(note.value, "競合時のメモ", "retry only refreshes the choices");
    await pick(); await settle();
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成薬C");
    assert.equal(form.grid.rows()[0].inputs.drug_code.value, "690000009");
    assert.equal(h.created().length, 1, "a refresh never resubmits");
  } finally {h.restore();}
}

// Design 3.6: 前回Do copies every rp, group, mix and comment; only the issue date is left; entered rows are replaced
// only after asking; two sources make a menu; after the save the other source is offered.
async function checkPrescriptionDoPrevious() {
  const h = rxWorkspaceHarness();
  const realNow = h.run("Date.now");
  try {
    h.run("Date.now = () => Date.UTC(2026, 11, 19, 1, 42, 30)");
    const previous = rxPreviousRecord();
    const other = {...rxPreviousRecord(), prescription_id: 6, version: 1, issued_on: "2026-11-02", institution: "合成整形外科", department: "",
      lines: [{...rxPreviousRecord().lines[0], drug_name: "見本錠S 5mg", drug_code: "690000005", comment: ""}], rp_numbers: [1], prep_groups: [], mixes: []};
    const refs = record => ({patient_id: 1, prescription_id: record.prescription_id, version: record.version, issued_on: record.issued_on,
      institution: record.institution, department: record.department, prescription_kind: record.prescription_kind});
    let sources = [refs(previous)];
    h.answers["hc/pharmacy/prescriptions"] = params => params.id ? {items: [[previous, other].find(rx => rx.prescription_id === Number(params.id))], more: false, previous: sources} :
      {items: [previous, other], more: false, previous: sources};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const doButton = form.querySelector(".rx-do");
    assert.ok(doButton, "the reception band offers 前回Do");
    assert.match(content(doButton), /前回Do[\s\S]*11\/19[\s\S]*合成クリニック[\s\S]*内科[\s\S]*2剤/, "the button names where it copies from");
    let count = 0;
    doButton.focus();
    await doButton.onclick(); count++;
    await settle();
    assert.equal(rxRps(form).length, 2, "every rp is copied");
    assert.equal(JSON.stringify(form.querySelectorAll('[name="drug_name"]').map(input => input.value).filter(Boolean)),
      JSON.stringify(["見本錠A 5mg", "見本錠B 10mg", "見本軟膏L 0.1%", "見本クリームM"]));
    assert.equal(form.querySelector('[name="issued_on"]').value, "", "the issue date is this prescription's own");
    assert.equal(form.querySelector('[name="institution"]').value, "合成クリニック");
    assert.equal(form.querySelector('[name="prescriber"]').value, "合成 四郎");
    assert.match(content(form), /前回 (2026\/)?11\/19\(.\) から作成/);
    assert.match(content(form), /写した/, "a copied comment says it was copied");
    assert.equal(previous.lines[0].ended_on, "2026-12-17");
    assert.equal(form.querySelector(".rx-start-suggestion"), null);
    assert.equal(form.querySelector('[name="start_all"]').value, "");
    assert.ok(rxRps(form).every(rp => !rp.inputs.started_on.value && !rp.inputs.ended_on.value));
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]')); count++;
    form.querySelector('[name="issued_on"]').focus();
    h.press(form, "Enter", {ctrlKey: true}); count++;
    await settle();
    count++;  // the acceptance
    assert.equal(count, 4, "前回Do to a registration by a clerk is four operations (design 3.5)");
    const [[, body]] = h.created();
    assert.equal(body.values.copied_from, 7);
    assert.equal(body.expected_source_version, 3);
    assert.equal(body.expected_patient_version, 2);
    assert.equal(body.values.issued_on, "2026-12-19");
    const medication = ({rp_no, drug_name, code_system, drug_code, usage, days, times, direction, dosage}) =>
      ({rp_no, drug_name, code_system, drug_code, usage, days, times, direction, dosage});
    assert.deepEqual(body.values.lines.map(medication), previous.lines.map(medication),
      "Do preserves each product, official directions, site, amount, unit and potency");
    assert.equal(JSON.stringify(body.values.prep_groups), JSON.stringify(previous.prep_groups), "the groups are copied");
    assert.equal(JSON.stringify(body.values.mixes), JSON.stringify(previous.mixes), "the mixes are copied");
    assert.equal(JSON.stringify(body.values.lines.map(line => line.mix_no)), JSON.stringify([null, null, 1, 1]));
    assert.equal(body.values.lines[0].comment, "血圧が低いときは連絡");
    for (const line of body.values.lines) {
      for (const key of ["dose", "daily_quantity", "quantity_unit", "total_quantity", "total_unit"]) {
        assert.ok(!Object.hasOwn(line, key), "calculated display values never become inputs: " + key);
      }
    }
    // The issue date is later than the day after the regular course. Neither RP inherits it.
    assert.deepEqual(body.values.lines.map(line => [line.started_on, line.ended_on]),
      [[null, null], [null, null], [null, null], [null, null]]);
    assert.equal(body.values.received_at, "2026-12-19T10:42", "the reception is now, never the previous one's");

    // Entered rows are replaced only after asking.
    const typed = h.run("rxForm")(1, null, () => {});
    await settle();
    typed.querySelector('[name="drug_name"]').value = "見本錠Z 10mg";
    h.review(() => false);
    await typed.querySelector(".rx-do").onclick();
    await settle();
    assert.match(h.reviews.at(-1).title, /入力中の1行を置き換えますか/);
    assert.equal(typed.querySelector('[name="drug_name"]').value, "見本錠Z 10mg", "a declined replacement keeps the entered rows");
    h.review(options => options.collect ? options.collect() : true);

    // Two sources: the button opens a menu chosen by number; after the save the other one is offered.
    sources = [refs(previous), refs(other)];
    const two = h.run("rxForm")(1, null, () => {});
    await settle();
    const twoDo = two.querySelector(".rx-do");
    twoDo.focus();
    await twoDo.onclick();
    const menu = two.querySelector(".rx-do-menu");
    assert.ok(menu && !menu.hidden && menu.getAttribute("role") === "menu", "two sources make a menu");
    assert.match(content(menu), /合成クリニック[\s\S]*合成整形外科/);
    h.press(two, "1");
    await settle();
    assert.equal(two.querySelector('[name="institution"]').value, "合成クリニック");
    two.querySelector('[name="issued_on"]').value = "2026-12-19";
    await two.onsubmit({preventDefault() {}});
    await settle();
    const next = find(two, node => node.tagName === "button" && /^続けて 合成整形外科 .*をDo$/.test(node.textContent));
    assert.ok(next, "after the save the other source is offered");
    assert.ok(next && !next.disabled, "another source is available only after saving");
    const holder = new Element("div");
    holder.append(two);
    h.type(two, "合成の再編集", two.querySelector('[name="note"]'));
    h.review(() => false);
    await next.onclick(); await settle();
    assert.match(h.reviews.at(-1).title, /未保存の入力/);
    assert.ok(holder.querySelector(".rx-form") === two);
    assert.equal(two.querySelector('[name="note"]').value, "合成の再編集");
    // A continuation must still be allowed before it discards the edited record.
    const reviews = h.reviews.length;
    h.review(() => {h.model.meta.write_level = "read_only"; return true;});
    await next.onclick(); await settle();
    assert.equal(h.reviews.length, reviews + 1);
    assert.ok(holder.querySelector(".rx-form") === two);
    assert.equal(two.querySelector('[name="note"]').value, "合成の再編集");
    assert.ok(h.run("hasEditors")(two));
    assert.equal(next.disabled, true);
    assert.equal(two.querySelector(".rx-next").querySelector(".state-note").dataset.tone, "warn");
    await next.onclick();
    assert.equal(h.reviews.length, reviews + 1);
    h.model.meta.write_level = "clinical_confirm";
    h.review(() => true);
    let finishUpdate;
    h.writes["pharmacy/prescription.update"] = body => new Promise(resolve => {
      finishUpdate = () => resolve({ok: true, data: {record: {...body.values, patient_id: 1, prescription_id: body.id,
        version: body.expected_version + 1, entry_method: "copy"}}});
    });
    const pendingUpdate = two.onsubmit({preventDefault() {}});
    await settle();
    assert.ok(next.disabled, "the current update has not returned");
    await next.onclick();
    assert.ok(holder.querySelector(".rx-form") === two);
    finishUpdate();
    await pendingUpdate; await settle();
    const go = two.querySelector(".rx-do-next");
    assert.ok(go && !go.disabled);
    // The latest prescription from the first source now has a different ID.
    sources = [{...refs(previous), prescription_id: 51}, refs(other)];
    await go.onclick(); await settle();
    const last = holder.querySelector(".rx-form");
    assert.equal(last.querySelector('[name="institution"]').value, other.institution);
    last.querySelector('[name="issued_on"]').value = "2026-12-19";
    const beforeLast = h.created().length;
    await last.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.created().length, beforeLast + 1);
    assert.equal(last.querySelector(".rx-do-next"), null, "a new ID from the same unlinked source is not offered again");

    // A drug with no name yet can already carry an entered dose.
    sources = [refs(previous)];
    const partial = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(partial, "7", partial.grid.rows()[0].inputs.amount);
    h.review(() => false);
    await partial.querySelector(".rx-do").onclick();
    assert.match(h.reviews.at(-1).title, /入力中の内容/);
    assert.equal(partial.grid.rows()[0].inputs.amount.value, "7");
    h.review(() => true);

    // A replaced draft has not consumed its source. A merged source keeps its identity after a spelling change.
    sources = [{...refs(previous), effective_source_id: 71}, {...refs(other), effective_source_id: 72}];
    const switched = h.run("rxForm")(1, null, () => {});
    holder.replaceChildren(switched);
    await settle();
    await switched.querySelector(".rx-do").onclick();
    h.press(switched, "1"); await settle();
    await switched.querySelector(".rx-do").onclick(); await settle();
    switched.querySelector('[name="issued_on"]').value = "2026-12-19";
    await switched.onsubmit({preventDefault() {}}); await settle();
    const goBack = switched.querySelector(".rx-do-next");
    assert.match(goBack.textContent, /合成クリニック/);
    sources[1] = {...sources[1], institution: "統合後の合成名", prescription_id: 70};
    const originalRead = h.answers["hc/pharmacy/prescriptions"];
    const usedReads = [];
    sources[1].effective_source_id = 73;
    h.answers["hc/pharmacy/prescriptions"] = params => {
      usedReads.push(params);
      return {...originalRead(params), previous: sources.slice(0, 1)};
    };
    await goBack.onclick(); await settle();
    h.answers["hc/pharmacy/prescriptions"] = originalRead;
    assert.ok(usedReads.some(params => !params.id) && usedReads.some(params => params.id));
    for (const params of usedReads) assert.ok(params.used.split(",").includes(String(other.prescription_id)));
    const back = holder.querySelector(".rx-form");
    assert.equal(back.querySelector('[name="institution"]').value, previous.institution);
    back.querySelector('[name="issued_on"]').value = "2026-12-19";
    const beforeBack = h.created().length;
    await back.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.created().length, beforeBack + 1);
    assert.equal(back.querySelector(".rx-do-next"), null, "the merged source is not offered again");

    // The saved institution can differ from the source chosen for the draft.
    sources = [refs(previous), refs(other)];
    const redirected = h.run("rxForm")(1, null, () => {});
    await settle();
    await redirected.querySelector(".rx-do").onclick();
    h.press(redirected, "1"); await settle();
    h.type(redirected, other.institution, redirected.querySelector('[name="institution"]'));
    h.type(redirected, other.department, redirected.querySelector('[name="department"]'));
    redirected.querySelector('[name="issued_on"]').value = "2026-12-19";
    const beforeRedirected = h.created().length;
    await redirected.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.created().length, beforeRedirected + 1);
    assert.equal(redirected.querySelector(".rx-do-next"), null, "neither the chosen nor the saved source is re-offered");
  } finally {sandbox.__realNow = realNow; h.run("Date.now = __realNow; delete globalThis.__realNow"); h.restore();}
}

// Design 2.9: a pharmacist registering a new prescription with every start entered confirms it in the same approval.
async function checkPrescriptionConfirmOnRegister() {
  for (const [pharmacist, signedIn] of [[true, true], [false, true], [true, false]]) {
    const h = rxWorkspaceHarness({pharmacist});
    h.model.resident = signedIn;
    try {
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      form.querySelector('[name="issued_on"]').value = "2026-12-19";
      await rxFillLine(h, form, rxElectronicLine("見本錠A 5mg", {days: 28}));
      const start = form.querySelector('[name="start_all"]');
      assert.ok(start, "the reception band sets the start of every rp left empty");
      h.type(form, "2026-12-18", start);
      await settle();
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, 1, "one review");
      const [review] = h.reviews;
      const [line] = h.created()[0][1].values.lines;
      assert.equal(line.direction.code, RX_TEST_AM.code);
      assert.equal(line.dosage.amount, "1");
      assert.equal(line.days, 28);
      const saved = h.created()[0][1];
      assert.deepEqual(saved.period_origins, [{origin: "manual"}]);
      assert.equal(saved.period_context.auto_used, false);
      assert.ok(saved.period_context.generation > 0);
      assert.equal(saved.expected_period_digest, "9".repeat(64));
      const box = review.controls.map(node => find(node, child => child.name === "confirm_periods")).find(Boolean);
      if (pharmacist && signedIn) {
        assert.equal(review.accept, "登録して服用期間を確定", "a pharmacist registers and confirms in one approval");
        assert.ok(box && box.checked, "「服用期間も確定する」 starts on");
        assert.ok(review.controls.some(node => content(node).includes("12/18")), "the review shows the periods it confirms");
        const [[, body]] = h.created();
        assert.equal(body.confirm_periods, true);
        assert.equal(body.values.lines[0].started_on, "2026-12-18");
      } else {
        assert.equal(review.accept, "処方を登録");
        assert.equal(box, undefined, "neither a clerk nor a launch without a sign-in is offered the confirmation");
        assert.equal(Object.hasOwn(h.created()[0][1], "confirm_periods"), false);
      }
    } finally {h.restore();}
  }
  // An edit keeps the two steps (owner decision 2 of design v4).
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const form = h.run("rxForm")(1, {...rxPreviousRecord(), period_confirmed_at: null}, () => {});
    await settle();
    form.querySelector('[name="prescriber"]').value = "合成 五郎";
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.notEqual(h.reviews[0].accept, "登録して服用期間を確定");
    for (const key of ["confirm_periods", "period_origins", "period_context", "expected_period_digest"]) {
      assert.equal(Object.hasOwn(h.updated()[0][1], key), false);
    }
  } finally {h.restore();}
}

async function checkPrescriptionUsageLookup() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(form, "合成薬", form.grid.pendingRow().inputs.drug_name);
    const rp = form.grid.rps().at(-1), {usage, form: kind} = rp.inputs;
    h.type(form, "1", kind);
    h.type(form, "合成薬変更後", rp.querySelector(".rx-drug").inputs.drug_name);
    assert.equal(form.grid.collect().lines[0].rp_no, 1);
    const list = rp.querySelector(".rx-usage-choices");
    const queries = () => h.reads.filter(([key]) => key === "hc/pharmacy/usage-candidates").map(([, p]) => p);
    usage.focus();
    usage.listeners.compositionstart();
    h.type(form, "ちょう", usage);
    h.press(form, "Enter", {isComposing: true, keyCode: 229});
    h.flush(); await settle();
    assert.equal(queries().length, 0);
    usage.value = "朝食後";
    usage.listeners.compositionend();
    h.press(form, "ArrowDown");
    await settle();
    h.press(form, "ArrowDown");
    h.flush(); await settle();
    assert.equal(queries().length, 1, "immediate lookup supersedes the queued composition result");
    assert.deepEqual(Object.keys(queries()[0]).sort(), ["form", "master", "q"]);
    assert.equal(queries()[0].master, "1");
    assert.equal(queries()[0].form, "1");
    assert.equal(queries()[0].q, "朝食後");
    assert.equal(usage.getAttribute("aria-controls"), list.id);
    assert.equal(usage.getAttribute("aria-activedescendant"), list.firstChild.id);
    assert.equal(list.firstChild.getAttribute("aria-selected"), "true");
    h.press(form, "Enter");
    assert.equal(rp.values().direction.code, RX_TEST_AM.code);
    assert.equal(usage.value, RX_TEST_AM.name);
    assert.equal(rp.inputs.per_day.value, "1");
    assert.equal(rp.inputs.per_day.readOnly, true);
    assert.deepEqual([...rp.values().timings], []);
    assert.ok(document.activeElement === rp.inputs.days);
    assert.equal(usage.getAttribute("aria-activedescendant"), null);
    rp.expand(true);
    assert.ok(rp.querySelector(".rx-drug").amountRow.hidden, "opening an Rp leaves drug details closed");
    assert.match(content(rp.querySelector(".rx-drug").amountRow.querySelector(".rx-more-name")), /合成薬変更後/);
    let finish;
    h.answers["hc/pharmacy/usage-candidates"] = () => new Promise(resolve => {finish = resolve;});
    usage.focus();
    h.press(form, "ArrowDown");
    await settle();
    assert.ok(h.press(form, "Escape").stopped);
    finish(rxOfficial([RX_TEST_MEALS]));
    await settle();
    assert.equal(usage.getAttribute("aria-expanded"), "false");
    assert.equal(list.children.length, 0);
    assert.equal(rp.values().direction.code, RX_TEST_AM.code);
  } finally {h.restore();}
}

// Design 3.7: the usage field offers presets by number, kana or text; a chosen one fills the breakdown except what was
// typed by hand.
async function checkPrescriptionUsagePresets() {
  const h = rxWorkspaceHarness();
  try {
    const shortcut = {number: 4, text: "朝食後", reading: "アサ"};
    h.answers["hc/pharmacy/usage-candidates"] = ({q}) => {
      if (q === shortcut.text) return rxOfficial([RX_TEST_AM]);
      if (q === "あさ") return rxOfficial([RX_TEST_AM, RX_TEST_MEALS]);
      return rxOfficial([], !q || /^0{0,2}4$/.test(q.normalize("NFKC")) ? [shortcut] : []);
    };
    for (const [typed, wait, match] of [["4", true, true], ["4", false, true], ["004", true, true],
      ["００４", false, true], ["000", false, false], ["0007", true, false], ["1004", false, false], ["4.0", true, false]]) {
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      const rp = rxRps(form)[0], {usage, form: kind, per_day: count} = rp.inputs;
      const list = rp.querySelector(".rx-usage-choices");
      h.type(form, "1", kind);
      usage.focus(); h.type(form, typed);
      if (wait) {h.flush(); await settle();}
      h.press(form, "Enter");
      await settle();
      assert.equal(usage.value, match ? shortcut.text : typed);
      assert.equal(rp.values().direction.code, "", "a local number only starts an official search");
      assert.equal(count.value, "");
      assert.ok(document.activeElement === usage);
      if (match) {
        assert.equal(list.getAttribute("role"), "listbox");
        assert.equal(list.firstChild.getAttribute("role"), "option");
        assert.match(content(list.firstChild), /１日１回朝食後/);
        h.press(form, "ArrowDown"); h.press(form, "Enter");
        assert.equal(rp.values().direction.code, RX_TEST_AM.code);
        assert.ok(document.activeElement === rp.inputs.days);
      }
    }
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const rp = rxRps(form)[0], {usage, per_day: count} = rp.inputs;
    h.type(form, "1", rp.inputs.form);
    usage.focus(); h.press(form, "ArrowDown"); await settle();
    assert.equal(h.reads.filter(([key]) => key === "hc/pharmacy/usage-candidates").at(-1)[1].q, "");
    const menu = rp.querySelector(".rx-usage-choices");
    assert.match(content(menu), /朝食後/);
    h.press(form, "Escape");
    assert.equal(menu.children.length, 0);
    h.type(form, "2", count);
    h.type(form, "あさ", usage); h.flush(); await settle();
    assert.match(content(menu), /１日１回朝食後.*１日３回朝昼夕食後/s);
    h.press(form, "ArrowDown"); h.press(form, "ArrowDown"); h.press(form, "Enter");
    assert.equal(usage.value, RX_TEST_MEALS.name);
    assert.equal(count.value, "2", "a conflicting hand-entered count requires review");
    assert.equal(count.readOnly, false);
    assert.match(content(rp.querySelector(".rx-direction-warning")), /回数を確認/);
    assert.ok(document.activeElement === count);
    usage.focus(); h.type(form, "合成の指示 週2回"); h.flush(); await settle();
    assert.equal(rp.values().direction.code, "");
    h.press(form, "ArrowUp"); h.press(form, "Enter");
    assert.equal(rp.values().direction.code, "0X0XXXXXXXXX0000");
    assert.equal(usage.value, "合成の指示 週2回");
  } finally {h.restore();}
}

async function checkPrescriptionCarryInstructions() {
  const h = rxWorkspaceHarness();
  try {
    const ear = {code: "2G71000000000000", name: "１日１回　点耳", site: 2, forms: ["3", "6", "9"], per_day: 1};
    const eye = {...ear, code: "2H71000000000000", name: "１日１回　点眼"};
    const line = rxElectronicLine("合成液", {entry: ear, form: "3", unit: "本", supplements: [{kind: "6", text: "右耳"}]});
    const record = lines => rxPreviousRecord({lines, rp_numbers: lines.map(() => 1), mixes: [], prep_groups: [], effective_source_id: 31});
    const open = async (source, copy = false) => {
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      const form = h.run("rxForm")(1, copy ? null : source, () => {});
      await settle();
      if (copy) {await form.querySelector(".rx-do").onclick(); await settle();}
      h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
      return form;
    };
    const pick = async (form, entry, rp = rxRps(form)[0]) => {
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
      rp.inputs.usage.focus();
      h.type(form, entry.code, rp.inputs.usage);
      h.press(form, "Enter");
      await settle();
      if (!rp.inputs.form.value) {
        assert.equal(rp.values().direction.code, "");
        h.press(form, "ArrowDown"); h.press(form, "Enter");
      }
      assert.equal(rp.values().direction.code, entry.code);
    };
    const blocked = (form, rp) => {
      const button = rp.checkInstructions();
      assert.ok(button && !button.hidden && !rp.detail.hidden);
      assert.ok(h.run("rxProblems")(form).some(issue => issue.input === button));
      return button;
    };
    for (const save of [false, true]) {
      const edit = await open(record([line]));
      let group = rxRps(edit)[0];
      h.type(edit, "左側", group.directions.supplements.fields[0].input);
      await pick(edit, eye);
      blocked(edit, group);
      h.type(edit, "右側", group.directions.supplements.fields[0].input);
      assert.equal(group.checkInstructions(), null);
      if (save) {
        edit.grid.saved(edit.grid.collect());
        group = rxRps(edit)[0];
      }
      await pick(edit, eye);
      assert.equal(group.checkInstructions(), null);
      h.type(edit, "", group.inputs.interval_days);
      await pick(edit, ear);
      blocked(edit, group);
      edit.grid.removeRow(edit.grid.rows()[0]);
      edit.grid.undo();
      blocked(edit, group);
      await pick(edit, eye);
      assert.equal(group.checkInstructions(), null);
    }
    for (const copy of [false, true]) {
      const form = await open(record([line]), copy), rp = rxRps(form)[0];
      assert.equal(rp.checkInstructions(), null);
      await pick(form, eye);
      blocked(form, rp);
      assert.equal(rp.values().direction.supplements[0].text, "右耳");
      assert.ok(rp.directions.supplements.panel.open);
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.reviews.length, 0);
      await pick(form, ear);
      assert.equal(rp.checkInstructions(), null, "returning to the original does not require approval");
      await pick(form, eye);
      h.type(form, "右眼", rp.directions.supplements.fields[0].input);
      assert.equal(rp.checkInstructions(), null);
      assert.equal(form.grid.collect().lines[0].direction.supplements[0].text, "右眼");
    }
    const oral = rxElectronicLine("合成錠", {amount: "3"});
    for (const action of ["move", "split"]) {
      const edit = await open(record([oral])), source = edit.grid.rps()[0];
      const drug = edit.grid.rows()[0];
      const blank = edit.grid.insertRow(source, null, action === "split" ? drug : null);
      if (action === "split") edit.grid.split(drug);
      else edit.grid.moveRow(drug, null);
      assert.notEqual(edit.grid.rpOf(drug), source);
      h.type(edit, "合成別薬", blank.inputs.drug_name);
      blocked(edit, source).onclick();
      assert.equal(source.checkInstructions(), null);
    }
    for (const action of ["undo", "split", "move"]) {
      const first = {...oral, started_on: "2026-12-20", ended_on: null};
      const edit = await open(record([first, {...first, drug_name: "合成錠B", drug_code: "690000002"}]));
      const second = edit.grid.rows()[1];
      if (action === "undo") {edit.grid.removeRow(second); edit.grid.undo();}
      else if (action === "split") edit.grid.split(second);
      else edit.grid.moveRow(second, null);
      await settle();
      assert.equal(edit.grid.rps().length, action === "undo" ? 1 : 2);
      const lines = edit.grid.collect().lines;
      assert.equal(lines.length, 2);
      assert.ok(lines.every(line => line.started_on === first.started_on && line.days === 7 && line.ended_on === null), action);
      h.type(edit, "6", edit.grid.rps()[0].inputs.days);
      await settle();
      assert.equal(edit.grid.rps()[0].inputs.ended_on.value, "2026-12-25", "editing days resumes calculation");
    }
    for (const move of [false, true]) {
      const first = {...oral, started_on: null, ended_on: null};
      const second = {...oral, rp_no: 2, drug_name: "合成錠B", drug_code: "690000002",
        started_on: "2026-12-20", ended_on: "2026-12-26"};
      const edit = await open({...record([first, second]), rp_numbers: [1, 2]});
      const [target, source] = edit.grid.rps();
      const band = edit.querySelector('[name="start_all"]');
      h.type(edit, "2026-12-20", band);
      await target.periodRead;
      assert.ok(target.carry().startFromBand && target.carry().endDerived);
      if (move) edit.grid.moveRow(edit.grid.rows()[1], target);
      else assert.equal(edit.grid.joinPrevious(source), true);
      assert.equal(edit.grid.rps().length, 1);
      h.type(edit, "2026-12-21", band);
      h.type(edit, "9", target.inputs.days);
      await settle();
      assert.equal(target.inputs.started_on.value, "2026-12-20");
      assert.equal(target.inputs.ended_on.value, "2026-12-26");
      assert.match(target.periodWarning.textContent, /終了日は入力済み/);
    }
    for (const calculating of [0, 1]) {
      const first = {...oral, started_on: "2026-12-20", ended_on: null};
      const edit = await open({...record([first, {...first, drug_name: "合成錠B",
        drug_code: "690000002", rp_no: 2}]), rp_numbers: [1, 2]});
      const [a, b] = edit.grid.rps();
      const active = [a, b][calculating];
      h.type(edit, "7", active.inputs.days);
      assert.ok(active.carry().calculating);
      const drug = edit.grid.rows()[1];
      edit.grid.moveRow(drug, a);
      assert.ok(edit.grid.rpOf(drug) === b, "do not mix a saved blank end with a calculation in progress");
      assert.equal(edit.grid.joinPrevious(b), false);
      assert.equal(edit.grid.rps().length, 2);
      await settle();
      assert.equal(active.inputs.ended_on.value, "2026-12-26");
      assert.equal([b, a][calculating].inputs.ended_on.value, "");
    }
    for (const manual of [false, true]) {
      const edit = await open(record([{...oral, started_on: "2026-12-20", ended_on: null}]));
      const group = edit.grid.rps()[0], drug = edit.grid.rows()[0];
      h.type(edit, "7", group.inputs.days);
      assert.ok(group.carry().calculating);
      edit.grid.removeRow(drug);
      await settle();
      assert.equal(group.inputs.ended_on.value, "2026-12-26");
      if (manual) h.type(edit, "2026-12-28", group.inputs.ended_on);
      edit.grid.undo();
      await settle();
      assert.equal(edit.grid.rps().length, manual ? 2 : 1);
      assert.equal(edit.grid.rpOf(drug) === group, !manual);
      assert.equal(group.inputs.ended_on.value, manual ? "2026-12-28" : "2026-12-26");
    }
    const dosage = await open(record([oral])), row = dosage.grid.rows()[0], kind = rxRps(dosage)[0].inputs.form;
    h.type(dosage, "", kind);
    assert.ok(!row.amountCheck, "a blank form cannot approve a new amount basis");
    h.type(dosage, "2", kind);
    assert.ok(row.amountCheck && h.run("rxProblems")(dosage).some(issue => issue.input === row.amountCheck));
    h.type(dosage, "1", kind);
    assert.ok(!row.amountCheck);
    h.type(dosage, "2", kind);
    row.amountCheck.onclick();
    assert.ok(!row.amountCheck);
    h.type(dosage, "", kind);
    h.type(dosage, "1", kind);
    h.type(dosage, "5", row.inputs.amount);
    h.type(dosage, "2", kind);
    assert.ok(row.amountCheck, "a new amount is not covered by returning to a previous basis");
    const same = {...oral, interval_days: 2, timings: ["morning"]};
    const form = await open(record([same])), grid = form.grid, rp = rxRps(form)[0];
    grid.removeRow(grid.rows()[0]);
    grid.undo();
    assert.equal(rp.checkInstructions(), null);
    grid.removeRow(grid.rows()[0]);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial();
    await rxFillLine(h, form, rxElectronicLine("合成別薬", {drug_code: "690000002"}));
    blocked(form, rp).onclick();
    assert.equal(rp.checkInstructions(), null);
    assert.equal(grid.collect().lines[0].interval_days, 2);
    assert.equal(grid.collect().lines[0].timings[0], "morning");
    const evening = {...RX_TEST_AM, code: "1011040000000000", name: "１日１回夕食後　服用"};
    {
      const edit = await open(record([line])), group = rxRps(edit)[0];
      await pick(edit, eye);
      const site = group.directions.supplements.fields[0].input;
      h.type(edit, "右", site);
      assert.ok(!group.checkInstructions());
      h.type(edit, "右耳", site);
      blocked(edit, group);
    }
    {
      const fresh = h.run("rxForm")(1, null, () => {}), group = rxRps(fresh)[0];
      h.type(fresh, "合成液", fresh.grid.rows()[0].inputs.drug_name);
      await pick(fresh, ear);
      h.type(fresh, "右耳", group.directions.supplements.fields[0].input);
      await pick(fresh, eye);
      h.type(fresh, "3", group.inputs.form);
      blocked(fresh, group);
    }
    {
      const edit = await open(record([same])), group = rxRps(edit)[0];
      h.type(edit, "", edit.grid.rows()[0].inputs.drug_name);
      edit.grid.removeRow(edit.grid.rows()[0]);
      h.type(edit, "合成別薬", edit.grid.rows()[0].inputs.drug_name);
      blocked(edit, group);
    }
    {
      const edit = await open(record([oral])), group = rxRps(edit)[0];
      await pick(edit, RX_TEST_AM);
      edit.grid.removeRow(edit.grid.rows()[0]);
      h.type(edit, "合成別薬", edit.grid.rows()[0].inputs.drug_name);
      await pick(edit, evening);
      h.type(edit, "3", group.inputs.days);
      assert.ok(!group.checkInstructions());
    }
    {
      const fresh = h.run("rxForm")(1, null, () => {}), group = rxRps(fresh)[0];
      const first = fresh.grid.rows()[0];
      h.type(fresh, "1", group.inputs.form);
      h.type(fresh, "", group.inputs.form);
      h.type(fresh, "3", first.inputs.amount);
      h.type(fresh, "1", group.inputs.form);
      assert.ok(!first.amountCheck);
    }
    await pick(form, evening);
    blocked(form, rp);
    h.type(form, "", rp.inputs.interval_days);
    blocked(form, rp);
    rp.timingBoxes.find(box => box.name === "timing-morning").checked = false;
    assert.equal(rp.checkInstructions(), null);
    const split = await open(record([line, {...line, drug_name: "合成液B", drug_code: "690000002"}]));
    await pick(split, eye);
    split.grid.split(split.grid.rows()[1]);
    const [a, b] = rxRps(split);
    blocked(split, a).onclick();
    assert.equal(split.grid.joinPrevious(b), false);
    blocked(split, b).onclick();
    assert.ok(split.grid.joinPrevious(b));
  } finally {h.restore();}
}

// Design 3.8/3.9: the kind is decided from the master forms, else from the usage; the select appears only when neither
// decides; a hand choice is marked and kept. The table says 内服, the select 内服（定時）.
async function checkPrescriptionKindDecision() {
  const h = rxWorkspaceHarness();
  try {
    assert.equal(h.run("RX_LINE_KINDS.regular"), "内服");
    assert.equal(h.run("typeof rxDecideKind"), "undefined", "there is no billing-form inference");
    const expected = {"1": "regular", "2": "prn", "3": "topical", "4": "other", "5": "injection", "6": "other", "9": "other"};
    const sample = h.run("rxForm")(1, null, () => {});
    const group = rxRps(sample)[0], basis = sample.grid.rows()[0].inputs.amount;
    assert.equal(group.inputs.form.value, "");
    for (const [key, kind] of Object.entries(expected)) {
      h.type(sample, key, group.inputs.form);
      assert.equal(group.kind, kind);
      assert.equal(group.values().direction.form, key);
      assert.equal(group.values().kind_source, "manual");
      const label = key === "1" ? "1日量" : key === "2" ? "1回量" : "全量";
      assert.ok(basis.getAttribute("aria-label").endsWith(label), key);
    }
    // The medicine master has a billing form. It never sets the prescribed form.

    h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [{name: "合成注射薬", code: "610000001",
      code_system: "mhlw_medicine", unit: "管", form_code: "4", adopted: true, recent: false, generic: null}]};
    const fresh = h.run("rxForm")(1, null, () => {});
    await settle();
    const first = rxRps(fresh)[0], drug = first.querySelector(".rx-drug");
    fresh.querySelector('[name="issued_on"]').value = "2026-12-19";
    drug.inputs.drug_name.focus();
    h.type(fresh, "合成注射");
    h.flush();
    await settle();
    h.press(fresh, "ArrowDown");
    h.press(fresh, "Enter");
    assert.equal(first.kind, "");
    assert.equal(drug.inputs.unit.value, "管");
    assert.equal(drug.dataset.form, "4");
    h.type(fresh, "1", drug.inputs.amount);
    h.type(fresh, "合成手入力錠", drug.inputs.drug_name);
    assert.equal(first.kind, "");
    assert.equal(drug.inputs.drug_code.value, "");
    assert.equal(drug.inputs.code_system.value, "");
    assert.equal(drug.dataset.form, "");
    assert.ok(!first.inputs.form.hidden);
    await fresh.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 0);
    assert.equal(first.inputs.form.getAttribute("aria-invalid"), "true");
    await rxFillLine(h, fresh, rxElectronicLine("合成手入力錠"));
    assert.ok(drug.amountCheck);
    drug.amountCheck.onclick();
    await fresh.onsubmit({preventDefault() {}});
    await settle();
    const written = h.created()[0][1].values.lines[0];
    assert.equal(written.kind_source, "manual");
    assert.equal(written.line_kind, "regular");
    assert.ok(!Object.hasOwn(written, "total_quantity"));
    assert.equal(written.drug_code, "690000001");
    const form = h.run("rxForm")(1, {...rxPreviousRecord(), period_confirmed_at: null}, () => {});
    await settle();
    const rp = rxRps(form)[0], kind = rp.inputs.form;
    assert.equal(kind.value, "1");
    assert.ok(!kind.hidden);
    assert.equal(kind.options.find(option => option.value === "1").textContent, "内服");
    assert.doesNotMatch(content(form), /毎日使う薬/);
    h.type(form, "4", kind);
    const [firstMedicine, secondMedicine] = form.grid.rows();
    assert.ok(firstMedicine.amountCheck && secondMedicine.amountCheck);
    // No master accompanied this record. Choosing the same usage for the new
    // form must still leave the original timing subject to review.
    assert.equal(rp.inputs.usage.value, RX_TEST_AM.name);
    assert.equal(rp.values().direction.code, "");
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === rp.inputs.usage));
    await rp.querySelector(".rx-usage-retry").onclick();
    rp.querySelector(".rx-usage-choice").click();
    assert.equal(rp.values().direction.code, RX_TEST_AM.code);
    for (const row of [firstMedicine, secondMedicine]) h.type(form, "", row.more.single);
    h.type(form, "見本錠C 1mg", firstMedicine.inputs.drug_name);
    h.type(form, "mhlw_medicine", firstMedicine.inputs.code_system);
    h.type(form, "690000009", firstMedicine.inputs.drug_code);
    firstMedicine.amountCheck.onclick();
    secondMedicine.amountCheck.onclick();
    assert.ok(rp.checkInstructions(), "the original morning timing is still attached");
    rp.checkInstructions().onclick();
    h.review(options => {
      const carry = options.controls.map(node => node.querySelector('[name="carry_prep"]')).find(Boolean);
      assert.ok(carry?.required, "a manual kind does not bypass preparation review on a replacement");
      carry.checked = true;
      return options.collect();
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [, body] = h.updated()[0];
    assert.equal(body.values.lines[0].line_kind, "other");
    assert.equal(body.values.lines[0].direction.form, "4");
    assert.equal(body.values.lines[1].direction.form, "4");
    assert.equal(body.values.lines[0].kind_source, "manual");
    assert.equal(body.values.lines[1].kind_source, "manual", "the kind is one per rp");
    assert.match(content(h.run("rxTable")([{drug_name: "見本錠A 5mg", line_kind: "regular", days: 28}])), /内服/, "the read view says 内服");
  } finally {h.restore();}
}

// Design 2.5/2.7: an old prescription opens grouped into rps by the server's rp_numbers, an old as-needed count reads
// as 回分, and saving it as it is sends rp numbers with groups and mixes.
async function checkPrescriptionOldData() {
  const h = rxWorkspaceHarness();
  try {
    const old = {prescription_id: 11, patient_id: 1, version: 2, issued_on: "2026-10-01", institution: "合成医院", department: "", prescriber: "",
      prescription_kind: "", received_at: null, note: "", entry_method: "manual", period_confirmed_at: 1796000000, voided_at: null,
      lines: [{drug_name: "見本錠A 5mg", dose: "1錠", usage: "朝食後", days: 14, line_kind: "regular", timings: ["morning"], rp_no: null, times: null},
        {drug_name: "見本錠B 10mg", dose: "1錠", usage: "朝食後", days: 14, line_kind: "regular", timings: ["morning"], rp_no: null, times: null},
        {drug_name: "見本錠K 200mg", dose: "1錠", usage: "痛いとき", days: null, times: 10, line_kind: "prn", timings: [], rp_no: null}],
      rp_numbers: [1, 1, 2], prep_groups: [], mixes: []};
    const form = h.run("rxForm")(1, old, () => {});
    await settle();
    assert.equal(rxRps(form).length, 2, "neighbouring lines with the same usage and days are one rp");
    assert.equal(rxRps(form)[0].getAttribute("aria-label"), "剤1");
    const prn = rxRps(form)[1];
    assert.equal(prn.querySelector('[name="times"]').value, "10");
    assert.equal(prn.querySelector('[name="times"]').hidden, false);
    assert.match(content(prn), /回分/);
    assert.match(content(h.run("rxTable")(old.lines)), /10回分/, "the read view says 回分 too");
    assert.equal(prn.querySelector('[name="total_quantity"]'), null);
    for (const row of form.grid.rows()) {
      assert.equal(row.inputs.amount.value, "");
      assert.equal(row.inputs.unit.value, "");
      assert.ok(!row.querySelector(".rx-recorded-text").open);
      assert.equal(form.grid.rpOf(row).inputs.usage.value, "");
    }
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.updated().length, 0, "a legacy entry cannot be resaved as-is");
    assert.equal(h.reviews.length, 0);
    const [a, b, c] = form.grid.rows();
    await rxFillLine(h, form, rxElectronicLine(a.inputs.drug_name.value, {days: 14}), a);
    assert.equal(b.inputs.amount.value, "", "a shared usage never copies another medicine's dose");
    await rxFillLine(h, form, rxElectronicLine(b.inputs.drug_name.value, {days: 14, drug_code: "690000002"}), b);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    await rxFillLine(h, form, rxElectronicLine(c.inputs.drug_name.value, {form: "2", times: 10, drug_code: "690000003"}), c);
    const params = h.reads.filter(([kind]) => kind === "hc/pharmacy/usage-candidates").map(([, p]) => p);
    assert.ok(params.length && params.every(p => p.master === "1" && !p.patient_id && !p.exclude_id),
      "the official lookup sends neither the patient nor the old prescription as a source");
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [, body] = h.updated()[0];
    assert.equal(JSON.stringify(body.values.lines.map(line => line.rp_no)), JSON.stringify([1, 1, 2]), "transcription preserves rp numbers");
    assert.equal(body.values.lines[2].times, 10);
    assert.equal(body.values.lines[2].days, null);
    assert.ok(Array.isArray(body.values.prep_groups) && Array.isArray(body.values.mixes));
    // Every line names only fields the server takes.
    const allowed = ["drug_name", "code_system", "drug_code", "dosage", "direction", "usage", "days", "started_on", "ended_on", "line_kind", "timings", "per_day",
      "interval_days", "one_pack", "mixing", "comment", "rp_no", "times", "route", "administration", "mix_no", "pack_exclusion", "pack_exclusion_note", "kind_source"];
    for (const line of body.values.lines) assert.deepEqual(Object.keys(line).filter(key => !allowed.includes(key)), []);
  } finally {h.restore();}
}

// Design 3.2/3.11: an unadopted drug is marked but never stops the registration; an imported draft with rows to check
// holds the primary button until each is fixed or kept.
async function checkPrescriptionMarksAndImport() {
  const h = rxWorkspaceHarness();
  try {
    h.answers["hc/pharmacy/drug-search"] = {status: "active", more: 0, items: [{name: "見本散H 50%", code: "690000009", code_system: "mhlw_medicine",
      unit: "g", form_code: "1", adopted: false, recent: false, generic: null}]};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const name = form.querySelector('[name="drug_name"]');
    name.focus();
    h.type(form, "見本散");
    h.flush();
    await settle();
    h.press(form, "ArrowDown");
    h.press(form, "Enter");
    assert.equal(name.value, "見本散H 50%");
    assert.match(content(rxRps(form)[0].querySelector(".rx-marks")), /未採用/, "an unadopted drug carries its mark");
    form.querySelector('[name="issued_on"]').value = "2026-12-19";
    const row = form.grid.rows()[0];
    assert.equal(row.inputs.unit.value, "g");
    await rxFillLine(h, form, rxElectronicLine(name.value, {unit: "g", drug_code: "690000009"}));
    assert.match(content(row.parts.marks), /未採用/);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 1, "an unadopted drug never stops the registration");
    // An imported draft: the rows to check hold the primary button, and their reasons never leave the screen.
    const draft = {issued_on: "2026-12-19", institution: "合成クリニック", lines: [
      rxElectronicLine("見本錠A 5mg", {days: 28, needs_review: "規格が読めません"}),
      rxElectronicLine("見本錠B 10mg", {days: 28, drug_code: "690000002"})]};
    const imported = h.run("rxForm")(1, draft, () => {}, {origin: {kind: "import", label: "取込"}});
    await settle();
    const primary = imported.querySelector(".rx-next").querySelector(".button-primary");
    assert.ok(primary, "the next step holds the one green button");
    assert.equal(primary.disabled, true, "rows to check hold the registration");
    assert.match(content(imported), /要確認 1行を直すか、このまま使うを選んでください/);
    assert.match(content(rxRps(imported)[0]), /要確認/);
    assert.match(content(imported), /取込/);
    await button(imported, "このまま使う").onclick();
    assert.equal(primary.disabled, false, "keeping the row releases the button");
    const before = h.created().length;
    await imported.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, before + 1, "the imported draft is registered");
    const [, body] = h.created().at(-1);
    assert.equal(body.values.lines.some(line => Object.hasOwn(line, "needs_review")), false, "the reasons stay on the screen");
  } finally {h.restore();}
}

function draftPaper(record) {
  return {preview: {...record, record_version: record.version, watermark: "下書き",
    fields: [["患者", "合成 花子"], ["宛先", "—"], ["本文", "合成の本文" + record.record_id]]}};
}
function fixedReportForm(data, record) {
  const records = [record], target = {patient: record.patient_id, visit: record.visit_id, created: record.visit_created_at};
  const page = sandbox.visitReportForm(record.patient_id, null, {
    fixed: options => sandbox.fixedReportFields({...options, data, reload: () => {}}),
    source: {records, target, visit: sandbox.visitReportSource(records, target)}});
  document.body.append(page);
  return page;
}

async function checkFixedReportLivePaper() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const first = {patient_id: 1, visit_id: 2, visit_created_at: 120, record_id: 7, status: "confirmed",
    version: 3, visit_version: 2, visit_date: "2026-12-10", visit_kind: "pharmacy.home_visit", visit_status: "done"};
  const records = [first, {...first, visit_id: 3, record_id: 9, visit_created_at: 122}];
  const target = {patient: 1, visit: 2, created: 120};
  const data = {reports: [], kinds: {physician: "医師", caremanager: "ケアマネジャー"}, recipient_limit: 100};
  const route = "hc/pharmacy/reports";
  const result = draftPaper;
  let page;
  try {
    h.answers[route] = result(first);
    const visit = sandbox.visitReportSource(records, target);
    page = sandbox.visitReportForm(1, null, {
      fixed: options => sandbox.fixedReportFields({...options, data, reload: () => {}}),
      source: {records, target, visit}});
    document.body.append(page);
    await settle();
    const sheet = page.querySelector(".live-paper-sheet");
    const form = page.querySelector("form");
    const who = form.querySelector('[name="recipient_kind"]'), name = form.querySelector('[name="recipient"]');
    assert.match(content(sheet), /合成の本文7/);
    assert.deepEqual(h.reads.filter(([path]) => path === route), [[route, {preview: "1", patient_id: 1,
      actor: 1, record_id: 7, record_version: 3, visit_version: 2}]]);
    const reads = h.reads.length;
    who.value = "caremanager";
    who.onchange();
    h.type(form, " 合成居宅 ", name);
    assert.match(content(sheet), /ケアマネジャー宛/);
    assert.match(content(sheet), /合成居宅/);
    h.type(form, "", name);
    assert.doesNotMatch(content(sheet), /合成居宅/);
    assert.equal(h.reads.length, reads, "editing does not request a new paper");
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    visit.input.value = "9";
    const pending = visit.input.onchange();
    assert.doesNotMatch(content(sheet), /合成の本文7/, "the previous visit disappears immediately");
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 0, "a pending read does not authorize a write");
    h.answers[route] = result(first);
    visit.input.value = "7";
    await visit.input.onchange();
    finish(result(records[1]));
    await pending;
    assert.match(content(sheet), /合成の本文7/);
    assert.doesNotMatch(content(sheet), /合成の本文9/);
    h.answers[route] = result({...records[1], visit_created_at: 121});
    visit.input.value = "9";
    await visit.input.onchange();
    assert.doesNotMatch(content(sheet), /合成の本文/);
    assert.match(content(sheet), /照合できません/);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 0, "the same visit id can belong to a different appointment after a restore");
    assert.match(content(form), /照合できるまで下書きは作れません/);
    h.answers[route] = result(first);
    visit.input.value = "7";
    await visit.input.onchange();
    // A cancelled scope lookup has already left applyScope's finally block.
    h.run("settledScopeRequest = ++scopeRequest");
    h.type(form, "合成の別の宛先", name);
    assert.match(content(sheet), /合成の別の宛先/, "cancelled scope switches do not retire the same patient's paper");
    assert.equal(h.posts.length, 0);
  } finally {page?.remove(); h.restore();}
}

async function checkReportDraftCount() {
  const h = rxWorkspaceHarness(), before = sandbox.hcPost;
  const pages = [];
  try {
    const record = {patient_id: 1, visit_id: 2, visit_created_at: 120, record_id: 7, status: "confirmed",
      version: 3, visit_version: 2, visit_date: "2026-12-10",
      visit_kind: "pharmacy.home_visit", visit_status: "done", patient_specific: "合成の確認"};
    h.answers["hc/pharmacy/reports"] = draftPaper(record);
    const sent = [];
    sandbox.hcPost = async (op, body) => {
      sent.push([op, body]);
      if (body.expected_report_count !== 1) throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
      return {record: {report_id: 4}};
    };
    const submit = async reports => {
      const data = {reports, kinds: {physician: "医師", caremanager: "ケアマネジャー"}, recipient_limit: 100};
      const page = fixedReportForm(data, record);
      pages.push(page);
      await settle();
      const form = page.querySelector("form");
      h.type(form, "7", form.querySelector('[name="record_id"]'));
      h.type(form, "physician", form.querySelector('[name="recipient_kind"]'));
      h.type(form, "合成医院", form.querySelector('[name="recipient"]'));
      await form.onsubmit({preventDefault() {}});
      return form;
    };
    const unrelated = [{patient_id: 1, record_id: 8, recipient_kind: "physician"},
      {patient_id: 1, record_id: 7, recipient_kind: "caremanager"},
      {patient_id: 2, record_id: 7, recipient_kind: "physician"}];
    const stale = await submit(unrelated);
    assert.equal(sent[0][0], "pharmacy/report.draft");
    assert.equal(sent[0][1].expected_report_count, 0);
    assert.equal(sent[0][1].expected_visit_created_at, 120);
    assert.match(content(h.reviews[0].controls[0]), /合成の本文7/);
    assert.doesNotMatch(content(h.reviews[0].controls[0]), /合成の確認/, "the review excludes notes absent from the actual paper");
    assert.match(content(stale.querySelector(".record-result")), /下書きは追加していません/);
    assert.ok(button(stale, "画面を更新する"));
    await stale.onsubmit({preventDefault() {}});
    assert.equal(sent.length, 1, "the earlier review cannot be sent again after a conflict");
    await submit([...unrelated, {patient_id: 1, record_id: 7, recipient_kind: "physician"}]);
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /作成済み 1件/);
    assert.equal(sent[1][1].expected_report_count, 1, "an explicit addition uses the reviewed count");
  } finally {for (const page of pages) page.remove(); sandbox.hcPost = before; h.restore();}
}

// An ordinary launch starts without an operator. Choosing one must not strand the typed report.
async function checkReportOperatorChosen() {
  const h = rxWorkspaceHarness(), before = sandbox.hcPost, model = h.run("hc"), sent = [];
  try {
    Object.assign(model, {actor: null, resident: false});
    sandbox.hcPost = async (op, body) => {sent.push([op, body]); return {record: {report_id: 4}};};
    const record = {patient_id: 1, visit_id: 2, visit_created_at: 120, record_id: 7, status: "confirmed",
      version: 3, visit_version: 2, visit_date: "2026-12-10",
      visit_kind: "pharmacy.home_visit", visit_status: "done"};
    const data = {reports: [], kinds: {physician: "医師"}, recipient_limit: 100};
    h.answers["hc/pharmacy/reports"] = draftPaper(record);
    const draft = async () => {
      const page = fixedReportForm(data, record);
      await settle();
      const form = page.querySelector("form");
      h.type(form, "7", form.querySelector('[name="record_id"]'));
      h.type(form, "physician", form.querySelector('[name="recipient_kind"]'));
      return {form, page};
    };
    const submit = form => form.onsubmit({preventDefault() {}});
    const {form, page} = await draft();
    await submit(form);
    assert.equal(sent.length, 0);
    model.actor = 1;
    page.refreshActor();
    await settle();
    await submit(form);
    assert.equal(sent.length, 1, content(form));
    page.remove();
    const moved = await draft();
    model.scope = "mine";
    await submit(moved.form);
    assert.equal(sent.length, 1, "a changed viewing range still stops the write");
    assert.match(content(moved.page), /表示する患者や範囲が変わった/);
    moved.page.remove();
  } finally {sandbox.hcPost = before; h.restore();}
}

async function checkSavedReportReader() {
  const h = rxWorkspaceHarness({pharmacist: true}), model = h.run("hc");
  const report = {patient_id: 1, record_id: 7, report_id: 4, version: 2, status: "confirmed",
    recipient_kind: "physician", created_at: 140, visit_id: 2, visit_created_at: 120, visit_date: "2026-12-10"};
  const page = sandbox.pharmacyReports(1, () => true, async () => ({records: []}),
    async () => ({reports: [report], kinds: {physician: "医師"}})).node;
  document.body.append(page);
  const show = sandbox.showPrintPreview;
  try {
    const paper = text => ({document: {...report, source_version: 3, fields: [["患者", text]], digest: "a".repeat(64),
      visit: {visit_id: 2, created_at: 120, version: 2, visit_date: report.visit_date, status: "done"}}});
    let finish, check;
    const route = "hc/pharmacy/report-document";
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    await page.registerReady;
    const entry = page.querySelector(".report-entry");
    entry.open = true;
    entry.ontoggle();
    model.actor = 2;
    finish(paper("合成旧表示"));
    await settle();
    assert.doesNotMatch(content(entry), /合成旧表示|読み込んでいます/);
    assert.match(content(entry), /操作者が変わりました/);
    h.answers[route] = paper("合成再表示");
    await button(entry, "もう一度読み込む").onclick();
    await settle();
    assert.match(content(entry), /合成再表示/);
    sandbox.showPrintPreview = () => ({requirePrintCheck: verify => {check = verify;}});
    await button(entry, "書面を確認").onclick();
    assert.equal(await check(), true);
    h.answers[route] = () => {throw Object.assign(new Error("合成の参照拒否"), {status: 403});};
    assert.equal(await check(), false);
    assert.doesNotMatch(content(page), /合成再表示/);
    assert.match(content(page), /閲覧範囲/);
    assert.deepEqual(h.posts, []);
  } finally {page.remove(); sandbox.showPrintPreview = show; h.restore();}
}

// A visit moved back to planned may still have a confirmed paper awaiting its provision record.
async function checkPlannedVisitKeepsReportProvision() {
  const h = rxWorkspaceHarness({pharmacist: true}), post = sandbox.hcPost;
  const record = {patient_id: 1, visit_id: 2, visit_created_at: 120, record_id: 7, version: 3, visit_version: 4,
    visit_date: "2026-12-10", visit_kind: "pharmacy.home_visit", visit_status: "planned", status: "confirmed"};
  const report = {...record, report_id: 4, recipient_kind: "physician", created_at: 140, version: 2};
  const page = sandbox.pharmacyReports(1, () => true, async () => ({records: [record]}),
    async () => ({reports: [report], kinds: {physician: "医師"}, methods: {hand: "手渡し"}, recipient_limit: 100})).node;
  document.body.append(page);
  try {
    const writes = [];
    sandbox.hcPost = async (op, body) => {
      writes.push([op, body.id, body.values?.provided_method, body.values?.provided_on]);
      return {record: {...report, ...body.values, version: 3}};
    };
    h.answers["hc/pharmacy/report-document"] = {document: {...report, source_version: 3, fields: [["患者", "合成"]],
      visit: {visit_id: 2, created_at: 120, version: 4, visit_date: record.visit_date, status: "planned"}}};
    h.answers["hc/pharmacy/reports"] = () => {throw Object.assign(new Error("合成の作成不可"), {code: "visit_not_done"});};
    await page.registerReady;
    const entry = page.querySelector(".report-entry");
    entry.open = true;
    entry.ontoggle();
    await settle();
    await button(entry, "提供したことを記録").onclick();
    const form = entry.querySelector(".report-form");
    h.type(form, "hand", form.querySelector('[name="provided_method"]'));
    h.type(form, record.visit_date, form.querySelector('[name="provided_on"]')).validity = {valid: true};
    button(page, "＋ 訪問の報告書を作る").click();
    await settle();
    assert.ok(page.querySelector(".report-entry") === entry);
    assert.ok(entry.querySelector(".report-form") === form);
    assert.ok(!form.querySelector(".record-actions").disabled);
    assert.ok(sandbox.hasEditors(form));
    const maker = page.querySelector(".visit-report-form");
    assert.match(content(page.querySelector(".visit-report-maker")), /訪問が「実施」になっていません/);
    h.type(maker, "physician", maker.querySelector('[name="recipient_kind"]'));
    await maker.onsubmit({preventDefault() {}});
    assert.deepEqual(writes, []);
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(writes, [["pharmacy/report.provided", 4, "hand", record.visit_date]]);
  } finally {page.remove(); sandbox.hcPost = post; h.restore();}
}

async function checkFixedReportRetirement() {
  const h = rxWorkspaceHarness({pharmacist: true}), post = sandbox.hcPost, model = h.run("hc");
  const record = {patient_id: 1, visit_id: 2, visit_created_at: 120, record_id: 7, version: 3, visit_version: 2,
    visit_date: "2026-12-10", visit_kind: "pharmacy.home_visit", visit_status: "done", status: "confirmed"};
  const route = "hc/pharmacy/report-document";
  const remaining = [];
  const check = async (step, error, move = "") => {
    const report = {...record, status: step === "confirm" ? "draft" : "confirmed", report_id: 4,
      recipient_kind: "physician", recipient: "合成の履歴", created_at: 140, version: 1};
    const paper = {document: {...report, source_version: 3, fields: [["患者", "合成の旧書面"]],
      watermark: report.status === "draft" ? "下書き" : "", digest: "a".repeat(64),
      visit: {visit_id: 2, created_at: 120, version: 2, visit_date: record.visit_date, status: "done"}}};
    const page = sandbox.pharmacyReports(1, () => true, async () => ({records: [record]}),
      async () => ({reports: [report], kinds: {physician: "医師"}, methods: {hand: "手渡し"}, recipient_limit: 100})).node;
    document.body.append(page);
    try {
      await page.registerReady;
      const entry = page.querySelector(".report-entry");
      h.answers[route] = paper;
      h.answers["hc/pharmacy/reports"] = draftPaper(record);
      let reject, pending;
      const writes = [];
      const wait = () => new Promise((resolve, fail) => {reject = fail;});
      sandbox.hcPost = (op, body) => {writes.push([op, body.expected_visit_created_at]); return wait();};
      if (step === "preview") {
        h.answers["hc/pharmacy/reports"] = wait;
        button(page, "＋ 訪問の報告書を作る").click();
        await settle();
        const form = page.querySelector(".visit-report-form");
        h.type(form, "合成の入力", form.querySelector('[name="recipient"]'));
      } else if (step === "draft") {
        button(page, "＋ 訪問の報告書を作る").click();
        await settle();
        const form = page.querySelector(".visit-report-form");
        h.type(form, "physician", form.querySelector('[name="recipient_kind"]'));
        h.type(form, "合成の入力", form.querySelector('[name="recipient"]'));
        assert.match(content(page), /合成の本文7/);
        pending = form.onsubmit({preventDefault() {}});
      } else {
        if (step === "read") h.answers[route] = wait;
        entry.open = true;
        entry.ontoggle();
        await settle();
        if (step === "print") {
          assert.match(content(page), /合成の旧書面/);
          h.answers[route] = wait;
          pending = button(entry, "書面を確認").onclick();
          entry.open = false;
          entry.ontoggle();
        } else if (step === "provided") {
          await button(entry, "提供したことを記録").onclick();
          const form = entry.querySelector(".report-form");
          h.type(form, "hand", form.querySelector('[name="provided_method"]'));
          h.type(form, "2026-12-10", form.querySelector('[name="provided_on"]')).validity = {valid: true};
          pending = form.onsubmit({preventDefault() {}});
        } else if (step === "confirm") pending = button(entry, "報告を確定する").onclick();
      }
      await settle();
      assert.deepEqual(writes, ["print", "read", "preview"].includes(step) ? [] : [["pharmacy/report." + step, 120]]);
      if (move) h.run(move);
      reject(Object.assign(new Error("合成の拒否"), error));
      await pending;
      await settle();
      if (step === "print") {
        entry.open = true;
        entry.ontoggle();
        await settle();
      }
      if (move === "hc.actor = 2" || move === "hc.patient = 2") {
        assert.ok(page.querySelector(".report-entry"), "another selection must not be retired");
      } else if (["not_qualified", "pharmacist_required", "auth_required", "connection_failed"].includes(error.code)) {
        const form = page.querySelector(".visit-report-form");
        assert.equal(form.querySelector('[name="recipient"]').value, "合成の入力");
        assert.ok(sandbox.hasEditors(form));
      } else {
        const form = page.querySelector(step === "provided" ? ".report-form" : ".visit-report-form");
        if (error.code === "version_conflict" && ["draft", "preview", "provided"].includes(step)) {
          const value = step === "provided" ? "provided_method" : "recipient";
          assert.equal(form.querySelector(`[name="${value}"]`).value, step === "provided" ? "hand" : "合成の入力");
          assert.ok(sandbox.hasEditors(form));
          if (step !== "preview") assert.ok(form.querySelector(".record-actions").disabled);
        } else assert.ok(!form);
        if (page.querySelector(".report-entry") || /合成の履歴|合成の旧書面|合成の本文7/.test(content(page)))
          remaining.push([step, error, move]);
      }
    } finally {
      // Keep the simulated lookup pending through the rejection, then finish it before the next example.
      if (move === "++scopeRequest") h.run("settledScopeRequest = scopeRequest");
      page.remove();
      model.actor = model.patient = 1;
    }
  };
  try {
    for (const step of ["draft", "confirm", "provided", "read", "print", "preview"]) {
      await check(step, step === "print" ? {status: 403} : {code: "project_not_allowed"});
      await check(step, {code: "version_conflict"}, "++scopeRequest");
    }
    for (const code of ["not_qualified", "pharmacist_required", "auth_required", "connection_failed"])
      await check("draft", {code, status: code === "connection_failed" ? 503 : 403});
    for (const move of ["hc.actor = 2", "hc.patient = 2"]) {
      await check("print", {status: 403}, move);
      await check("draft", {code: "project_not_allowed"}, move);
      await check("read", {code: "version_conflict"}, move);
    }
    assert.deepEqual(remaining, []);
    const report = {patient_id: 1, record_id: 7, report_id: 4, status: "confirmed", version: 1};
    for (const created_at of [undefined, null, "120", NaN]) {
      h.answers[route] = {document: {...report, source_version: 3, fields: [["患者", "合成"]],
        visit: {visit_id: 2, version: 2, visit_date: record.visit_date, status: "done", created_at}}};
      await assert.rejects(() => sandbox.readReportDocument(report), /対象の報告/);
    }
  } finally {sandbox.hcPost = post; h.restore();}
}

async function checkSavedReport() {
  const h = rxWorkspaceHarness({pharmacist: true}), post = sandbox.hcPost;
  const record = {patient_id: 1, visit_id: 2, visit_created_at: 120, record_id: 7, version: 3, visit_version: 2,
    visit_date: "2026-12-10", visit_kind: "pharmacy.home_visit", visit_status: "done", status: "confirmed"};
  const draft = {...record, status: "draft", report_id: 4, recipient_kind: "physician", created_at: 140, version: 1};
  h.answers["hc/pharmacy/reports"] = draftPaper(record);
  const other = {...draft, report_id: 5};
  const current = sandbox.careScopeGuard();
  current.workTarget = {patient: 1, visit: 2, created: 120, section: "reports", current};
  let reports = [other], fail = false, writes = 0;
  let duringRead;
  const read = async () => {
    if (fail) throw new Error("合成の読込失敗");
    duringRead?.();
    return {reports, kinds: {physician: "医師"}, methods: {hand: "手渡し"}, recipient_limit: 100};
  };
  const submit = form => form.onsubmit({preventDefault() {}});
  const create = async node => {
    button(node, "＋ 訪問の報告書を作る").click();
    await settle();
    const form = node.querySelector(".visit-report-form");
    assert.ok(form?.classList.contains("report-form"), content(node));
    h.type(form, "physician", form.querySelector('[name="recipient_kind"]'));
    await submit(form);
  };
  const open = async node => {
    const rows = node.querySelectorAll(".report-entry").filter(entry => entry.open);
    assert.equal(rows.length, 1, content(node));
    assert.match(content(rows[0]), /報告 4/);
    const header = rows[0].querySelector("summary");
    assert.ok(document.activeElement === header, "focus the saved report, even after a read failure");
    assert.equal(header.scrollOptions?.block, "start");
    rows[0].ontoggle();
    await settle();
    return rows[0];
  };
  try {
    h.answers["hc/pharmacy/report-document"] = ({id}) => {
      assert.equal(id, 4);
      const row = reports.find(item => item.report_id === id);
      return {document: {...row, source_version: 3, fields: [["患者", "合成"]], watermark: row.status === "draft" ? "下書き" : "",
        visit: {visit_id: 2, created_at: 120, version: 2, visit_date: record.visit_date, status: "done"}}};
    };
    sandbox.hcPost = async (op, body) => {
      writes++;
      const saved = op.endsWith(".draft") ? draft : {...draft, status: "confirmed", version: body.expected_version + 1, ...body.values};
      reports = [other, saved];
      return {record: saved};
    };
    const {node} = sandbox.pharmacyReports(1, current, async () => ({records: [record]}), read);
    document.body.append(node);
    await node.registerReady;
    fail = true;
    await create(node);
    fail = false;
    await button(node, "もう一度読み込む").onclick();
    await settle();
    assert.equal(writes, 1);
    const created = await open(node);
    await button(created, "報告を確定する").onclick();
    const confirmed = await open(node);
    await button(confirmed, "提供したことを記録").onclick();
    const form = confirmed.querySelector(".report-form");
    h.type(form, "hand", form.querySelector('[name="provided_method"]'));
    h.type(form, "2026-12-10", form.querySelector('[name="provided_on"]')).validity = {valid: true};
    await submit(form);
    assert.match(content(await open(node)), /提供を記録済み/);
    assert.equal(writes, 3);
    const sibling = sandbox.el("input");
    document.body.append(sibling);
    duringRead = () => sibling.focus();
    await create(node);
    assert.ok(document.activeElement === sibling, "reading the saved report must not interrupt another field");
    duringRead = null;
    sibling.remove();
    for (const mismatch of [{visit_created_at: 121}, {visit_id: 3}, {patient_id: 2}, {record_id: 9}, {version: 2}]) {
      sandbox.hcPost = async () => {
        reports = [other, {...draft, ...mismatch}];
        return {record: draft};
      };
      await create(node);
      assert.ok(node.querySelectorAll(".report-entry").every(entry => !entry.open));
      assert.match(content(node), /保存した報告を照合できませんでした/);
    }
    // A malformed write receipt cannot identify a report, even when the list contains just one draft.
    sandbox.hcPost = async () => {
      reports = [draft];
      return {record: {...draft, record_id: 8}};
    };
    await create(node);
    assert.match(content(node), /保存した報告を照合できませんでした/);
    assert.ok(!node.querySelector(".report-entry").open);
    // Appointment changes during the read must reach the menu and the schedule return link together.
    const back = {date: record.visit_date, time: "13:00", staff: 3, created: 120, workVisit: true, current};
    current.workTarget = {...current.workTarget, back, prescription: 9, order: 11};
    const moved = {...draft, visit_date: "2026-12-12", start_time: "15:30", staff_id: 4};
    sandbox.hcPost = async () => {
      reports = [moved];
      return {record: draft};
    };
    await create(node);
    assert.equal(current.workTarget.time, "15:30");
    assert.equal(back.date, moved.visit_date);
    assert.equal(back.staff, "all");
    assert.equal(current.workTarget.order, 11);
    sandbox.hcPost = async () => {
      reports = [{...moved, visit_status: "cancelled"}];
      return {record: draft};
    };
    await create(node);
    assert.match(content(node.querySelector(".report-entry").querySelector("summary")), /訪問取消済み/);
    assert.ok(node.querySelector(".report-entry").open, "a cancelled visit still has the saved report");
    assert.equal(current.workTarget.visit, undefined);
    assert.equal(current.workTarget.order, undefined);
    assert.equal(current.workTarget.prescription, 9);
    assert.equal(back.workVisit, false);
    node.remove();
    // A report can be started from a different confirmed record on the same day.
    const second = {...record, record_id: 8, visit_id: 3, visit_created_at: 121, start_time: "14:30"};
    h.answers["hc/pharmacy/reports"] = ({record_id}) => draftPaper(record_id === 8 ? second : record);
    const saved = {...draft, ...second, status: "draft", report_id: 6, version: 1};
    sandbox.hcPost = async () => {
      reports = [other, saved];
      return {record: {report_id: 6, record_id: 8, version: 1, status: "draft"}};
    };
    for (const newChoice of [false, true]) {
      reports = [other];
      current.workTarget = {patient: 1, visit: 2, created: 120, prescription: 9, order: 11, section: "reports", current};
      const [notes, card] = sandbox.pharmacyFollowup(1, current, null,
        route => route.endsWith("visit-records") ? Promise.resolve({records: [record, second]}) : read());
      document.body.append(notes, card);
      await Promise.all([notes.registerReady, card.registerReady]);
      button(card, "＋ 訪問の報告書を作る").click();
      await settle();
      const edit = card.querySelector(".visit-report-form");
      assert.ok(edit?.classList.contains("report-form"), content(card));
      h.type(edit, "8", edit.querySelector('[name="record_id"]'));
      await edit.querySelector('[name="record_id"]').onchange();
      h.type(edit, "physician", edit.querySelector('[name="recipient_kind"]'));
      fail = newChoice;
      await submit(edit);
      if (newChoice) {
        sandbox.pharmacySelectWork(current, {...current.workTarget, prescription: 10, order: null});
        fail = false;
        await button(card, "もう一度読み込む").onclick();
      }
      await settle();
      if (newChoice) {
        assert.equal(current.workTarget.prescription, 10);
        assert.equal(current.workTarget.visit, 2);
        assert.ok(card.querySelectorAll(".report-entry").every(entry => !entry.open));
      } else {
        assert.equal(current.workTarget.visit, 3);
        assert.equal(current.workTarget.created, 121);
        assert.equal(current.workTarget.time, "14:30");
        assert.equal(current.workTarget.prescription, undefined);
        assert.equal(current.workTarget.order, undefined);
        assert.match(content(notes.querySelector(".pharmacy-selected")), /記録ID 8/);
        assert.match(content(card.querySelector(".pharmacy-flow")), /訪問ID 3/);
        assert.doesNotMatch(content(card.querySelector(".pharmacy-selected")), /報告 5/);
        assert.ok(card.querySelector(".report-entry").open);
      }
      notes.remove();
      card.remove();
    }
    // Both formats share the report page. Do not choose another visit if an ID was reused.
    const kind = "pharmacy.visit_report";
    h.answers["hc/documents"] = {documents: []};
    h.answers["hc/organizations"] = {items: []};
    const materials = [];
    h.answers["hc/pharmacy/visit-report-materials"] = ({record_id}) => {
      materials.push(record_id);
      return {record, visit: {visit_id: 2, created_at: 120, version: 2, visit_date: record.visit_date, kind: record.visit_kind,
        status: "done"}, recipients: []};
    };
    for (const enabled of [false, true]) {
      Object.assign(h.run("hc").meta, {documents: {[kind]: "訪問報告書"}, open_documents: enabled ? [kind] : []});
      for (const created of [121, 120]) {
        current.workTarget = {patient: 1, visit: 2, created, section: "reports", current};
        const page = sandbox.pharmacyReports(1, current, async () => ({records: [second, record]}), read).node;
        document.body.append(page);
        await page.registerReady;
        button(page, "＋ 訪問の報告書を作る").click();
        await settle();
        const forms = page.querySelectorAll(".visit-report-form");
        if (created === 120) {
          assert.equal(forms.length, 1, content(page));
          assert.equal(forms[0].classList.contains("report-form"), !enabled);
          assert.equal(page.querySelector('[name="record_id"]').value, "7");
        } else {
          assert.equal(forms.length, 0);
          assert.match(content(page), /選んだ訪問の確定記録を特定できません/);
        }
        assert.deepEqual(materials, enabled && created === 120 ? [7] : []);
        page.remove();
      }
    }
  } finally {sandbox.hcPost = post; h.restore();}
}

module.exports = [
  whenPharmacy(collected("1084-2 checkPrescriptionDoPrevious", checkPrescriptionDoPrevious)),
  whenPharmacy(collected("Electronic history", checkElectronicHistory)),
  whenPharmacy(collected("Unreadable prescription direction", checkUnreadableDirection)),
  whenPharmacy(collected("Unreadable prescription timings", checkUnreadableTimings)),
  whenPharmacy(collected("Unreadable instruction targets", checkUnreadableTargets)),
  whenPharmacy(collected("Omitted previous source", checkOmittedPreviousSource)),
  whenPharmacy(collected("1084-2 checkPrescriptionLatestDo", checkPrescriptionLatestDo)),
  whenPharmacy(collected("1084-2 checkPrescriptionConfirmOnRegister", checkPrescriptionConfirmOnRegister)),
  whenPharmacy(collected("1084-2 checkPrescriptionUsageLookup", checkPrescriptionUsageLookup)),
  whenPharmacy(collected("1084-2 checkPrescriptionUsagePresets", checkPrescriptionUsagePresets)),
  whenPharmacy(collected("1084-2 checkPrescriptionCarryInstructions", checkPrescriptionCarryInstructions)),
  whenPharmacy(collected("1084-2 checkPrescriptionKindDecision", checkPrescriptionKindDecision)),
  whenPharmacy(collected("1084-2 checkPrescriptionOldData", checkPrescriptionOldData)),
  whenPharmacy(collected("1084-2 checkPrescriptionMarksAndImport", checkPrescriptionMarksAndImport)),
  whenPharmacy(collected("checkFixedReportLivePaper", checkFixedReportLivePaper)),
  whenPharmacy(collected("checkReportDraftCount", checkReportDraftCount)),
  whenPharmacy(collected("checkReportOperatorChosen", checkReportOperatorChosen)),
  whenPharmacy(collected("checkPlannedVisitKeepsReportProvision", checkPlannedVisitKeepsReportProvision)),
  whenPharmacy(collected("checkFixedReportRetirement", checkFixedReportRetirement)),
  whenPharmacy(collected("checkSavedReport", checkSavedReport)),
  whenPharmacy(collected("checkSavedReportReader", checkSavedReportReader)),
];
