"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, button, document, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function checkReportChecklist() {
  const hc = vm.runInContext("hc", sandbox);
  const prior = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const model = {...hc};
  try {
    Object.assign(hc, {resident: true, actor: 3, staffAdmin: true, user: {staff_id: 3}, readOnly: false,
      staff: [{staff_id: 3, active: true, qualifications: ["pharmacy.pharmacist"]}],
      meta: {visit_kinds: {"pharmacy.home_visit": "定期の訪問"},
        visit_kind_labels: {"pharmacy.home_visit": "定期の訪問", "synthetic.off": "無効な職種の訪問"}}});
    const row = {code: "K2", item: "合成の事項", state: "draft", edition: 1, decision_id: 0, row_digest: "abc",
      source: {title: "合成資料", section: "合成の項", origin: "転載", quotation: "合成の引用", checked_on: "2026-05-01"},
      additional_sources: [], visit_kinds: ["pharmacy.home_visit", "synthetic.off", "synthetic.unknown"], insurances: ["care"], care_levels: [],
      effective_from_notice: "適用開始日は未確認", can_approve: false};
    const box = sandbox.reportChecklistSettings(() => true);
    sandbox.api = async () => {throw new Error();};
    await button(box, "点検表を開く").onclick();
    sandbox.api = async () => ({items: [row]});
    await button(box, "点検表を再読み込み").onclick();
    assert.match(content(box), /適用開始日は未確認/);
    assert.match(content(box), /転載/);
    assert.match(content(box), /定期の訪問[^]*無効な職種の訪問[^]*訪問/);
    assert.doesNotMatch(content(box), /synthetic\./, "a kind is never shown by its code");
    assert.match(content(box), /合成の引用/);
    assert.ok(!button(box, "この行を承認"));
    assert.match(content(box), /一次資料を確認するまで/);
    Object.assign(row, {can_approve: true, effective_from: "2026-06-01", method: "manual"});
    row.source.origin = "一次資料";
    hc.staffAdmin = false;
    await button(box, "点検表を更新する").onclick();
    assert.ok(!button(box, "この行を承認"));
    hc.staffAdmin = true;
    await button(box, "点検表を更新する").onclick();
    assert.match(content(box), /薬剤師が確認/);
    const writes = [];
    sandbox.hcPost = async (op, body) => {writes.push([op, body.values]);};
    sandbox.reviewAction = async () => null;
    await button(box, "この行を承認").onclick();
    assert.equal(writes.length, 0);
    sandbox.reviewAction = async ({controls}) => {
      const until = controls[0].querySelector("input");
      assert.equal(until.min, row.effective_from);
      until.value = "2026-06-30";
      return true;
    };
    await button(box, "この行を承認").onclick();
    assert.equal(writes[0][1].effective_from, "2026-06-01");
    assert.equal(writes[0][1].effective_until, "2026-06-30");
    sandbox.reviewAction = async ({controls}) => {
      assert.equal(controls.length, 0);
      return true;
    };
    Object.assign(row, {state: "approved", decision_id: 1, decision: {effective_until: ""}});
    await button(box, "点検表を更新する").onclick();
    await button(box, "この行を停止").onclick();
    assert.equal(writes[1][1].state, "stopped");
    assert.equal(writes[1][1].expected_decision_id, 1);
  } finally {
    Object.assign(sandbox, prior);
    Object.assign(hc, model);
  }
}

async function checkReportMaterialsIdentity() {
  const run = source => vm.runInContext(source, sandbox);
  const hc = run("hc"), previous = {...hc}, prior = sandbox.api, turn = run("scopeRequest");
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {patient: 3, actor: 1, scope: "all"});
    const record = {patient_id: 3, visit_id: 40, record_id: 70, status: "confirmed"};
    for (const change of ["patient", "visit", "actor", "scope"]) {
      hc.actor = 1;
      sandbox.api = async path => {
        if (path === "hc/pharmacy/visit-records") return {records: [record]};
        assert.equal(path, "hc/pharmacy/visit-report-materials");
        if (change === "actor") hc.actor = 2;
        if (change === "scope") run("++scopeRequest");
        return {record: {...record, patient_id: change === "patient" ? 4 : 3}, visit: {visit_id: change === "visit" ? 41 : 40},
          recipients: [{organization: "対象外の合成事業所"}]};
      };
      const box = sandbox.visitReportMaker({patientId: 3, visitId: 40});
      host.replaceChildren(box);
      await settle();
      assert.doesNotMatch(content(box), /対象外の合成事業所/);
      assert.match(content(box), change === "actor" || change === "scope" ? /開き直してください/ : /選んだ訪問記録と合いません/);
    }
    let retry;
    sandbox.api = async () => ({from: "2026-06-10", to: "2026-06-10", items: []});
    const results = [{relation: "physician", organization_id: 1, document_id: 10, state: "kept", status: "confirmed", problems: ["evidence_corrected"]},
      {relation: "caremanager", organization_id: 2, document_id: 11, state: "failed", code: "version_conflict", attempted: false}];
    const shown = sandbox.visitReportResults(3, results, [], () => {}, {visit_id: 40, visit_date: "2026-06-10"},
      (notice, failed) => {retry = {notice, failed};});
    host.replaceChildren(shown.node);
    await settle();
    assert.match(content(host), /本文は未着手/);
    assert.match(content(host), /元の記録が変わりました/);
    assert.doesNotMatch(content(host), /作っている途中/);
    await button(host, "最新の材料で続きを作る").onclick();
    assert.match(retry.notice, /ケアマネジャー/);
    assert.match(retry.notice, /すべての宛先/);
    assert.equal(retry.failed.length, 1);
    assert.equal(retry.failed[0], results[1]);
  } finally {
    host.remove();
    sandbox.api = prior;
    Object.assign(hc, previous);
    run(`scopeRequest = ${turn}`);
  }
}

