"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

async function receiptStates() {
  const row = {patient_id: 1, receipt_id: 1, channel: "fax", received_at: "2026-12-10T09:00", version: 1};
  const draw = props => sandbox.receiptEntry({...row, ...props}, () => {});
  const pending = draw({});
  assert.match(content(pending), /未確認/);
  assert.match(content(draw({visit_id: 5})), /訪問 5 ・ 受取 1 ・ 第1版/);
  assert.match(content(draw({residual_instruction: "reduce_inform"})), /減量した上で/);
  assert.match(content(draw({residual_instruction: "inform"})), /以前の様式/);
  assert.match(content(draw({residual_instruction: "none"})), /指示なし/);
  assert.match(content(pending), /FAX・未入力/);
  assert.ok(button(pending, "既存の処方に結ぶ"));
  button(pending, "受取を取り消す").onclick();
  await settle();
  assert.match(content(pending), /理由（必須）/);
  assert.match(content(draw({prescription_id: 1, voided_at: 1})), /処方は取消済み/);
  assert.equal(button(draw({cancelled_at: 1}), "既存の処方に結ぶ"), null);
}
function savedEvidenceStates() {
  const entries = [["previous_regular", "recorded", []], ["previous_temporary", "recorded", ["same_day_cancelled"]],
    ["do_source", "recorded", ["latest_is_other_temporary", "other_source"]], ["paper_qr", "blank", []],
    ["effective", "unfetched", []], ["notebook_actual", "unconfirmed", []],
    ["residual_applied", "explicit_zero", []], ["supply_reduction", "recorded", []]];
  const item = {input_path: "sources", not_compared: [{field: "days", reason: "no_base"}],
    evidence: entries.map(([role, state, flags]) => ({role, state, flags, field: "days",
      value: state === "explicit_zero" ? 0 : 7, unit: "日分", issued_on: "2026-11-19"}))};
  const render = (row, data = {}) => sandbox.rxSavedEvidence(row, data).map(content).join(" ");
  const text = render(item);
  assert.match(text, /前回の定期.*7日分.*前回の臨時.*同日取消.*Do元.*直近の臨時とは別.*処方元が異なる/s);
  assert.match(text, /処方せんQR.*空欄.*照会後の指示.*未取得.*電子お薬手帳QR.*調剤記録.*未確認.*残薬充当.*0日分（明示ゼロ）.*交付減.*7日分/s);
  assert.match(text, /原指示を確認できません/);
  assert.doesNotMatch(text, /false|手帳の実績|交付済/);
  assert.match(text, /電子お薬手帳QR.*調剤日 2026-11-19.*調剤記録・日数.*未確認.*交付実績.*未確認/s);
  assert.equal(text.split("交付実績").length, 2);
  assert.match(render({...item, evidence: [], input_path: "manual_only"}), /手入力のみ/);
  assert.match(render({...item, evidence: [item.evidence[5]], input_path: "notebook_only"}), /電子お薬手帳QRの調剤記録のみ.*交付実績.*未確認/s);
  const absent = {unlisted_status: "ok", unlisted_held: 1, unlisted: [{
    source: {source_prescription_id: 4, source_prescription_version: 2, source_position: 6},
    non_dispensed_basis: [{prescription_id: 5, prescription_version: 1, adjustment_id: 9, version: 2}]}]};
  const box = sandbox.rxSavedEvidence(item, absent).at(-1);
  assert.match(content(box.querySelector("summary")), /今回記載のない薬.*1薬.*照合保留 1件/);
  assert.match(content(box), /今回記載のない薬.*薬名不明.*規格不明.*元の処方4・第2版・6行目.*処方5・第1版.*非交付/s);
  assert.doesNotMatch(content(box), /中止|再開|追加/);
  box.open = true;
  button(box, "今回記載のない薬を閉じる").onclick();
  assert.equal(box.open, false);
  assert.equal(sandbox.document.activeElement, box.querySelector("summary"));
  const held = sandbox.rxSavedEvidence(item, {...absent, unlisted: []}).at(-1);
  assert.match(content(held.querySelector("summary")), /今回記載のない薬.*照合保留 1件/);
  assert.doesNotMatch(content(held), /0薬|非交付|調整9/);
  const source = {source_prescription_id: 4, source_prescription_version: 2, issued_on: "2026-01-01"};
  const basis = {prescription_id: 5, prescription_version: 1, version: 2, issued_on: "2026-02-01", outcome: "not_dispensed"};
  const pair = {...absent, unlisted_held: 0, unlisted: [
    {source: {...source, source_position: 1, drug_name: "合成錠A", strength: "10mg"},
      non_dispensed_basis: [{...basis, adjustment_id: 9}, {...basis, adjustment_id: 10, outcome: "removed"}]},
    {source: {...source, source_position: 3, drug_name: "合成錠C"}, non_dispensed_basis: [{...basis, adjustment_id: 11}]}]};
  const section = sandbox.rxSavedEvidence(item, pair).at(-1);
  assert.match(content(section.querySelector("summary")), /今回記載のない薬.*2薬/);
  assert.match(content(section), /合成錠A.*10mg.*2026-02-01.*残薬調整.*非交付.*処方から除外.*調整9.*調整10.*合成錠C.*規格不明.*調整11/s);
  assert.equal(content(section).split("合成錠A").length, 2);
  assert.doesNotMatch(content(section), /中止|再開|追加|照合保留/);
  for (const status of ["unfetched", "stale"]) {
    const hidden = render(item, {...pair, unlisted_status: status});
    assert.match(hidden, /今回記載のない薬　未取得/);
    assert.doesNotMatch(hidden, /2薬|合成錠C|調整9|調整11/);
  }
}
module.exports = [whenPharmacy(collected("1880 原指示と実績、未取得、今回記載のない薬を区別", savedEvidenceStates)),
  whenPharmacy(collected("436 receipt states", receiptStates))];

const receipt = {patient_id: 1, receipt_id: 17, version: 4, channel: "fax", received_at: "2026-11-29T09:15",
  issued_on: "2026-11-28", institution: "合成受取医院", prescriber: "合成 受取医"};
const fillReceipt = form => button(form, "医療機関・処方医を空欄に入れる");
const header = form => ["institution", "department", "prescriber", "issued_on", "received_at"]
  .map(name => form.querySelector('[name="' + name + '"]').value);

async function receiptContinuations() {
  const {document} = require("../runtime");
  const h = require("../rx_support").rxWorkspaceHarness(), previous = document.activeElement;
  const host = document.createElement("div");
  document.body.append(host);
  try {
    let rows = [], version = "one", wait;
    const list = async (route = "receipts.pending", prescription) => {
      h.answers["hc/pharmacy/" + route] = ({offset}) => {
        const page = {items: rows.slice(offset, offset + 50), more: offset + 50 < rows.length, history_revision: version};
        return wait ? new Promise(resolve => {wait.finish = () => resolve(page);}) : page;
      };
      const inquiry = route === "inquiries";
      const view = sandbox.rxPaperList(inquiry ? "提案・照会" : "この処方の受取", route, 1, () => true, row => {
        const entry = document.createElement("p");
        entry.className = "synthetic-receipt";
        entry.textContent = inquiry ? "照会 " + row.inquiry_id : "受取 " + row.receipt_id;
        return entry;
      }, null, {prescription}, 0);
      host.replaceChildren(view);
      view.open = true;
      view.ontoggle();
      await settle();
      return view;
    };
    const ids = () => [...host.querySelectorAll(".synthetic-receipt")].map(n => Number(n.textContent.split(" ")[1]));
    const more = () => button(host, "さらに表示");
    const populate = size => Array.from({length: size}, (_, i) => ({receipt_id: i + 1, patient_id: 1, version: 1}));
    for (const n of [0, 49, 50, 51, 101]) {
      rows = populate(n);
      const view = await list("receipts.of-prescription", 4);
      if (n > 50) assert.match(content(view.querySelector("summary")), /50件以上/);
      for (let offset = 50; offset < n; offset += 50) await more().onclick();
      assert.deepEqual(ids(), rows.map(r => r.receipt_id));
      assert.equal(more(), null);
      assert.equal(view.querySelector("summary").textContent, "この処方の受取（" + n + "件）");
    }
    for (const n of [51, 101]) {
      rows = populate(n);
      await list();
      if (n > 51) await more().onclick();
      rows.shift();
      version += "x";
      await more().onclick();
      assert.match(content(host), /表示中に履歴が変わりました/);
      assert.equal(ids().length, n - 1);
      await button(host, "もう一度読み込む").onclick();
      assert.deepEqual(ids(), rows.map(r => r.receipt_id));
      assert.equal(document.activeElement.textContent, "受取 " + (n - 1));
      assert.equal(more(), null);
    }
    for (const [route, id, label] of [["receipts.pending", "receipt_id", "受取"], ["inquiries", "inquiry_id", "照会"]]) {
      rows = Array.from({length: 51}, (_, i) => ({[id]: i + 1, patient_id: 1, version: 1}));
      await list(route);
      rows.unshift({[id]: 52, patient_id: 1, version: 1});
      version += "x";
      await more().onclick();
      assert.match(content(host), /表示中に履歴が変わりました/);
      assert.deepEqual(ids(), rows.slice(1, 51).map(r => r[id]));
      await button(host, "もう一度読み込む").onclick();
      assert.equal(document.activeElement.textContent, label + " 50");
      assert.equal(more(), null);
      assert.deepEqual(ids(), rows.map(r => r[id]));
    }
    for (const change of ["insert", "removed", "edited", "distant"]) {
      rows = populate(51);
      await list();
      if (change === "removed") rows.splice(49, 1);
      if (change === "edited") rows[49] = {...rows[49], version: 2};
      if (change === "insert" || change === "distant") {
        rows.unshift(...populate(change === "insert" ? 51 : 500).map(row => ({...row, receipt_id: row.receipt_id + 51})));
      }
      version += "x";
      await more().onclick();
      const start = h.reads.length;
      await button(host, "もう一度読み込む").onclick();
      assert.ok(h.reads.length - start <= 3, change);
      if (change === "insert") {
        assert.equal(document.activeElement.textContent, "受取 50");
      } else {
        assert.match(content(host), /元の位置に戻れませんでした/, change);
        assert.ok(!document.activeElement.classList.contains("synthetic-receipt"), change);
      }
      if (change === "distant") {
        assert.match(content(host), /「さらに表示」/);
        await more().onclick();
        assert.doesNotMatch(content(host), /「さらに表示」/);
      }
      assert.deepEqual(ids(), rows.slice(0, change === "distant" ? 200 : rows.length).map(row => row.receipt_id));
    }
    // Only the request to recover the old position may fetch more than the first page.
    for (const failure of ["offline", "changed", "denied"]) {
      rows = populate(51);
      const name = failure === "denied" ? "receipts.of-prescription" : "receipts.pending";
      await list(name, failure === "denied" ? 4 : undefined);
      rows.unshift({receipt_id: 52, patient_id: 1});
      version += "x";
      await more().onclick();
      const route = "hc/pharmacy/" + name;
      const page = h.answers[route], offsets = [];
      h.answers[route] = args => {
        offsets.push(args.offset);
        if (offsets.length === 2) {
          if (failure === "offline") throw new Error("合成・続きの取得失敗");
          if (failure === "denied") throw {status: 403, code: "connection_failed"};
          version += "x";
        }
        return page(args);
      };
      await button(host, "もう一度読み込む").onclick();
      assert.deepEqual(offsets, [0, 50]);
      assert.equal(ids().length, 0);
      if (failure === "denied") {
        assert.doesNotMatch(content(host), /件以上/);
        assert.match(content(host), /権限/);
      }
      await button(host, "もう一度読み込む").onclick();
      assert.deepEqual(offsets, [0, 50, 0], failure);
      assert.deepEqual(ids(), rows.slice(0, 50).map(r => r.receipt_id));
      await more().onclick();
      assert.deepEqual(ids(), rows.map(r => r.receipt_id));
    }
    const v = await list();
    wait = {};
    const pending = more().onclick();
    const stale = wait.finish;
    wait = null;
    h.model.actor++;
    rows = [{receipt_id: 90, patient_id: 1}];
    v.refreshActor();
    await settle();
    stale();
    await pending;
    assert.deepEqual(ids(), [90]);
    v.open = false;
    const reads = h.reads.length;
    h.model.actor++;
    rows = [{receipt_id: 91, patient_id: 1}];
    v.refreshActor();
    await settle();
    assert.equal(h.reads.length, reads);
    assert.deepEqual(ids(), []);
    v.open = true;
    v.ontoggle();
    await settle();
    assert.deepEqual(ids(), [91]);
    assert.equal(h.reads.length, reads + 1);
    const old = {item_key: 5, patient_id: 1, drug_name: "合成薬", version: 8, quantity: 20, unit: "錠",
      updated_at: 1796000000, use_id: 17, removed: 0};
    const history = "hc/pharmacy/residual.history";
    let events = Array.from({length: 51}, (_, i) => ({...old, version: 51 - i}));
    h.answers[history] = ({offset}) => ({items: events.slice(offset, offset + 50),
      more: events.length > offset + 50, history_revision: String(events.length)});
    const changes = sandbox.rxPaperList("変更履歴", "residual.history", 1, () => true,
      sandbox.residualChange, null, {item_key: 5});
    host.replaceChildren(changes);
    changes.open = true;
    changes.ontoggle();
    await settle();
    assert.match(content(host), /記録日時.*使用記録 17/);
    assert.doesNotMatch(content(host), /取消理由/);
    events.unshift({...old, version: 52, use_id: null, removed: 1, removal_reason: "別の合成記録"});
    await more().onclick();
    assert.match(content(host), /表示中に履歴が変わりました/);
    await button(host, "もう一度読み込む").onclick();
    assert.equal(more(), null);
    assert.match(content(document.activeElement), /明細 5 ・ 第2版/);
    assert.equal(content(host).match(/取消理由 別の合成記録/g)?.length, 1);
    assert.deepEqual([...content(host).matchAll(/明細 5 ・ 第(\d+)版/g)].map(m => Number(m[1])), events.map(r => r.version));
    assert.equal(h.posts.length, 0);
  } finally {
    host.remove();
    document.activeElement = previous;
    h.restore();
  }
}
module.exports.push(whenPharmacy(collected("受付履歴を同じ版でつなぎ、受取の消込と追加後は元の場所で読み直す", receiptContinuations)));

