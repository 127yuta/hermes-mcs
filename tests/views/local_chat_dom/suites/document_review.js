"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, tick, storageUses} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const version = id => ({document_id: id, patient_id: 3, kind: "nursing.note", status: "confirmed",
  confirmed_version: 1, version: 4, digest: "合成の版", current: true, form: [{item: "memo", label: "所見"}],
  values: {memo: "合成の所見"}, header: {patient: {name: "合成 花子"}, recipient: {organization: "合成医院"}}});
const check = (...issues) => ({digest: "a".repeat(64), notices: [], unread_dates: 0, issues});
const amount = {kind: "amount", item: "memo", found: "10mg", against: "5mg"};
const row = {kind: "required", row: "K2", found: "報告の記録が見つかりません。", against: "提供方法",
  choices: [["meeting", "サービス担当者会議で伝えた"], ["no_plan", "ケアプランが無い"]]};

async function withChecks(test) {
  const hc = vm.runInContext("hc", sandbox);
  const prior = {actor: hc.actor, patient: hc.patient, scope: hc.scope, meta: hc.meta};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, ResizeObserver: sandbox.ResizeObserver,
    showPrintPreview: sandbox.showPrintPreview, innerWidth: sandbox.innerWidth};
  const proto = Element.prototype, oldShow = proto.showModal, oldClose = proto.close;
  const focused = document.activeElement, uses = storageUses.length;
  const host = document.createElement("div");
  document.body.append(host);
  const h = {host, posts: [], printed: [], read: () => check(), dialog: null};
  try {
    Object.assign(hc, {actor: 1, patient: 3, scope: "all", meta: {drafters: {"nursing.note": "合成の記録書"}}});
    sandbox.innerWidth = 375;
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    proto.showModal = function() {this.open = true; h.dialog = this;};
    proto.close = function() {this.open = false; this.onclose?.();};
    sandbox.api = async (path, params) => {
      if (path === "hc/document-version") return {record: version(params.id)};
      assert.equal(path, "hc/document-review");
      if (h.draft) {
        assert.equal(params.expected_version, 4);
        assert.ok(!Object.hasOwn(params, "confirmed_version"));
      } else assert.equal(params.confirmed_version, 1);
      return h.read(params.id);
    };
    sandbox.hcPost = async (op, body) => {
      h.posts.push([op, JSON.parse(JSON.stringify(body))]);
      if (h.refuse) throw Object.assign(new Error(), {code: h.refuse, fields: []});
      const printed = id => ({...version(id), output_id: id});
      return body.documents ? {records: body.documents.map(v => printed(v.id))} : {record: printed(body.id)};
    };
    sandbox.showPrintPreview = (title, trigger, ...papers) => h.printed.push(papers);
    h.start = async bundle => {
      const box = bundle ? sandbox.documentBundlePrint([version(12), version(13)], {load() {}}) :
        sandbox.documentPrint(version(12));
      host.append(box);
      await tick();
      return button(box, bundle ? "確定した2件をまとめて印刷" : "印刷内容を確認");
    };
    h.submit = () => h.dialog.querySelector("form").onsubmit({preventDefault() {}});
    await test(h);
    assert.equal(storageUses.length, uses);
  } finally {
    if (h.dialog?.open) h.dialog.close();
    h.dialog?.remove();
    host.remove();
    Object.assign(hc, prior);
    Object.assign(sandbox, saved);
    proto.showModal = oldShow; proto.close = oldClose;
    document.activeElement = focused;
  }
}

