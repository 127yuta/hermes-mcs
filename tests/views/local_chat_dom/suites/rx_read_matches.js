"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, Element, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxChecked, RX_TEST_AM} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const route = "hc/pharmacy/prescriptions";
const match = {kind: "prescription", id: 7, version: 3, reason: "recent_source", conflict: false,
  date_basis: "issued", issued_on: "2026-12-17", dispensed_on: null, institution: "合成医院", department: "内科",
  differences: {drug: "different", usage: "unknown", days: "same"}};
const book = {date_basis: "dispensed", dispensed_on: "2026-12-18", record: {issued_on: ""}, matches: [match]};
const saved = rxPreviousRecord({issued_on: match.issued_on, institution: match.institution});
const row = dialog => dialog.querySelector(".lookup-row");

async function withDialog(test) {
  const h = rxWorkspaceHarness();
  const focus = document.activeElement, show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    await test(h, () => dialog);
  } finally {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    document.activeElement = focus;
    h.restore();
  }
}

async function withMatches(test) {
  await withDialog(async (h, shown) => {
    const form = document.createElement("form"), day = document.createElement("input");
    day.name = "issued_on";
    day.value = "2026-12-16";
    form.append(day);
    document.body.append(form);
    const open = (data = book, current = () => true) => {
      const trigger = h.run("rxMatchButton")(1, data, current);
      assert.equal(trigger.type, "button");
      assert.equal(trigger.getAttribute("aria-haspopup"), "dialog");
      form.append(trigger);
      trigger.focus();
      trigger.click();
      assert.ok(shown()?.open);
      return {trigger, dialog: shown()};
    };
    try {
      await test(h, open);
      assert.equal(day.value, "2026-12-16");
      assert.deepEqual(h.posts, []);
      assert.deepEqual(h.reviews, []);
    } finally {form.remove();}
  });
}

async function matchSummaries() {
  await withMatches(async (h, open) => {
    const make = h.run("rxMatchButton"), day = h.run("dayLabel");
    for (const data of [{}, {matches: []}]) assert.equal(make(1, data, () => true), null);
    const source = {...match, id: 9, kind: "dispensing", reason: "same_dispensed_on", date_basis: "dispensed",
      issued_on: null, dispensed_on: book.dispensed_on, note: "非表示の補足"};
    const {trigger, dialog} = open({...book, matches: [match, {...match, id: 8, reason: "same_drugs",
      issued_on: book.dispensed_on}, source], more_matches: true, conflicts: ["内部だけの一覧"]});
    assert.equal(trigger.textContent, "候補を見る");
    const rows = dialog.querySelectorAll(".lookup-row");
    assert.equal(rows.length, 3);
    assert.equal(document.activeElement, rows[0]);
    assert.match(content(dialog), /合成 花子（患者ID 1）/);
    assert.match(content(dialog), /読み取り時の内容と比較/);
    assert.match(content(dialog), /一部を表示/);
    assert.doesNotMatch(content(dialog), /非表示の補足|内部だけの一覧|要確認/);
    assert.ok(content(rows[0]).includes("交付日 " + day(match.issued_on)));
    assert.match(content(rows[0]), /参考.*同じ処方元.*調剤日以前/);
    assert.match(content(rows[0]), /薬は異なる ／ 用法は比較できません ／ 日数は同じ/);
    assert.match(content(rows[1]), /調剤日と同じ日に交付・薬が同じ/);
    assert.equal(rows[2].tagName, "div");
    assert.match(content(rows[2]), /調剤資料ID 9/);
    assert.ok(content(rows[2]).includes("調剤日 " + day(book.dispensed_on)));
    assert.doesNotMatch(content(rows[2]), /交付日|処方を見る/);
    assert.deepEqual(h.reads, []);
    button(dialog, "閉じる").click();
    assert.equal(document.activeElement, trigger);
    const checked = open({header: {issued_on: match.issued_on}, matches: [
      {...match, conflict: true, reason: "same_source", dispensed_on: book.dispensed_on},
      {...match, conflict: true, reason: "same_institution", id: 10}, {...match, reason: "same_drugs", id: 11}]});
    assert.equal(checked.trigger.textContent, "候補を確認");
    assert.match(content(checked.dialog), /入力内容と比較/);
    assert.match(content(checked.dialog), /要確認.*交付日と処方元が同じ/);
    assert.match(content(checked.dialog), /要確認.*交付日と医療機関が同じ.*診療科は未確認/);
    assert.match(content(checked.dialog), /参考.*交付日と薬が同じ/);
    assert.match(content(row(checked.dialog)), /交付日.*調剤日/);
    assert.deepEqual(h.reads, []);
  });
}