async function paperContinuationRefusals() {
  const {document} = require("../runtime");
  const h = require("../rx_support").rxWorkspaceHarness(), previous = document.activeElement;
  const host = document.createElement("div");
  document.body.append(host);
  try {
    const more = () => button(host, "さらに表示");
    for (const route of ["receipts.of-prescription", "residual.history", "residuals", "inquiries", "inquiries.of-prescription"]) {
      let reject, id = 7;
      h.answers["hc/pharmacy/" + route] = ({offset}) => offset ? new Promise((_, fail) => {reject = fail;}) :
        {items: [{patient_id: 1, item_key: 5, version: 1, receipt_id: id, inquiry_id: id}], more: true, history_revision: "a"};
      const params = route === "residual.history" ? {item_key: 5} : route.endsWith(".of-prescription") ? {prescription: 4} : {};
      const open = async () => {
        const view = sandbox.rxPaperList("履歴", route, 1, () => true, row => {
          const edit = document.createElement("button");
          edit.textContent = "合成記録 " + row.receipt_id + " を訂正";
          return edit;
        }, null, params);
        host.replaceChildren(view);
        view.open = true;
        view.ontoggle();
        await settle();
        return view;
      };
      for (const refusal of [{code: "project_not_allowed"}, {status: 403}]) {
        const view = await open();
        const offline = more().onclick();
        reject({status: 503});
        await offline;
        assert.ok(button(view, "合成記録 7 を訂正"));
        assert.match(content(view), /以前の記録を読み込めませんでした/);
        const pending = more().onclick();
        reject(refusal);
        await pending;
        assert.doesNotMatch(content(view), /合成記録|件以上|さらに表示/, route);
        assert.match(content(view), /権限/, route);
        await button(view, "もう一度読み込む").onclick();
        assert.ok(button(view, "合成記録 7 を訂正"));
      }
      const view = await open();
      for (const switchActor of [true, false]) {
        const stale = more().onclick();
        if (switchActor) h.model.actor++;
        id++;
        await view.refreshActor();
        reject({status: 403});
        await stale;
        assert.doesNotMatch(content(view), /権限|以前の記録を読み込めませんでした/);
        assert.ok(button(view, "合成記録 " + id + " を訂正"));
        if (params.prescription) assert.match(content(view.querySelector("summary")), /1件以上/);
      }
    }
    assert.equal(h.posts.length, 0);
  } finally {
    host.remove();
    document.activeElement = previous;
    h.restore();
  }
}
module.exports.push(whenPharmacy(collected("履歴の続きで閲覧を拒否されたら現職員の一覧と操作だけを閉じる", paperContinuationRefusals)));

async function receiptToPrescription() {
  const {document} = require("../runtime"), h = require("../rx_support").rxWorkspaceHarness();
  const original = sandbox.setScreen, page = h.model.page, active = document.activeElement;
  try {
    const history = sandbox.rxHistory(1, () => true);
    h.model.page = {querySelector: () => history};
    sandbox.setScreen = (mode, options) => {
      assert.equal(mode, "patients");
      assert.equal(options.patient, receipt.patient_id);
      assert.equal(options.section, "prescriptions");
      h.model.mode = mode;
      options.onShown("edit");
    };
    const route = "hc/pharmacy/receipts", requests = () => h.reads.filter(([kind]) => kind === route);
    h.answers[route] = {items: [{...receipt}]};
    button(sandbox.receiptEntry(receipt, () => {}, true), "処方を入力").click();
    await settle();
    const form = history.querySelector(".rx-workspace");
    assert.ok(form);
    assert.match(content(form), /受取番号 17.*FAX/);
    const received = header(form)[4];
    assert.ok(received && received !== receipt.received_at);
    assert.deepEqual(header(form), ["", "", "", "", received]);
    assert.deepEqual(requests(), []);
    assert.equal(h.run("changedEditors").has(form), false);
    fillReceipt(form).click();
    await settle();
    assert.deepEqual(requests(), [[route, {patient: 1, id: 17, version: 4}]]);
    assert.deepEqual(header(form), [receipt.institution, "", receipt.prescriber, "", received]);
    assert.ok(h.run("changedEditors").has(form));
    assert.deepEqual(h.posts, []);
  } finally {
    sandbox.setScreen = original;
    h.model.page = page;
    document.activeElement = active;
    h.restore();
  }
}
module.exports.push(whenPharmacy(collected("receipt to new prescription", receiptToPrescription)));

async function receiptFillGuards() {
  const {document} = require("../runtime"), active = document.activeElement;
  const h = require("../rx_support").rxWorkspaceHarness();
  try {
    h.model.mode = "patients";
    const make = () => sandbox.rxForm(1, null, () => {}, {receipt});
    const route = "hc/pharmacy/receipts";
    h.answers[route] = {items: [receipt]};
    for (const field of ["institution", "prescriber", "department"]) {
      const form = make();
      await settle();
      h.type(form, "別の入力", form.querySelector('[name="' + field + '"]'));
      const before = header(form);
      fillReceipt(form).click();
      await settle();
      assert.deepEqual(header(form), before, field);
    }
    const partial = make();
    await settle();
    h.type(partial, receipt.institution, partial.querySelector('[name="institution"]'));
    h.type(partial, "2026-12-01", partial.querySelector('[name="issued_on"]'));
    h.type(partial, "2026-12-02T09:30", partial.querySelector('[name="received_at"]'));
    fillReceipt(partial).click();
    await settle();
    assert.deepEqual(header(partial), [receipt.institution, "", receipt.prescriber, "2026-12-01", "2026-12-02T09:30"]);
    for (const change of ["version", "cancelled", "typing", "patient", "actor"]) {
      let finish;
      h.answers[route] = () => new Promise(resolve => {finish = resolve;});
      const form = make();
      await settle();
      fillReceipt(form).click();
      await settle();
      assert.ok(finish, change);
      if (change === "typing") h.type(form, "2026-11-30", form.querySelector('[name="issued_on"]'));
      if (change === "patient") h.model.patient = 2;
      if (change === "actor") h.model.actor = null;
      const before = header(form);
      const date = form.querySelector('[name="issued_on"]');
      if (change === "version") date.focus();
      finish({items: change === "cancelled" ? [] : [change === "version" ? {...receipt, version: 5} : receipt]});
      await settle();
      assert.deepEqual(header(form), before, change);
      if (change === "version") assert.equal(document.activeElement, date);
      if (change === "cancelled") assert.match(document.activeElement.textContent, /受取が変わった/);
      Object.assign(h.model, {patient: 1, actor: 1});
    }
    assert.deepEqual(h.posts, []);
  } finally {document.activeElement = active; h.restore();}
}
module.exports.push(whenPharmacy(collected("receipt fill guards", receiptFillGuards)));