const careLink = "ケアマネジャーの宛先欄へ", doctorLink = "主治医の宛先欄へ";
async function withMissingRecipient(test, {readOnly = false, open = true, lost = false} = {}) {
  await withChecks(async h => {
    const hc = vm.runInContext("hc", sandbox), kind = "pharmacy.visit_report";
    const was = {staff: hc.staff, readOnly: hc.readOnly, editorDrafts: hc.editorDrafts};
    const visit = {patient_id: 3, visit_id: 40, visit_date: "2026-06-10", visit_created_at: 123.25,
      visit_status: "done", record_id: 70, status: "confirmed", version: 3, visit_version: 5};
    const other = {...visit, visit_id: 41, visit_created_at: 113.125, record_id: 71};
    const record = {...version(12), kind, visit_id: visit.visit_id};
    const current = () => true;
    current.workTarget = {patient: 3, visit: 41, created: other.visit_created_at, section: "reports", current};
    Object.assign(h, {current, hc, record, reads: [], records: [other, visit],
      issue: {...row, row: "M8", item: "recipient", visit_created_at: visit.visit_created_at, missing_recipients: ["caremanager"]},
      recipients: [{relation: "physician", organization_id: 5, organization: "合成医院", selected: true},
        {relation: "caremanager", organization_id: 6, contact_id: 9, organization: "合成居宅", selected: false}]});
    h.read = () => check(h.issue);
    const api = sandbox.api;
    sandbox.api = async (path, params) => {
      if (path === "hc/documents") return {documents: []};
      if (path === "hc/organizations") return {items: []};
      if (path === "hc/document-version") return {record};
      if (path !== "hc/pharmacy/visit-report-materials") return api(path, params);
      h.reads.push(params.record_id);
      const chosen = h.records.find(r => r.record_id === params.record_id);
      // An answer may already have been assembled when another terminal changes the contact.
      const answer = structuredClone({record: chosen, visit: {visit_id: chosen.visit_id, visit_date: chosen.visit_date,
        kind: "pharmacy.transition_initial", version: 5, created_at: chosen.visit_created_at, status: "done"},
        recipients: h.recipients, blockers: [], prescriptions: {items: []}});
      await h.pending;
      if (h.readError) throw h.readError;
      return answer;
    };
    try {
      hc.readOnly = readOnly;
      hc.editorDrafts = false;
      hc.staff = [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}];
      hc.meta = {...hc.meta, documents: {[kind]: [1]}, open_documents: open ? [kind] : [],
        write_level: readOnly ? "read_only" : "clinical_confirm", visit_kinds: {"pharmacy.transition_initial": "在宅移行の初期"}};
      const {node} = sandbox.pharmacyReports(3, current, async () => {
        await h.recordRead;
        return {records: structuredClone(h.records)};
      }, async () => ({reports: []}));
      h.host.append(node);
      await node.registerReady;
      h.page = node.querySelector(".report-workspace");
      h.draw = async overrides => {
        h.panel?.remove();
        h.panel = sandbox.documentPrint({...record, ...overrides});
        h.page.append(h.panel);
        await tick();
      };
      h.jump = (label = careLink) => {
        const link = button(h.panel, label);
        link.focus();
        return link.onclick();
      };
      await h.draw();
      if (lost) h.refuse = "outcome_unknown";
      await test(h);
      assert.equal(current.workTarget.visit, 41, "only a successful preparation can change the chart selection");
      assert.deepEqual(h.posts.map(([op, body]) => [op, body.record_id]), lost ? [["pharmacy/visit-report.prepare", 71]] : []);
      assert.deepEqual(h.printed, []);
    } finally {
      for (const control of sandbox.editingControls(h.host)) sandbox.trackEditor(control, false);
      Object.assign(hc, was);
    }
  });
}

async function checkMissingReportRecipients() {
  await withMissingRecipient(async h => {
    assert.deepEqual(h.reads, []);
    assert.ok(!button(h.panel, doctorLink));
    await h.jump();
    const [doctor, care] = h.page.querySelectorAll('[name="recipient"]');
    assert.equal(document.activeElement, care);
    assert.equal(care.value, "caremanager");
    assert.equal(h.page.querySelector('[name="record_id"]').value, "70");
    assert.deepEqual([doctor.checked, care.checked], [true, false]);
    const text = h.page.querySelector('[name="key_message"]');
    text.value = "入力途中の合成の文";
    text.dispatchEvent({type: "input", bubbles: true});
    button(h.page, "＋ 訪問の報告書を作る").click();
    h.issue.missing_recipients = ["physician", "caremanager", "constructor"];
    await h.draw();
    assert.equal(h.panel.querySelector(".document-check").querySelectorAll("button").length, 2);
    await h.jump(doctorLink);
    assert.equal(document.activeElement, doctor);
    assert.equal(h.page.querySelector('[name="key_message"]').value, text.value);
    assert.deepEqual(h.reads, [70, 70], "recheck the retained form without replacing it");
    const review = vm.runInContext("documentReview", sandbox);
    const request = review.withChecks(h.record, h.read(), {body: {}, review: {controls: []}});
    const controls = document.createElement("div");
    controls.append(...request.review.controls);
    assert.equal(controls.querySelectorAll("select").length, 1);
    assert.ok(!button(controls, careLink));
  });
  await withMissingRecipient(async h => {
    let release;
    h.recordRead = new Promise(resolve => {release = resolve;});
    button(h.page, "＋ 訪問の報告書を作る").click();
    const moving = h.jump();
    release();
    await moving;
    assert.deepEqual(h.reads, [70]);
    assert.equal(document.activeElement.value, "caremanager");
    assert.equal(h.page.querySelector('[name="record_id"]').value, "70");
  });
  await withMissingRecipient(async h => {
    button(h.page, "＋ 訪問の報告書を作る").click();
    await tick();
    const key = h.page.querySelector('[name="key_message"]');
    key.value = "別の訪問で入力中";
    key.dispatchEvent({type: "input", bubbles: true});
    await h.jump();
    assert.deepEqual(h.reads, [71]);
    assert.equal(h.page.querySelector('[name="key_message"]'), key);
    assert.equal(key.value, "別の訪問で入力中");
    assert.match(content(h.panel), /宛先欄を開けません/);
    key.value = "";
    key.dispatchEvent({type: "input", bubbles: true});
    await h.jump();
    assert.deepEqual(h.reads, [71, 70]);
    assert.equal(document.activeElement.value, "caremanager");
  });
}