// Reject only after the recipients and the sibling paper have reached the screen.
async function batchDenial(route, failure, {move = null, ordinary = false, firstFails = false, firstSaved = false, print = false} = {}) {
  const hc = vm.runInContext("hc", sandbox), previous = {...hc};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const page = document.createElement("div"), paper = document.createElement("div");
  const denied = [], sent = [];
  const draft = !print && ["hc/document", "hc/document-review", "document.confirm"].includes(route);
  const recipients = firstSaved ? ["physician", "caremanager", "physician"] : ["physician", "caremanager"];
  const rows = recipients.map((recipient_kind, i) => ({
    visit_id: 40, patient_id: 3, document_id: 401 + i, recipient_kind, organization_id: 5 + i, contact_id: null,
    recipient: "合成宛先" + i, version: 2, status: draft ? "draft" : "confirmed", confirmed_version: draft ? 0 : 1,
    digest: "a".repeat(64)}));
  let armed = false;
  const reject = async (path, id) => {
    if (!armed || route !== path) return;
    if (firstFails && id === 401) throw new Error("合成の一時的な失敗");
    if (firstFails) await settle();
    if (move) Object.assign(hc, move);
    throw failure;
  };
  try {
    Object.assign(hc, {patient: 3, actor: 1, page, scope: "all", readOnly: false,
      staff: [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}],
      meta: {...hc.meta, write_level: "clinical_confirm"}});
    sandbox.api = async (path, params) => {
      await reject(path, params.id);
      if (path === "hc/pharmacy/report-status") return {from: params.from, to: params.to, items: rows};
      if (path === "hc/document-provisions") return {methods: {hand: "手渡し"}};
      if (path === "hc/document-review") return {issues: [], notices: [], digest: "b".repeat(64)};
      assert.ok(["hc/document", "hc/document-version"].includes(path));
      const row = rows.find(r => r.document_id === params.id);
      return {record: {...row, kind: "pharmacy.visit_report", form: [], values: {}, generated: true,
        recipient: {relation: row.recipient_kind, organization_id: row.organization_id, contact_id: null},
        header: {patient: {name: "合成患者"}, recipient: {organization: row.recipient}},
        ...(draft ? {} : {current: true})}};
    };
    sandbox.hcPost = async (path, body) => {
      sent.push(firstSaved ? body.id : path);
      if (firstSaved && body.id === 401) {
        rows[0] = {...rows[0], status: "confirmed", confirmed_version: 1,
          ...(draft ? {version: 3} : {provided_on: body.values.provided_on})};
        return {record: rows[0]};
      }
      await reject(path, body.id);
      throw new Error("unexpected write");
    };
    sandbox.reviewAction = async () => true;
    const box = sandbox.visitReportSet({patientId: 3, visitId: 40, visitDate: "2026-06-10", onDenied: error => {
      denied.push(error);
      page.replaceChildren("閲覧範囲を確認してください。");
    }});
    paper.textContent = "合成の書面";
    page.append(paper, box);
    document.body.append(page);
    await settle();
    assert.match(content(page), /合成宛先0/);
    armed = true;
    if (route === "hc/pharmacy/report-status") await box.refresh();
    else if (draft) await button(box, `確定前に確認（${rows.length}通）`).onclick();
    else if (print) await button(box, "確定した2件をまとめて印刷").onclick();
    else {
      const sheet = box.querySelector(".document-provision-sheet");
      sheet.open = true;
      await sheet.ontoggle();
      if (route === "document.provided") {
        for (const input of sheet.querySelectorAll('[name="method"]')) {
          input.value = "hand";
          input.dispatchEvent({type: "change", bubbles: true});
        }
        if (firstSaved) {
          const days = sheet.querySelectorAll('[name="provided_on"]');
          days[1].value = "2026-06-11";
          days[2].value = "2026-06-12";
        }
        await sheet.querySelector("form").onsubmit({preventDefault() {}});
      }
    }
    await settle();
    if (firstSaved) {
      assert.deepEqual(denied, []);
      assert.deepEqual(sent, [401, 402], "leave the third recipient unsent");
      const stages = box.querySelectorAll(".visit-report-set-row");
      assert.match(content(stages[0]), draft ? /確定済み/ : /提供した（/);
      assert.match(content(box), draft ? /3通中1通の確定が完了/ : /3通中1通の提供記録が完了/);
      assert.match(content(box), /画面の接続情報が変わり[\s\S]*操作はまだ行っていません/);
      if (draft) assert.ok(button(box, "確定前に確認（2通）"));
      else {
        assert.deepEqual(Array.from(box.querySelectorAll('[name="method"]'), input => input.value), ["", "hand", "hand"]);
        assert.deepEqual(Array.from(box.querySelectorAll('[name="provided_on"]'), input => input.value).slice(1),
          ["2026-06-11", "2026-06-12"]);
        assert.ok(sandbox.hasEditors(box));
      }
    } else if (ordinary || move) {
      assert.deepEqual(denied, []);
      assert.match(content(page), /合成の書面/);
      if (ordinary) {
        if (failure.code === "screen_changed") {
          assert.deepEqual(sent, ["document.provided"]);
          assert.match(content(box), /画面の接続情報が変わり/);
        } else assert.deepEqual(sent, ["document.provided", "document.provided"]);
        assert.equal(box.querySelector('[name="method"]').value, "hand");
        assert.ok(sandbox.hasEditors(box));
      }
    } else {
      assert.deepEqual(denied, [failure], route);
      assert.doesNotMatch(content(page), /合成宛先|合成の書面/);
      assert.deepEqual(sent, route.startsWith("hc/") ? [] : [route], "another recipient cannot follow a denial");
      await box.refresh();
      assert.doesNotMatch(content(box), /合成宛先/);
    }
  } finally {
    page.remove();
    sandbox.hasEditors(page);
    Object.assign(sandbox, saved);
    Object.assign(hc, previous);
  }
}

