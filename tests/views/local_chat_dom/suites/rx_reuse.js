"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

async function scenario(test) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const visit = {visit_id: 7, patient_id: 1, visit_date: "2026-12-10", version: 3};
  const fact = {fact_id: 11, version: 1, quote: "🌱勤務変更、朝に支援", purposes: ["doctor", "care_manager"]};
  const data = {patient_id: 1, visit, fact_id: 11, version: 1, history: [],
    targets: ["doctor", "care_manager"].map((purpose, i) => ({purpose, office: i ? "居宅" : "医院", target_id: i + 4,
      target_version: 3, field: "key_message", label: "一番伝えたいこと", value: i ? "居宅への追記" : "以前の入力",
      token: String(i).repeat(64), ranges: [[6, 10]]}))};
  let valid = true, invalidations = 0;
  const old = sandbox.navBadgesStale, previousKey = sandbox.newRequestKey;
  sandbox.newRequestKey = () => "synthetic-only-0001";
  sandbox.navBadgesStale = () => {};
  h.answers["hc/pharmacy/hearing-reuse"] = () => data;
  const open = () => sandbox.hearingReuse({patient: 1, visit, fact, guard: () => valid, invalidate: () => invalidations++,
    refresh: () => {}, labels: {doctor: "医師", care_manager: "ケアマネ"},
    button: (text, onclick) => sandbox.el("button", text, "", {type: "button", onclick})});
  const view = open();
  document.body.append(view);
  try {
    assert.equal(h.reads.length, 0);
    view.open = true;
    await view.ontoggle();
    const picker = view.querySelector("select");
    assert.ok(picker, content(view));
    picker.value = "0";
    picker.onchange();
    await test({h, view, picker, data, open, fact, invalidations: () => invalidations, leave: () => {valid = false;}});
  } finally {
    sandbox.trackEditor(view, false);
    view.remove();
    sandbox.navBadgesStale = old; sandbox.newRequestKey = previousKey;
    h.restore();
  }
}

async function compareOnly() {
  await scenario(async ({h, view, picker}) => {
    const [source, extra] = view.querySelectorAll("textarea");
    const preview = view.querySelector(".hearing-selection");
    assert.match(content(preview), /以前の入力/);
    assert.doesNotMatch(content(preview), /朝に支援|勤務|居宅への追記/);
    source.selectionStart = 0; source.selectionEnd = 5;
    button(view, "選択した範囲を引用").onclick();
    assert.match(content(view), /確定記録にある範囲/);
    source.selectionStart = source.value.indexOf("朝"); source.selectionEnd = source.value.length;
    button(view, "選択した範囲を引用").onclick();
    extra.value = "再訪時に確認";
    extra.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.match(content(preview), /以前の入力\n朝に支援\n再訪時に確認/);
    assert.doesNotMatch(content(preview), /勤務/);
    assert.ok(picker.disabled && sandbox.hasEditors(view));
    button(view, "選択を取り消す").onclick();
    assert.ok(!sandbox.hasEditors(view));
    picker.value = "1"; picker.onchange();
    assert.match(content(view), /居宅への追記/);
    assert.doesNotMatch(content(view), /以前の入力|再訪時に確認/);
    await view.ontoggle();
    assert.deepEqual([h.reads.length, h.posts.length], [1, 0]);
  });
}

async function outcomeUnknown() {
  for (const found of [true, false]) await scenario(async ({h, view, data, invalidations}) => {
    button(view, "引用する　朝に支援").onclick();
    let receipt;
    h.writes["pharmacy/hearing-reuse.save"] = body => {
      receipt = {patient_id: 1, visit_id: 7, visit_version: 3, fact_id: 11, fact_version: 1, operation_id: body.operation_id,
        start: 6, end: 10, purpose: "doctor", target_id: 4, field: "key_message", status: "saved", target_version: 4};
      return h.posts.length === 1 ? {unknown: true} : {ok: true, data: {record: receipt}};
    };
    const save = button(view, "下書きに追記");
    await Promise.all([save.onclick(), save.onclick()]);
    assert.equal(h.posts.length, 1);
    assert.ok(invalidations() > 0 && sandbox.hasEditors(view));
    assert.doesNotMatch(JSON.stringify(h.posts), /勤務変更|以前の入力|朝に支援/);
    h.answers["hc/pharmacy/hearing-reuse"] = params => {
      assert.equal(params.operation_id, receipt.operation_id);
      return {...data, status: found ? "saved" : "unknown", record: found ? receipt : null};
    };
    if (found) {
      receipt.visit_version--;
      await button(view, "保存結果を確認する").onclick();
      assert.match(content(view), /保存結果が分かりません/);
      assert.ok(sandbox.hasEditors(view));
      receipt.visit_version++;
    }
    await button(view, "保存結果を確認する").onclick();
    assert.equal(h.posts.length, 1);
    if (!found) {
      await button(view, "同じ内容を再送する").onclick();
      assert.deepEqual(h.posts[0], h.posts[1]);
    }
    assert.match(content(view), /保存済み/);
    assert.ok(!sandbox.hasEditors(view));
  });
}