async function checkReportRecipientRecheck() {
  for (const change of [
    h => {h.recipients[1].organization_id++;},
    h => {h.recipients[1].contact_id++;},
    h => h.recipients.pop(),
    h => h.recipients.push({...h.recipients[1], contact_id: 11}),
    h => {h.records[1].patient_id++;},
    h => {h.records[1].version++;},
    h => {h.readError = new Error("合成の読込失敗");},
  ]) await withMissingRecipient(async h => {
    await h.jump();
    const entry = document.activeElement, message = h.page.querySelector('[name="key_message"]');
    message.value = "合成の未保存の入力";
    message.dispatchEvent({type: "input", bubbles: true});
    entry.checked = true;
    entry.dispatchEvent({type: "change", bubbles: true});
    change(h);
    await h.draw();
    await h.jump();
    assert.deepEqual(h.reads, [70, 70]);
    assert.equal(document.activeElement, button(h.panel, careLink));
    assert.match(content(h.panel), /宛先欄を開けません/);
    assert.equal(h.page.querySelector('[name="key_message"]'), message);
    assert.equal(message.value, "合成の未保存の入力");
    assert.ok(entry.checked && h.page.contains(entry));
  });
  await withMissingRecipient(async h => {
    await h.jump();
    h.readError = {code: "project_not_allowed"};
    await h.jump();
    assert.equal(h.page.querySelector(".visit-report-make"), null);
  });
}

async function checkReportRecipientUnknownOutcome() {
  await withMissingRecipient(async h => {
    button(h.page, "＋ 訪問の報告書を作る").click();
    await tick();
    await h.page.querySelector(".visit-report-form").onsubmit({preventDefault() {}});
    const again = button(h.page, "作成状況を更新する");
    assert.ok(again);
    await h.jump();
    assert.deepEqual(h.reads, [71]);
    assert.equal(h.page.querySelector('[name="record_id"]').value, "71");
    assert.equal(button(h.page, "作成状況を更新する"), again);
    await again.onclick();
    assert.deepEqual(h.reads, [71, 71]);
  }, {lost: true});
}

async function followPendingReportSelection(h, change) {
  button(h.page, "＋ 訪問の報告書を作る").click();
  await tick();
  let release;
  h.pending = new Promise(resolve => {release = resolve;});
  const select = h.page.querySelector('[name="record_id"]');
  select.value = "70";
  const selection = select.onchange();
  await tick();
  assert.deepEqual(h.reads, [71, 70]);
  if (change) {
    change(h.recipients[1]);
    await h.draw();
  }
  const moving = h.jump();
  await tick();
  assert.doesNotMatch(content(h.panel), /宛先欄を開けません/);
  release();
  await Promise.all([selection, moving]);
}

async function checkReportRecipientPendingRecheck() {
  for (const change of [
    entry => {entry.contact_id++;},
    entry => {entry.organization_id++; entry.contact_id++;},
  ]) await withMissingRecipient(async h => {
    await followPendingReportSelection(h, change);
    assert.equal(document.activeElement, button(h.panel, careLink));
    assert.match(content(h.panel), /現在の宛先と照合できません/);
    assert.deepEqual(h.reads, [71, 70, 70]);
  });
}

async function checkReportRecipientPendingSelection() {
  await withMissingRecipient(async h => {
    await followPendingReportSelection(h);
    assert.deepEqual(h.reads, [71, 70, 70]);
    assert.equal(document.activeElement, h.page.querySelectorAll('[name="recipient"]')[1]);
    assert.equal(document.activeElement.value, "caremanager");
  });
  await withMissingRecipient(async h => {
    await h.jump();
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    const moving = h.jump();
    await tick();
    const select = h.page.querySelector('[name="record_id"]');
    select.focus();
    select.value = "71";
    await select.onchange();
    release();
    await moving;
    await tick();
    assert.deepEqual(h.reads, [70, 70, 71]);
    assert.equal(select.value, "71");
    assert.equal(document.activeElement, select);
  });
}

