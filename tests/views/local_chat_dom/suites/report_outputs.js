"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, button, content, settle, runTimers, StubEvent} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function reportOutputs() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, setScreen: sandbox.setScreen, reviewAction: sandbox.reviewAction,
    showPrintPreview: sandbox.showPrintPreview};
  const host = document.createElement("div");
  document.body.append(host);
  const row = (n, contact = 2) => ({patient_name: "合成 " + n, patient_id: n, visit_id: n, document_id: n,
    organization_id: 1, contact_id: contact, recipient: "合成 宛先", status: "confirmed", version: 4,
    confirmed_version: 2, digest: "合成" + n, message: "出力の記録が見つかりません", chart_copied: true,
    chart_copied_on: "2026-12-01", report_copied_on: n === 2 ? "2026-12-02" : null});
  const response = ({from, to}, rows) => ({from, to, items: rows.map(item => ({...item, visit_date: from})),
    missing_visit_count: rows.length});
  let rows = [row(1), row(2), row(3, 3)], prints = 0, fail = "version_conflict", sent, finishCheck;
  const digest = id => String(id).padStart(64, '0');
  const reads = [], writes = [], previews = [];
  let hold = false, issues = [], unavailable = [], waitForOutput;
  try {
    Object.assign(hc, {actor: 1, enabled: true, readOnly: false, officeWide: true, scope: "all", printSheet: null,
      meta: {...hc.meta, write_level: "nonclinical_write"}});
    sandbox.api = async (route, params) => {
      if (route !== "hc/document-review") return response(params, rows);
      reads.push(params.id);
      if (hold) await new Promise(resolve => {finishCheck = resolve;});
      if (unavailable.includes(params.id)) throw new Error("合成の失敗");
      return {digest: digest(params.id), notices: [], issues: issues.includes(params.id) ?
        [{kind: "required", found: "合成の確認", row: "M1", against: "合成の項目", choices: [["yes", "確認"]]}] : []};
    };
    sandbox.hcPost = async (op, body, {verify}) => {
      assert.equal(op, "document.output-bundle");
      sent = Array.from(body.documents, item => item.id);
      writes.push(body.documents);
      if (waitForOutput) await waitForOutput;
      if (fail) throw Object.assign(new Error(), {code: fail, batchIndex: 2});
      const records = sent.map(id => ({...rows[id - 1], output_id: id, current: true, kind: "pharmacy.visit_report",
        form: [], values: {}, recipient: {organization_id: 1, contact_id: 2}}));
      assert.ok(verify({records}));
      assert.ok(!verify({records: records.slice(1)}));
      assert.ok(!verify({records: records.map(r => ({...r, recipient: {organization_id: 1, contact_id: 3}}))}));
      return {records};
    };
    // Inspect the rendered papers outside the UI's catch for a failed print.
    sandbox.showPrintPreview = (title, trigger, ...papers) => {
      previews.push({title, trigger: trigger.textContent, papers: papers.map(content)});
      prints++;
    };
    const dayRows = rows;
    rows = ["care_insurance", "emergency_visit", "no_coverage"].map((reason, i) => ({
      ...row(i + 1), message: "", record_id: i + 20, output_version: 2, provided_on: "2026-12-02",
      recipient_check: {reason, missing: i ? [] : ["caremanager"]}}));
    const gapPanel = sandbox.pharmacyReportOutputs("2026-12");
    host.append(gapPanel);
    await settle();
    assert.match(content(gapPanel), /ケアマネジャー宛ての報告書が見つかりません/);
    assert.match(content(gapPanel), /緊急の訪問です/);
    assert.match(content(gapPanel), /訪問日の保険が未登録です/);
    assert.equal(gapPanel.querySelectorAll(".month-visit").length, 3);
    assert.doesNotMatch(content(gapPanel), /文書 1 を開く|出力の記録あり|報告書 第2版の転記記録/);
    assert.ok(button(gapPanel, "訪問記録を開く"));
    gapPanel.remove();
    const instruction_summary = {prescription_id: 51, prescription_version: 4, issued_on: "2026-12-01",
      previous_prescription_id: 37, previous_prescription_version: 1,
      report: {has_unconfirmed: true, items: [{kind: "processing", label: "加工", reason: "processing_unconfirmed",
        unconfirmed: true, targets: [{scope: "line", number: 2}], summary: "加工：薬剤師未確認（要確認）"}]}};
    rows = [{...row(1), instruction_summary, output_version: 2, provided_on: "2026-12-02", message: ""},
      {patient_id: 2, visit_id: 2, record_id: 3, patient_name: "合成 2", instruction_summary: {
        ...instruction_summary, prescription_id: 52}, recipient_check: {missing: ["physician"]}}];
    const review = sandbox.pharmacyReportOutputs("2026-12");
    host.append(review);
    await settle();
    const notices = review.querySelectorAll(".rx-report-instruction-changes");
    assert.equal(notices.length, 2);
    assert.deepEqual([...notices].map(n => button(n, "2行目を開く").getAttribute("aria-label")).sort(),
      ["2行目を開く（処方ID 51 第4版）", "2行目を開く（処方ID 52 第4版）"]);
    assert.match(content(review), /2行目[\s\S]*加工：薬剤師未確認[\s\S]*処方ID 51 第4版/);
    assert.match(content(review), /処方ID 52 第4版/);
    assert.doesNotMatch(content(review), /処方ID 37|false|undefined/);
    review.remove();
    const legacy = {patient_id: 1, report_id: 5, status: "confirmed", version: 2, provided_on: "2026-12-02"};
    const paper = sandbox.reportDetails(legacy, {}, {...legacy, title: "合成報告", fields: [["指導", "合成の本文"]],
      instruction_summary: {...instruction_summary, unconfirmed_items: instruction_summary.report.items}});
    assert.equal(paper.querySelector(".rx-report-instruction-changes").querySelectorAll("li").length, 1);
    assert.match(content(paper.querySelector(".pharmacy-document")), /合成の本文/);
    assert.doesNotMatch(content(paper.querySelector(".pharmacy-document")), /薬剤師未確認|処方ID 51|2行目を開く/);
    rows = dayRows;
    rows[0] = {...rows[0], instruction_summary};
    const panel = sandbox.pharmacyReportOutputs("2026-12");
    host.append(panel);
    await settle();
    assert.match(content(panel), /訪問記録の要点　薬歴へ写した日 2026-12-01/);
    assert.equal(content(panel).split("報告書 第2版の転記記録 2026-12-02").length - 1, 1);
    const daily = button(panel, "1日ぶんの印刷");
    await daily.onclick();
    assert.equal(panel.querySelectorAll(".report-group").length, 2);
    const group = () => panel.querySelector(".report-group");
    assert.match(content(group()), /加工：薬剤師未確認/);
    const inspect = () => button(group(), "まとめて印刷").onclick();
    const send = n => button(group(), n + "件を印刷する");
    await inspect();
    assert.deepEqual(reads, [1, 2]);
    assert.equal(writes.length, 0);
    await send(2).onclick();
    assert.deepEqual(sent, [1, 2]);
    assert.doesNotMatch(JSON.stringify(writes[0]), /instruction_summary|薬剤師未確認/);
    assert.deepEqual(Array.from(writes[0], item => item.expected_check), [digest(1), digest(2)]);
    assert.equal(prints, 0);
    assert.match(content(group()), /文書 2[\s\S]*変わりました/);
    assert.equal(writes.length, 1);
    fail = false;
    const remaining = send(1);
    await Promise.all([remaining.onclick(), remaining.onclick()]);
    assert.deepEqual(sent, [1]);
    assert.equal(prints, 1);
    assert.equal(writes.length, 2);
    await daily.onclick();
    await inspect();
    fail = "check_required";
    await send(2).onclick();
    assert.ok(send(1));
    assert.ok(button(group(), "この報告書を開いて確かめる"));
    fail = false;
    issues = [1];
    await daily.onclick();
    await inspect();
    assert.match(content(group()), /報告の記録[\s\S]*合成の確認/);
    assert.equal(group().querySelector("select"), null);
    await send(1).onclick();
    assert.deepEqual(sent, [2]);
    assert.equal(prints, 2);
    unavailable = [2];
    await daily.onclick();
    await inspect();
    assert.match(content(group()), /点検を読めませんでした/);
    assert.equal(send(1), null);
    assert.equal(send(2), null);
    assert.equal(writes.length, 4);
    issues = [1, 2]; unavailable = [];
    await daily.onclick();
    await inspect();
    assert.match(content(group()), /先に確かめる文書 2件/);
    assert.equal(send(1), null);
    assert.equal(send(2), null);
    issues = [];
    await daily.onclick();
    await inspect();
    await send(2).onclick();
    assert.deepEqual(sent, [1, 2]);
    assert.equal(prints, 3);
    assert.match(content(group()), /出力の記録あり ・ 提供の記録が見つかりません/);
    assert.deepEqual(previews.map(item => item.papers.length), [1, 1, 2]);
    assert.equal(previews[2].trigger, "一覧を更新する");
    assert.match(previews[2].title, /合成 宛先/);
    assert.match(previews[2].papers[0], /文書 1/);
    assert.match(previews[2].papers[1], /文書 2/);
    assert.equal(writes.length, 5);
    issues = []; unavailable = []; hold = true;
    await daily.onclick();
    const previous = inspect();
    assert.match(content(group()), /点検しています（1\/2件）/);
    const checked = group().querySelector("input");
    checked.checked = false; checked.onchange();
    finishCheck(); await previous;
    assert.equal(send(2), null);
    checked.checked = true; checked.onchange();
    const priorDay = inspect(), n = reads.length;
    const day = panel.querySelector(".output-filters").querySelector("input");
    day.value = day.value === "2026-12-01" ? "2026-12-02" : "2026-12-01";
    await day.onchange();
    finishCheck(); await priorDay;
    assert.equal(reads.length, n);
    assert.equal(send(2), null);
    hold = false;
    const monthly = button(panel, "月の確認");
    const saveLater = async () => {
      await daily.onclick();
      await inspect();
      const other = panel.querySelectorAll(".report-group")[1];
      await button(other, "まとめて印刷").onclick();
      let resolve;
      waitForOutput = new Promise(done => {resolve = done;});
      const saving = send(2).onclick();
      return {other, finish: async () => {resolve(); await saving; waitForOutput = null;}};
    };
    const batch = await saveLater();
    const original = group(), printedDay = day.value;
    let moved = false, warned = false;
    sandbox.reviewAction = async ({title, fields}) => {
      warned = title === "保存結果を確認しています" && fields[0][1].includes("報告書");
      return false;
    };
    // Both the month controls and the neighbouring tabs use the outer page's leave guard.
    await sandbox.leaveEditors(host, () => {moved = true;});
    assert.ok(warned && !moved, "changing the month would otherwise hide an output already being recorded");
    sandbox.reviewAction = saved.reviewAction;
    await monthly.onclick();
    await daily.onclick();
    day.value = "2026-12-03";
    await day.onchange();
    await button(batch.other, "一覧を更新する").onclick();
    const duplicate = button(batch.other, "1件を印刷する").onclick();
    const locked = monthly.disabled && daily.disabled && day.disabled && batch.other.disabled;
    const leave = document.createElement("dialog");
    leave.open = true;
    host.append(leave);
    await batch.finish();
    await duplicate;
    assert.equal(sandbox.hasEditors(host), false);
    assert.equal(panel.getAttribute("aria-busy"), null);
    assert.equal(prints, 3, "keep the navigation decision usable when the save finishes first");
    leave.open = false;
    leave.dispatchEvent(new StubEvent("close"));
    leave.remove();
    await runTimers();
    assert.equal(prints, 4, "changing a filter must not lose the saved papers");
    assert.ok(locked);
    assert.equal(group(), original);
    assert.equal(day.value, printedDay);
    assert.ok(!monthly.disabled && !daily.disabled && !day.disabled && !batch.other.disabled);
    assert.equal(writes.length, 6);
    for (const change of [{scope: "mine"}, {actor: 2}, {view: hc.view + 1}]) {
      const savedState = {...hc};
      const pending = await saveLater();
      Object.assign(hc, change);
      await pending.finish();
      Object.assign(hc, savedState);
      assert.equal(prints, 4, "do not open a paper for a different scope, operator or screen");
      assert.ok(!day.disabled && !monthly.disabled);
    }
    const accessChanged = await saveLater();
    hc.meta.write_level = "read_only";
    await panel.refreshActor();
    await accessChanged.finish();
    assert.equal(prints, 4);
    assert.ok(group().querySelector("input").disabled);
    assert.match(content(panel), /閲覧のみのため、印刷はできません/);
    hc.meta.write_level = "nonclinical_write";
    await panel.refreshActor();
    const beforeAccessChange = {checked: reads.length, submitted: writes.length};
    const verifyReadOnly = () => {
      assert.match(content(panel), /閲覧のみのため、印刷はできません/);
      for (const fieldset of panel.querySelectorAll(".report-group")) {
        for (const check of fieldset.querySelectorAll("input")) assert.ok(check.disabled && !check.checked);
        assert.equal(button(fieldset, "まとめて印刷").disabled, true);
      }
      assert.equal(send(2), null);
      assert.ok(!button(group(), "文書 1 を開く").disabled);
    };
    hc.meta.write_level = "read_only";
    await inspect();
    await settle();
    verifyReadOnly();
    await inspect();
    assert.equal(reads.length, beforeAccessChange.checked);
    await button(panel, "月の確認").onclick();
    assert.match(content(panel), /薬歴へ写した日/);
    assert.ok(!button(panel, "文書 1 を開く").disabled);
    await daily.onclick();
    verifyReadOnly();

    hc.meta.write_level = "nonclinical_write";
    await panel.refreshActor();
    hold = true;
    const checking = inspect();
    assert.equal(button(group(), "まとめて印刷").getAttribute("aria-disabled"), "true");
    hc.meta.write_level = "read_only";
    finishCheck(); await checking; await settle();
    assert.equal(reads.length, beforeAccessChange.checked + 1);
    verifyReadOnly();

    hold = false;
    hc.meta.write_level = "nonclinical_write";
    await daily.onclick();
    await inspect();
    const pendingPrint = send(2);
    hc.meta.write_level = "read_only";
    await pendingPrint.onclick();
    await settle();
    verifyReadOnly();
    hc.meta.write_level = "nonclinical_write";
    await panel.refreshActor();
    await pendingPrint.onclick();
    assert.equal(writes.length, beforeAccessChange.submitted);
    for (const check of group().querySelectorAll("input")) {
      check.checked = false; check.onchange();
    }
    const empty = button(group(), "まとめて印刷");
    assert.equal(empty.disabled, true);
    assert.equal(empty.getAttribute("aria-disabled"), "true");
    assert.match(content(group()), /0件を選択中/);
    // Unlike an unavailable check on a single letter, a range denial retires the entire visible day.
    const read = sandbox.api, preview = sandbox.showPrintPreview;
    let verifySheet;
    const rejected = async () => {throw {status: 403, code: "project_not_allowed"};};
    for (const step of ["review", "write", "sheet"]) {
      await daily.onclick();
      const before = writes.length;
      fail = step === "write" ? "project_not_allowed" : false;
      if (step === "review") sandbox.api = rejected;
      if (step === "sheet") sandbox.showPrintPreview = () => ({requirePrintCheck(check) {verifySheet = check;}});
      await inspect();
      if (step !== "review") await send(2).onclick();
      if (step === "sheet") {
        sandbox.api = rejected;
        await assert.rejects(verifySheet, {code: "project_not_allowed"});
      }
      assert.equal(writes.length, before + Number(step !== "review"));
      assert.equal(group(), null, step);
      assert.doesNotMatch(content(panel), /合成 宛先|合成 1|合成 2/);
      assert.match(content(panel), /表示範囲/);
      sandbox.api = read;
      sandbox.showPrintPreview = preview;
    }
    // Another recipient can lose access after the printed sibling has already opened its own sheet.
    await daily.onclick();
    let rejectLate;
    sandbox.api = (path, params) => path === "hc/document-review" && params.id === 3
      ? new Promise((_, reject) => {rejectLate = reject;}) : read(path, params);
    const sibling = panel.querySelectorAll(".report-group")[1];
    const checkingSibling = button(sibling, "まとめて印刷").onclick();
    let closed = false;
    sandbox.showPrintPreview = () => {
      hc.printSheet = {shut({navigating}) {closed = navigating; hc.printSheet = null;}};
      return hc.printSheet;
    };
    await inspect();
    await send(2).onclick();
    assert.ok(hc.printSheet);
    rejectLate({code: "project_not_allowed", status: 403});
    await checkingSibling;
    assert.equal(closed, true);
    assert.equal(hc.printSheet, null);
    assert.equal(group(), null);
    sandbox.api = read;
    sandbox.showPrintPreview = preview;
    rows = Array.from({length: 31}, (_, i) => row(i + 1));
    await daily.onclick();
    const many = button(panel, "まとめて印刷");
    assert.equal(many.disabled, true);
    const first = panel.querySelector(".report-group").querySelector("input");
    first.checked = false; first.onchange();
    assert.equal(many.disabled, false);
    rows = [row(1), {...row(1), document_id: null, report_id: 1, recipient: ""}];
    let destination;
    sandbox.setScreen = (screen, options) => {destination = [screen, options.patient, options.tab, options.section];};
    for (const mode of ["月の確認", "1日ぶんの印刷"]) {
      await button(panel, mode).onclick();
      button(panel, "文書 1 を開く").click();
      assert.deepEqual(destination, ["patients", 1, "edit", "reports"]);
      button(panel, "従来の報告 1 を開く").click();
      assert.deepEqual(destination, ["patients", 1, "edit", "reports"]);
    }
    rows = [];
    await daily.onclick();
    assert.match(content(panel), /確定した訪問記録はありません/);
    hc.officeWide = false;
    await daily.onclick();
    assert.match(content(panel), /範囲外/);
    sandbox.api = async () => {throw new Error("合成");};
    await daily.onclick();
    assert.match(content(panel), /読み込めません/);
    let finish;
    sandbox.api = (route, params) => new Promise(resolve => {finish = () => resolve(response(params, [row(9)]));});
    const pending = daily.onclick();
    sandbox.api = async (route, params) => response(params, []);
    await button(panel, "月の確認").onclick();
    finish(); await pending;
    assert.doesNotMatch(content(panel), /合成 9/);
    sandbox.api = (route, params) => new Promise(resolve => {finish = () => resolve(response(params, [row(7)]));});
    const oldScope = daily.onclick();
    hc.scope = "mine";
    finish(); await oldScope;
    assert.doesNotMatch(content(panel), /合成 7/);
    hc.actor = 2; panel.refreshActor();
    assert.equal(panel.children.length, 0);
  } finally {host.remove(); Object.assign(hc, before); Object.assign(sandbox, saved);}
}