async function inquiryStates() {
  const row = {patient_id: 1, inquiry_id: 1, kind: "inquiry", status: "sent", channel: "phone",
    content: "合成の照会", category: "other", sent_at: "2026-12-10T09:00", version: 2};
  const draw = props => sandbox.inquiryEntry({...row, ...props}, () => {});
  const sent = draw({});
  assert.match(content(sent), /照会済・回答の記録なし/);
  assert.ok(button(sent, "回答を記録"));
  assert.equal(button(sent, "結果を確定"), null);
  const answered = draw({answered_at: "2026-12-10T09:30", answer: "合成の回答"});
  assert.match(content(answered), /回答あり・反映未確認/);
  assert.doesNotMatch(content(draw({status: "withdrawn", answered_at: row.sent_at})), /反映未確認|回答の記録なし/);
  assert.ok(button(answered, "回答を訂正"));
  const model = require("node:vm").runInContext("hc", sandbox);
  const old = {staff: model.staff, actor: model.actor, resident: model.resident};
  try {
    const person = {staff_id: 1, active: true, qualifications: ["core.clerk"]};
    Object.assign(model, {actor: 1, resident: true, staff: [person]});
    const control = button(answered, "結果を確定").parentNode;
    control.refreshActor();
    assert.equal(control.hidden, true);
    person.qualifications = ["pharmacy.pharmacist"];
    control.refreshActor();
    assert.equal(control.hidden, false);
  } finally {Object.assign(model, old);}
  assert.match(content(sandbox.rxInquiryLinks({patient_id: 1, prescription_id: 2, inquiry_count: 3})), /3件/);
  assert.match(content(draw({reflected_voided_at: 1})), /反映先の処方は取消済み/);
  const final = draw({status: "partial", reflected_prescription_id: 2, reflected_scope: "合成薬A",
    reflected_version: 3, current_version: 4, content_changed: true});
  assert.match(content(final), /疑義照会 1 ・ 第2版/);
  assert.match(content(final), /反映時は第3版 ・ 現在は第4版/);
  assert.match(content(final), /反映後に処方の内容が変わりました/);
  assert.match(content(final), /反映範囲　合成薬A/);
  assert.match(content(final), /一部反映/);
  assert.match(content(final.querySelector(".rx-inquiry-sources")), /反映先の現在の処方を開く/);
  assert.match(content(draw({status: "reflected", reflected_prescription_id: 2, reflected_version: 3, current_version: 3})),
    /反映した処方を開く/);
  assert.match(content(draw({status: "partial", reflected_prescription_id: 2, updated_at: 1798000000})),
    /結果確定（一部反映）　時刻未確認[\s\S]*反映時の版は未確認/);
  assert.equal(button(final, "記録を取り消す"), null);
}
module.exports.push(whenPharmacy(collected("436 inquiry states", inquiryStates)));

async function inquiryComparison() {
  const {document} = require("../runtime");
  const h = require("../rx_support").rxWorkspaceHarness();
  const row = {patient_id: 1, inquiry_id: 3, kind: "inquiry", channel: "phone", category: "other", version: 4,
    target_drug: "合成薬A", status: "partial", sent_at: "2026-12-10T09:00", answered_at: "2026-12-10T09:30",
    prescription_id: 5, reflected_prescription_id: 5, current_version: 3, reflected_version: 2,
    resolved_at: Date.UTC(2026, 11, 10, 1, 30) / 1000};
  const detail = sandbox.inquiryEntry(row, () => {});
  document.body.append(detail);
  try {
    const panels = detail.querySelector(".rx-inquiry-sources").querySelectorAll("details");
    assert.equal(panels.length, 1, "a legacy inquiry has only the reflected prescription when the original is unknown");
    assert.match(content(detail), /伝達時の版は未確認/);
    assert.match(content(detail), /疑義照会日時　2026-12-10 09:00[\s\S]*回答日時　2026-12-10 09:30[\s\S]*結果確定（一部反映）　2026-12-10 10:30/);
    detail.open = true;
    detail.ontoggle();
    assert.equal(h.reads.length, 0);
    const panel = panels[0];
    const open = async () => {panel.open = true; await panel.ontoggle();};
    const rx = {patient_id: 1, prescription_id: 5, version: 3, issued_on: "2026-12-10", lines: [], institution: "合成医院"};
    const pinned = {...row, sent_prescription_version: 1, target_current_version: 3};
    const blocked = sandbox.inquiryEntry({...pinned, target_wrong_patient: 1, reflected_wrong_patient: 1,
      target_voided_at: 1, reflected_voided_at: 1}, () => {});
    assert.match(content(blocked), /患者の取り違え/);
    assert.doesNotMatch(content(blocked), /伝達時は第|反映時は第|処方を開く/);
    assert.equal(blocked.querySelector(".rx-inquiry-sources"), null);
    const partial = sandbox.inquiryEntry({...pinned, reflected_prescription_id: 6, reflected_wrong_patient: 1,
      reflected_voided_at: 1}, () => {});
    assert.match(content(partial), /患者の取り違えで反映先の処方を取消済み/);
    assert.equal(partial.querySelector(".rx-inquiry-sources").querySelectorAll("details").length, 1);
    assert.match(content(partial), /伝達時の対象処方を開く/);
    const pair = sandbox.inquiryEntry(pinned, () => {});
    detail.append(pair);
    pair.open = true;
    const originals = pair.querySelector(".rx-inquiry-sources").querySelectorAll("details");
    assert.equal(originals.length, 2);
    const source = originals[0];
    source.open = true;
    const prior = {...rx, version: 1, institution: "伝達時の合成医院"};
    h.answers["hc/pharmacy/inquiries"] = {items: [{...pinned, sent_prescription: prior}]};
    await source.ontoggle();
    assert.match(content(source), /伝達時の合成医院/);
    h.answers["hc/pharmacy/inquiries"] = {items: [{...pinned, target_wrong_patient: 1, sent_prescription: prior}]};
    await source.ontoggle();
    assert.match(content(source), /患者の取り違え/);
    assert.doesNotMatch(content(source), /合成医院/);
    for (const mismatch of [null, rx, {...prior, patient_id: 2}, {...prior, prescription_id: 7}]) {
      h.answers["hc/pharmacy/inquiries"] = {items: [{...pinned, sent_prescription: mismatch}]};
      await source.ontoggle();
      assert.match(content(source), /照合できません/);
      assert.doesNotMatch(content(source), /合成医院/);
    }
    pair.remove();
    h.answers["hc/pharmacy/inquiries"] = {items: [row]};
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    await open();
    assert.match(content(panel), /対象薬　合成薬A[\s\S]*合成医院/);
    detail.open = false;
    detail.ontoggle();
    assert.doesNotMatch(content(panel), /合成医院/);
    detail.open = true;
    for (const mismatch of [{version: 4}, {patient_id: 2}, {prescription_id: 4}]) {
      h.answers["hc/pharmacy/prescriptions"] = {items: [{...rx, ...mismatch}]};
      await open();
      assert.match(content(panel), /照合できません/);
      assert.doesNotMatch(content(panel), /合成医院/);
    }
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    h.answers["hc/pharmacy/inquiries"] = {items: [{...row, version: 5}]};
    await open();
    assert.doesNotMatch(content(panel), /合成医院/);
    let finish;
    sandbox.api = async route => route.endsWith("/inquiries") ? {items: [row]} :
      new Promise(resolve => {finish = resolve;});
    const pending = open();
    const view = h.model.view;
    h.model.view = view + 2;
    finish({items: [rx]});
    await pending;
    assert.doesNotMatch(content(panel), /合成医院/);
    h.model.view = view;
    sandbox.api = async () => ({items: [{...row, status: "sent", answered_at: null}], unanswered_count: 6});
    const list = sandbox.rxPaperList("照会", "inquiries", 1, () => true, sandbox.inquiryEntry);
    detail.append(list);
    list.open = true;
    list.ontoggle();
    await settle();
    assert.match(content(list), /回答の記録なし　6件/);
    assert.equal(h.posts.length, 0);
  } finally {detail.remove(); h.restore();}
}
module.exports.push(whenPharmacy(collected("436 compare the confirmed answer and the current prescription", inquiryComparison)));

function residualCounts() {
  const draw = quantity => sandbox.residualEntry({patient_id: 1, item_key: 2, drug_name: "合成薬A",
    quantity, unit: "錠", visit_id: 5, version: 1}, () => {});
  assert.match(content(draw(null)), /未計数/);
  assert.match(content(draw(null)), /訪問 5 ・ 明細 2 ・ 第1版/);
  assert.doesNotMatch(content(draw(null)), /0錠|残薬なし/);
  assert.match(content(draw(0)), /0錠/);
  assert.equal(button(draw(0), "持ち帰り・返納を記録"), null);
  assert.ok(button(draw(7), "持ち帰り・返納を記録"));
}
module.exports.push(whenPharmacy(collected("436 residual counts", residualCounts)));

function residualUseDetails() {
  assert.match(sandbox.residualPeriod({suggested_days: null}), /計算できません/);
  const period = sandbox.residualPeriod({suggested_days: 7, started_on: "2026-12-10", suggested_end: "2026-12-16"});
  assert.equal(content(period).replaceAll("\n", ""), "7日分（2026-12-10〜2026-12-16）");
  assert.deepEqual([...period.querySelectorAll("time")].map(date => date.getAttribute("datetime")),
    ["2026-12-10", "2026-12-16"]);
  assert.equal(sandbox.residualPeriod({suggested_days: 7, suggested_end: "2026-12-16"}), "7日分");
  const row = {patient_id: 1, item_key: 1, version: 2, quantity: 14, remaining: 0, unit: "錠", drug_name: "合成薬A",
    reuse: 1, uses: [{used_quantity: 14, prescription_id: 1, suggested_days: 7}]};
  const node = sandbox.residualEntry(row, () => {});
  assert.match(content(node), /残り 0錠/);
  assert.match(content(node), /記録時の案.*7日分.*規格未確認/s);
  assert.doesNotMatch(content(node), /残薬分の服用期間案　7日分/);
  assert.equal(button(node, "使った残薬を記録"), null);
  assert.ok(button(node, "処方と服用期間を確認"));
  const older = sandbox.residualEntry({...row, remaining: 4, recounted_on: "2026-12-08"}, () => {});
  assert.match(content(older), /12月8日に数え直しています/);
  assert.equal(button(older, "使った残薬を記録"), null);
  const related = sandbox.residualEntry({...row, remaining: 4, recounted_on: "2026-12-08", related_item_keys: [8, 9],
    later_counts: [{item_key: 8, visit_id: 6, counted_at: "2026-12-08T15:30"},
      {item_key: 9, visit_id: 7, visit_date: "2026-12-07"}]}, () => {});
  assert.match(content(related), /後の実測.*明細 8.*訪問 6.*2026-12-08 15:30.*2026-12-07（実測時刻不明）/s);
  const cancelled = sandbox.residualEntry({...row, remaining: 4, visit_cancelled: true}, () => {});
  assert.match(content(cancelled), /取り消した訪問の記録/);
  assert.equal(button(cancelled, "使った残薬を記録"), null);
}
module.exports.push(whenPharmacy(collected("436 residual uses", residualUseDetails)));