async function checkMissingReportRecipientGuards() {
  await withMissingRecipient(async h => {
    h.recipients[1].document = {document_id: 20, remove_references_first: true};
    await h.jump();
    assert.equal(document.activeElement, h.page.querySelectorAll(".visit-report-recipient")[1]);
    assert.match(content(document.activeElement), /前の担当者/);
  });
  await withMissingRecipient(async h => {
    for (const invalid of [{current: false}, {visit_created_at: 200}, {visit_id: null}, {patient_id: 4}]) {
      await h.draw(invalid);
      assert.ok(!button(h.panel, careLink));
    }
    assert.deepEqual(h.reads, []);
  });
  for (const options of [{readOnly: true}, {open: false}]) await withMissingRecipient(async h => {
    assert.ok(!button(h.panel, careLink));
    assert.deepEqual(h.reads, []);
  }, options);
  for (const setup of [
    h => {h.records[1].patient_id = 4;},
    h => {h.records[1].visit_created_at++;},
    h => {h.records[1].visit_status = "cancelled";},
    h => h.records.push({...h.records[1], record_id: 72}),
    h => h.recipients.pop(),
    h => h.recipients.push({...h.recipients[1], organization_id: 7}),
  ]) await withMissingRecipient(async h => {
    setup(h);
    await h.jump();
    assert.equal(document.activeElement, button(h.panel, careLink));
    assert.match(content(h.panel), /宛先欄を開けません/);
    assert.ok(!h.reads.includes(71));
  });
  for (const invalidate of [h => {h.hc.patient = 4;}, h => {h.hc.actor = 2;},
    h => {h.hc.meta.write_level = "read_only";}, h => button(h.panel, "印刷内容を確認").focus()]) {
    await withMissingRecipient(async h => {
      let release;
      h.pending = new Promise(resolve => {release = resolve;});
      const moving = h.jump();
      await tick();
      assert.deepEqual(h.reads, [70]);
      invalidate(h);
      const active = document.activeElement;
      release();
      await moving;
      assert.equal(document.activeElement, active);
    });
  }
}

async function checkDocumentReviewAnswers() {
  await withChecks(async h => {
    h.read = () => check(amount, {...amount, found: "7日分"}, {...row, item: "memo"});
    const trigger = await h.start();
    assert.match(content(h.host), /10mg[\s\S]*5mg/);
    const detail = h.host.querySelector(".document-checks").querySelector("details");
    assert.match(content(detail.querySelector("summary")), /確定版の「所見」を見る/);
    assert.equal(content(detail.querySelector(".document-value")), "合成の所見");
    const cancel = trigger.onclick(); await tick();
    assert.ok([...h.dialog.querySelectorAll(".document-check")].every(group => !group.querySelector("details")));
    h.dialog.onkeydown({key: "Escape", stopPropagation() {}});
    h.dialog.close(); // the native default of Escape
    await cancel;
    assert.equal(document.activeElement, trigger);
    const pending = trigger.onclick(); await tick();
    assert.equal(h.dialog.querySelectorAll("input").length, 1);
    assert.doesNotMatch(content(h.dialog), /問題なし|適合|算定/);
    assert.match(content(h.dialog), /サービス担当者会議で伝えた/);
    h.submit();
    assert.equal(h.dialog.open, true);
    h.dialog.querySelector("input").checked = true;
    h.submit();
    assert.equal(h.posts.length, 0);
    h.dialog.querySelector("select").value = "meeting";
    h.submit(); await pending;
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].expected_check, "a".repeat(64));
    assert.deepEqual(h.posts[0][1].checked, {kinds: ["amount"], rows: {K2: "meeting"}});
    assert.doesNotMatch(content(h.printed[0][0]), /10mg|提供方法/);
  });
}

