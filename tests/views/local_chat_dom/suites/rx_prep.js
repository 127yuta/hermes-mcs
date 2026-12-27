"use strict";
const assert = require("node:assert/strict");
const {document, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function workspace(h, record) {
  const form = h.run("rxForm")(1, {...record, period_confirmed_at: null}, () => {});
  const grid = form.grid, panel = grid.prepPanel;
  const menu = (index, key) => {
    grid.rows()[index].inputs.drug_name.focus();
    h.press(form, "ContextMenu");
    h.press(form, key);
  };
  const field = name => panel.querySelector('[name="prep_' + name + '"]');
  const members = () => panel.querySelectorAll('[name="prep_member"]');
  const edit = label => grid.legend.querySelectorAll(".rx-prep-edit").find(node => node.textContent.includes(label)).click();
  const click = label => button(panel, label).click();
  const apply = () => click("入力に反映");
  return {form, grid, panel, menu, field, members, edit, click, apply};
}

async function checkPrepEntry() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord({prep_groups: [], mixes: []});
    for (const line of record.lines) Object.assign(line, {mixing: null, mix_no: null, one_pack: null});
    const {form, grid, panel, menu, field, members, edit, apply, click} = workspace(h, record);
    await settle();
    menu(0, "g");
    assert.equal(document.activeElement, field("kind"));
    h.press(form, "Escape");
    assert.ok(panel.hidden);
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    menu(1, " ");
    menu(0, "G");
    assert.ok(members()[0].checked && members()[1].checked);
    h.type(form, "合成包", field("label"));
    const times = panel.querySelectorAll('[name="prep_timing"]');
    times[0].checked = times[2].checked = true;
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 0);
    assert.match(form.querySelector(".form-problems").querySelector("button").textContent, /入力に反映/);
    apply();
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    edit("合成包");
    h.type(form, "合成指示", field("note"));
    apply();
    menu(1, "x");
    field("reason").value = "other";
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /補足/);
    h.type(form, "合成理由", field("note"));
    apply();
    assert.equal(grid.collect().lines[1].one_pack, null);
    menu(2, "c");
    members()[1].checked = false;
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /2つ以上/);
    members()[0].checked = true;
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /同じ剤/);
    members()[0].checked = false;
    members()[3].checked = true;
    h.type(form, "1:2", field("ratio"));
    apply();
    edit("混合1");
    h.type(form, "2:3", field("ratio"));
    apply();
    const issues = h.run("rxProblems")(form, ["prep_groups.1.label", "mixes.1.ratio_text"]);
    assert.ok(issues.some(issue => issue.input.textContent.includes("合成包") && issue.text.includes("20字")));
    assert.ok(issues.some(issue => issue.input.textContent.includes("混合1") && issue.text.includes("40字")));
    await form.onsubmit({preventDefault() {}});
    await settle();
    const sent = h.updated()[0][1].values;
    assert.deepEqual(sent.prep_groups, [{group_no: 1, kind: "one_pack", label: "合成包", timings: ["evening", "morning"],
      note: "合成指示", positions: [1]}]);
    assert.deepEqual(sent.mixes, [{mix_no: 1, rp_no: 2, ratio_text: "2:3", note: ""}]);
    assert.equal(sent.lines[0].one_pack, true);
    assert.equal(sent.lines[1].pack_exclusion_note, "合成理由");
    assert.equal(sent.lines[1].pack_exclusion, "other");
    assert.ok(sent.lines.slice(2).every(line => line.mixing && line.mix_no === 1));
    assert.equal(JSON.stringify(grid.collect().prep_groups), JSON.stringify(sent.prep_groups));
    edit("包外");
    click("包外を解除");
    assert.equal(grid.collect().lines[1].pack_exclusion_note, "");
    edit("混合1");
    click("混合を解除");
    assert.ok(grid.collect().lines.every(line => line.mix_no === null && line.mixing === null));
    edit("合成包");
    click("まとめを外す");
    assert.equal(grid.collect().lines[0].one_pack, null);
  } finally {h.restore();}
}