async function residualTakeReview() {
  const {document} = require("../runtime");
  const hc = require("node:vm").runInContext("hc", sandbox), prior = {...hc};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const host = document.createElement("div"), posts = [], reviews = [];
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 1, patient: 7, scope: "all"});
    const row = {patient_id: 7, item_key: 1, version: 2, quantity: 14, remaining: 14, unit: "錠",
      drug_name: "合成薬", count_revision: "before", reuse: 1};
    const later = {...row, count_revision: "after", recounted_on: "2026-12-08", later_counts: [
      {item_key: 2, visit_id: 9, counted_at: "2026-12-08T15:30"}]};
    sandbox.api = async (_path, query) => {
      assert.equal(query.id, 1);
      return {items: [later]};
    };
    sandbox.reviewAction = async review => {reviews.push(review); return true;};
    sandbox.hcPost = async (_op, body) => {
      posts.push(body);
      throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
    };
    const form = sandbox.residualTakeForm(row, [], () => {});
    host.append(form);
    const values = {taken_at: "2026-12-09T09:00", taken_by: "1", taken_quantity: "4.5",
      disposition: "kept_at_office", disposition_to: "合成保管先"};
    for (const [name, value] of Object.entries(values)) form.querySelector('[name="' + name + '"]').value = value;
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 1);
    assert.match(content(form), /後の実測.*2026-12-08 15:30/s);
    for (const [name, value] of Object.entries(values)) assert.equal(form.querySelector('[name="' + name + '"]').value, value);
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(posts.map(b => [b.item_key, b.count_revision, b.values.taken_quantity]), [[1,"before",4.5],[1,"after",4.5]]);
    assert.match(JSON.stringify(reviews[1].fields), /明細 2/);
  } finally {host.remove(); Object.assign(hc, prior); Object.assign(sandbox, saved);}
}
module.exports.push(whenPharmacy(collected("2034 review later counts before a take-back", residualTakeReview)));

async function residualSchedule() {
  const {document} = require("../runtime");
  const hc = require("node:vm").runInContext("hc", sandbox);
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const actor = hc.actor, host = document.createElement("div"), posts = [];
  document.body.append(host);
  try {
    hc.actor = 1;
    const drug = {drug_name: "合成薬A", code_system: "mhlw_medicine", drug_code: "690000001"};
    const row = {...drug, patient_id: 7, item_key: 1, version: 1, remaining: 6, unit: "錠"};
    const rx = {patient_id: 7, prescription_id: 2, version: 3, issued_on: "2027-01-04",
      instructions: [], lines: [{...drug, quantity_unit: "錠"}], residual_day_reasons: [""]};
    sandbox.api = async (path, params) => {
      assert.equal(path, "hc/pharmacy/prescriptions");
      assert.equal(params.residual, "1");
      return params.offset ? {items: [{...rx, prescription_id: 4, instructions: undefined}]} :
        {items: [{...rx, lines: [rx.lines[0], {...rx.lines[0]}], residual_day_reasons: ["", "paper_schedule_untranscribed"]},
          {...rx, prescription_id: 3, instructions: [{kind: "schedule"}], residual_day_reasons: ["schedule"]}], more: true};
    };
    sandbox.hcPost = async (op, body) => {
      posts.push([op, body]);
      return {plan: {used_quantity: 6}};
    };
    sandbox.reviewAction = async () => false;
    let form = await sandbox.residualUseForm(row, () => {});
    host.append(form);
    const input = name => form.querySelector('[name="' + name + '"]');
    const set = (name, value) => {
      input(name).value = value;
      input(name).dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    };
    const submit = () => form.onsubmit({preventDefault() {}});
    const unit = input("measure"), days = unit.draftDynamicOption;
    set("prescription", "2:1");
    assert.equal(days.disabled, false);
    set("measure", "days");
    set("amount", "3");
    await submit();
    assert.equal(posts.length, 1);
    assert.equal(posts[0][1].days, 3);
    set("prescription", "2:2");
    await submit();
    assert.equal(posts.length, 1);
    assert.equal(unit.getAttribute("aria-invalid"), "true");
    assert.equal(input("amount").value, "3");
    assert.match(content(form), /服用日程が未転記.*日数に換算できません。紙の処方せんの原文を確認/);
    set("prescription", "3:1");
    await submit();
    assert.equal(posts.length, 1);
    assert.equal(unit.getAttribute("aria-invalid"), "true");
    assert.equal(unit.value, "days");
    assert.equal(input("amount").value, "3");
    assert.match(content(form), /日数に換算できません/);
    set("measure", "quantity");
    assert.equal(input("amount").value, "");
    assert.equal(days.disabled, true);
    set("amount", "6");
    await submit();
    assert.equal(posts.length, 2);
    assert.equal(posts[1][0], "pharmacy/residual.preview");
    assert.equal(posts[1][1].used_quantity, 6);
    assert.equal(posts[1][1].days, undefined);
    set("prescription", "2:2");
    assert.equal(days.disabled, true);
    assert.equal(input("amount").value, "6");
    assert.equal(content(form).split("原文を確認").length, 2);
    await submit();
    assert.equal(posts[2][1].line_no, 2);
    assert.equal(posts[2][1].used_quantity, 6);
    assert.equal(posts[2][1].days, undefined);
    set("prescription", "2:1");
    assert.equal(days.disabled, false);
    assert.equal(input("amount").value, "6");
    assert.doesNotMatch(content(form), /原文を確認/);
    await button(form, "候補をさらに表示").onclick();
    set("prescription", "4:1");
    assert.equal(days.disabled, true);
    assert.match(content(form), /日程を確認できない/);
    set("prescription", "2:1");
    assert.equal(days.disabled, false);
    set("measure", "days");
    assert.equal(input("amount").value, "");
    set("amount", "8");
    sandbox.hcPost = async () => {throw new Error("この日数では指定日と重なります。");};
    await submit();
    assert.match(content(form), /指定日と重なります/);
    assert.equal(input("amount").value, "8");
    set("measure", "quantity");
    assert.equal(input("amount").value, "");

    form.remove();
    posts.length = 0;
    sandbox.hcPost = async (op, body) => {
      posts.push([op, body]);
      return {plan: {used_quantity: 6, suggested_days: 3}};
    };
    const reviews = [];
    sandbox.reviewAction = async ({fields}) => {reviews.push(fields); return false;};
    form = await sandbox.residualUseForm({...row, drug_code: "", code_system: ""}, () => {});
    host.append(form);
    const measure = input("measure"), amount = input("amount");
    // Initial options must match the signature saved before the unit became fixed.
    assert.equal(measure.draftDynamicOption.disabled, false);
    assert.equal(measure.closest(".hc-field").hidden, true);
    assert.match(content(amount.closest(".hc-field")), /使った量.*錠/);
    assert.match(content(form), /規格.*日数に換算できません/);
    set("prescription", "2:1");
    assert.equal(measure.draftDynamicOption.disabled, true);
    set("amount", "6");
    await submit();
    assert.equal(posts.length, 1);
    assert.equal(posts[0][1].used_quantity, 6);
    assert.equal(posts[0][1].days, undefined);
    assert.equal(reviews.length, 1);
    const checked = Object.fromEntries(reviews[0]);
    assert.equal(checked["差し引く数量"], "6錠");
    assert.equal(checked["残薬分の服用期間案"], "規格未確認（薬剤名のみ一致）");
    assert.match(checked["反映先"], /合成薬A/);
    assert.ok(!("入力単位" in checked));
    set("prescription", "2:2");
    assert.match(content(form), /服用日程が未転記/);
    // Never interpret a restored day count as a quantity, even if the names match.
    set("prescription", "");
    const restoreDays = () => {
      const fields = ["prescription", "measure", "amount"].map(input);
      // The small DOM stub exposes options even on inputs and has no :enabled selector.
      Object.defineProperty(input("amount"), "options", {value: undefined});
      for (const option of form.querySelectorAll("option")) {
        const matches = option.matches.bind(option);
        option.matches = selector => selector === ":enabled" ? !option.disabled : matches(selector);
      }
      const draft = [[0, "2:1"], [1, "days"], [2, "3"]];
      const resolve = () => sandbox.draftRestoreValues(form, fields, draft);
      const values = resolve();
      assert.ok(values);
      assert.ok(sandbox.applyDraftValues(form, values, () => true, resolve, action => action === "restore"));
    };
    restoreDays();
    assert.equal(measure.closest(".hc-field").hidden, false);
    assert.equal(measure.getAttribute("aria-invalid"), "true");
    assert.equal(amount.value, "3");
    await submit();
    assert.equal(posts.length, 1);
    assert.equal(content(form).split("入力単位を「錠」").length, 2);
    set("measure", "quantity");
    assert.doesNotMatch(content(form), /入力単位を「錠」/);
    assert.equal(amount.value, "");
    assert.equal(measure.closest(".hc-field").hidden, true);
    assert.equal(measure.draftDynamicOption.disabled, true);
    assert.equal(document.activeElement, amount);

    // A different amount in the preview must not reach confirmation or registration.
    set("amount", "5");
    await submit();
    assert.equal(posts.length, 2);
    assert.equal(posts[1][0], "pharmacy/residual.preview");
    assert.equal(posts[1][1].used_quantity, 5);
    assert.equal(reviews.length, 1);
    assert.match(content(form), /差し引く数量が入力と一致しません/);
    assert.equal(amount.value, "5");

    // A previous inventory can be recorded in 日分 without any known prescription unit.
    form.remove();
    sandbox.api = async () => ({items: [{...rx, lines: [{drug_name: drug.drug_name}], residual_day_reasons: ["quantity"]}]});
    form = await sandbox.residualUseForm({...row, drug_code: "", code_system: "", unit: "日分"}, () => {});
    host.append(form);
    const mode = input("measure");
    restoreDays();
    assert.equal(mode.value, "days");
    assert.equal(input("amount").value, "3");
    assert.deepEqual([...mode.querySelectorAll("option")].map(o => content(o)), ["数量（日分）", "日数から換算"]);
    assert.match(content(mode.closest(".hc-field")), /入力単位を「数量（日分）」/);
    await submit();
    assert.equal(posts.length, 2);
    assert.equal(document.activeElement, mode);
    set("measure", "quantity");
    assert.equal(input("amount").value, "");
    assert.equal(document.activeElement, input("amount"));
    set("amount", "6");
    await submit();
    assert.equal(posts.length, 3);
    assert.equal(posts[2][1].used_quantity, 6);
    assert.ok(!("days" in posts[2][1]));
  } finally {
    host.remove();
    Object.assign(sandbox, saved);
    hc.actor = actor;
  }
}
module.exports.push(whenPharmacy(collected("1758 residual day eligibility", residualSchedule)));