async function checkDocumentReviewRetryAndConflict() {
  await withChecks(async h => {
    h.read = () => {throw new Error();};
    const trigger = await h.start();
    assert.match(content(h.host), /点検を読み込めません/);
    await trigger.onclick();
    assert.equal(h.dialog, null);
    h.read = () => check();
    await button(h.host, "もう一度読み込む").onclick();
    assert.equal(h.host.querySelector(".document-checks").children.length, 0);
    const pending = trigger.onclick(); await tick();
    assert.equal(h.dialog.querySelector(".document-check"), null);
    h.read = () => check(amount);
    h.refuse = "check_required";
    h.submit(); await pending;
    assert.equal(h.posts[0][1].expected_check, "a".repeat(64));
    assert.match(content(h.host), /出力していません[\s\S]*10mg/);
    const again = trigger.onclick(); await tick();
    h.dialog.querySelector("input").checked = true;
    h.refuse = "version_conflict";
    h.read = () => check({...amount, found: "20mg"});
    h.submit(); await again;
    assert.match(content(h.host), /20mg/);
    assert.equal(h.printed.length, 0);
  });
}

async function checkBundleNamesExcludedDocuments() {
  await withChecks(async h => {
    h.read = () => check(amount);
    const trigger = await h.start(true);
    await trigger.onclick();
    assert.match(content(h.host), /合成の記録書[\s\S]*文書 12[\s\S]*文書 13/);
    assert.equal(h.posts.length, 0);
    h.read = id => id === 13 ? check(row) : check();
    const pending = trigger.onclick(); await tick();
    assert.match(content(h.dialog), /今回印刷しない文書[\s\S]*合成の記録書[\s\S]*文書 13/);
    assert.ok(button(h.dialog, "残り1件を記録して印刷画面へ"));
    h.submit(); await pending;
    assert.deepEqual(h.posts[0][1].documents.map(v => v.id), [12]);
    assert.equal(h.printed[0].length, 1);
    assert.equal(h.posts[0][1].documents[0].expected_check, "a".repeat(64));
  });
}

async function checkOutputReceiptAndRetry() {
  await withChecks(async h => {
    const hc = vm.runInContext("hc", sandbox);
    hc.meta.request_key_ops = ["document.output"];
    const old = sandbox.newRequestKey;
    try {
      sandbox.newRequestKey = () => "synthetic-request";
      const trigger = await h.start();
      h.refuse = "output_already_recorded";
      const pending = trigger.onclick(); await tick();
      h.submit(); await pending;
      assert.match(h.posts[0][1].request_key, /^\d{13}-synthetic-request$/);
      assert.equal(h.printed.length, 0);
      assert.ok(button(h.host, "画面を更新する"));
      await trigger.onclick();
      assert.equal(h.posts.length, 1);
    } finally {sandbox.newRequestKey = old;}
  });
}

async function checkDraftPosition() {
  await withChecks(async h => {
    h.draft = true;
    const review = vm.runInContext("documentReview", sandbox);
    const record = {...version(12), status: "correcting", values: {memo: "別の行\n💊朝10mgを服用"}};
    delete record.current;
    let reads = 0;
    h.read = () => {reads++; return check({...amount, start: 6, end: 10}, {...row, item: "memo"});};
    const panel = review.draft(record, () => true);
    h.host.append(panel);
    await tick();
    assert.equal(reads, 1);
    assert.equal(panel.querySelector("mark").textContent, "10mg");
    assert.match(content(panel), /2行目　💊朝[\s\S]*10mg[\s\S]*を服用/);
    assert.doesNotMatch(content(panel), /別の行|確定版の「所見」を見る/);
    h.read = () => check();
    const blank = review.draft(record, () => true);
    h.host.append(blank);
    await tick();
    assert.equal(blank.children.length, 0);
    assert.equal(h.posts.length, 0);
  });
}

async function checkDraftReviewGuidance() {
  await withChecks(async h => {
    h.draft = true;
    const review = vm.runInContext("documentReview", sandbox);
    const record = {...version(12), status: "draft", confirmed_version: 0};
    delete record.current;
    const notice = "報告の点検表は未点検です。確定後に確認できます。";
    for (const issues of [[], [amount]]) {
      h.read = () => ({...check(...issues), notices: [notice], unread_dates: 2});
      const panel = review.draft(record, () => true);
      h.host.append(panel);
      await tick();
      assert.equal(panel.getAttribute("aria-live"), "polite");
      assert.equal(content(panel).split(notice).length, 2);
      assert.match(content(panel), /読み取れなかった日付が2件/);
      assert.doesNotMatch(content(panel), /適合|問題なし|指摘[ は]*0件|算定/);
      assert.equal(panel.querySelectorAll("summary").length, issues.length);
      if (issues.length) assert.doesNotMatch(content(panel.querySelector("details")), /未点検|読み取れなかった/);
    }
    assert.equal(h.posts.length, 0);
  });
}