async function matchReadOnly() {
  await withMatches(async (h, open) => {
    h.answers[route] = {items: [saved]};
    const {dialog} = open();
    const first = row(dialog);
    first.click();
    await settle();
    assert.deepEqual(h.reads, [[route, {patient: 1, id: 7}]]);
    const view = dialog.querySelector(".rx-read");
    assert.match(content(view), /見本錠A 5mg/);
    assert.match(content(view), /合成のメモ/);
    assert.doesNotMatch(content(dialog), /保存|登録する|直す/);
    const back = button(dialog, "候補一覧に戻る");
    assert.equal(document.activeElement, back);
    back.click();
    assert.equal(document.activeElement, first);
    assert.equal(dialog.querySelector(".rx-read"), null);
    assert.equal(h.reads.length, 1);
  });
}

async function matchRejected() {
  await withMatches(async (h, open) => {
    const {dialog} = open();
    const mismatches = [{patient_id: 2}, {prescription_id: 2}, {version: 4}, {voided_at: 1}, {voided_at: undefined},
      {issued_on: "2026-11-18"}, {dispensed_on: "2026-12-18"}];
    for (const items of [[], [saved, saved], ...mismatches.map(change => [{...saved, ...change}])]) {
      h.answers[route] = {items};
      row(dialog).click();
      await settle();
      assert.match(content(dialog), /照合できません/);
      assert.doesNotMatch(content(dialog), /合成のメモ|見本錠A/);
      button(dialog, "候補一覧に戻る").click();
    }
    h.answers[route] = () => {throw new Error("内部の取得情報");};
    row(dialog).click();
    await settle();
    assert.match(content(dialog), /読み込めませんでした/);
    assert.doesNotMatch(content(dialog), /内部の取得情報/);
    h.answers[route] = {items: [saved]};
    button(dialog, "もう一度読み込む").click();
    await settle();
    assert.match(content(dialog.querySelector(".rx-read")), /見本錠A 5mg/);
  });
}

async function lateMatch() {
  await withMatches(async (h, open) => {
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const {dialog} = open({...book, matches: [match, {...match, id: 8}]});
    const [first, second] = dialog.querySelectorAll(".lookup-row");
    first.click();
    const old = finish;
    button(dialog, "候補一覧に戻る").click();
    second.click();
    finish({items: [{...saved, prescription_id: 8, note: "後から開いた合成処方"}]});
    await settle();
    old({items: [saved]});
    await settle();
    assert.match(content(dialog), /後から開いた合成処方/);
    assert.doesNotMatch(content(dialog), /合成のメモ/);
    button(dialog, "候補一覧に戻る").click();
    first.click();
    dialog.close();
    finish({items: [saved]});
    await settle();
    assert.doesNotMatch(content(dialog), /合成のメモ/);
  });
}

async function previewDuringMatch() {
  await withMatches(async (h, open) => {
    const {trigger, dialog} = open();
    const first = row(dialog);
    trigger.updateMatches({header: {issued_on: match.issued_on}, matches: [
      {...match, id: 20, conflict: true, reason: "same_source", institution: "合成の変更後医院"}]});
    assert.equal(trigger.textContent, "候補を確認");
    assert.equal(document.activeElement, first);
    assert.match(content(dialog), /読み取り時の内容と比較/);
    assert.doesNotMatch(content(dialog), /変更後医院/);
    h.answers[route] = {items: [saved]};
    first.click();
    trigger.updateMatches({matches: []});
    await settle();
    assert.ok(trigger.hidden);
    assert.ok(dialog.open);
    assert.match(content(dialog.querySelector(".rx-read")), /見本錠A 5mg/);
    assert.deepEqual(h.reads, [[route, {patient: 1, id: 7}]]);
    dialog.close();
    assert.equal(document.activeElement.name, "issued_on");
    trigger.click();
    assert.equal(document.body.querySelector(".rx-match-dialog"), null);
    trigger.updateMatches({header: {issued_on: match.issued_on}, matches: [{...match, reason: "same_drugs", id: 9}]});
    assert.ok(!trigger.hidden);
    trigger.click();
    const next = document.body.querySelector(".rx-match-dialog");
    assert.match(content(next), /入力内容と比較/);
    assert.match(content(next), /処方ID 9/);
    assert.doesNotMatch(content(next), /読み取り時|変更後医院/);
  });
}