async function reportChangeImpactRegression() {
  const {rxWorkspaceHarness} = require("../rx_support");
  const h = rxWorkspaceHarness({pharmacist: true});
  const savedOpen = sandbox.pharmacyOpenRegister;
  const docs = [];
  const ref = {patient_id: 1, prescription_id: 4, version: 2, issued_on: "2026-12-01", institution: "合成医院"};
  const docRow = {id: 11, kind: "document", patient_id: 1, document_id: 11, version: 3, confirmed_version: 1, latest: 2,
    fields: {prescription_changes: "処方の変更"}, recipient_organization_id: 9, recipient_contact_id: null,
    recipient_relation: "physician", recipient: "合成医院", provided_on: "2026-12-02", output_at: 1796000000,
    group: "review", reasons: ["changed"]};
  const unprovided = {...docRow, id: 12, document_id: 12, recipient_relation: "caremanager", recipient: "合成ケアマネ",
    provided_on: null, message: "提供の記録なし"};
  const doc = {patient_id: 1, document_id: 11, version: 3, confirmed_version: 1, current: false,
    kind: "pharmacy.visit_report", recipient: {organization_id: 9, contact_id: null, relation: "physician"},
    confirmed_at: 1796000000, header: {recipient: {organization: "合成医院"}}, values: {prescription_changes: ["合成薬旧"]},
    form: [{item: "prescription_changes", label: "処方の変更", type: "lines"}]};
  const panel = sandbox.rxImpactPanel(1, 4, 2, rx => sandbox.el("p", rx.name));
  document.body.append(panel);
  try {
    sandbox.pharmacyOpenRegister = (target, section) => docs.push([target.patient, section]);
    h.answers["hc/pharmacy/change-impact"] = params => params.detail ? {
      ...ref, item: docRow, detail: {document: doc, current: {...ref, name: "合成薬新"}, charts: [], provisions: []},
    } : {...ref, revision: "r1", origin: {kind: "update", at: 1797000000}, items: [docRow, unprovided], unavailable: ["document"]};
    panel.open = true;
    await panel.ontoggle();
    // 医師への旧版提供とケアマネへの未提供を混同せず、根拠なし文書は未判定＋文書検索導線を出す
    assert.match(content(panel), /合成医院[\s\S]*第1版（旧版）[\s\S]*提供の記録 2026-12-02/);
    assert.match(content(panel), /合成ケアマネ[\s\S]*提供の記録なし/);
    assert.match(content(panel), /未判定/);
    const first = panel.querySelector("details");
    first.open = true;
    await first.ontoggle();
    assert.match(content(panel), /合成薬旧[\s\S]*合成薬新/);
    button(panel, "この患者の文書を探す").onclick();
    assert.deepEqual(docs, [[1, "documents"]]);
    assert.deepEqual(h.posts, []);
  } finally {
    sandbox.pharmacyOpenRegister = savedOpen;
    panel.remove();
    h.restore();
  }
}

