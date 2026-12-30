"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, Element, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxChecked, rxSplitFill, RX_TEST_AM} = require("../rx_support");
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
      {...match, conflict: true, reason: "same_source", dispensed_on: book.dispensed_on,
        fill: {kind: "refill", refill_count: 3, current_fill: null}},
      {...match, conflict: true, reason: "same_institution", id: 10, fill: {kind: "split", split: null}},
      {...match, reason: "same_drugs", id: 11, fill: rxSplitFill()}]});
    assert.match(content(checked.dialog), /リフィル 総使用3回.*何回目かは原本で確認/);
    assert.match(content(checked.dialog), /分割の記載あり・今回量は原本で確認/);
    assert.match(content(checked.dialog), /原本.*剤1 今回14日分.*訂正後の指示.*剤1 今回8日分.*剤2 今回10日分.*登録 1行目 7日分、2行目 10日分/);
    const label = h.run("rxFillLabel");
    const split = rxSplitFill();
    assert.equal(label(split).split("分割 全2回の1回目").length, 2);
    assert.match(label({...split, split: {current: 2, total: 2}}), /原本 分割 全2回の1回目.*訂正後の指示 分割 全2回の2回目/);
    const uncertain = label({kind: "split", split: {current: 1, total: 2}, portions: [
      {rp_no: 1, current: null, total: 28, unit: "日分"}, {rp_no: 3, current: 3, total: 9, unit: "回分"}],
    registered: [{days: null, times: 3}, {days: null, times: null}]});
    assert.match(uncertain, /剤1 今回量は原本で確認、剤3 今回3回分／全9回分.*登録 1行目 3回分、2行目 未確認/);
    assert.doesNotMatch(uncertain, /28日分|今回null/);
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
    assert.deepEqual(h.reads, [[route, {patient: 1, id: 7, actor: 1}]]);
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
    assert.deepEqual(h.reads, [[route, {patient: 1, id: 7, actor: 1}]]);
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