async function checkMissingReportFields() {
  await withChecks(async h => {
    const review = vm.runInContext("documentReview", sandbox);
    const record = {...version(12), form: [{item: "request_on", label: "依頼の日"},
      {item: "request_note", label: "依頼の内容"}, {item: "internal", label: "書面にない欄", paper: "none"}],
      values: {request_on: "", request_note: "合成の確定原文", internal: "非表示の合成値"}};
    const issue = {...row, row: "M5", item: "request_on", missing_items: ["request_on", "request_note"],
      found: "依頼の日・依頼の内容が未記入です。", against: "緊急訪問の依頼を確認", choices: [["proceed", "このまま出力する"]]};
    const result = check(issue);
    h.host.append(...review.details(record, result));
    assert.deepEqual(Array.from(h.host.querySelectorAll("summary"), content),
      ["確定版の「依頼の日」を見る", "確定版の「依頼の内容」を見る"]);
    assert.match(content(h.host), /未記入[\s\S]*合成の確定原文/);
    assert.doesNotMatch(content(h.host), /依頼の日　依頼の日/);
    h.host.replaceChildren(...review.details(record, check({...issue, missing_items: ["request_on", "internal", "unknown"]})));
    assert.equal(h.host.querySelectorAll("summary").length, 1);
    assert.doesNotMatch(content(h.host), /書面にない欄|非表示の合成値/);
    const request = review.withChecks(record, result, {body: {}, review: {controls: []}});
    h.host.replaceChildren(...request.review.controls);
    assert.equal(h.host.querySelectorAll("select").length, 1);
    assert.equal(h.host.querySelectorAll("details").length, 0);
    const problems = {show: items => items.length > 0};
    assert.equal(request.review.collect(problems), null);
    h.host.querySelector("select").value = "proceed";
    const answer = request.body(request.review.collect(problems));
    assert.equal(answer.expected_check, result.digest);
    assert.deepEqual({...answer.checked.rows}, {M5: "proceed"});
    assert.equal(h.posts.length, 0);
  });
}

async function checkScheduleBeforeIssue() {
  await withChecks(async h => {
    const review = vm.runInContext("documentReview", sandbox);
    const row = {visit_id: 2, date: "2026-10-01", time_band: "午前", cancelled: false};
    const shown = {recipient: {name: "合成の施設", active: true}, revision: "old", schedule: [row]};
    const request = {body: {scope: "all", month: "2026-10", recipient_id: 1, recipient_type: "facility"}};
    assert.equal(await review.schedule(shown, h.host, request, async () => shown), request);
    assert.equal(h.host.children.length, 0);
    const fresh = {...shown, revision: "new", schedule: [{...row, visit_id: 3}, {...row, date: "2026-10-02"}]};
    const refused = await review.schedule(shown, h.host, request, async () => fresh);
    assert.equal(refused.stale, true);
    assert.match(content(h.host), /1行目.*10\/1[\s\S]*台帳.*10\/2/);
    h.host.replaceChildren();
    const renamed = {...shown, revision: "renamed", recipient: {name: "合成の新施設", active: true}};
    assert.equal((await review.schedule(shown, h.host, request, async () => renamed)).stale, true);
    assert.match(content(h.host), /合成の施設[\s\S]*台帳の宛先　合成の新施設/);
    h.host.replaceChildren();
    const revised = await review.schedule(shown, h.host, request, async () => ({...shown, revision: "new"}));
    assert.equal(revised.stale, true);
    const partial = await review.schedule(shown, h.host, request, async () => ({...fresh, partial: true}));
    assert.equal(partial.stale, true);
    assert.equal(h.host.children.length, 0);
    assert.equal(h.posts.length, 0);
  });
}