async function reportDocumentLinkVersionContext() {
  const saved = {openRegisterSearchHit: sandbox.openRegisterSearchHit};
  const calls = [];
  sandbox.openRegisterSearchHit = (...args) => calls.push(args);
  try {
    const confirmed = {patient_id: 1, visit_id: 6, document_id: 5, organization_id: 19, contact_id: 7,
      recipient_kind: "physician", status: "confirmed", version: 4, confirmed_version: 2,
      provided_on: "2026-12-01", message: "出力の記録が見つかりません"};
    sandbox.reportDocumentLink(confirmed).onclick();
    assert.equal(calls.length, 1);
    assert.equal(calls[0][2].expectedVersion, undefined, "reportDocumentLink never sets prescription expectedVersion");
    assert.equal(calls[0][2].workTarget.documentVersion, 4);
    assert.equal(calls[0][2].workTarget.confirmedVersion, 2);
    assert.equal(calls[0][2].workTarget.listedProvidedOn, "2026-12-01");
    assert.equal(calls[0][2].workTarget.documentReviewReason, "出力の記録が見つかりません");

    const draft = {...confirmed, status: "draft", version: 2, confirmed_version: 0, provided_on: null,
      message: "報告書が確定していません"};
    sandbox.reportDocumentLink(draft).onclick();
    assert.equal(calls.length, 2);
    assert.equal(calls[1][2].workTarget.documentVersion, 2);
    assert.equal(calls[1][2].workTarget.confirmedVersion, null, "unconfirmed report keeps confirmedVersion null, not 0");
  } finally {
    Object.assign(sandbox, saved);
  }
}