async function residualEvidenceScope() {
  const {document} = require("../runtime");
  const hc = require("node:vm").runInContext("hc", sandbox);
  const before = {actor: hc.actor, patient: hc.patient, scope: hc.scope};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost};
  const pending = [], calls = [], posts = [], host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {patient: 7, actor: 1, scope: "all"});
    const row = {patient_id: 7, drug_name: "合成薬A", item_key: 11, version: 3, remaining: 6, unit: "錠"};
    const rx = {patient_id: 7, prescription_id: 2, version: 4, issued_on: "2026-01-05",
      department: "合成科", prescriber: "合成医",
      instructions: [], lines: [{drug_name: "合成薬B"}, {drug_name: row.drug_name, rp_no: 3, quantity_unit: "錠", usage: "朝食後"}],
      residual_day_reasons: ["", ""]};
    const data = {patient_id: 7, prescription_id: 2, version: 4, places: [
      {source: "self", result: "set", visit_date: "2026-01-08", current: true, targets: [{item_key: 11}]},
      {source: "family", current: true, targets: [{item_key: 99}]}
    ], counts: [{...row, candidate_lines: [2], reasons: ["in_use"], quantity: 9,
      uses: [{used_quantity: 3, scope: "other_source"}, {used_quantity: 2, cancelled_at: 1}]}],
      supply: {adjustments: [{kind: "runout", active: true, adjusted_on: "2026-01-26", period_conflict: true}],
        forecast: {dates: {runout: {correction: {observation_state: "recounted"}}},
        observed: {visit_date: "2026-01-08", covers: "previous",
        includes_visit_day: false, remaining_days: 5, dates: {runout: "2026-01-28"}}}}};
    sandbox.hcPost = async op => {posts.push(op);};
    sandbox.api = async (path, params) => {
      if (path === "hc/pharmacy/prescriptions") return {items: [rx, {...rx, prescription_id: 3}]};
      calls.push([path, params.part, params.patient, params.prescription]);
      return new Promise(resolve => pending.push(resolve));
    };
    const form = await sandbox.residualUseForm(row, () => {});
    host.append(form);
    const selection = form.querySelector('[name="prescription"]');
    const select = value => {
      selection.value = value;
      selection.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    };
    const checkChoice = () => {
      const option = [...selection.querySelectorAll("option")].find(item => item.value === selection.value);
      assert.match(content(option), /^2行目 ・ 合成薬A ・ Rp\.3 ・ 朝食後 ・ 処方2・第4版.*合成科 合成医/);
      assert.doesNotMatch(content(option), /合成薬B/);
    };
    const evidence = selection.closest(".hc-field").nextElementSibling;
    const checkTarget = id => {
      assert.equal(evidence.hidden, false);
      assert.deepEqual(content(evidence).match(/処方[23]・第4版/g), [`処方${id}・第4版`]);
      assert.match(content(evidence), /2行目.*合成薬A.*朝食後/);
      assert.doesNotMatch(content(evidence), /合成薬B/);
    };
    select("3:2");
    checkTarget(3);
    select("2:2");
    checkTarget(2);
    assert.match(content(evidence), /読み込んでいます/);
    checkChoice();
    assert.deepEqual(calls, [3, 2].map(id => ["hc/pharmacy/residuals", "evidence", 7, id]));
    pending.pop()(data);
    await settle();
    pending.pop()({...data, prescription_id: 3, supply: {adjustments: [], forecast: null}});
    await settle();
    checkTarget(2);
    assert.equal(evidence.id, selection.id + "-evidence");
    assert.match(content(evidence), /処方2・第4版.*2行目.*合成薬A.*朝食後.*この薬の残薬/s);
    assert.doesNotMatch(content(evidence), /処方3|合成薬B/);
    assert.match(content(form), /9錠.*別の処方元で活用 3錠.*残り 6錠/);
    assert.match(content(form), /本人の申告/);
    assert.match(content(form), /処方元全体.*5日分.*前回分のみ.*当日を除く/);
    assert.match(content(form), /残薬からの計算日.*1月28日/);
    assert.doesNotMatch(content(form), /確定待ち/);
    assert.doesNotMatch(content(form), /2錠|家族の申告/);
    assert.match(content(form), /1月26日.*再確認.*服用期間と合いません/);
    select("3:2");
    checkTarget(3);
    assert.doesNotMatch(content(evidence), /9錠|本人の申告/);
    pending.pop()({...data, prescription_id: 3});
    await settle();
    assert.match(content(evidence), /処方3・第4版/);
    select("2:2");
    pending.pop()({...data, supply: {adjustments: [], forecast: {...data.supply.forecast,
      dates: {runout: {calculated: "2026-01-19", correction: null}}}}});
    await settle();
    assert.match(content(form), /1月28日.*残薬から・確定待ち/);
    assert.match(content(form), /いまの計算日.*1月19日/);
    const places = ["morning", "evening", "unknown"].map((timing, index) => ({
      source: "direct", timing, result: ["set", "empty", "unclear"][index], current: true, witnessed: index < 2,
      visit_date: "2026-01-08", observed_at: "2026-01-07T09:30", targets: [{item_key: 11}],
      starts_on: index < 2 ? "2026-01-09" : null, ends_on: index < 2 ? "2026-01-09" : null,
    }));
    select("2:2");
    pending.pop()({...data, places, supply: {...data.supply, forecast: {}}});
    await settle();
    assert.match(content(form), /2026-01-09 ・ 朝 ・ 職員が現認 ・ セットあり ・ 確認 2026-01-07 09:30/);
    assert.match(content(form), /2026-01-09 ・ 夕 ・ 職員が現認 ・ 空/);
    assert.match(content(form), /対象日不明.*現物の範囲未確認/);
    assert.match(content(form), /処方元全体.*薬が切れる日の補正/);
    select("");
    assert.equal(content(evidence), "");
    assert.doesNotMatch(content(form), /9錠|本人の申告/);
    select("3:2");
    select("");
    pending.pop()({...data, prescription_id: 3});
    await settle();
    assert.equal(content(evidence), "");
    select("2:2");
    pending.pop()(Promise.reject(new Error("合成の取得失敗")));
    await settle();
    checkTarget(2);
    assert.match(content(evidence), /読み込めません/);
    assert.doesNotMatch(content(evidence), /読み込んでいます|9錠|本人の申告/);
    select("2:2");
    pending.pop()({...data, counts: []});
    await settle();
    checkTarget(2);
    assert.match(content(evidence), /照合できません/);
    for (const invalid of [{patient_id: 8}, {prescription_id: 3}, {version: 5}, {counts: [{...row, version: 5}]},
      {counts: [{...data.counts[0], remaining: 0}]}]) {
      select("2:2");
      pending.pop()({...data, ...invalid});
      await settle();
      assert.doesNotMatch(content(form), /9錠|本人の申告/);
      assert.match(content(form), /読み込めません|照合できません/);
      checkChoice();
      checkTarget(2);
    }
    for (const key of ["patient", "actor", "scope"]) {
      const old = hc[key];
      select("2:2");
      hc[key] = key === "scope" ? "mine" : 8;
      pending.pop()(data);
      await settle();
      assert.doesNotMatch(content(form), /9錠|本人の申告/);
      assert.equal(content(evidence), "");
      select("3:2");
      assert.equal(content(evidence), "");
      assert.equal(pending.length, 0);
      hc[key] = old;
    }
    assert.deepEqual(posts, []);
  } finally {
    host.remove();
    Object.assign(hc, before);
    Object.assign(sandbox, saved);
  }
}
module.exports.push(whenPharmacy(collected("1759 residual evidence scope", residualEvidenceScope)));

async function visitPaperInputs() {
  const {document} = require("../runtime");
  const hc = require("node:vm").runInContext("hc", sandbox);
  const old = {actor: hc.actor, staff: hc.staff};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(hc, {actor: 1, staff: [{staff_id: 1, active: true, name: "合成 担当"}]});
    const visit = {patient_id: 7, visit_id: 5, visit_date: "2026-12-10"};
    let changes = 0, sent, episode = null;
    const changed = () => {changes++;};
    sandbox.api = async (path, params) => {
      if (params.patient === 8) return {items: [visit]};
      assert.equal(params.patient, 7);
      if (path === "hc/pharmacy/episodes") return {episode};
      if (path === "hc/pharmacy/work-items") return {items: [{...visit, episode_id: 2, status: "open", kind: "entry",
        title: "入力", work_item_id: 3, version: 2}]};
      if (path === "hc/pharmacy/visit-run") return {visit, planned_calls: [{organization: "合成医院"}]};
      if (path === "hc/pharmacy/prescriptions") return {items: [{patient_id: 7, institution: "合成医院", prescriber: "合成医", issued_on: "2026-12-01"}]};
      if (path === "hc/files") return {items: [{patient_id: 7, file_id: 6, title: "合成書類"}]};
      if (path === "hc/visits") return params.offset ? {items: [{...visit, visit_id: 99}]} :
        {items: Array.from({length: 11}, (_, i) => ({...visit, visit_id: i + 1})), more: true};
      assert.equal(params.visit, 5);
      return {items: []};
    };
    const choices = await sandbox.rxPaperChoices(7, true);
    const select = sandbox.rxPaperField(["visit_id", "訪問", "select", choices], 11);
    assert.ok(choices[11] && !choices[99]);
    await button(select, "候補をさらに表示").onclick();
    assert.ok(choices[99]);
    assert.equal(select.querySelector("select").value, "11");
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body, options) => {
      sent = {op, body};
      const record = op === "pharmacy/work_item.assign" ?
        {...visit, episode_id: 2, work_item_id: 3, version: 3, assignee_staff_id: body.staff_id, kind: "entry"} :
        {...body.values, version: 1, receipt_id: 2, inquiry_id: 3, status: "draft"};
      assert.ok(options.verify({record}));
      return {record};
    };
    const receipts = sandbox.visitReceipts(visit, () => true, changed);
    host.append(receipts);
    await settle();
    assert.equal(button(host, "入力担当への引継ぎ"), null);
    assert.equal(host.querySelector('[name="prescriber"]').value, "合成医");
    button(host, "患者・家族から").click();
    const form = host.querySelector("form");
    assert.equal(form.dataset.unsaved, "true");
    await button(host, "ファイルを選ぶ").onclick();
    form.querySelector('[name="file_id"]').value = "6";
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(changes, 1);
    assert.equal(sent.op, "pharmacy/receipt.record");
    assert.equal(sent.body.values.channel, "visit_family");
    assert.equal(sent.body.values.visit_id, 5);
    assert.equal(sent.body.values.file_id, 6);
    assert.match(content(host), /処方入力・紐付けの確認/);
    episode = {...visit, episode_id: 2};
    host.replaceChildren(sandbox.visitReceipts(visit, () => true, changed));
    await settle();
    const handoff = button(host, "入力担当への引継ぎ").closest("form");
    handoff.querySelector('[name="staff_id"]').value = "1";
    await handoff.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(sent.op, "pharmacy/work_item.assign");
    assert.equal(sent.body.expected_version, 2);
    assert.equal(changes, 2);
    host.replaceChildren(sandbox.visitProposals(visit, () => true, changed));
    await settle();
    const draft = host.querySelector("form");
    draft.querySelector('[name="category"]').value = "other";
    draft.querySelector('[name="content"]').value = "合成の提案";
    await draft.onsubmit({preventDefault() {}});
    assert.equal(sent.op, "pharmacy/inquiry.save");
    assert.equal(sent.body.values.visit_id, 5);
    assert.equal(changes, 3);
    await assert.rejects(sandbox.rxPaperChoices(8, true));
    await settle();

    // A cancelled visit cannot be linked to a new proposal. An existing link survives a draft edit.
    sandbox.api = async path => ({items: path === "hc/visits" ? [{...visit, status: "cancelled"}] : []});
    const residual = {...visit, visit_cancelled: true, item_key: 31, drug_name: "合成薬A", version: 1};
    host.replaceChildren(sandbox.residualEntry(residual, () => {}));
    button(host, "残薬から提案を作る").onclick();
    await settle();
    const proposal = host.querySelector("form");
    assert.equal(proposal.querySelector('[name="visit_id"]').value, "");
    assert.equal(proposal.querySelector('[name="target_drug"]').value, residual.drug_name);
    proposal.querySelector('[name="content"]').value = "合成の残薬調整案";
    await proposal.onsubmit({preventDefault() {}});
    assert.equal(sent.op, "pharmacy/inquiry.save");
    assert.equal(sent.body.values.visit_id, null);
    assert.equal(sent.body.values.residual_item_key, 31);
    host.replaceChildren(sandbox.inquiryEntry({...sent.body.values, ...visit, inquiry_id: 4, version: 1,
      status: "draft"}, () => {}));
    button(host, "下書きを直す").onclick();
    await settle();
    assert.equal(host.querySelector('[name="visit_id"]').value, "5");
    // What was chosen in the review may be superseded before the pharmacist submits the result.
    sandbox.api = async () => ({items: [{patient_id: 7, prescription_id: 12, version: 6, issued_on: "2026-12-10"}]});
    const resolution = await sandbox.inquiryResolution({...visit, inquiry_id: 4, version: 3, answer: "合成の回答"}, () => {}, []);
    host.replaceChildren(resolution);
    assert.match(content(resolution), /第6版/);
    resolution.querySelector('[name="status"]').value = "partial";
    resolution.querySelector('[name="reflected_prescription_id"]').value = "12";
    resolution.querySelector('[name="reflected_scope"]').value = "合成薬Aのみ";
    sandbox.hcPost = async (op, body) => {
      sent = {op, body};
      return {record: {inquiry_id: 4, version: 4, status: "partial"}};
    };
    await resolution.onsubmit({preventDefault() {}});
    assert.equal(sent.op, "pharmacy/inquiry.resolve");
    assert.deepEqual({...sent.body}, {id: 4, expected_version: 3, status: "partial", reflected_prescription_id: 12,
      reflected_scope: "合成薬Aのみ", prescription_version: 6});
  } finally {
    host.remove();
    Object.assign(sandbox, saved);
    Object.assign(hc, old);
  }
}
module.exports.push(whenPharmacy(collected("436 visit paper inputs", visitPaperInputs)));