async function checkReportBatchReadAccess() {
  await batchDenial("hc/pharmacy/report-status", {code: "project_not_allowed"});
  await batchDenial("hc/document", {code: "project_not_allowed"});
  await batchDenial("hc/document-review", {status: 401});
  await batchDenial("hc/document-review", {status: 403}, {firstFails: true});
  await batchDenial("hc/document-provisions", {status: 403});
  await batchDenial("hc/document-version", {code: "bad_scope"}, {print: true});
  await batchDenial("hc/document-review", {status: 403}, {print: true});
}

async function checkReportBatchWriteAccess() {
  await batchDenial("document.confirm", {code: "project_not_allowed"});
  await batchDenial("document.provided", {status: 403});
  for (const route of ["document.confirm", "document.provided"]) {
    await batchDenial(route, {status: 403, code: "screen_changed"}, {firstSaved: true});
  }
  await batchDenial("document.output-bundle", {code: "project_not_allowed"}, {print: true});
  for (const code of ["auth_required", "pharmacist_required", "not_qualified", "screen_changed"]) {
    await batchDenial("document.provided", {status: 403, code}, {ordinary: true});
  }
}

async function checkReportBatchLateDenial() {
  await batchDenial("hc/document-review", {status: 401}, {move: {actor: 2}});
  await batchDenial("document.confirm", {status: 403}, {move: {patient: 4}});
  await batchDenial("hc/document-provisions", {status: 403}, {move: {actor: 2}});
  await batchDenial("document.provided", {code: "bad_scope"}, {move: {scope: "mine"}});
  await batchDenial("hc/document-version", {status: 401}, {move: {patient: 4}, print: true});
}

module.exports = [whenPharmacy(collected("1417 checkReportChecklist", checkReportChecklist)),
  whenPharmacy(collected("checkReportBatchReadAccess", checkReportBatchReadAccess)),
  whenPharmacy(collected("checkReportBatchWriteAccess", checkReportBatchWriteAccess)),
  whenPharmacy(collected("checkReportBatchLateDenial", checkReportBatchLateDenial)),
  whenPharmacy(collected("1416 checkReportMaterialsIdentity", checkReportMaterialsIdentity))];