async function reportProvisionReferences() {
  const h = require("../rx_support").rxWorkspaceHarness({pharmacist: true});
  const host = document.createElement("div");
  document.body.append(host);
  try {
    const day = "2026-12-10";
    const shared = {report_version: 3, provided_on: day, provision_target_date: day, recipient: "合成医院"};
    const modern = {...shared, report_id: null, document_id: 5, confirmed_version: 2, provision_id: 10,
      digest: "合成確定版", organization_id: 6, contact_id: null};
    const legacy = {...shared, report_id: 5, document_id: null, provision_id: 10};
    const row = {record_id: 7, visit_id: 4, provisions: [modern, legacy, modern]};
    const paper = {patient_id: 1, record_id: 7, report_id: 5, version: 3, status: "confirmed", source_version: 1,
      visit: {visit_id: 4, version: 1, created_at: 1, visit_date: day, status: "done"},
      provided_date_state: "valid", provision_target_date: day, title: "合成旧様式", fields: [["宛先", "合成医院"]]};
    const record = {document_id: 5, patient_id: 1, version: 3, status: "confirmed", confirmed_version: 2,
      kind: "pharmacy.visit_report", digest: modern.digest, visit_id: 4, values: {visit_date: day}, current: true,
      form: [], evidence: {points: [["pharmacy.visit_record", 7]]}, header: {recipient: {organization: "合成医院"}},
      recipient: {organization_id: 6, contact_id: null, relation: "physician"}};
    const event = {...modern, reversed: false, superseded: false, reverses: null,
      provided_date_state: "valid", recipient: record.header.recipient};
    h.answers["hc/document-version"] = {record};
    h.answers["hc/document-provisions"] = {provisions: [event]};
    h.answers["hc/pharmacy/report-document"] = {document: paper};
    const panels = h.run("residualReportReferences")(row, 1, {current: () => true});
    assert.equal(panels.length, 2);
    host.append(...panels);
    const [now, old] = panels;
    assert.equal(h.reads.length, 0);
    now.open = true;
    await now.ontoggle();
    assert.ok(now.querySelector("table"), content(now));
    event.reversed = true;
    await now.ontoggle();
    assert.match(content(now), /変わりました/);
    assert.ok(!now.querySelector("table"));
    event.reversed = false;
    record.patient_id = 2;
    await now.ontoggle();
    assert.ok(!now.querySelector("table"));
    old.open = true;
    await old.ontoggle();
    assert.match(content(old), /合成旧様式/);
    paper.visit.visit_id++;
    await old.ontoggle();
    assert.doesNotMatch(content(old), /合成旧様式/);
    assert.equal(h.posts.length, 0);
  } finally {
    host.remove();
    h.restore();
  }
}