async function paperReadSwitches() {
  const {document} = require("../runtime");
  const h = require("../rx_support").rxWorkspaceHarness();
  const host = document.createElement("div"), originalView = h.model.view;
  document.body.append(host);
  try {
    for (const change of ["actor", "patient", "scope", "back"]) {
      let finish;
      const original = {actor: h.model.actor, patient: h.model.patient, scope: h.model.scope, view: h.model.view};
      sandbox.api = () => new Promise(resolve => {finish = resolve;});
      const choices = sandbox.rxPaperChoices(1);
      if (change === "actor") h.model.actor = 2;
      if (change === "patient") h.model.patient = 2;
      if (change === "scope") h.model.scope = "changed";
      if (change === "back") h.model.view = originalView + 2;
      finish({items: [{patient_id: 1, prescription_id: 9, version: 3, institution: "合成の旧表示"}]});
      await assert.rejects(choices, /画面を更新して/);
      Object.assign(h.model, original);
    }
    let finish;
    const open = sandbox.rxPaperAction("合成の処方を開く", () => new Promise(resolve => {
      finish = text => {
        const note = document.createElement("p");
        note.textContent = text;
        resolve(note);
      };
    }));
    host.append(open);
    const start = button(open, "合成の処方を開く");
    start.click();
    h.model.view = originalView + 2;
    finish("合成の古い内容");
    await settle();
    assert.doesNotMatch(content(open), /合成の古い内容/);
    start.click();
    finish("合成の最新内容");
    await settle();
    assert.match(content(open), /合成の最新内容/);
    h.model.view = originalView;
    sandbox.api = async () => ({items: [{patient_id: 2, item_key: 8, quantity: 4, drug_name: "合成の別人"}]});
    const list = sandbox.rxPaperList("残薬", "residuals", 1, () => true, sandbox.residualDescription);
    host.append(list);
    list.open = true;
    list.ontoggle();
    await settle();
    assert.doesNotMatch(content(list), /合成の別人/);
    assert.match(content(list), /読み込めませんでした/);
    let allowed = true;
    const form = sandbox.rxPaperForm("回答を記録", "inquiry.answer", [], {}, () => {}, () => ({id: 8}), [],
      {guard: () => allowed});
    host.replaceChildren(form);
    sandbox.reviewAction = async () => {allowed = false; return true;};
    await form.onsubmit({preventDefault() {}});
    assert.equal(allowed, false);
    assert.equal(h.posts.length, 0);
  } finally {
    host.remove();
    h.restore();
  }
}
module.exports.push(whenPharmacy(collected("436 paper scope and review", paperReadSwitches)));

async function residualVisitReads() {
  const {document} = require("../runtime");
  const h = require("../rx_support").rxWorkspaceHarness(), before = document.activeElement;
  const reads = [], root = sandbox.pharmacyResiduals(1, () => true);
  document.body.append(root);
  try {
    sandbox.api = (path, {patient, visit}, options) => {
      if (path === "hc/visits") return {items: [11, 12].map(visit_id => ({patient_id: 1, visit_id, visit_date: "2026-12-" + visit_id}))};
      if (!visit) return {items: []};
      // Deliver even cancelled reads, including a late failure for the same visit.
      return new Promise((resolve, reject) => reads.push({path, patient, visit, signal: options?.signal, reject,
        finish: version => resolve({check: {patient_id: patient, visit_id: visit, state: "none", declared: "none", version}})}));
    };
    h.writes["pharmacy/residual.check"] = () => ({ok: false, data: {error: "version_conflict"}});
    root.open = true;
    root.ontoggle();
    await settle();
    button(root, "訪問ごとの確認").click();
    await settle();
    const input = root.querySelector('[name="visit_id"]');
    const choose = id => {input.value = String(id); return input.onchange();};
    const first = choose(11), other = choose(12), back = choose(11);
    await choose("");
    const cancelled = reads.map(r => r.signal?.aborted);
    const latest = choose(11);
    assert.deepEqual(reads.map(r => [r.path, r.patient, r.visit]), [11, 12, 11, 11].map(id => ["hc/pharmacy/residuals", 1, id]));
    reads[3].finish(41);
    await latest;
    const form = root.querySelector("form"), state = form.querySelector('[name="state"]');
    h.type(form, "unchecked", state);
    state.focus();
    reads[0].finish(7);
    reads[1].finish(8);
    await Promise.all([first, other]);
    const afterSuccess = root.querySelectorAll("form").length;
    reads[2].reject(new Error("late"));
    await back;
    assert.equal(afterSuccess, 1);
    assert.equal(root.querySelector("form"), form);
    assert.equal(document.activeElement, state);
    assert.doesNotMatch(content(root), /確認結果を読み込めませんでした/);
    assert.deepEqual(cancelled, [true, true, true]);
    assert.equal(reads[3].signal.aborted, false);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.deepEqual(h.posts, [["api/hc/pharmacy/residual.check", {actor: 1, expected_version: 41,
      values: {patient_id: 1, visit_id: 11, state: "unchecked"}}]]);
  } finally {
    root.remove();
    document.activeElement = before;
    h.restore();
  }
}
module.exports.push(whenPharmacy(collected("residual visit reads", residualVisitReads)));

async function residualVisitReaderChanges() {
  const h = require("../rx_support").rxWorkspaceHarness();
  const {document} = require("../runtime"), root = document.createElement("div");
  document.body.append(root);
  try {
    h.model.resident = false;
    h.answers["hc/visits"] = {items: [{patient_id: 1, visit_id: 11, visit_date: "2026-12-11"}]};
    root.append(await sandbox.residualChecks(1, () => {}, () => true));
    const input = root.querySelector("select");
    for (const failed of [false, true]) {
      h.model.actor = 1;
      h.answers["hc/pharmacy/residuals"] = async () => {
        if (failed) throw Error("合成の遅着");
        return {check: {patient_id: 1, visit_id: 11, version: 7, state: "none"}};
      };
      input.value = "11";
      const pending = input.onchange();
      h.model.actor = null; // A staff refresh can clear the operator without firing onchange.
      await pending;
      assert.equal(input.value, "");
      assert.match(content(root), /訪問を選び直してください/);
      assert.equal(root.querySelector("form"), null);
      assert.doesNotMatch(content(root), /確認結果を読み込めませんでした/);
    }
  } finally {root.remove(); h.restore();}
}
module.exports.push(whenPharmacy(collected("residual visit reader changes", residualVisitReaderChanges)));

async function removalReferences() {
  const api = sandbox.api;
  try {
    const row = {patient_id: 7, item_key: 31, drug_name: "合成薬A", quantity: 3, unit: "錠",
      removals: [{order_id: 4, order_version: 6}]};
    const removal = {item_key: 31, drug: row.drug_name, quantity: 1, unit: "錠", disposition: "store"};
    sandbox.api = async (path, params) => {
      if (path === "hc/pharmacy/residuals") {
        assert.equal(params.patient, 7);
        assert.equal(params.id, 31);
        return {items: [row]};
      }
      assert.equal(path, "hc/pharmacy/dispensing.order");
      assert.equal(params.id, 4);
      return {record: {order_id: 4, patient_id: 7, prescription_id: 12, events: [
        {order_version: 5, at: 1, action: "removal", removal, reason: "別の記録"},
        {order_version: 6, at: 2, action: "removal", removal, reason: "合成の理由"}]}};
    };
    const [target] = sandbox.removalTargets(7, removal);
    button(target, "残薬を開く（番号 31）").onclick();
    await settle();
    assert.match(content(target), /合成薬A.*3錠/);
    const entry = sandbox.residualEntry(row, () => {});
    button(entry, "この薬を取り外した記録（指図 4 ・ 第6版）").onclick();
    await settle();
    assert.match(content(entry), /合成の理由/);
    assert.doesNotMatch(content(entry), /別の記録/);
  } finally {sandbox.api = api;}
}
module.exports.push(whenPharmacy(collected("436 removal references", removalReferences)));