async function checkPrepUndoAndSupplement() {
  const h = rxWorkspaceHarness();
  try {
    for (const [index, label, remove] of [[0, "包A", "まとめを外す"], [2, "混合", "混合を解除"]]) {
      const {grid, edit, click} = workspace(h, rxPreviousRecord());
      await settle();
      grid.removeRow(grid.rows()[index]);
      grid.undo();
      assert.equal(grid.rows().length, 4);
      grid.removeRow(grid.rows()[index]);
      edit(label);
      click(remove);
      grid.undo();
      assert.equal(grid.rows().length, 3, "a removed row cannot restore obsolete instructions");
      assert.ok(grid.collect().lines.every(line => index ? !line.mixing && !line.mix_no : !line.one_pack));
    }
    const numbered = workspace(h, rxPreviousRecord({prep_groups: [
      {group_no: 1, kind: "one_pack", positions: [1], timings: [], label: "", note: ""},
      {group_no: 2, kind: "one_pack", positions: [2], timings: [], label: "", note: ""},
    ]})).grid;
    await settle();
    numbered.removeRow(numbered.rows()[0]);
    assert.equal(numbered.collect().prep_groups[0].group_no, 1);
    assert.equal(numbered.prepTarget("prep_groups", 1).textContent, "一包化1");
    numbered.undo();
    assert.equal(numbered.prepTarget("prep_groups", 2).textContent, "一包化2");
    const single = rxElectronicLine("合成錠", {supplements: [{kind: "2", text: "一包化"}]});
    const {grid, panel, menu, field, apply} = workspace(h, rxPreviousRecord({lines: [single], rp_numbers: [1], prep_groups: [], mixes: []}));
    await settle();
    menu(0, "X");
    field("reason").value = "light";
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /用法の補足/);
    assert.equal(grid.collect().lines[0].pack_exclusion, "");
    grid.removeRow(grid.rows()[0]);
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /並びが変わりました/);
  } finally {h.restore();}
}