async function checkRecipientOutputPrecheckFlow() {
  await withChecks(async h => {
    const hc = vm.runInContext("hc", sandbox);
    const saved = {enabled: hc.enabled, resident: hc.resident, user: hc.user,
      window: sandbox.window, showNotice: sandbox.showNotice};
    const digest1 = "b".repeat(64), digest2 = "c".repeat(64);
    const row = {visit_id: 2, date: "2026-10-01", time_band: "午前", cancelled: false, staff: "合成 職員"};
    const reviewData = (digest, issues) => ({output_kind: "schedule-patient", digest, issues, notices: ["中止の予定 1件を含みます。"],
      unread_dates: 0, table: 0, v: 2});
    const baseData = {recipient: {name: "合成 花子", active: 1}, fields: ["date", "time_band", "kind", "staff"],
      schedule: [row], handovers: [], revision: "rev-1", issued_at: 1000, issue_changed: true,
      review: reviewData(digest1, [{kind: "source_changed", item: "", start: 0, end: 0,
        found: "前回発行または受け渡し後に予定が変わっています。", against: "前回の予定表"}])};
    let fresh = baseData;
    try {
      Object.assign(hc, {enabled: true, resident: true, user: {staff_id: 1}});
      hc.meta = {...hc.meta, record_actions: {"core.output": {new: ["output"], issued: ["output"]}}};
      sandbox.window = {print() {}};
      sandbox.showNotice = () => {};
      sandbox.showPrintPreview = (...args) => {h.printed.push(args); return null;};
      sandbox.api = async (path) => {
        assert.equal(path, "hc/recipient-schedule");
        return fresh;
      };
      sandbox.hcPost = async (op, body) => {
        h.posts.push([op, JSON.parse(JSON.stringify(body))]);
        return {issued: {month: "2026-10", rows: [row], fields: baseData.fields}};
      };
      const view = document.createElement("div");
      h.host.append(view);
      sandbox.buildRecipientOutput(view, {recipient_type: "patient", recipient_id: 3, month: "2026-10", name: "合成 花子"},
        baseData, () => {});
      assert.match(content(view), /前回発行または受け渡し後に予定が変わっています/);
      assert.match(content(view), /中止の予定 1件を含みます/);

      // A stale review digest during re-check stops issuing and locks controls until reload.
      fresh = {...baseData, review: reviewData(digest2, [{kind: "party", item: "recipient.name", start: 0, end: 5,
        found: "合成 花子", against: "同じ氏名の別の患者が同じ月に予定されています"}])};
      await button(view, "印刷内容を確認").onclick();
      assert.equal(h.posts.length, 0);
      assert.match(content(view), /予定表の照合結果が変わりました。発行していません/);
      assert.match(content(view), /同じ氏名の別の患者/);
      assert.ok(button(view, "画面を更新する"), "stale precheck locks issuing and offers reload");

      // After refreshing the view with a current review, confirming the issue sends expected_check + checked.
      fresh = baseData;
      sandbox.buildRecipientOutput(view, {recipient_type: "patient", recipient_id: 3, month: "2026-10", name: "合成 花子"},
        baseData, () => {});
      const pending = button(view, "印刷内容を確認").onclick(); await tick();
      assert.equal(h.dialog.open, true);
      h.submit();
      assert.equal(h.posts.length, 0, "cannot issue before confirming the precheck item");
      h.dialog.querySelector("input").checked = true;
      h.submit(); await pending;
      assert.equal(h.posts.length, 1);
      assert.equal(h.posts[0][0], "recipient-schedule.issue");
      assert.equal(h.posts[0][1].expected_check, digest1);
      assert.deepEqual(h.posts[0][1].checked, {kinds: ["source_changed"], rows: {}});
    } finally {
      Object.assign(hc, {enabled: saved.enabled, resident: saved.resident, user: saved.user});
      sandbox.window = saved.window;
      sandbox.showNotice = saved.showNotice;
    }
  });
}

async function checkDailyVisitsPrecheckFlow() {
  await withChecks(async h => {
    const saved = {printSheet: sandbox.printSheet};
    const digest = "d".repeat(64);
    const printed = [];
    try {
      sandbox.printSheet = (...args) => printed.push(args);
      sandbox.hcPost = async (op, body) => {
        h.posts.push([op, JSON.parse(JSON.stringify(body))]);
        if (body.preview) {
          return {report: "daily-visits", date: "2026-12-04", count: 2, review: {
            output_kind: "daily-visits", digest, unread_dates: 0, notices: [], table: 0, v: 2,
            issues: [{kind: "party", item: "patient", start: 0, end: 5, found: "合成 花子",
              against: "同じ氏名の患者が複数います（印刷・CSVに患者IDは入りません）"}],
          }};
        }
        if (!body.expected_check) throw Object.assign(new Error("check_required"), {code: "check_required"});
        if (h.refuse) throw Object.assign(new Error(h.refuse), {code: h.refuse});
        return {title: "その日の訪問の一覧", date: "2026-12-04", columns: ["時刻", "患者"], rows: [], count: 2};
      };
      const output = sandbox.dayOutputForm("2026-12-04");
      h.host.append(output.box);
      output.pick("all", "全員", [
        {visit_id: 1, version: 1, patient_id: 3, patient_name: "合成 花子"},
        {visit_id: 2, version: 1, patient_id: 4, patient_name: "合成　花子"},
      ]);
      await button(output.box, "印刷する").onclick();
      assert.equal(h.posts.length, 2);
      assert.equal(h.posts[1][1].preview, true);
      assert.match(content(output.box), /同じ氏名の患者が複数います/);
      const proceed = button(output.box, "確かめて印刷へ");
      proceed.onclick();
      assert.equal(h.posts.length, 2, "unchecked box blocks printing");
      assert.match(content(output.box), /確かめた項目に印を付けてください/);
      output.box.querySelector(".document-checks").querySelector("input").checked = true;
      proceed.onclick(); await tick();
      assert.equal(h.posts.length, 3);
      assert.equal(h.posts[2][1].expected_check, digest);
      assert.deepEqual(h.posts[2][1].checked, {kinds: ["party"], rows: {}});
      assert.equal(printed.length, 1);

      // Switching staff clears any open precheck panel.
      await button(output.box, "印刷する").onclick();
      assert.ok(button(output.box, "確かめて印刷へ"));
      output.pick(2, "合成 二", [{visit_id: 1, version: 1, patient_id: 3, patient_name: "合成 花子"}]);
      assert.equal(output.box.querySelector(".document-checks").children.length, 0);
    } finally {
      sandbox.printSheet = saved.printSheet;
    }
  });
}