// R08 (#1628): 紙の原指示・登録処方・手帳の調剤結果を3層で分離表示し、rxReadNotes の表示フローへ配線する。
async function paperThreeLayerDisplay() {
  const h = require("../rx_support").rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const viewData = {
      layers: {
        paper_origin: {
          present: true, source_kind: "rx",
          header: {issued_on: "2026-12-17", expires_on: "2026-12-24", residual_instruction: "inquiry",
            split: {total: 3, current: 1}, refill_count: 2},
          lines: [{drug_name: "合成先発錠５ｍｇ", amount: "2", unit: "錠", days: 14,
            split_current: 14, split_total: 42, change_restrictions: ["generic_prohibited"], brand_preference: true}],
        },
        registered: {
          present: true, source_kind: "rx",
          header: {prescription_id: 101, version: 2, issued_on: "2026-12-17", issued_on_basis: "rx_51"},
          lines: [{drug_name: "合成先発錠５ｍｇ", amount: "2", unit: "錠", days: 10}],
        },
        dispensed: {
          present: true, source_kind: "techo",
          header: {dispensed_on: "2026-12-18", pharmacy: "合成調剤薬局"},
          lines: [{drug_name: "合成後発錠５ｍｇ", amount: "2", unit: "錠", days: 10}],
        },
      },
      comparisons: {
        origin_vs_registered: {recheck_required: true, affected_targets: [{scope: "line", field: "days"}]},
        registered_vs_dispensed: {has_differences: true, rows: [{index: 1, status: "different", changed_fields: ["drug"]}]},
      },
      workflow: {mode: "registered_with_both", projected_counts: {prescriptions: 0, orders: 0, dispensing_documents: 0}},
    };
    const root = sandbox.rxThreeLayerView(viewData);
    const paperPanel = root.querySelector('[data-layer="paper_origin"]');
    const regPanel = root.querySelector('[data-layer="registered"]');
    const dispPanel = root.querySelector('[data-layer="dispensed"]');
    assert.ok(paperPanel && regPanel && dispPanel);
    assert.match(content(paperPanel), /使用期限 2026-12-24[\s\S]*3回中1回目[\s\S]*総使用2回/);
    assert.match(content(paperPanel), /合成先発錠５ｍｇ[\s\S]*14日分[\s\S]*後発品変更不可[\s\S]*先発医薬品患者希望/);
    assert.match(content(regPanel), /処方ID 101[\s\S]*第2版[\s\S]*10日分/);
    assert.match(content(dispPanel), /調剤日 2026-12-18[\s\S]*合成調剤薬局[\s\S]*合成後発錠５ｍｇ/);
    assert.match(content(root), /再確認対象/);
    assert.match(content(root), /登録処方と調剤結果に違いがあります（理由は推測せず原本を確認）：1行目 薬品が異なります/);
    assert.match(content(root), /処方 0件 ・ 調剤作業 0件 ・ 調剤資料 0件/);

    // rxReadNotes の既存表示フローへ draft.three_layer として配線されること。
    const {rxElectronicLine, RX_TEST_AM} = require("../rx_support");
    const draft = {
      read_id: "r08-wired", source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null,
      record: {issued_on: "2026-12-17", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
        lines: [rxElectronicLine("合成先発錠５ｍｇ", {selection_digest: "a".repeat(64)})],
        product_units: {"1": "錠"}, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}},
      checks: [],
      three_layer: viewData,
    };
    const form = h.run("rxForm")(1, draft.record, () => {});
    const notes = h.run("rxReadNotes")(form, draft);
    assert.ok(notes.top.querySelector(".rx-three-layer"));
    assert.ok(notes.top.querySelector('[data-layer="paper_origin"]'));
    assert.ok(notes.top.querySelector('[data-layer="dispensed"]'));
  } finally {h.restore();}
}
module.exports.push(whenPharmacy(collected("1628 paper three layer display", paperThreeLayerDisplay)));

async function paperCorrectionAndHistory() {
  const {document} = require("../runtime");
  const {rxWorkspaceHarness, rxPreviousRecord, rxChecked} = require("../rx_support");
  const h = rxWorkspaceHarness();
  const origin = {source_kind: "rx", source_version: "11", issued_on: "2026-11-19",
    split: {total: 3, current: 2}, lines: [{drug_name: "合成原指示", change_restrictions: ["generic_prohibited"]}]};
  const rx = rxPreviousRecord({paper_origin: {...origin, version: 1, basis: "rx_original", work_digest: "a".repeat(64)},
    has_linked_dispensing: true});
  const sources = [40, 42].map((id, i) => ({read_source_id: id, version: i + 2, prescription_id: 7,
    prescription_version: 3, layer: {present: true, header: {dispensed_on: "2026-11-20"},
      lines: [{drug_name: "合成調剤" + id, quantity: 10 + i, quantity_unit: "日分"}]},
    fields: {split_number: {prescription: 2, source: null, status: "unknown"}}, pairs: [], comparisons: []}));
  const three_layer = {layers: {paper_origin: {present: true, header: origin, lines: origin.lines},
    registered: {present: true, header: rx, lines: rx.lines}}, dispensing_sources: sources};
  const host = document.createElement("section");
  document.body.append(host);
  try {
    h.answers["hc/pharmacy/prescriptions"] = {items: [{...rx, three_layer}]};
    host.append(h.run("rxReadView")(rx));
    await settle();
    assert.deepEqual(h.reads[0][1], {patient: 1, id: 7, actor: 1});
    const panels = host.querySelectorAll('[data-layer="dispensed"]');
    assert.equal(panels.length, 2);
    assert.match(content(panels[0]), /資料ID 40・第2版[\s\S]*合成調剤40[\s\S]*10日分/);
    assert.doesNotMatch(content(panels[0]), /合成調剤42/);
    assert.match(content(panels[1]), /資料ID 42・第3版[\s\S]*11日分/);
    assert.match(content(host), /処方は2回目[\s\S]*手帳に回数の記載なし/);
    assert.equal(h.posts.length, 0);
    const form = h.run("rxForm")(1, rx, () => {});
    host.replaceChildren(form);
    await settle();
    h.type(form, "合成訂正", form.querySelector('[name="note"]'));
    for (const altered of [true, false]) {
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
        paper_origin: altered ? {...origin, split: null} : origin, three_layer});
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.updated().length, altered ? 0 : 1);
    }
    assert.deepEqual(h.updated()[0][1].values.paper_origin, origin);
    assert.equal(h.reviews.length, 1);
    assert.ok(h.reviews[0].controls.some(control => content(control).includes("後発品変更不可")));
  } finally {host.remove(); h.restore();}
}
module.exports.push(whenPharmacy(collected("1626 paper correction and linked history", paperCorrectionAndHistory)));

module.exports.push(whenPharmacy(collected("1874 continuation paper", () => require("../rx_carryover").checkCarryover("paper"))));
module.exports.push(whenPharmacy(collected("1874 continuation unavailable", () => require("../rx_carryover").checkCarryover("unavailable"))));

async function checkSavedMissingReview() {
  const {rxWorkspaceHarness} = require("../rx_support");
  const {document} = require("../runtime");
  const source = {source_prescription_id: 5, source_prescription_version: 3, source_position: 2, revision: "a".repeat(64)};
  const candidate = {...source, source_info: {drug_name: "合成錠F", strength: "10mg", issued_on: "2026-09-10"},
    state: "pending", evidence: [{adjustment_id: 4, version: 3, prescription_id: 6, prescription_version: 2,
      reason: "合成の調整理由", outcome: "not_dispensed", issued_on: "2026-10-02"}]};
  const rx = {patient_id: 1, prescription_id: 9, version: 2, issued_on: "2026-11-01"};
  const path = "hc/pharmacy/zero-dispense-followups";
  for (const pharmacist of [false, true]) {
    const h = rxWorkspaceHarness({pharmacist});
    const crypto = sandbox.crypto;
    sandbox.crypto = {randomUUID: () => "12345678-1234-4123-8123-123456789012"};
    const review = h.run("rxZeroDispenseReview")(rx, () => true);
    document.body.append(review);
    try {
      const list = {status: "ok", current_id: 9, display_context: {patient_id: 1, issued_on: rx.issued_on},
        issue_versions: [[9, 2]], candidates: [candidate],
        confirmed: [], unresolved: [], excluded: []};
      h.answers[path] = list;
      assert.equal(h.reads.length, 0);
      review.open = true;
      await review.ontoggle();
      assert.match(content(review), /未確認 1薬.*合成錠F.*合成の調整理由/s);
      const confirm = button(review, "確認結果を記録");
      assert.equal(!!confirm, pharmacist);
      assert.equal(h.posts.length, 0);
      if (!pharmacist) continue;
      for (const when of ["confirm", "open", "save"]) {
        let denied = 0;
        const panel = h.run("rxFollowupReference")(rx, candidate, () => true);
        panel.onReferenceInvalid = () => {denied++;};
        document.body.append(panel);
        const refuse = () => {throw Object.assign(new Error("権限なし"), {status: 403});};
        try {
          if (when === "open") h.answers[path] = refuse;
          panel.open = true;
          await panel.ontoggle();
          if (when !== "open") {
            assert.match(content(panel), /合成錠F.*10mg.*合成の調整理由/s);
            if (when === "confirm") h.answers[path] = refuse;
            else {
              h.review(() => "原本を照合");
              h.writes["pharmacy/zero-dispense.review"] = () => ({ok: false, status: 403, data: {error: "forbidden"}});
            }
            await button(panel, "確認結果を記録").onclick();
          }
          assert.doesNotMatch(content(panel), /合成錠F|10mg|合成の調整理由|確認結果を記録/);
          assert.equal(denied, 1);
          assert.equal(h.posts.length, when === "save" ? 1 : 0);
        } finally {
          panel.remove();
          h.answers[path] = list;
          h.posts.length = 0;
        }
      }
      let result;
      h.review(options => {
        const select = options.controls[0].querySelector("select");
        const problems = {show: issues => issues.length > 0};
        assert.equal(options.collect(problems), null);
        select.value = "原本を照合";
        return options.collect(problems);
      });
      h.writes["pharmacy/zero-dispense.review"] = sent => {
        result = sent.values;
        const record = {...result, review_id: 17};
        list.candidates = [];
        list.confirmed = [{...candidate, state: "confirmed", review: record}];
        return {ok: true, data: {record}};
      };
      await Promise.all([confirm.onclick(), confirm.onclick()]);
      assert.equal(h.posts.length, 1);
      assert.deepEqual(result, {...source, patient_id: 1, prescription_id: 9, prescription_version: 2,
        reason: "原本を照合", action: "confirm"});
      assert.match(content(review), /確認済み 1薬.*原本を照合/s);
      assert.equal(button(review, "確認結果を記録"), null);
      const undo = button(review, "確認を取り消す");
      undo.closest("details").open = true;
      list.confirmed = [];
      list.candidates = [candidate];
      await undo.onclick();
      assert.equal(h.posts.length, 1, "another operator's withdrawal retired this decision");
      assert.match(content(review), /根拠が変わりました/);
      list.issue_versions = [[9, 3]];
      await review.ontoggle();
      assert.doesNotMatch(content(review), /合成錠F|未確認 1薬/);
      list.issue_versions = [[9, 2]];
      let resolve;
      h.answers[path] = () => new Promise(done => {resolve = done;});
      const pending = review.ontoggle();
      review.refreshActorRead();
      resolve(list);
      await pending;
      assert.doesNotMatch(content(review), /合成錠F/);
    } finally {review.remove(); sandbox.crypto = crypto; h.restore();}
  }
}

module.exports.push(whenPharmacy(collected("2024 保存済み処方の確認を薬剤師だけに限定し、先行判断と旧応答を退ける", checkSavedMissingReview)));