async function matchScopeChanged() {
  for (const change of [{actor: 2}, {staff: [{staff_id: 1, active: false}]}, {patient: 2}, {patient: null},
    {scope: "limited", scopeResolved: {patients: []}}, null]) {
    await withMatches(async (h, open) => {
      let finish, valid = true;
      h.answers[route] = () => new Promise(resolve => {finish = resolve;});
      const {trigger, dialog} = open(book, () => valid);
      row(dialog).click();
      if (change) Object.assign(h.model, change); else valid = false;
      finish({items: [saved]});
      await settle();
      assert.ok(!dialog.open);
      assert.doesNotMatch(content(dialog), /合成のメモ/);
      trigger.click();
      assert.equal(h.reads.length, 1);
    });
  }
}

async function invalidMatchSummary() {
  await withMatches(async (h, open) => {
    const {dialog} = open({matches: [{...match, id: 0}, {...match, version: "3"},
      {...match, kind: "other"}, {...match, date_basis: "dispensed"}]});
    assert.match(content(dialog), /候補の情報を確認できません/);
    assert.doesNotMatch(content(dialog), /合成医院|処方を見る/);
    assert.equal(row(dialog), null);
    assert.deepEqual(h.reads, []);
  });
}

// Enter through the register, including scan-start and the single-paper shortcut.
async function withScannedMatch(kind, test) {
  await withDialog(async (h, shown) => {
    const paper = kind === "rx", fixture = require("../../../fixtures/rx_read_scan.json").complete;
    const draft = {source_kind: kind, source_version: paper ? "11" : "08", read_id: "match-" + kind,
      date_basis: paper ? "issued" : "dispensed", dispensed_on: paper ? null : book.dispensed_on,
      matches: [paper ? {...match, reason: "same_source", conflict: true} : match], checks: [],
      record: {institution: match.institution, department: match.department, issued_on: paper ? match.issued_on : "",
        prescriber: "", prescription_kind: "", lines: [rxElectronicLine("合成の読取薬", {selection_digest: "d".repeat(64)})],
        product_units: {"1": "錠"}, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}}};
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[route] = {items: [saved], more: false, previous: []};
    h.writes["pharmacy/prescription.scan"] = () => ({ok: true, data: {...fixture, drafts: [draft],
      rp_count: 1, line_count: 1}});
    h.writes["pharmacy/prescription.scan-start"] = () => ({ok: true, data: {ok: true}});
    h.writes["pharmacy/prescription.scan-discard"] = () => ({ok: true, data: {}});
    const crypto = sandbox.crypto;
    const card = h.run("rxHistory")(1, () => true);
    document.body.append(card);
    let panel;
    try {
      sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000010"};
      await settle();
      button(card, "QRを読む").click();
      panel = card.querySelector(".rx-scan");
      const file = panel.querySelector("input");
      file.files = [{size: 20}];
      await file.onchange();
      await button(panel, "処方入力へ").onclick();
      await settle();
      assert.equal(h.posts.filter(([path]) => path.endsWith(".scan-start")).length, 1);
      await test({h, card, panel, shown});
    } finally {
      panel?.leave();
      card.remove();
      if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    }
  });
}