async function visitReportFollowups() {
  const h = require("../rx_support").rxWorkspaceHarness({pharmacist: true});
  const host = document.createElement("div"), path = "hc/pharmacy/zero-dispense-followups";
  document.body.append(host);
  const day = "2026-12-10", visit = {visit_id: 5, version: 3, visit_date: day, status: "done"};
  const source = {prescription_id: 7, version: 2, issued_on: day, institution: "合成医院"};
  const item = {source_prescription_id: 4, source_prescription_version: 3, source_position: 2, revision: "合成版",
    source_info: {drug_name: "合成薬F", issued_on: "2026-10-01", strength: "10mg"},
    evidence: [{adjustment_id: 2, version: 3, prescription_id: 6, prescription_version: 2,
      issued_on: "2026-11-01", outcome: "not_dispensed", reason: "合成の理由"}], state: "inquiring",
    inquiry: {inquiry_id: 3, version: 1}};
  const answer = {status: "ok", current_id: 7, display_context: {patient_id: 1, issued_on: day}, issue_versions: [[7, 2]],
    candidates: [item], confirmed: [], unresolved: [], excluded: []};
  const record = {patient_id: 1, visit_id: 5, recipient: {relation: "physician"}, values: {visit_date: day},
    evidence: {points: [["pharmacy.visit_record", 4]]}};
  h.answers["hc/pharmacy/visit-report-materials"] = {record: {patient_id: 1, record_id: 4}, visit,
    prescriptions: {items: [source]}};
  h.answers[path] = answer;
  const edit = h.run("visitReportExcludedInput")({item: "prescription_excluded", type: "lines"}, [], "synthetic", record);
  host.append(edit.node);
  try {
    await settle();
    assert.match(content(edit.node), /合成薬F.*今回記載なし.*前回は残薬のため交付なし.*現在 照会中/s);
    assert.deepEqual(h.reads.filter(([route]) => route === path), [[path, {patient: 1, prescription: 7, version: 2}]]);
    const panel = edit.node.querySelector("details");
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /合成の理由/);
    assert.equal(edit.input.value, "");
    edit.input.value = "7";
    edit.sync();
    assert.doesNotMatch(content(edit.node), /合成薬F/);
    h.answers[path] = {...answer, candidates: [], unresolved: [{...item, reason: "delivery_conflict"}]};
    edit.input.value = "";
    edit.sync();
    await settle();
    assert.match(content(edit.node), /元の処方との照合が必要/);
    edit.input.value = "6";
    edit.sync();
    await settle();
    assert.doesNotMatch(content(edit.node), /合成薬F|元の処方との照合が必要/);
    h.answers[path] = answer;
    edit.input.value = "4";
    edit.sync();
    await settle();
    assert.doesNotMatch(content(edit.node), /合成薬F/);
    let finish;
    h.answers[path] = () => new Promise(resolve => {finish = resolve;});
    edit.input.value = "";
    edit.sync();
    await settle();
    edit.input.value = "7";
    edit.sync();
    finish(answer);
    await settle();
    assert.doesNotMatch(content(edit.node), /合成薬F/);
    h.answers[path] = answer;
    const diff = {state: "no_change", items: [], evidence: [source, {...source, prescription_id: 6}]};
    const part = h.run("previsitChange")(1, diff, () => {}, visit);
    host.append(part);
    await settle();
    assert.match(content(part), /違いはありません.*現在 照会中/s);
    assert.equal(edit.input.value, "7");
    const before = h.reads.length;
    host.append(h.run("previsitChange")(1, diff, () => {}));
    await settle();
    assert.equal(h.reads.length, before);
    h.model.staff[0].qualifications = ["core.clerk"];
    for (const node of part.querySelectorAll(".actor-restricted")) node.refreshActorRead?.();
    assert.doesNotMatch(content(part), /合成薬F/);
    assert.equal(h.posts.length, 0);
  } finally {host.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("2025 訪問前と報告編集中に今回記載なしの根拠を開き、除外と役割変更で隠す", visitReportFollowups)),
  whenPharmacy(collected("2021 同番号の旧・新様式を区別し、取消・別患者・別訪問の報告を表示しない", reportProvisionReferences)),
  whenPharmacy(collected("visit report month, recipient bundles and stale reads", reportOutputs)),
  whenPharmacy(collected("1586 report_outputs change-impact delivered and unjudged regression", reportChangeImpactRegression)),
  whenPharmacy(collected("N09 reportDocumentLink carries documentVersion and confirmedVersion without reusing expectedVersion", reportDocumentLinkVersionContext)),
];