async function remountAfterUnknown() {
  for (const result of ["saved", "unknown", "actor", "scope", "version", "fact", "permission", "patient", "changed"]) {
    await scenario(async ({h, view, picker, data, open, fact}) => {
      data.history = [{purpose: "doctor", status: "saved", target_id: 4, field: "key_message", target_version: 4}];
      picker.value = "1"; picker.onchange();
      button(view, "引用する　朝に支援").onclick();
      const input = view.querySelectorAll("textarea").at(-1);
      input.value = "合成の追記";
      input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      let receipt;
      h.writes["pharmacy/hearing-reuse.save"] = body => {
        receipt = {patient_id: 1, visit_id: 7, visit_version: 3, fact_id: 11, fact_version: 1, operation_id: body.operation_id,
          start: 6, end: 10, purpose: "care_manager", target_id: 5, field: "key_message", status: "saved", target_version: 4};
        return h.posts.length === 1 ? {unknown: true} : {ok: true, data: {record: receipt}};
      };
      await button(view, "下書きに追記").onclick();
      assert.match(content(view), /保存結果が分かりません/);
      view.remove();
      if (result === "actor" || result === "patient") h.model[result]++;
      if (result === "scope") h.model.scope = "assigned";
      if (result === "version") data.visit.version++;
      if (result === "fact") fact.version++;
      if (result === "permission") h.model.meta.write_level = "clinical_draft";
      if (result === "changed") data.targets[1].token = "c".repeat(64);
      h.answers["hc/pharmacy/hearing-reuse"] = params => params.operation_id ?
        {...data, status: result === "saved" ? "saved" : "unknown", record: result === "saved" ? receipt : null} : data;
      const again = open();
      document.body.append(again);
      try {
        again.open = true;
        await again.ontoggle();
        assert.equal(h.posts.length, 1);
        if (!["saved", "unknown", "changed"].includes(result)) {
          assert.ok(!h.reads.some(([,params]) => params.operation_id));
          assert.doesNotMatch(content(again), /合成の追記|同じ内容を再送/);
          return;
        }
        assert.equal(h.reads[1][1].operation_id, receipt.operation_id);
        if (result === "changed") {
          assert.doesNotMatch(content(again), /合成の追記|同じ内容を再送/);
          return;
        }
        if (result === "unknown") {
          assert.match(content(again), /合成の追記/);
          await button(again, "同じ内容を再送する").onclick();
          assert.deepEqual(h.posts[0], h.posts[1]);
        }
        assert.match(content(again), /保存済み/);
        assert.ok(!sandbox.hasEditors(again));
      } finally {sandbox.trackEditor(again, false); again.remove();}
    });
  }
}

async function changingActor() {
  await scenario(async ({h, view, leave}) => {
    button(view, "引用する　朝に支援").onclick();
    sandbox.reviewAction = async () => {leave(); return true;};
    await button(view, "下書きに追記").onclick();
    assert.equal(h.posts.length, 0);
  });
}

async function editionAndRecipient() {
  const h = rxWorkspaceHarness({pharmacist: true});
  let active = true;
  const original = {fact_id: 2, fact_version: 1, visit_date: "2026-12-10", visit_id: 7, source_kind: "memo",
    source_id: 9, source_version: 9, start: 6, end: 10, target_version: 2};
  const data = {patient_id: 1, document_id: 4, version: 3, confirmed_version: 1,
    items: [{patient_id: 1, document_id: 4, version: 3, confirmed_version: 1, purpose: "doctor", target_id: 4,
      label: "一番伝えたいこと", recipient: "合成医院", provided_on: null, sources: [original], value: "朝に支援",
      reasons: ["発言が撤回されました"], premises: ["支援者の変更"], prescriptions: []}]};
  const view = sandbox.hearingImpacts(1, {document: 4, version: 3, confirmed_version: 1}, () => active);
  document.body.append(view);
  try {
    assert.equal(h.reads.length, 0);
    h.answers["hc/pharmacy/hearing-reuse"] = data;
    view.open = true; await view.ontoggle();
    assert.match(content(view), /合成医院/);
    assert.match(content(view), /提供の記録なし/);
    assert.match(content(view), /発言が撤回されました/);
    assert.match(content(view), /生活の前提が変わりました/);
    assert.match(content(view), /7〜10文字目/);
    data.items[0].provided_on = "2026-12-10";
    await view.ontoggle();
    assert.match(content(view), /2026-12-10 提供済み/);
    data.confirmed_version = 2;
    await view.ontoggle();
    assert.doesNotMatch(content(view), /朝に支援|合成医院/);
    data.confirmed_version = 1;
    h.answers["hc/pharmacy/hearing-reuse"] = () => {active = false; return data;};
    await view.ontoggle();
    assert.doesNotMatch(content(view), /朝に支援|合成医院/);
    assert.equal(h.posts.length, 0);
  } finally {view.remove(); h.restore();}
}

module.exports = [compareOnly, outcomeUnknown, remountAfterUnknown, changingActor, editionAndRecipient].map(test => whenPharmacy(collected("聞き取りを反映する欄の確認 " + test.name, test)));
