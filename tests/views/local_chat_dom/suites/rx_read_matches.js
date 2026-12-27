"use strict";
const assert = require("node:assert/strict");
const {document, Element, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const route = "hc/pharmacy/prescriptions";
const match = {kind: "prescription", id: 7, version: 3, reason: "recent_source", conflict: false,
  date_basis: "issued", issued_on: "2026-12-17", dispensed_on: null, institution: "合成医院", department: "内科",
  differences: {drug: "different", usage: "unknown", days: "same"}};
const book = {date_basis: "dispensed", dispensed_on: "2026-12-18", record: {issued_on: ""}, matches: [match]};
const saved = rxPreviousRecord({issued_on: match.issued_on, institution: match.institution});
const row = dialog => dialog.querySelector(".lookup-row");

async function withMatches(test) {
  const h = rxWorkspaceHarness(), make = h.run("rxMatchButton");
  const focus = document.activeElement, show = Element.prototype.showModal, close = Element.prototype.close;
  const form = document.createElement("form"), day = document.createElement("input");
  day.name = "issued_on";
  day.value = "2026-12-16";
  form.append(day);
  document.body.append(form);
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    const open = (data = book, current = () => true) => {
      const trigger = make(1, data, current);
      assert.equal(trigger.type, "button");
      assert.equal(trigger.getAttribute("aria-haspopup"), "dialog");
      form.append(trigger);
      trigger.focus();
      trigger.click();
      assert.ok(dialog?.open);
      return {trigger, dialog};
    };
    await test(h, open);
    assert.equal(day.value, "2026-12-16");
    assert.deepEqual(h.posts, []);
    assert.deepEqual(h.reviews, []);
  } finally {
    if (dialog?.open) dialog.close();
    form.remove();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    document.activeElement = focus;
    h.restore();
  }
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

module.exports = [matchSummaries, matchReadOnly, matchRejected, lateMatch, previewDuringMatch, matchScopeChanged, invalidMatchSummary]
  .map(test => whenPharmacy(collected("1609 " + test.name, test)));