async function checkMissingInquiry() {
  const {rxWorkspaceHarness} = require("../rx_support");
  const {document} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  const crypto = sandbox.crypto;
  sandbox.crypto = {randomUUID: () => "12345678-1234-4123-8123-123456789012"};
  const rx = {patient_id: 1, prescription_id: 9, version: 2, issued_on: "2026-11-01"};
  const source = {source_prescription_id: 5, source_prescription_version: 3, source_position: 2, revision: "a".repeat(64)};
  const item = {...source, source_info: {drug_name: "合成錠F", strength: "10mg", issued_on: "2026-09-10"},
    state: "pending", evidence: [{adjustment_id: 4, version: 3, prescription_id: 6, prescription_version: 2,
      reason: "合成の調整理由", outcome: "not_dispensed", issued_on: "2026-10-02"}]};
  const another = {...item, source_position: 4, source_info: {...item.source_info, strength: "20mg"}};
  const list = {status: "ok", current_id: 9, display_context: {patient_id: 1, issued_on: rx.issued_on},
    issue_versions: [[9, 2]], candidates: [item, another], confirmed: [], unresolved: [], excluded: []};
  h.answers["hc/pharmacy/zero-dispense-followups"] = list;
  const inquiry = {patient_id: 1, prescription_id: 5, sent_prescription_version: 3, target_current_version: 3,
    inquiry_id: 12, version: 7, kind: "inquiry", status: "sent", category: "residual", target_drug: "合成錠Ｆ",
    sent_at: "2026-10-25T10:00", content: "合成の照会内容", zero_dispense_reviewed: false};
  h.answers["hc/pharmacy/inquiries.of-prescription"] = ({prescription}) => ({items: prescription === 5 ? [
    inquiry, {...inquiry, inquiry_id: 13, target_drug: "合成錠G"}, {...inquiry, inquiry_id: 14, sent_prescription_version: 2},
    {...inquiry, inquiry_id: 15, category: "other"}, {...inquiry, inquiry_id: 16, patient_id: 5}] : []});
  const saved = [];
  const panel = h.run("rxZeroDispenseReview")(rx, () => true, {focusKey: source, onSaved: row => saved.push(row)});
  document.body.append(panel);
  try {
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /複数あるため/);
    assert.doesNotMatch(content(panel), /20mg|既存の照会を選ぶ/);
    list.candidates[1] = {...another, source_info: {...another.source_info, drug_name: "合成錠G"}};
    await panel.ontoggle();
    const pick = panel.querySelector(".review-evidence");
    pick.open = true;
    await pick.ontoggle();
    assert.match(content(panel), /照会12に結ぶ/);
    assert.doesNotMatch(content(panel), /照会1[3456]に結ぶ/);
    h.writes["pharmacy/zero-dispense.review"] = ({values}) => {
      assert.deepEqual(values, {...source, patient_id: 1, prescription_id: 9, prescription_version: 2,
        action: "inquire", reason: "", inquiry_id: 12, inquiry_version: 7});
      list.candidates[0] = {...item, revision: "b".repeat(64), state: "inquiring",
        inquiry: {inquiry_id: 12, version: 7, issue: "answer_changed"}};
      return {ok: true, data: {record: {...values, review_id: 8}}};
    };
    await button(panel, "照会12に結ぶ").onclick();
    assert.equal(saved[0]?.review_id, 8);
    assert.match(content(panel), /根拠が変わりました/);
    assert.doesNotMatch(content(panel), /合成錠G|確認結果を記録/);
    const all = h.run("rxZeroDispenseReview")(rx, () => true);
    panel.append(all);
    all.open = true;
    await all.ontoggle();
    assert.match(content(all), /未確認 2薬.*照会先の処方か回答が変わりました/s);
    const card = all.querySelector(".rx-evidence");
    assert.doesNotMatch(content(card), /確認結果を記録|既存の照会を選ぶ/);
    h.answers["hc/pharmacy/inquiries"] = {items: [inquiry]};
    const linked = card.querySelector(".review-evidence");
    linked.open = true;
    await linked.ontoggle();
    assert.match(content(linked), /合成の照会内容/);
    assert.equal(h.posts.length, 1);
    h.review(() => "照会の対象を再確認");
    h.writes["pharmacy/zero-dispense.review"] = ({values}) => {
      assert.equal(values.action, "withdraw");
      assert.equal(values.reason, "照会の対象を再確認");
      assert.ok(!Object.hasOwn(values, "inquiry_id") && !Object.hasOwn(values, "inquiry_version"));
      return {unknown: true};
    };
    const withdraw = button(card, "照会との紐付けを取り消す");
    await withdraw.onclick();
    await withdraw.onclick();
    assert.equal(h.posts.length, 2);
    assert.ok(button(card, "画面を更新する"));
    // The read-back after a lost reply shows the withdrawal committed. The old inquiry stays spent.
    list.candidates[0] = {...item, revision: "c".repeat(64), review: {review_id: 9, action: "withdraw"}};
    const spent = {...inquiry, zero_dispense_reviewed: true};
    const rows = [spent];
    h.answers["hc/pharmacy/inquiries.of-prescription"] = ({prescription}) => ({items: prescription === 5 ? rows : []});
    await button(card, "画面を更新する").onclick();
    await settle();
    const again = all.querySelector(".review-evidence");
    again.open = true;
    await again.ontoggle();
    assert.match(content(again), /取り消した後も再選択できません/);
    rows.push({...inquiry, inquiry_id: 17}, {...inquiry, inquiry_id: 18, zero_dispense_reviewed: null});
    await again.ontoggle();
    assert.match(content(again), /照会17に結ぶ.*関連付け履歴を確認できません/s);
    assert.doesNotMatch(content(again), /照会1[28]に結ぶ/);
    assert.equal(h.posts.length, 2);
    h.model.staff = [];
    await button(all, "確認結果を記録").onclick();
    assert.equal(h.posts.length, 2);
  } finally {panel.remove(); sandbox.crypto = crypto; h.restore();}
}

module.exports.push(whenPharmacy(collected("2024 同名の照会を選ばせず、指図の1件から既存照会へ戻る", checkMissingInquiry)));

async function checkInquiryAdjustment() {
  const {document, StubEvent} = require("../runtime");
  const h = require("../rx_support").rxWorkspaceHarness({pharmacist: true});
  const crypto = sandbox.crypto, host = document.createElement("div");
  sandbox.crypto = {randomUUID: () => "12345678-1234-4123-8123-123456789012"};
  document.body.append(host);
  try {
    const source = {patient_id: 1, prescription_id: 5, version: 3, issued_on: "2026-10-09", institution: "合成医院",
      lines: [{drug_name: "合成薬A", drug_code: "690000001", code_system: "YJ", usage: "朝食後"}]};
    const target = {...source, prescription_id: 8, version: 2, issued_on: "2026-11-06", lines: [{drug_name: "合成薬B"}]};
    const row = {patient_id: 1, prescription_id: 5, sent_prescription_version: 3, target_current_version: 3,
      inquiry_id: 12, version: 3, category: "residual", target_drug: "合成薬A", answer: "合成の回答", answered_at: "2026-11-06"};
    h.answers["hc/pharmacy/prescriptions"] = {items: [target, source]};
    h.answers["hc/pharmacy/inquiries"] = {items: [{...row, sent_prescription: source}]};
    const form = await sandbox.inquiryResolution(row, () => {}, []);
    host.append(form);
    const field = name => form.querySelector('[name="' + name + '"]');
    assert.match(content(form), /合成薬A.*朝食後/s);
    assert.ok(!field("outcome_1").value);
    field("status").value = "partial";
    field("reflected_scope").value = "pos:1";
    field("reason_1").value = "別の反映先";
    field("reflected_prescription_id").value = "8";
    field("reflected_prescription_id").dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(field("reason_1").value, "");
    field("outcome_1").value = "removed";
    field("role_1").value = "continue";
    field("reason_1").value = "合成の残薬調整";
    const latest = {...row, version: 4, status: "partial", reflected_prescription_id: 8, reflected_version: 2,
      current_version: 2, sent_prescription: source};
    h.writes["pharmacy/inquiry.resolve"] = () => ({ok: false, data: {error: "residual_conflict", batch_index: 1}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.match(content(form), /この薬の処方と交付記録を照合/);
    assert.equal(document.activeElement === field("outcome_1"), true);
    assert.equal(field("reason_1").value, "合成の残薬調整");
    h.posts.length = 0;
    let saved;
    h.writes["pharmacy/inquiry.resolve"] = sent => {
      assert.deepEqual(sent.zero_dispense_adjustments, [{source_prescription_id: 5, source_prescription_version: 3,
        source_position: 1, scope: "linked", outcome: "removed", role: "continue", reason: "合成の残薬調整"}]);
      saved = {...sent.zero_dispense_adjustments[0], patient_id: 1, prescription_id: 8, prescription_version: 2,
        adjustment_id: 4, version: 1, inquiry_id: 12, inquiry_version: 4, valid: true};
      return {ok: true, data: {record: latest, zero_dispense_adjustments: [saved]}};
    };
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 1, content(form));
    assert.equal(saved.source_position, 1);
    h.answers["hc/pharmacy/inquiries"] = {items: [latest]};
    h.answers["hc/pharmacy/zero-dispense-adjustments"] = ({offset, inquiry}) => {
      assert.equal(inquiry, 12);
      if (!offset) return {patient_id: 1, items: [saved], more: true};
      assert.equal(offset, 1);
      return {patient_id: 1, items: [{...saved, adjustment_id: 3, valid: false, cancelled_at: 1,
        reason: "取消前の合成理由", cancel_reason: "合成の訂正"}], more: false};
    };
    for (const readOnly of [true, false]) {
      const panel = sandbox.inquiryAdjustmentHistory(latest, {open: true, isConnected: true}, () => {}, readOnly);
      host.replaceChildren(panel);
      panel.open = true;
      await panel.ontoggle();
      assert.match(content(panel), /合成薬A.*処方から外れた.*合成の残薬調整/s);
      assert.match(content(panel), /取消前の合成理由/);
      assert.doesNotMatch(content(panel), /訂正した内容を記録/);
      assert.equal(content(panel).includes("非交付の記録を取り消す"), !readOnly);
      if (readOnly) continue;
      button(panel, "非交付の記録を取り消す").onclick();
      await settle();
      const cancellation = panel.querySelector("form");
      cancellation.querySelector('[name="reason"]').value = "合成の取消理由";
      h.writes["pharmacy/zero-dispense.cancel"] = sent => {
        assert.deepEqual([sent.id, sent.expected_version, sent.reason], [4, 1, "合成の取消理由"]);
        return {ok: true, data: {record: {...saved, cancelled_at: 1, version: 2}}};
      };
      await cancellation.onsubmit({preventDefault() {}});
      assert.equal(h.posts.length, 2);
      assert.match(h.posts[1][0], /zero-dispense.cancel/);
    }
  } finally {host.remove(); sandbox.crypto = crypto; h.restore();}
}
module.exports.push(whenPharmacy(collected("2010 伝達時の元行だけを反映と同時に保存し、一度だけ表示", checkInquiryAdjustment)));