async function checkUnjudgedVisitReportAndViewerLink() {
  await withChecks(async h => {
    const hc = vm.runInContext("hc", sandbox);
    const review = vm.runInContext("documentReview", sandbox);
    const opened = [];
    const oldModules = hc.modules;
    const oldStaff = hc.staff;
    const oldResident = hc.resident;
    try {
      h.draft = true;
      hc.modules = {...oldModules, pharmacy: {...(oldModules?.pharmacy || {}), openDocuments: pid => opened.push(pid)}};
      // 閲覧のみの非薬剤師でも、根拠なしの訪問報告書は「未判定」と既存文書検索導線を表示する
      hc.staff = [{staff_id: 1, active: true, name: "合成 事務", qualifications: ["core.clerk"]}];
      hc.resident = false;
      hc.meta = {...hc.meta, write_level: "read_only", modules: [{name: "pharmacy"}]};
      const noEvidence = {...version(21), kind: "pharmacy.visit_report", evidence: {}};
      const draftPanel = review.draft(noEvidence, () => true);
      h.host.append(draftPanel);
      await tick();
      assert.match(content(draftPanel), /未判定/);
      assert.match(content(draftPanel), /既存の文書検索/);
      button(draftPanel, "この患者の文書を探す").onclick();
      assert.deepEqual(opened, [3]);
      // 根拠あり文書でも閲覧権限職員には閲覧案内と文書検索導線を出す（書込みは発生しない）
      const withEvidence = {...version(22), kind: "pharmacy.visit_report",
        evidence: {prescription_changes: [["pharmacy.prescription", 5]]}};
      const viewerPanel = review.draft(withEvidence, () => true);
      h.host.append(viewerPanel);
      await tick();
      assert.match(content(viewerPanel), /処方・聞き取りとの照合（閲覧）/);
      button(viewerPanel, "この患者の文書を探す").onclick();
      assert.deepEqual(opened, [3, 3]);
      assert.equal(h.posts.length, 0);
    } finally {
      hc.modules = oldModules;
      hc.staff = oldStaff;
      hc.resident = oldResident;
    }
  });
}

module.exports = [
  collected("1417 checkDraftReviewGuidance", checkDraftReviewGuidance),
  collected("1417 checkMissingReportFields", checkMissingReportFields),
  whenPharmacy(collected("1417 checkMissingReportRecipients", checkMissingReportRecipients)),
  whenPharmacy(collected("1417 checkMissingReportRecipientGuards", checkMissingReportRecipientGuards)),
  whenPharmacy(collected("1417 checkReportRecipientRecheck", checkReportRecipientRecheck)),
  whenPharmacy(collected("1417 checkReportRecipientUnknownOutcome", checkReportRecipientUnknownOutcome)),
  whenPharmacy(collected("1417 checkReportRecipientPendingSelection", checkReportRecipientPendingSelection)),
  whenPharmacy(collected("1417 checkReportRecipientPendingRecheck", checkReportRecipientPendingRecheck)),
  ...[checkDocumentReviewAnswers, checkDocumentReviewRetryAndConflict,
    checkBundleNamesExcludedDocuments, checkOutputReceiptAndRetry, checkDraftPosition, checkScheduleBeforeIssue,
    checkRecipientOutputPrecheckFlow, checkDailyVisitsPrecheckFlow]
    .map(test => collected("719 " + test.name, test)),
  whenPharmacy(collected("719 " + checkUnjudgedVisitReportAndViewerLink.name, checkUnjudgedVisitReportAndViewerLink)),
];