async function checkComplexInstructionsUIAndDownstream() {
  // X03-X15 frontend UI: progressive disclosure, leading-zero rate, pharmacist confirmation,
  // 前回Do mandatory reconfirmation, instruction_comparison diff, and downstream views.
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    // 1. Simple oral prescription keeps complex panel collapsed (X14).
    const simple = rxPreviousRecord({lines: [rxElectronicLine("合成単純錠")], rp_numbers: [1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, {...simple, period_confirmed_at: null}, () => {});
    document.body.append(form);
    await settle();
    const grid = form.grid;
    assert.equal(grid.instructionPanel.dataset.complexOpen, "false", "simple oral rx hides complex details by default");

    // 2. X11 continuous_infusion: preserves leading zero "0.05", rejects ".05".
    grid.openInstruction("continuous_infusion", grid.rows()[0], null);
    const ed = grid.instructionPanel.querySelector(".rx-instruction-editor");
    assert.ok(!ed.hidden);
    ed.querySelector('[name="ix_rate_amount"]').value = ".05";
    button(ed, "指示を反映").click();
    assert.match(content(ed), /先頭の0を省略せず/);
    ed.querySelector('[name="ix_rate_amount"]').value = "0.05";
    button(ed, "指示を反映").click();
    assert.ok(ed.hidden);
    const collected1 = grid.collectInstructions();
    assert.equal(collected1.length, 1);
    assert.equal(collected1[0].kind, "continuous_infusion");
    assert.equal(collected1[0].value.rate.amount, "0.05", "leading zero preserved verbatim");

    // 3. X05 processing + pharmacist confirmation + bulk target selection.
    grid.openInstruction("processing", null, null);
    ed.querySelector('[name="ix_confirm_status"]').value = "confirmed";
    button(ed, "指示を反映").click();
    assert.match(content(ed), /根拠の版/);
    ed.querySelector('[name="ix_evidence_version"]').value = "第5版";
    ed.querySelector('[name="ix_evidence_date"]').value = "2026-12-20";
    button(ed, "指示を反映").click();
    const collected2 = grid.collectInstructions();
    assert.equal(collected2.length, 2);
    assert.equal(collected2[1].value.confirmation.status, "confirmed");
    assert.equal(collected2[1].value.confirmation.confirmed_by, 1);

    // 4. X13 instruction_comparison renders changes clearly.
    grid.renderInstructionComparison({
      status: "different",
      items: [{kind: "continuous_infusion", status: "different", changed_axes: ["rate"]}],
    });
    assert.ok(!grid.instructionComparisonBox.hidden);
    assert.match(content(grid.instructionComparisonBox), /持続注射（rate）/);

    // 5. Submitting sends values.instructions cleanly.
    await form.onsubmit({preventDefault() {}});
    await settle();
    const updated = h.updated().at(-1)[1].values;
    assert.equal(updated.instructions.length, 2);
    assert.equal(updated.instructions[0].value.rate.amount, "0.05");
    form.remove();

    // 6. 前回Do copies instructions but forces reconfirmation on processing & continuous_infusion.
    const prevWithIx = rxPreviousRecord({
      lines: [rxElectronicLine("合成持続薬")], rp_numbers: [1], prep_groups: [], mixes: [],
      instructions: [
        {kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 1}],
          value: {method: "crush", confirmation: {status: "confirmed", evidence_version: "v1", evidence_date: "2026-12-01", confirmed_by: 1}}},
      ],
    });
    const src = {patient_id: 1, prescription_id: prevWithIx.prescription_id, version: prevWithIx.version,
      issued_on: prevWithIx.issued_on, institution: prevWithIx.institution, department: prevWithIx.department, effective_source_id: 91};
    h.answers["hc/pharmacy/prescriptions"] = {items: [prevWithIx], previous: [src], more: false};
    const copied = h.run("rxForm")(1, null, () => {}, {doFrom: src});
    document.body.append(copied);
    await settle();
    assert.equal(copied.grid.instructions[0].value.confirmation.status, "unconfirmed", "前回Do never silently carries pharmacist confirmation");
    assert.ok(h.run("rxProblems")(copied).some(p => /前回Doから引き継いだ指示/.test(p.text)));
    copied.remove();

    // 7. X15 downstream views: rxSummary (history) renders instructions & instruction_changes / blocked_reasons.
    const summaryNode = h.run("rxSummary")({
      ...prevWithIx,
      instruction_changes: {
        has_changes: true, has_unconfirmed: true,
        drug_timeline: {has_changes: true, items: [{kind: "processing", label: "加工", status: "different", unconfirmed: true, summary: "加工：薬剤師未確認（要確認）"}]},
      },
      blocked_reasons: [{kind: "processing", label: "加工", reason: "processing_unconfirmed"}],
    });
    assert.match(content(summaryNode), /追加指示/);
    assert.match(content(summaryNode), /加工：薬剤師未確認（要確認）/);
    assert.match(content(summaryNode), /確認待ち/);

    // 8. X15 downstream views: dispensing board, visit run, and report outputs render instruction_changes & blocked_reasons.
    const sampleChanges = {
      has_changes: true,
      has_unconfirmed: true,
      dispensing_board: {
        changed: true, requires_recheck: true, blocked_steps: ["packaging", "audit", "set"],
        blocking_reasons: [{kind: "narcotic_pca", label: "麻薬PCA", reason: "narcotic_pca_unconfirmed"}],
        items: [{kind: "narcotic_pca", label: "麻薬PCA", status: "different", unconfirmed: true, summary: "麻薬PCA：薬剤師未確認（要確認）"}],
      },
      visit_sheet: {
        requires_attention: true, auto_generated_administration: false,
        items: [{kind: "continuous_infusion", label: "持続注射", check_required: true, summary: "持続注射：変更あり（rate）"}],
      },
      report: {
        has_unconfirmed: true, preserves_past_records: true,
        items: [{kind: "processing", label: "加工", unconfirmed: true, summary: "加工：薬剤師未確認（要確認）"}],
      },
    };
    const boardRow = {
      order_id: 91, patient_id: 1, patient_name: "合成 花子", prescription_id: 7, issued_on: "2026-12-20",
      kind: "regular", priority: "normal", step: "packaging", status: "open", version: 1, current_digest: "d".repeat(64),
      events: [], instruction_changes: sampleChanges,
    };
    h.answers["hc/pharmacy/dispensing.board"] = {items: [boardRow], more: false};
    h.answers["hc/pharmacy/dispensing.order"] = {record: boardRow, prescription: prevWithIx, instruction_changes: sampleChanges};
    const {sandbox} = require("../runtime");
    const boardRoot = document.createElement("div");
    document.body.append(boardRoot);
    const savedBoard = {hcMain: sandbox.hcMain, hcScreen: sandbox.hcScreen, heading: h.run("shell").heading};
    try {
      h.run("shell").heading = () => {};
      sandbox.hcScreen = () => () => true;
      sandbox.hcMain = node => boardRoot.replaceChildren(node);
      h.run("showDispensingBoard")({});
      await settle();
      assert.match(content(boardRoot), /追加指示の確認待ち/);
      boardRoot.querySelector(".dispensing-entry").click();
      await settle();
      assert.match(content(boardRoot), /薬剤師確認が完了するまで/);
      assert.match(content(boardRoot), /麻薬PCA：薬剤師未確認（要確認）/);
    } finally {
      sandbox.hcMain = savedBoard.hcMain;
      sandbox.hcScreen = savedBoard.hcScreen;
      h.run("shell").heading = savedBoard.heading;
      boardRoot.remove();
    }

    h.answers["hc/pharmacy/visit-run"] = {
      supported: true,
      visit: {visit_id: 12, patient_id: 1, kind: "pharmacy.visit", version: 1, status: "planned", created_at: 1, staff_id: 1},
      episode: {version: 1, phase: "onsite"}, receipt: {state: "unknown", waiting: 0},
      accompany: {state: "unknown"}, planned_calls: [], missing: [], followup: [],
      instruction_changes: sampleChanges,
    };
    const visitRun = await h.run("pharmacyVisitRun")(
      {visit_id: 12, patient_id: 1, kind: "pharmacy.visit", version: 1, staff_id: 1, visit_date: "2026-12-20", start_time: "10:00", created_at: 1},
      () => true, () => {});
    const onsite = visitRun.stage("onsite", () => {});
    assert.match(content(onsite), /持続注射：変更あり（rate）/);

    h.answers["hc/pharmacy/report-status"] = {
      from: "2026-12-01", to: "2026-12-31", missing_visit_count: 0,
      items: [{
        patient_id: 1, patient_name: "合成 花子", visit_id: 12, visit_date: "2026-12-20",
        document_id: 30, confirmed_version: 1, output_version: 0, status: "confirmed",
        recipient: "合成医院", message: "未出力", instruction_changes: sampleChanges,
      }],
    };
    const reportRoot = h.run("pharmacyReportOutputs")("2026-12");
    document.body.append(reportRoot);
    await settle();
    assert.match(content(reportRoot), /過去版の記録は保持されます/);
    assert.match(content(reportRoot), /加工：薬剤師未確認（要確認）/);
    reportRoot.remove();
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1426 checkPrepEntry", checkPrepEntry)),
  whenPharmacy(collected("1426 checkPrepUndoAndSupplement", checkPrepUndoAndSupplement)),
  whenPharmacy(collected("x03_x15 checkComplexInstructionsUIAndDownstream", checkComplexInstructionsUIAndDownstream)),
];