async function prescriptionScanMatch() {
  await withScannedMatch("rx", async ({h, card, panel, shown}) => {
    const form = panel.querySelector(".rx-workspace"), trigger = form.querySelector(".rx-match-button");
    assert.equal(trigger.textContent, "候補を確認");
    trigger.click();
    assert.match(content(shown()), /読み取り時の内容と比較/);
    row(shown()).click();
    await settle();
    assert.match(content(shown().querySelector(".rx-read")), /見本錠A/);
    shown().close();
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成の読取薬");
    // A reference candidate remains until save. Only the edited date and the original row are sent.
    const day = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-12-19", day);
    h.writes["pharmacy/prescription.preview"] = body => {
      const result = rxChecked(body, {matches: [{...match, id: 73, issued_on: day.value, reason: "same_drugs",
        differences: {drug: "same", usage: "same", days: "same"}}]});
      result.data.header.issued_on_basis = "corrected";
      return result;
    };
    h.writes["pharmacy/prescription.create"] = ({values}) => ({ok: true, data: {record: {
      ...values, prescription_id: 31, patient_id: 1, version: 1, entry_method: "read", issued_on_basis: "corrected",
      dispensed_on: null, read_source_kind: "rx", read_source_version: "11", rp_numbers: [1]}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.deepEqual(body.read, {id: "match-rx", row_ids: [1], excluded: []});
    assert.equal(body.values.issued_on, "2026-12-19");
    assert.equal(body.values.lines[0].drug_name, "合成の読取薬");
    assert.doesNotMatch(JSON.stringify(body), /matches|見本錠A/);
    assert.equal(card.querySelector(".rx-scan"), null);
    assert.equal(form.querySelector(".rx-match-button"), null);
    trigger.click();
    assert.ok(!shown().open);
  });
}

async function bookScanMatch() {
  await withScannedMatch("techo", async ({h, card, panel, shown}) => {
    assert.equal(panel.querySelector("form"), null);
    const choose = panel.querySelector(".rx-match-button");
    choose.click();
    assert.match(content(shown()), /調剤日以前/);
    shown().close();
    button(panel, "新しい処方として入力する").click();
    await settle();
    const form = panel.querySelector(".rx-workspace"), day = form.querySelector('[name="issued_on"]');
    const trigger = form.querySelector(".rx-match-button");
    h.flush();
    await settle();
    trigger.click();
    row(shown()).click();
    await settle();
    assert.match(content(shown().querySelector(".rx-read")), /見本錠A/);
    shown().close();
    assert.equal(day.value, "");
    assert.ok(!h.posts.some(([path]) => path.endsWith(".preview")));

    const pending = new Map();
    h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve =>
      pending.set(body.values.issued_on, matches => resolve(rxChecked(body, {matches}))));
    const edit = async date => {
      h.type(form, date, day);
      h.flush();
      await settle();
      assert.ok(pending.has(date));
    };
    await edit("2026-12-15");
    await edit("2026-12-17");
    pending.get("2026-12-17")([{...match, reason: "same_source", conflict: true, id: 72}]);
    await settle();
    pending.get("2026-12-15")([]);
    await settle();
    assert.equal(form.querySelector(".rx-match-button"), trigger);
    trigger.click();
    assert.match(content(shown()), /入力内容と比較[\s\S]*処方ID 72/);
    shown().close();
    await edit("2026-12-16");
    trigger.click();
    assert.match(content(shown()), /読み取り時の内容と比較[\s\S]*処方ID 7・/);
    shown().close();
    await button(panel, "やめる").onclick();
    pending.get("2026-12-16")([{...match, id: 81}]);
    await settle();
    assert.equal(card.querySelector(".rx-scan"), null);
    trigger.click();
    choose.click();
    assert.ok(!shown().open);
    assert.equal(h.created().length, 0);
  });
}

async function switchedChartDuringMatch() {
  await withScannedMatch("techo", async ({h, card, panel, shown}) => {
    const trigger = panel.querySelector(".rx-match-button");
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    trigger.click();
    row(shown()).click();
    h.model.patient = 2;
    finish({items: [saved]});
    await settle();
    assert.ok(!shown().open);
    assert.doesNotMatch(content(shown()), /合成のメモ|見本錠A/);
    assert.equal(card.querySelector(".rx-scan"), null);
    assert.equal(h.posts.filter(([path]) => path.endsWith(".scan-discard")).length, 1);
    assert.equal(h.created().length, 0);
  });
}

module.exports = [matchSummaries, matchReadOnly, matchRejected, lateMatch, previewDuringMatch, matchScopeChanged,
  invalidMatchSummary, prescriptionScanMatch, bookScanMatch, switchedChartDuringMatch]
  .map(test => whenPharmacy(collected("1609 " + test.name, test)));