async function interruptedMatch() {
  for (const order of ["before", "after", "alreadyShown"]) {
    await withScannedMatch("rx", async ({h, panel, shown}) => {
      const form = panel.querySelector(".rx-workspace"), hidden = document.hidden;
      const trigger = form.querySelector(".rx-match-button");
      let finish;
      h.answers[route] = () => new Promise(resolve => {finish = () => resolve({items: [saved]});});
      h.writes["pharmacy/prescription.preview"] = body => {
        const result = rxChecked(body, {matches: [{...match, version: 4}]});
        result.data.header.issued_on_basis = "rx_51";
        return result;
      };
      try {
        trigger.click();
        const old = shown();
        assert.match(content(row(old)), /第3版/);
        row(old).click();
        if (order === "alreadyShown") {finish(); await settle(); assert.ok(old.querySelector(".rx-read"));}
        document.hidden = true;
        form.entryVisibility(true);
        if (order === "before") {finish(); await settle();}
        document.hidden = false;
        form.entryVisibility(false);
        await settle();
        if (order === "after") {finish(); await settle();}
        assert.ok(!old.open && !old.isConnected);
        if (order !== "alreadyShown") assert.equal(old.querySelector(".rx-read"), null);
        assert.ok(!trigger.hidden);
        trigger.click();
        assert.match(content(row(shown())), /第4版/);
        h.answers[route] = {items: [{...saved, version: 4, note: "合成の新版"}]};
        row(shown()).click();
        await settle();
        assert.match(content(shown().querySelector(".rx-read")), /合成の新版/);
        assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成の読取薬");
        assert.equal(h.created().length, 0);
      } finally {document.hidden = hidden;}
    });
  }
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

async function bookCautionWhileLoading(result) {
  await withScannedMatch("techo", async ({h, panel, shown}) => {
    const known = {...h.patient, caution_note: "合成の既知の注意"};
    Object.assign(h.model.patientIdentity, known);
    let finish;
    h.answers["hc/patient"] = () => new Promise(resolve => {finish = resolve;});
    button(panel, "新しい処方として入力する").click();
    await settle();
    const form = panel.querySelector(".rx-workspace");
    if (result === "failed") {finish(null); await settle();}
    form.querySelector(".rx-match-button").click();
    row(shown()).click();
    await settle();
    const detail = shown().querySelector(".rx-read");
    assert.match(content(form), /合成の既知の注意/);
    assert.match(content(detail), /合成の既知の注意/);
    assert.equal(form.reviewPatient(), null, "a note alone never authorizes a write");
    if (result === "failed") {
      shown().close();
      h.answers["hc/patient"] = {patient: known};
      await button(form.querySelector(".rx-allergies"), "更新する").onclick();
      assert.equal(form.reviewPatient().expected_patient_version, known.version);
    } else {
      const fresh = {...known, version: 5, caution_note: result === "cleared" ? "" : "合成の新しい注意"};
      finish({patient: fresh});
      await settle();
      assert.equal(form.reviewPatient().expected_patient_version, 5);
      assert.ok(shown().open && shown().contains(detail));
      for (const owner of [form, detail]) {
        assert.doesNotMatch(content(owner), /合成の既知の注意/);
        if (fresh.caution_note) assert.match(content(owner), /合成の新しい注意/);
        else assert.doesNotMatch(content(owner), /患者の注意事項/);
      }
    }
    assert.equal(h.created().length, 0);
  });
}

async function bookCautionAfterRetry(result) {
  await withScannedMatch("techo", async ({h, card, panel, shown}) => {
    Object.assign(h.model.patientIdentity, h.patient, {caution_note: result === "added" ? "" : "合成の既知の注意"});
    h.answers["hc/patient"] = null;
    button(panel, "新しい処方として入力する").click();
    await settle();
    const form = panel.querySelector(".rx-workspace");
    const inspect = async owner => {
      owner.querySelector(".rx-match-button").click();
      row(shown()).click();
      await settle();
      return shown().querySelector(".rx-read");
    };
    const caution = owner => owner.querySelector(".rx-patient-caution")?.textContent || "";
    const before = caution(form);
    const item = card.querySelector(".rx-history").querySelector(".rx-record");
    if (result === "retry") {
      item.open = true;
      item.ontoggle();
      await settle();
      assert.equal(caution(item.querySelector(".rx-read")), before);
    }
    let finish;
    h.answers["hc/patient"] = () => new Promise(resolve => {finish = resolve;});
    const retry = result === "retry" || result === "failed";
    if (retry) await form.onsubmit({preventDefault() {}});
    const loading = (retry ? form.querySelector(".rx-reload-person") : button(form.querySelector(".rx-allergies"), "更新する")).onclick();
    const detail = await inspect(form);
    assert.equal(caution(form), before);
    assert.equal(caution(detail), before);
    assert.equal(form.reviewPatient(), null);
    const cleared = result === "cleared", failed = result === "failed";
    finish(failed ? null : {patient: {...h.patient, version: 5, caution_note: cleared ? "" : "合成の更新後の注意"}});
    await loading;
    const expected = failed ? before : cleared ? "" : "患者の注意事項　合成の更新後の注意";
    assert.equal(caution(form), expected);
    assert.equal(caution(detail), expected);
    assert.equal(form.reviewPatient()?.expected_patient_version, failed ? undefined : 5);
    shown().close();
    button(form, "電子お薬手帳QRに戻る").click();
    const returned = await inspect(panel.querySelector(".rx-read-queue"));
    assert.equal(caution(returned), expected);
    shown().close();
    button(panel, "既存の処方を確認する").click();
    item.open = true;
    item.ontoggle();
    await settle();
    assert.equal(caution(item.querySelector(".rx-read")), expected);
    button(panel, "既存の処方を確認する").click();
    assert.equal(item.querySelector(".rx-read").querySelectorAll(".rx-patient-caution").length, 1);
    assert.equal(h.model.patientIdentity.version, h.patient.version, "the chart heading owns its own edition");
    assert.equal(h.created().length, 0);
  });
}

async function interruptedQueueMatch(order) {
  await withScannedMatch("techo", async ({h, panel, shown}) => {
    const trigger = panel.querySelector(".rx-match-button"), list = panel.querySelector(".rx-read-queue");
    const hidden = document.hidden;
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = () => resolve({items: [saved]});});
    try {
      trigger.click();
      const old = shown();
      row(old).click();
      if (order === "shown") {finish(); await settle(); assert.ok(old.querySelector(".rx-read"));}
      if (order === "park") assert.ok(panel.park());
      else {
        document.hidden = true;
        list.entryVisibility?.(true);
        document.hidden = false;
        list.entryVisibility?.(false);
      }
      assert.ok(!old.open && !old.isConnected);
      if (order !== "shown") {finish(); await settle(); assert.equal(old.querySelector(".rx-read"), null);}
      assert.equal(panel.querySelector(".rx-workspace"), null);
      assert.equal(h.created().length, 0);
      if (order === "park") return;
      h.answers[route] = {items: [{...saved, version: 4}]};
      trigger.click();
      row(shown()).click();
      await settle();
      assert.match(content(shown()), /最新の処方歴/);
      assert.equal(shown().querySelector(".rx-read"), null);
    } finally {document.hidden = hidden;}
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

async function reconcileHoldRequiresReviewAndKeepsRequestKey() {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  let serial = 0;
  try {
    sandbox.crypto = {randomUUID: () => `11111111-1111-4111-8111-${String(++serial).padStart(12, "0")}`};
    const digest = "c".repeat(64);
    h.writes["pharmacy/prescription.reconcile-preview"] = body => ({
      ok: true,
      data: {
        action: body.action, digest,
        source: {dispensed_on: "2026-12-18", source_institution: "合成中央病院", source_department: "内科",
          lines: [{position: 1, drug_name: "合成後発錠5mg", amount: "2", unit: "錠", usage: "朝夕", quantity: 10, quantity_unit: "日分", unknown_reasons: []}]},
      },
    });
    let attempts = 0;
    h.writes["pharmacy/prescription.reconcile"] = () => {
      attempts++;
      if (attempts === 1) return {unknown: true};
      return {ok: true, data: {record: {read_source_id: 91, patient_id: 1, version: 1, state: "pending"}}};
    };
    const done = [];
    const box = h.run("rxReconcileActions")({
      patientId: 1, patientVersion: 2, readId: "read-hold-1", patientUnknown: true,
      onDone: (rec, action) => done.push([rec.read_source_id, action]),
    });
    document.body.append(box);
    try {
      // 患者未照合時は本人確認チェックなしで preview にも進めない。
      await button(box, "調剤資料として保留").onclick();
      await settle();
      assert.equal(h.posts.length, 0);
      assert.match(content(box), /原本で本人を確認/);

      // 本人確認チェック後、最終確認ダイアログをキャンセルすれば reconcile は 0 回。
      const check = box.querySelector('[name="patient_confirmed"]');
      check.checked = true;
      h.review(() => false);
      await button(box, "調剤資料として保留").onclick();
      await settle();
      assert.equal(h.posts.filter(([p]) => p.endsWith("reconcile-preview")).length, 1);
      assert.equal(h.posts.filter(([p]) => p.endsWith("reconcile-preview"))[0][1].patient_confirmed, true);
      assert.equal(h.posts.filter(([p]) => p.endsWith("prescription.reconcile")).length, 0);
      assert.equal(h.reviews.length, 1);
      assert.match(JSON.stringify(h.reviews[0].fields), /処方 \+0 ／ 調剤作業 \+0 ／ 調剤資料 \+1/);

      // 承認後に結果不明となった場合、同一 request_key を保持して再送ロック・再送する。
      h.review(() => true);
      await button(box, "調剤資料として保留").onclick();
      await settle();
      const firstWrites = h.posts.filter(([p]) => p.endsWith("prescription.reconcile"));
      assert.equal(firstWrites.length, 1);
      assert.match(firstWrites[0][1].request_key, /^\d+-11111111-1111-4111-8111-000000000001$/);
      assert.equal(button(box, "調剤資料として保留").disabled, true);
      const resend = box.querySelector(".rx-reconcile-resend");
      assert.ok(!resend.hidden);
      await resend.onclick();
      await settle();
      const allWrites = h.posts.filter(([p]) => p.endsWith("prescription.reconcile"));
      assert.equal(allWrites.length, 2);
      assert.deepEqual(allWrites[1][1], allWrites[0][1], "retry must keep identical request_key and digest");
      assert.deepEqual(done, [[91, "hold"]]);
    } finally {box.remove();}
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function reconcileLinkManyToManyCompareAndReview() {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "22222222-2222-4222-8222-000000000001"};
    const previewBase = {
      action: "link", patient_id: 1, patient_version: 2,
      prescription: {
        prescription_id: 7, version: 3, issued_on: "2026-12-17",
        lines: [
          {position: 1, drug_name: "合成先発錠5mg", dosage: {amount: "2", unit: "錠"}, usage: "1日2回 朝夕食後", days: 14},
          {position: 2, drug_name: "合成胃薬錠10mg", dosage: {amount: "1", unit: "錠"}, usage: "1日1回 朝食後", days: 14},
        ],
      },
      source: {
        read_source_id: null, version: null, state: "preview",
        dispensed_on: "2026-12-18", source_institution: "合成医院", source_department: "内科",
        lines: [
          {position: 1, drug_name: "合成後発錠5mg", strength: "5mg", amount: "1", unit: "錠", usage: "朝食後", quantity: 14, quantity_unit: "日分", unknown_reasons: []},
          {position: 2, drug_name: "合成後発錠5mg", strength: "5mg", amount: "1", unit: "錠", usage: "夕食後", quantity: 77, quantity_unit: "日分", unknown_reasons: []},
          {position: 3, drug_name: "合成追加軟膏", strength: "0.1%", amount: "10", unit: "g", usage: "塗布", quantity: 1, quantity_unit: "本", unknown_reasons: ["amount_basis"]},
        ],
      },
      proposals: [{source_position: 1, prescription_position: 1, reason: "ingredient_strength_form"}],
      unmatched: [
        {source_position: 2, unmatched_reason: "ambiguous"},
        {source_position: 3, unmatched_reason: "incomparable"},
        {prescription_position: 2, unmatched_reason: "unmatched"},
      ],
      comparisons: [
        {prescription_position: 1, source_position: 1, fields: {
          brand: {status: "different", prescription: "合成先発錠5mg", source: "合成後発錠5mg", reason: null},
          usage: {status: "unknown", prescription: "1日2回 朝夕食後", source: "朝食後", reason: "unverified_usage"},
          days: {status: "same", prescription: 14, source: 14, reason: null},
        }},
      ],
    };
    const previews = [];
    h.writes["pharmacy/prescription.reconcile-preview"] = body => {
      previews.push(body);
      if (!body.pairs) return {ok: true, data: {...previewBase, digest: null, pairs: [], comparison_count: 1, more_comparisons: false}};
      const matched = body.pairs.filter(p => !p.unmatched_reason);
      const comparisons = [...previewBase.comparisons, {...matched[1], fields: {
        days: {status: "different", prescription: 14, source: 77},
      }}];
      return {ok: true, data: {...previewBase, digest: "d".repeat(64), pairs: matched, proposals: [],
        unmatched: body.pairs.filter(p => p.unmatched_reason).reverse(), comparisons, comparison_count: 2, more_comparisons: false}};
    };
    h.writes["pharmacy/prescription.reconcile"] = () => ({
      ok: true, data: {record: {read_source_id: 55, patient_id: 1, version: 2, state: "linked", prescription_id: 7, prescription_version: 3}},
    });
    const box = h.run("rxReconcileActions")({
      patientId: 1, patientVersion: 2, readId: "read-link-1", patientUnknown: true, match, canClinical: true,
    });
    document.body.append(box);
    try {
      const identity = box.querySelector('[name="patient_confirmed"]');
      const openEditor = button(box, "この処方と照合して記録");
      await openEditor.onclick();
      assert.equal(previews.length, 0);
      identity.checked = true; identity.onchange();
      await openEditor.onclick();
      await settle();
      assert.equal(previews.length, 1);
      assert.equal(previews[0].pairs, undefined);
      assert.equal(previews[0].patient_confirmed, true);
      assert.match(content(box), /確認が必要な差分・未照合/);
      assert.match(content(box), /製品名 相違.*合成先発錠5mg.*合成後発錠5mg/);
      assert.match(content(box), /用法 比較不能.*用法コード未確認/);
      assert.match(content(box), /一致している項目/);
      assert.match(content(box), /調剤2行目：候補が複数/);

      // 多対多（調剤1行目・2行目をどちらも処方1行目へ対応、調剤3行目を added、処方2行目を missing）を選択する。
      const p11 = box.querySelector('[name="pair-1-1"]');
      const p21 = box.querySelector('[name="pair-2-1"]');
      assert.equal(p11.checked, true);
      p21.checked = true; p21.onchange();
      const reason = box.querySelector('[name="source-unmatched-3"]');
      reason.value = "added"; reason.onchange();
      box.querySelector('[name="rx-unmatched-2"]').value = "missing";
      assert.equal(box.querySelector('[name="rx-unmatched-1"]').disabled, true);
      assert.equal(box.querySelector(".rx-reconcile-diffs"), null);

      // 確認ダイアログでキャンセルすると送信されない。
      h.review(() => false);
      await box.querySelector(".rx-reconcile-link-confirm").onclick();
      await settle();
      assert.equal(previews.length, 2);
      assert.equal(h.reviews.length, 1);
      const review = h.reviews[0].controls.map(content).join("\n");
      const changed = /処方1行目 ↔ 調剤2行目：日数 相違（処方: 14 ／ 調剤: 77）/;
      for (const text of [review, content(box)]) {
        assert.match(text, changed);
        assert.match(text, /調剤3行目：調剤にのみ記載/);
        assert.match(text, /処方2行目：処方にのみ記載/);
        assert.doesNotMatch(text, /調剤2行目：候補が複数/);
      }
      assert.match(review, /調剤2行目 ↔ 処方1行目/);
      assert.equal(box.querySelector('[name="rx-unmatched-1"]').disabled, true);
      assert.equal(h.posts.filter(([p]) => p.endsWith("prescription.reconcile")).length, 0);

      // 戻った後に理由を消すと前の比較は失効し、選択が揃うまでは再照合にも進まない。
      reason.value = ""; reason.onchange();
      assert.doesNotMatch(content(box), changed);
      await box.querySelector(".rx-reconcile-link-confirm").onclick();
      assert.match(content(box), /調剤3行目の対応先または対応先なしの理由/);
      assert.equal(previews.length, 2);
      assert.equal(h.reviews.length, 1);
      reason.value = "added"; reason.onchange();

      // 承認すると確定 pairs と digest で 1 回送信される。
      h.review(() => true);
      await box.querySelector(".rx-reconcile-link-confirm").onclick();
      await settle();
      const writes = h.posts.filter(([p]) => p.endsWith("prescription.reconcile"));
      assert.equal(h.reviews.length, 2);
      assert.equal(previews.length, 3);
      assert.equal(writes.length, 1);
      assert.equal(writes[0][1].patient_confirmed, true);
      assert.equal(writes[0][1].expected_digest, "d".repeat(64));
      assert.deepEqual(writes[0][1].pairs, [
        {source_position: 1, prescription_position: 1},
        {source_position: 2, prescription_position: 1},
        {source_position: 3, unmatched_reason: "added"},
        {prescription_position: 2, unmatched_reason: "missing"},
      ]);
    } finally {box.remove();}
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function reconcileLinkRequiresCompleteCurrentComparison() {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  const source = {read_source_id: 42, version: 1, state: "pending", lines: [{position: 1}, {position: 2}]};
  const prescription = {prescription_id: 7, version: 3, lines: [{position: 1}]};
  const pair = pos => ({source_position: pos, prescription_position: 1});
  const page = pos => ({
    action: "link", digest: "e".repeat(64), pairs: [pair(pos)], comparison_count: 2, more_comparisons: pos === 1,
    comparisons: [{...pair(pos), fields: {days: {
      status: pos === 1 ? "same" : "different", prescription: 14, source: pos === 1 ? 14 : 77,
    }}}],
  });
  const first = {...page(1), patient_id: 1, patient_version: 2, source, prescription, unmatched: [], proposals: []};
  const box = h.run("rxReconcileActions")({patientId: 1, patientVersion: 2, source,
    matches: [match, {...match, id: 8}], canClinical: true});
  document.body.append(box);
  try {
    sandbox.crypto = {randomUUID: () => "44444444-4444-4444-8444-000000000001"};
    let last = () => page(2);
    const proposed = {...first, digest: null, pairs: [], proposals: [pair(1)], comparison_count: 1,
      more_comparisons: false, unmatched: [{source_position: 2, unmatched_reason: "ambiguous"}]};
    h.writes["pharmacy/prescription.reconcile-preview"] = async body => ({ok: true,
      data: !body.pairs ? proposed : body.offset ? await last() : first});
    const openEditor = box.querySelector(".rx-reconcile-link");
    await openEditor.onclick();
    const confirm = box.querySelector(".rx-reconcile-link-confirm");
    const second = box.querySelector('[name="pair-2-1"]');
    const apply = box.querySelector(".rx-reconcile-apply-proposals");
    const writes = () => h.posts.filter(([path]) => path.endsWith("prescription.reconcile"));
    second.checked = true; second.onchange();

    // Missing, repeated or stale pages must not turn the first page into an approvable comparison.
    for (const partial of [{comparisons: []}, {comparisons: page(1).comparisons}, {digest: "f".repeat(64)},
      {comparisons: [{...pair(2), fields: {}}]}, {more_comparisons: true},
      {source: {...source, version: 2}}, {prescription: {...prescription, version: 4}}, {patient_version: 3}]) {
      last = () => ({...page(2), ...partial});
      await confirm.onclick();
      assert.match(content(box), /比較結果を確認できません/);
      assert.equal(box.querySelector(".rx-reconcile-diffs"), null);
      assert.equal(confirm.disabled, false);
    }
    assert.equal(h.reviews.length, 0);
    assert.equal(h.posts.at(-1)[1].offset, 1);
    assert.equal(h.posts.at(-1)[1].expected_digest, first.digest);
    assert.deepEqual(h.posts.at(-1)[1].pairs, [pair(1), pair(2)]);

    // Switching away and back before the delayed response arrives still invalidates it.
    let release;
    last = () => new Promise(resolve => {release = () => resolve(page(2));});
    const delayed = confirm.onclick();
    await settle();
    assert.equal(confirm.disabled, true);
    await confirm.onclick();
    apply.onclick();
    second.checked = true; second.onchange();
    release();
    await delayed;
    assert.equal(h.reviews.length, 0);
    assert.equal(box.querySelector(".rx-reconcile-diffs"), null);

    // Approval applies only to the reviewed selection, even if a change happens inside the dialog.
    last = () => page(2);
    h.review(() => {second.checked = false; second.onchange(); return true;});
    await confirm.onclick();
    assert.equal(h.reviews.length, 1);
    assert.match(h.reviews[0].controls.map(content).join("\n"), /調剤2行目：日数 相違.*14.*77/);
    assert.equal(box.querySelector(".rx-reconcile-diffs"), null);
    assert.equal(writes().length, 0);
    const picker = box.querySelector("select");
    picker.value = "1"; picker.onchange();
    assert.equal(box.querySelector(".rx-reconcile-compare"), null);
    picker.value = "0"; picker.onchange();
    await openEditor.onclick();
    const before = h.posts.length;
    await confirm.onclick();
    assert.equal(h.posts.length, before);

    const next = box.querySelector('[name="pair-2-1"]');
    next.checked = true; next.onchange();
    h.review(() => {h.model.patient = 2; return true;});
    await box.querySelector(".rx-reconcile-link-confirm").onclick();
    assert.equal(h.reviews.length, 2);
    assert.equal(writes().length, 0);
  } finally {
    box.remove();
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function reconcileSourcesPanelHistoryAndReasonChoice() {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  try {
    sandbox.crypto = {randomUUID: () => "33333333-3333-4333-8333-000000000001"};
    let state = "linked", version = 2;
    const item = () => ({read_source_id: 42, patient_id: 1, dispensed_on: "2026-12-18",
      source_institution: "合成病院", source_department: "内科", state, version});
    h.answers["hc/pharmacy/dispensing-sources"] = params => params.id ? ({
      record: {
        ...item(),
        lines: [{position: 1, drug_name: "合成後発錠5mg", amount: "2", unit: "錠", usage: "朝夕", quantity: 14, quantity_unit: "日分", unknown_reasons: []}],
        versions: [
          {version: 1, state: "pending", prescription_id: null, prescription_version: null, actor_staff_id: 1, reason: "held", pairs: []},
          {version: 2, state: "linked", prescription_id: 7, prescription_version: 3, actor_staff_id: 1, reason: "linked", pairs: [{source_position: 1, prescription_position: 1}]},
        ],
      },
      revision: String(version), more: false,
    }) : ({items: [item()], revision: String(version), more: false});
    h.writes["pharmacy/prescription.reconcile-preview"] = body => ({
      ok: true, data: {action: body.action, digest: "e".repeat(64), reason: body.reason},
    });
    h.writes["pharmacy/prescription.reconcile"] = body => {
      version++;
      state = body.action === "unlink" ? "pending" : body.action === "void" ? "voided" : "pending";
      return {ok: true, data: {record: {read_source_id: 42, patient_id: 1, version, state}}};
    };

    const panel = h.run("rxDispensingSourcesPanel")({patientId: 1, patientVersion: 2});
    document.body.append(panel);
    try {
      await settle();
      assert.match(content(panel), /照合済み[\s\S]*合成病院[\s\S]*調剤資料ID 42・第2版/);
      panel.querySelector(".rx-dispensing-open").onclick();
      await settle();
      assert.match(content(panel), /原本の調剤内容（1行）/);
      assert.match(content(panel), /第1版.*調剤資料として保留/);
      assert.match(content(panel), /第2版.*処方ID 7（第3版）/);

      // 取消ボタンで理由未選択なら送信不可。entry_error を選ぶとそのまま送られる（ハードコード禁止）。
      panel.querySelector(".rx-reconcile-void").onclick();
      await panel.querySelector(".rx-reconcile-reason-submit").onclick();
      await settle();
      assert.match(content(panel), /理由を選択してください/);
      assert.equal(h.posts.length, 0);
      panel.querySelector('[name="reconcile-void-reason"]').value = "entry_error";
      h.review(() => true);
      await panel.querySelector(".rx-reconcile-reason-submit").onclick();
      await settle();
      const voidWrite = h.posts.find(([p]) => p.endsWith("prescription.reconcile"));
      assert.equal(voidWrite[1].action, "void");
      assert.equal(voidWrite[1].reason, "entry_error");
      assert.match(content(panel), /取消済み[\s\S]*第3版/);

      // 事務職員は閲覧のみ（操作ボタンを出さない）。
      h.model.staff = [{staff_id: 1, name: "合成 事務", active: true, qualifications: ["core.clerk"]}];
      const clerkPanel = h.run("rxDispensingSourcesPanel")({patientId: 1, patientVersion: 2});
      document.body.append(clerkPanel);
      try {
        await settle();
        clerkPanel.querySelector(".rx-dispensing-open").onclick();
        await settle();
        assert.equal(clerkPanel.querySelector(".rx-reconcile-restore"), null);
        assert.match(content(clerkPanel), /薬剤師が常駐モードで行います/);
      } finally {clerkPanel.remove();}
    } finally {panel.remove();}
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function linkedDispensingPrescription() {
  await withScannedMatch("techo", async ({h, card, panel, shown}) => {
    const item = {read_source_id: 42, patient_id: 1, dispensed_on: book.dispensed_on,
      source_institution: "合成の調剤資料", state: "linked", version: 5};
    const linked = {version: item.version, state: "linked", prescription_id: 7, prescription_version: 3, reason: "linked"};
    const record = {...item, lines: [], versions: [linked, {...linked, version: 1, prescription_version: 2}]};
    h.answers["hc/pharmacy/dispensing-sources"] = params => params.id ? {record} : {items: [item]};
    const detail = (issued = match.issued_on, dispensed = null, version = saved.version) => {
      const header = {prescription_id: 7, version, issued_on: issued};
      const source = {read_source_id: 42, version: item.version, dispensed_on: item.dispensed_on};
      const link = {read_source_id: 42, version: item.version, prescription_id: 7, prescription_version: linked.prescription_version,
        layer: {present: true, header: source, lines: []},
        fields: {dispensed_on: {prescription: dispensed, source: item.dispensed_on}}};
      return {...saved, version, issued_on: issued, dispensed_on: dispensed,
        ...(dispensed ? {entry_method: "read", read_source_kind: "techo"} : {}),
        three_layer: {layers: {registered: {present: true, header, lines: []}}, dispensing_sources: [link]}};
    };
    const writes = h.posts.length;
    for (const [toggle, host] of [[card.querySelector(".rx-open-dispensing-sources"), card.querySelector(".rx-dispensing-entry")],
      [panel.querySelector(".rx-dispensing-history-toggle"), panel]]) {
      toggle.click();
      await settle();
      host.querySelector(".rx-dispensing-open").click();
      await settle();
      assert.match(content(host), /当時の照合先.*処方ID 7（第2版）/);
      const buttons = host.querySelectorAll("button").filter(b => b.textContent === "関連先の処方を見る");
      assert.equal(buttons.length, 1);
      const open = async rx => {
        h.answers[route] = {items: [rx]};
        const start = h.reads.length;
        buttons[0].click();
        await settle();
        assert.deepEqual(h.reads.slice(start), [[route, {patient: 1, id: 7, actor: 1}]]);
        assert.ok(shown().open);
        return shown();
      };
      // Period confirmation advances only the registered edition. The server retains the reviewed reference.
      const confirmed = () => detail(match.issued_on, null, 4);
      for (const rx of [detail(), detail(book.dispensed_on), detail(match.issued_on, book.dispensed_on),
        detail(match.issued_on, "2026-12-19"), confirmed()]) {
        const dialog = await open(rx);
        assert.match(content(dialog.querySelector(".rx-read")), /見本錠A/);
        if (rx.version === 4) assert.match(content(dialog.querySelector("h3")), /現在の処方は第4版（照合時は第3版）/);
        else assert.doesNotMatch(content(dialog.querySelector("h3")), /照合時/);
        assert.match(content(dialog), /処方ID 7　合成医院/);
        assert.doesNotMatch(content(dialog), /合成の調剤資料|登録確認に戻る/);
        const info = content(dialog.querySelector(".rx-entry-info"));
        assert.ok(info.includes("交付日　" + h.run("dayLabel")(rx.issued_on)));
        if (rx.dispensed_on) assert.ok(info.includes("調剤日　" + h.run("dayLabel")(rx.dispensed_on)));
        else assert.doesNotMatch(info, /調剤日/);
        button(dialog, "履歴に戻る").click();
        assert.equal(document.activeElement, buttons[0]);
      }
      const changed = detail(), removed = detail(), duplicate = detail(), wrongDate = detail(), wrongEdition = detail();
      const rebound = confirmed(), stale = confirmed(), wrongSource = confirmed(), wrongRx = confirmed();
      rebound.three_layer.dispensing_sources[0].prescription_version = 4;
      stale.three_layer.dispensing_sources = [];
      wrongSource.three_layer.dispensing_sources[0].layer.header.read_source_id++;
      wrongRx.three_layer.dispensing_sources[0].prescription_id++;
      changed.three_layer.dispensing_sources[0].version++;
      removed.three_layer.dispensing_sources = [];
      duplicate.three_layer.dispensing_sources.push(duplicate.three_layer.dispensing_sources[0]);
      wrongDate.three_layer.dispensing_sources[0].fields.dispensed_on.source = match.issued_on;
      wrongEdition.three_layer.dispensing_sources[0].prescription_version--;
      for (const rx of [changed, removed, duplicate, wrongDate, wrongEdition, detail("2026-12-19"), detail("2026-02-30"),
        detail(match.issued_on, "2026-12-16"), rebound, stale, wrongSource, wrongRx,
        detail(match.issued_on, null, 2), detail(match.issued_on, null, "4"),
        ...[{patient_id: 2}, {prescription_id: 8}, {version: 4}, {voided_at: 1}, {issued_on: book.dispensed_on},
          {dispensed_on: book.dispensed_on}, {three_layer: null}].map(change => ({...detail(), ...change}))]) {
        const dialog = await open(rx);
        assert.match(content(dialog), /関連先の処方を照合できません/);
        assert.equal(dialog.querySelector(".rx-read"), null);
        dialog.close();
      }
      assert.equal(h.posts.length, writes);
      let finish;
      h.answers[route] = () => new Promise(resolve => {finish = resolve;});
      buttons[0].click();
      h.model.actor = 2;
      finish({items: [detail()]});
      await settle();
      assert.ok(!shown().open);
      assert.doesNotMatch(content(shown()), /見本錠A/);
      h.model.actor = 1;
      toggle.click();
    }
    // The scan queue drops its draft when its owner changes.
    assert.deepEqual(h.posts.slice(writes).map(([path]) => path), ["api/hc/pharmacy/prescription.scan-discard"]);
  });
}

// The same prescription can open from book 82 or from a candidate. Book 81 has its own revision.
async function linkedPrescriptionVersions(phase, from = "linked") {
  const candidate = from !== "linked", editing = from === "editor";
  await withScannedMatch(editing ? "rx" : "techo", async ({h, card, panel, shown}) => {
    const reverse = phase === "reverse" || phase === "foreign";
    h.model.staff[0].qualifications = ["pharmacy.pharmacist"];
    const rx = {...saved, lines: [rxElectronicLine("合成A錠", {position: 1})], rp_numbers: [1], mixes: [], prep_groups: []};
    const first = {patient_id: 1, read_source_id: 81, version: 4, state: reverse ? "pending" : "linked",
      dispensed_on: book.dispensed_on, lines: [{position: 1, drug_name: "合成B錠"}]};
    const second = {...first, read_source_id: 82, version: 3, state: "linked",
      versions: [{version: 3, state: "linked", prescription_id: rx.prescription_id, prescription_version: rx.version}]};
    const link = ({read_source_id, version, dispensed_on, lines}) => ({
      read_source_id, version, prescription_id: rx.prescription_id, prescription_version: rx.version,
      layer: {present: true, header: {read_source_id, version, dispensed_on}, lines},
      fields: {dispensed_on: {prescription: null, source: dispensed_on}},
    });
    const pair = {source_position: 1, prescription_position: 1};
    const comparisons = [{...pair, fields: {daily: {status: "different", prescription: "1", source: "2"},
      unit: {status: "same", prescription: "錠", source: "錠"}}}];
    const firstLink = {...link({...first, version: reverse ? 5 : first.version}), pairs: [pair], comparisons};
    if (phase === "foreign") firstLink.layer.header.patient_id = 2;
    const page = (...sources) => ({items: [{...rx, three_layer: {
      layers: {registered: {present: true, header: rx, lines: rx.lines}}, dispensing_sources: sources,
    }}]});
    const sources = [first, second];
    h.answers["hc/pharmacy/dispensing-sources"] = ({id}) => id ?
      {record: sources.find(s => s.read_source_id === id)} : {items: [...sources]};
    h.answers[route] = {items: [rx]};
    card.querySelector(".rx-open-dispensing-sources").click();
    const form = panel.querySelector(".rx-workspace");
    if (editing) {
      h.writes["pharmacy/prescription.preview"] = body => {
        const result = rxChecked(body, {matches: [{...match, reason: "same_source", conflict: true}]});
        result.data.header.issued_on_basis = "rx_51";
        return result;
      };
      h.type(form, match.issued_on, form.querySelector('[name="issued_on"]'));
      h.flush();
    } else panel.querySelector(".rx-dispensing-history-toggle").click();
    await settle();
    const register = card.querySelector(".rx-dispensing-entry"), queue = panel.querySelector(".rx-read-dispensing-host");
    const [viewer, origin] = editing || phase === "late" ? [queue, register] : [register, queue];
    const row = origin.querySelector(".rx-dispensing-item");
    let finish;
    const delayed = data => new Promise(resolve => {finish = () => resolve(data);});
    if (reverse) {
      h.writes["pharmacy/prescription.reconcile-preview"] = ({pairs}) => {
        const result = {ok: true, data: {action: "link", patient_id: 1, patient_version: 2, prescription: rx, source: first,
          proposals: [pair], pairs: pairs || [], digest: pairs ? "d".repeat(64) : null, unmatched: [],
          comparisons, comparison_count: 1, more_comparisons: false}};
        return pairs ? delayed(result) : result;
      };
      h.review(() => false);
      row.querySelector(".rx-dispensing-open").click(); await settle();
      await row.querySelector(".rx-reconcile-link").onclick();
      row.querySelector(".rx-reconcile-link-confirm").click(); await settle();
      assert.ok(finish);
    }
    if (!candidate) {viewer.querySelectorAll(".rx-dispensing-open")[1].click(); await settle();}
    const trigger = candidate ? (form || panel).querySelector(".rx-match-button") : button(viewer, "関連先の処方を見る");
    const close = candidate ? "閉じる" : "履歴に戻る";
    const initial = phase === "late" ? page(link(second), firstLink) : page(firstLink, link(second));
    h.answers[route] = () => phase === "late" ? delayed(initial) : initial;
    const before = h.reads.length;
    trigger.click(); await settle();
    const dialog = shown();
    assert.ok(dialog.open);
    if (candidate) {
      assert.match(content(dialog), editing ? /入力内容と比較/ : /読み取り時の内容と比較/);
      dialog.querySelector(".lookup-row").click(); await settle();
    }
    assert.deepEqual(h.reads.slice(before), [[route, {patient: 1, id: 7, actor: 1}]]);
    if (reverse) {
      if (phase === "foreign") assert.doesNotMatch(content(dialog), /資料ID 81|1錠.*2錠/s);
      else assert.match(content(dialog), /資料ID 81・第5版.*資料ID 82・第3版/s);
      button(dialog, close).click();
      finish(); await settle();
      assert.equal(h.reviews.length, phase === "foreign" ? 1 : 0);
      if (phase === "reverse") {
        assert.match(content(row), /照合済み.*第5版/s);
        assert.equal(row.querySelector(".rx-reconcile-compare"), null);
      }
    } else {
      if (phase === "late") assert.match(content(dialog), /読み込んでいます/);
      else assert.match(content(dialog), /資料ID 81・第4版.*1錠.*2錠.*資料ID 82・第3版/s);
      sources[0] = {...first, version: 5, state: "voided"};
      await origin.querySelector(".rx-dispensing-sources").reload();
      if (phase === "late") {finish(); await settle();}
      assert.doesNotMatch(content(dialog), /資料ID 81・第4版|1錠.*2錠/s);
      assert.match(content(dialog), /調剤資料が更新されました/);
      assert.ok(dialog.querySelector(".rx-table"));
      if (phase === "shown") {
        await button(dialog, "もう一度読み込む").onclick();
        assert.match(content(dialog), /調剤資料が更新されました/);
        assert.doesNotMatch(content(dialog), /資料ID 81・第4版|1錠.*2錠/s);
      }
      h.answers[route] = phase === "removed" ? page() : page(link(second));
      await button(dialog, "もう一度読み込む").onclick();
      if (phase === "removed") {
        assert.match(content(dialog), /関連先の処方を照合できません/);
        assert.doesNotMatch(content(dialog), /合成医院/);
        assert.equal(dialog.querySelector(".rx-read"), null);
      } else assert.match(content(dialog), /資料ID 82・第3版/);
      assert.doesNotMatch(content(dialog), /資料ID 81/);
      if (candidate) {
        button(dialog, "候補一覧に戻る").click();
        assert.equal(document.activeElement, dialog.querySelector(".lookup-row"));
      }
      button(dialog, close).click();
    }
    assert.equal(document.activeElement, trigger);
    if (editing) assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成の読取薬");
    assert.equal(h.created().length + h.updated().length, 0);
    assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.reconcile")).length, 0);
  });
}

async function historyDraftCandidateVersions() {
  await withDialog(async (h, shown) => {
    h.answers[route] = {items: [saved], more: false};
    const card = h.run("rxHistory")(1, () => true);
    document.body.append(card);
    try {
      await card.registerReady;
      const entry = card.querySelector(".rx-record");
      entry.open = true; entry.ontoggle();
      await button(entry, "この処方から作る").onclick();
      await button(entry, "下書きを作る").onclick(); await settle();
      const form = entry.querySelector(".rx-workspace");
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {matches: [match]});
      h.type(form, match.issued_on, form.querySelector('[name="issued_on"]'));
      h.flush(); await settle();
      const source = {read_source_id: 81, version: 4};
      card.rxStart.dispensingVersions.observe([{...source, patient_id: 1, version: 5, state: "voided"}]);
      h.answers[route] = {items: [{...saved, three_layer: {layers: {registered: {present: true, header: saved, lines: saved.lines}},
        dispensing_sources: [{...source, layer: {present: true, header: source, lines: []}}]}}]};
      form.querySelector(".rx-match-button").click();
      row(shown()).click(); await settle();
      assert.doesNotMatch(content(shown()), /資料ID 81・第4版/);
      assert.match(content(shown()), /調剤資料が更新されました/);
      assert.equal(h.created().length + h.updated().length, 0);
    } finally {card.remove();}
  });
}

async function staleDispensingSourceHistory() {
  const h = rxWorkspaceHarness({pharmacist: true}), prior = globalThis.connectByParent;
  let panel;
  try {
    globalThis.connectByParent = true;
    const item = {read_source_id: 42, patient_id: 1, dispensed_on: "2026-12-18",
      source_institution: "合成病院", state: "linked", version: 2};
    const linked = {version: 2, state: "linked", prescription_id: 7, prescription_version: 3, reason: "linked",
      pairs: [{source_position: 1, prescription_position: 1}]};
    // A correction can invalidate an older link without adding an edition to the source's audit trail.
    const record = {...item, state: "stale", versions: [linked], lines: []};
    h.answers["hc/pharmacy/dispensing-sources"] = params => params.id ? {record} : {items: [{...item}]};
    h.answers[route] = {items: [{...saved, version: 4, paper_origin: {split: {total: 3, current: 2}}}]};
    panel = h.run("rxDispensingSourcesPanel")({patientId: 1, patientVersion: 2});
    document.body.append(panel);
    await settle();
    assert.match(content(panel), /照合済み/);
    for (const state of ["linked", "stale"]) {
      if (state === "stale") {
        item.state = state;
        await panel.reload();
        assert.match(content(panel), /要再照合/);
      }
      panel.querySelector(".rx-dispensing-open").onclick();
      await settle();
      assert.match(content(panel), /要再照合（処方変更あり）/);
      assert.doesNotMatch(content(panel), /照合済み/);
      assert.match(content(panel), /第2版.*当時の照合先.*処方ID 7（第3版）/);
      assert.equal(button(panel, "関連先の処方を見る"), null);
      assert.ok(panel.querySelector(".rx-reconcile-link"));
      assert.equal(panel.querySelector(".rx-reconcile-unlink"), null);
      assert.equal(linked.state, "linked");
      assert.equal(h.posts.length, 0);
    }
    // Reopening the same row must not let an earlier response restore an invalidated link.
    const toggle = panel.querySelector(".rx-dispensing-open");
    toggle.onclick();
    let finish;
    h.answers["hc/pharmacy/dispensing-sources"] = () => new Promise(resolve => {finish = resolve;});
    toggle.onclick();
    toggle.onclick();
    h.answers["hc/pharmacy/dispensing-sources"] = {record};
    toggle.onclick();
    await settle();
    finish({record: {...record, state: "linked"}});
    await settle();
    assert.match(content(panel), /要再照合（処方変更あり）/);
    assert.doesNotMatch(content(panel), /照合済み/);
    assert.ok(panel.querySelector(".rx-reconcile-link"));
  } finally {
    panel?.remove();
    globalThis.connectByParent = prior;
    h.restore();
  }
}

async function dispensingLinkCombinedReviewHelper() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const checked = {
      lines: [{drug_name: "合成先発錠5mg", dosage: {amount: "2", unit: "錠"}, usage: "朝夕", days: 14}],
      dispensing_link: {
        source: {dispensed_on: "2026-12-18", lines: [{position: 1, drug_name: "合成後発錠5mg", amount: "2", unit: "錠", usage: "朝夕", quantity: 14, quantity_unit: "日分", unknown_reasons: []}]},
        proposals: [{source_position: 1, prescription_position: 1, reason: "ingredient_strength_form"}],
        pairs: [], unmatched: [], comparisons: [],
      },
    };
    const helper = h.run("rxDispensingLinkReview")(1, checked, {read_source_id: 12, expected_version: 1}, () => true);
    document.body.append(...helper.evidence);
    try {
      const collected = JSON.parse(JSON.stringify(helper.collect()));
      assert.deepEqual(collected, {
        dispensing_link: {read_source_id: 12, expected_version: 1, pairs: [{source_position: 1, prescription_position: 1}]},
      });
    } finally {for (const node of helper.evidence) node.remove();}
  } finally {h.restore();}
}

function checkBookComparisonReferences() {
  const h = rxWorkspaceHarness();
  try {
    const differences = h.run("rxDispensingDifferences"), comparison = h.run("rxPrescriptionComparison");
    const source = {dispensed_on: "2026-12-27", read_source_id: 9, version: 2, state: "pending"};
    const prescription = {issued_on: "2026-12-25", prescription_id: 7, version: 3};
    const edge = {source_position: 1, prescription_position: 4};
    const fields = {
      unit: {status: "same", prescription: "錠", source: "錠"},
      daily: {status: "different", prescription: "1", source: "2"},
      usage: {status: "unknown", reason: "unverified_usage", prescription: "非表示", source: "非表示"},
      days: {status: "different", prescription: 997, source: null},
      hidden_field: {status: "different", prescription: "非表示", source: "非表示"},
    };
    const data = {source, prescription, pairs: [], proposals: [edge], comparisons: [{...edge, fields}],
      unmatched: [{source_position: 2, unmatched_reason: "ambiguous"}, {prescription_position: 6, unmatched_reason: "missing"}]};
    const shown = content(differences(data));
    assert.match(shown, /登録処方.*交付日 .*12\/25.*処方ID 7 第3版.*手帳.*調剤日 .*12\/27.*資料ID 9 第2版.*照合候補/s);
    assert.match(shown, /相違1薬.*比較不能1薬.*処方の未照合1薬.*調剤の未照合1薬/s);
    assert.match(shown, /1日量 相違.*1錠.*2錠.*用法 比較不能.*日数 比較不能/s);
    assert.doesNotMatch(shown, /997|非表示|hidden_field|中止|相違はありません/);
    const noUnit = content(differences({...data, comparisons: [{...edge, fields: {
      daily: {status: "different", prescription: "881", source: "882"},
      unit: {status: "unknown", reason: "unknown_unit", prescription: "錠", source: null},
    }}]}));
    assert.match(noUnit, /1日量 相違（単位を確認）.*単位 比較不能/);
    assert.doesNotMatch(noUnit, /881|882/);
    for (const other of [{source: {...source, state: "voided"}}, {prescription: {...prescription, voided_at: 1}},
      {source: {...source, dispensed_on: "2026-12-24"}}, {proposals: [edge, {...edge, source_position: 2}]}]) {
      const unsafe = content(differences({...data, ...other}));
      assert.match(unsafe, /比較できません|比較不能/);
      assert.doesNotMatch(unsafe, /1錠|2錠|相違はありません/);
    }
    const same = {source_position: 2, prescription_position: 6};
    const saved = {...source, layer: {header: source},
      prescription_id: 7, prescription_version: 3, pairs: [same, edge],
      comparisons: [...data.comparisons, {...same, fields: {days: {status: "same", prescription: 7, source: 7}}}]};
    const first = rxElectronicLine("合成の薬乙", {position: 4});
    const second = rxElectronicLine("合成の薬甲", {position: 6, drug_code: "690000002"});
    const current = {...prescription, lines: [first, second], has_linked_dispensing: true};
    const render = (record, {recheck_dispensing = false, loadedPositions = [2, 1], other = first, prior = {}} = {}) => {
      const view = record && {dispensing_sources: [record], recheck_dispensing, layers: {registered: {header: prescription}}};
      const root = document.createElement("div");
      root.append(...comparison({lines: [second, other], three_layer: view, ...prior},
        {current, kinds: h.run("RX_KINDS"), loadedPositions}));
      return root;
    };
    const mapped = render(saved).querySelectorAll(".rx-compare-jump");
    assert.equal(mapped[0].parentNode.hidden, true);
    assert.match(content(mapped[1].parentNode), /今回2行目.*合成の薬乙.*調剤1行目/s);
    for (const uncertain of [render({...saved, pairs: [edge]}), render(saved, {loadedPositions: [2, 2]}),
      render(saved, {loadedPositions: null}), render(saved, {loadedPositions: [2, null]}),
      render(saved, {other: {...first, drug_code: second.drug_code}}), render(saved, {other: {...first, days: 14}})]) {
      const row = uncertain.querySelectorAll(".rx-compare-jump")[1].parentNode;
      assert.equal(row.hidden, false);
      assert.match(content(row), /手帳と比較不能/);
      assert.doesNotMatch(content(row), /調剤1行目/);
    }
    const earlier = render({...saved, prescription_version: 2});
    assert.match(content(earlier), /処方ID 7 第2版/);
    assert.equal(earlier.querySelector(".rx-compare-jump"), null);
    const prior = {previous: prescription, marks: {lines: [], missing: [], groups: [], mixes: []}};
    const older = render({...saved, prescription_version: 2}, {prior});
    assert.match(content(older), /表示対象外 0薬/);
    assert.match(content(older.querySelector(".rx-compare-jump").parentNode), /手帳と比較不能（照合先を確認）/);
    for (const partial of [render(null), render({...saved, comparisons: saved.comparisons.slice(1)})]) {
      const row = partial.querySelectorAll(".rx-compare-jump")[1].parentNode;
      assert.equal(row.hidden, false);
      assert.match(content(row), /照合結果を未取得/);
    }
    const reread = render({...saved, version: 3});
    assert.match(content(reread), /再照合/);
    assert.doesNotMatch(content(reread), /1錠|2錠/);
    const cleared = render({...saved, pairs: [], comparisons: []}, {recheck_dispensing: true});
    assert.match(content(cleared), /再照合/);
    assert.doesNotMatch(content(cleared), /1錠|2錠|中止|処方を削除/);
  } finally {h.restore();}
}

module.exports = [matchSummaries, matchReadOnly, matchRejected, lateMatch, previewDuringMatch, interruptedMatch, matchScopeChanged,
  invalidMatchSummary, prescriptionScanMatch, bookScanMatch, switchedChartDuringMatch,
  reconcileHoldRequiresReviewAndKeepsRequestKey, reconcileLinkManyToManyCompareAndReview,
  reconcileLinkRequiresCompleteCurrentComparison, reconcileSourcesPanelHistoryAndReasonChoice, staleDispensingSourceHistory,
  linkedDispensingPrescription, dispensingLinkCombinedReviewHelper]
  .map(test => whenPharmacy(collected("1609 " + test.name, test))).concat(
    ["pending", "cleared", "failed"].map(result =>
      whenPharmacy(collected("1720 book caution " + result, () => bookCautionWhileLoading(result)))),
    ["retry", "failed", "changed", "cleared", "added"].map(result =>
      whenPharmacy(collected("1720 book retry " + result, () => bookCautionAfterRetry(result)))),
    ["late", "shown", "park"].map(order =>
      whenPharmacy(collected("1720 queue match " + order, () => interruptedQueueMatch(order)))));
module.exports.push(whenPharmacy(collected("1730 checkBookComparisonReferences", checkBookComparisonReferences)));
for (const phase of ["shown", "late", "removed", "reverse", "foreign"]) {
  module.exports.push(whenPharmacy(collected("1730 linkedPrescriptionVersions " + phase, () => linkedPrescriptionVersions(phase))));
}
module.exports.push(whenPharmacy(collected("1730 historyDraftCandidateVersions", historyDraftCandidateVersions)));
for (const from of ["queue", "editor"]) for (const phase of ["shown", "late", "reverse", "foreign"]) {
  module.exports.push(whenPharmacy(collected(`1730 candidateVersions ${from} ${phase}`, () => linkedPrescriptionVersions(phase, from))));
}

module.exports.push(whenPharmacy(collected("1874 continuation foreign", () => require("../rx_carryover").checkCarryover("foreign"))));
