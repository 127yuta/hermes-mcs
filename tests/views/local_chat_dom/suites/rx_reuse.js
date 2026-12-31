"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {visitParts} = require("./visit_parts");
const {rxWorkspaceHarness} = require("../rx_support");

async function scenario(test, {pharmacist = true} = {}) {
  const h = rxWorkspaceHarness({pharmacist});
  const assignment = h.model.assignmentRevision;
  const visit = {visit_id: 7, patient_id: 1, visit_date: "2026-12-10", version: 3};
  const fact = {fact_id: 11, version: 1, quote: "🌱勤務変更、朝に支援", purposes: ["doctor", "care_manager"]};
  const data = {patient_id: 1, visit, fact_id: 11, version: 1, history: [],
    targets: ["doctor", "care_manager"].map((purpose, i) => ({purpose, office: i ? "居宅" : "医院", target_id: i + 4,
      target_version: 3, field: "key_message", label: "一番伝えたいこと", value: i ? "居宅への追記" : "以前の入力",
      token: String(i).repeat(64), ranges: [[6, 10]]}))};
  if (!pharmacist) {
    fact.purposes = ["record"];
    data.targets = [{purpose: "record", target_id: 0, target_version: 0, field: "support", label: "服薬支援",
      value: "", token: "a".repeat(64), ranges: [[0, [...fact.quote].length]]}];
  }
  let valid = true, invalidations = 0;
  const old = sandbox.navBadgesStale, previousKey = sandbox.newRequestKey;
  sandbox.newRequestKey = () => "synthetic-only-0001";
  sandbox.navBadgesStale = () => {};
  h.answers["hc/pharmacy/hearing-reuse"] = () => data;
  const open = () => sandbox.hearingReuse({patient: 1, visit, fact, guard: () => valid, invalidate: () => invalidations++,
    refresh: () => {}, labels: {doctor: "医師", care_manager: "ケアマネ", record: "訪問記録"},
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

async function promiseNeedsFollowUpUse() {
  await scenario(async ({view, open, fact}) => {
    const offered = purposes => {
      Object.assign(fact, {source_kind: "transcript", purposes});
      return content(open()).includes("約束を既存用件として登録");
    };
    assert.deepEqual([offered(["record"]), offered(["record", "carryover"])], [false, true]);
    assert.ok(view);
  });
}

async function compareOnly() {
  await scenario(async ({h, view, picker}) => {
    const [source, extra] = view.querySelectorAll("textarea");
    const preview = view.querySelector(".hearing-selection");
    assert.match(content(preview), /以前の入力/);
    assert.match(content(view.querySelector(".hearing-scope")), /この宛先の下書き.*送信はしません/);
    assert.match(content(view.querySelector(".hearing-destination")), /医師.*医院/);
    assert.doesNotMatch(content(preview), /朝に支援|勤務|居宅への追記/);
    source.selectionStart = 0; source.selectionEnd = 5;
    button(view, "選択した範囲を引用").onclick();
    assert.match(content(view), /確定記録にある範囲/);
    source.selectionStart = source.value.indexOf("朝"); source.selectionEnd = source.value.length;
    button(view, "選択した範囲を引用").onclick();
    assert.equal(document.activeElement, extra);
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

async function refusedQuote() {
  await scenario(async ({h, view}) => {
    h.writes["pharmacy/hearing-reuse.save"] = () => ({ok: false, status: 400, data: {error: "copy_not_allowed"}});
    button(view, "引用する　朝に支援").onclick();
    await button(view, "下書きに追記").onclick();
    assert.equal(h.posts.length, 1);
    assert.match(content(view), /未保存です。.*引用する範囲と反映先/);
    assert.doesNotMatch(content(view), /別の患者の処方/);
    assert.ok(sandbox.hasEditors(view));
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
  for (const result of ["saved", "unknown", "actor", "scope", "assignment", "version", "versionSaved", "versionMismatch", "date", "fact", "permission", "patient", "changed"]) {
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
      if (result === "assignment") h.model.assignmentRevision = (h.model.assignmentRevision || 0) + 1;
      if (result.startsWith("version")) data.visit.version++;
      if (result === "date") data.visit.visit_date = "2026-12-11";
      if (result === "fact") fact.version++;
      if (result === "permission") h.model.meta.write_level = "clinical_draft";
      if (result === "changed") data.targets[1].token = "c".repeat(64);
      let found = result === "saved" || result === "versionSaved" || result === "versionMismatch";
      let proof = result === "versionMismatch" ? {...receipt, operation_id: "different-operation"} : receipt;
      h.answers["hc/pharmacy/hearing-reuse"] = params => params.operation_id ?
        {...data, status: found ? "saved" : "unknown", record: found ? proof : null} : data;
      const again = open();
      document.body.append(again);
      try {
        again.open = true;
        await again.ontoggle();
        assert.equal(h.posts.length, 1);
        if (result.startsWith("version")) {
          assert.equal(h.reads[1][1].operation_id, receipt.operation_id);
          assert.equal(h.reads.length, 2);
          assert.doesNotMatch(content(again), /合成の追記|居宅への追記|同じ内容を再送/);
          assert.ok(!again.querySelector("textarea") && !again.querySelector("select"));
          if (!found || result === "versionMismatch") {
            assert.doesNotMatch(content(again), /保存済み/);
            assert.match(content(again), /再送できません/);
            proof = receipt;
            found = true;
            await button(again, "保存結果を確認する").onclick();
            assert.equal(h.reads[2][1].operation_id, receipt.operation_id);
          }
          assert.match(content(again), /ケアマネ.*保存済み/);
          assert.ok(!sandbox.hasEditors(again));
          assert.equal(h.posts.length, 1);
          return;
        }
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

async function missedBeforeVisitChange() {
  await scenario(async ({h, view, picker, data, open}) => {
    data.history = [{purpose: "doctor", status: "saved", target_id: 4, field: "key_message",
      target_version: 4, start: 6, end: 10}];
    picker.value = "1"; picker.onchange();
    button(view, "引用する　朝に支援").onclick();
    h.writes["pharmacy/hearing-reuse.save"] = () => ({unknown: true});
    await button(view, "下書きに追記").onclick();
    const [, op] = h.posts[0];
    view.remove();
    data.visit.version++;
    const proof = {patient_id: 1, visit: data.visit, fact_id: 11, record: null, status: "not_applied",
      operation_id: op.operation_id, version: 1, requested_version: 3};
    let response;
    h.answers["hc/pharmacy/hearing-reuse"] = params => {
      if (!params.operation_id) return data;
      assert.equal(params.operation_id, op.operation_id);
      assert.equal(params.version, 3);
      assert.equal(params.actor, h.model.actor);
      return response;
    };
    const again = open();
    document.body.append(again);
    try {
      again.open = true;
      for (const invalid of [{status: "unknown"}, {operation_id: "different"}, {version: 2}, {requested_version: 4},
                             {record: {status: "saved"}}]) {
        response = {...proof, ...invalid};
        if (h.reads.length === 1) await again.ontoggle();
        else await button(again, "保存結果を確認する").onclick();
        assert.doesNotMatch(content(again), /選び直す|同じ内容を再送|居宅への追記/);
        assert.ok(!again.querySelector("select"));
      }
      response = proof;
      await button(again, "保存結果を確認する").onclick();
      assert.match(content(again), /ケアマネへの変更は保存されていません/);
      await button(again, "最新の訪問で選び直す").onclick();
      const latest = again.querySelector("select");
      assert.equal(document.activeElement, latest);
      assert.equal(latest.value, "");
      assert.ok(!again.querySelector("textarea"));
      latest.value = "0"; latest.onchange();
      button(again, "引用する　朝に支援").onclick();
      assert.match(content(again), /すでに保存済み/);
      assert.doesNotMatch(content(again.querySelector(".hearing-selection")), /朝に支援/);
      assert.equal(latest.disabled, false);
      assert.equal(h.posts.length, 1);
      button(again, "選択を取り消す").onclick();
      latest.value = "1"; latest.onchange();
      button(again, "引用する　朝に支援").onclick();
      sandbox.newRequestKey = () => "synthetic-op-new-02";
      h.writes["pharmacy/hearing-reuse.save"] = body => ({ok: true, data: {record: {
        patient_id: 1, visit_id: 7, visit_version: 4, fact_id: 11, fact_version: 1, operation_id: body.operation_id,
        start: 6, end: 10, purpose: "care_manager", target_id: 5, field: "key_message", status: "saved", target_version: 4
      }}});
      await button(again, "下書きに追記").onclick();
      assert.equal(h.posts.length, 2);
      assert.notEqual(h.posts[1][1].operation_id, op.operation_id);
      assert.equal(h.posts[1][1].expected_visit_version, 4);
      assert.match(content(again), /保存済み.*ケアマネ/);
    } finally {sandbox.trackEditor(again, false); again.remove();}
  });
}

async function clerkRecordAfterVisitChange() {
  await scenario(async ({h, view, data, open}) => {
    button(view, "選んだ箇所を全文引用する").onclick();
    h.writes["pharmacy/hearing-reuse.save"] = () => ({unknown: true});
    await button(view, "下書きに追記").onclick();
    const [, op] = h.posts[0];
    view.remove();
    data.visit.version++;
    data.targets[0].token = "b".repeat(64);
    h.answers["hc/pharmacy/hearing-reuse"] = params => {
      if (!params.operation_id) return data;
      assert.deepEqual([params.actor, params.operation_id, params.version], [h.model.actor, op.operation_id, 3]);
      return {patient_id: 1, visit: data.visit, fact_id: 11, record: null, status: "not_applied",
        operation_id: op.operation_id, version: 1, requested_version: 3};
    };
    const again = open();
    document.body.append(again);
    try {
      again.open = true;
      await again.ontoggle();
      assert.match(content(again), /訪問記録への変更は保存されていません/);
      assert.doesNotMatch(content(again), /同じ内容を再送|勤務変更|ケアマネ|医師/);
      assert.equal(h.reads.length, 2);
      await button(again, "最新の訪問で選び直す").onclick();
      const latest = again.querySelector("select");
      assert.equal(latest.value, "");
      assert.equal(document.activeElement, latest);
      assert.equal(h.posts.length, 1);
    } finally {sandbox.trackEditor(again, false); again.remove();}
  }, {pharmacist: false});
}

async function changingActor() {
  await scenario(async ({h, view, leave}) => {
    button(view, "引用する　朝に支援").onclick();
    sandbox.reviewAction = async () => {leave(); return true;};
    await button(view, "下書きに追記").onclick();
    assert.equal(h.posts.length, 0);
  });
}

async function automaticReportHistory() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const original = sandbox.openRegisterSearchHit, destinations = [];
  const source = {source_kind: "record", source_id: 7, source_version: 2, fact_id: 3, fact_version: 1,
    visit_id: 8, visit_date: "2026-12-10", start: 4, end: 10, restricted: true};
  const base = {patient_id: 1, automatic: true, target_id: 4, version: 6, purpose: "doctor", recipient: "合成医院",
    recipient_relation: "physician", label: "相談の事項", sources: [source], reasons: ["この宛先への共有許可を確認できません。"],
    premises: [], prescriptions: []};
  const items = [{...base, document_id: 4, confirmed_version: 1, latest: 2, provided_on: "2026-12-10"},
    {...base, document_id: 4, confirmed_version: null, latest: 2, provided_on: null}, {...base, report_id: 4, status: "confirmed"},
    {...base, document_id: 5, target_id: 5, confirmed_version: null, latest: 0, provided_on: null},
    {...base, document_id: 6, target_id: 6, confirmed_version: 1, latest: 1, provided_on: null,
      recorded_provided_on: "2026-12-09", provided_date_state: "before_visit"}];
  const view = sandbox.hearingImpacts(1, {visit: 8, version: 1}, () => true, {choice: () => assert.fail("自動転記は手動引用ではない")});
  document.body.append(view);
  try {
    h.answers["hc/pharmacy/hearing-reuse"] = {patient_id: 1, visit: {visit_id: 8, version: 1}, items};
    sandbox.openRegisterSearchHit = (...args) => destinations.push(args);
    view.open = true; await view.ontoggle();
    assert.match(content(view), /確定 第1版（旧版）/);
    assert.match(content(view), /2026-12-10 提供済み/);
    assert.match(content(view), /2026-12-09 の提供の記録がありますが、日付の確認が必要です/);
    assert.match(content(view), /訪問記録からの自動転記/);
    assert.match(content(view), /下書きを作り直して/);
    assert.doesNotMatch(content(view), /undefined|外す引用/);
    button(view, "報告書の版と訂正履歴を確認").onclick();
    button(view, "下書きを確認").onclick();
    button(view, "旧様式の報告を確認").onclick();
    assert.equal(destinations[0][0].document_id, 4);
    assert.equal(destinations[0][2].expectedVersion, undefined, "report impact never reuses prescription expectedVersion");
    assert.equal(destinations[0][2].workTarget.documentVersion, 6);
    assert.equal(destinations[0][2].workTarget.confirmedVersion, 2, "旧版の行からも最新の確定版を渡す");
    assert.equal(destinations[0][2].workTarget.listedProvidedOn, null, "旧版の提供日は最新の確定版と比べない");
    assert.match(destinations[0][2].workTarget.documentReviewReason, /^確定 第1版（旧版）　この宛先/);
    assert.equal(destinations[1][0].document_id, 4);
    assert.equal(destinations[1][2].workTarget.documentVersion, 6);
    assert.equal(destinations[1][2].workTarget.confirmedVersion, 2, "訂正中の下書きは前の確定版を渡す");
    assert.equal(destinations[2][0].report_id, 4);
    assert.equal(destinations[2][0].document_id, undefined);
    [...view.querySelectorAll("button")].filter(node => content(node) === "下書きを確認").at(-1).onclick();
    assert.equal(destinations[3][0].document_id, 5);
    assert.equal(destinations[3][2].workTarget.confirmedVersion, null, "一度も確定していない報告書を確定 第0版にしない");
    assert.equal(h.posts.length, 0);
    view.refreshActorRead();
    assert.doesNotMatch(content(view), /合成医院|提供済み/);
  } finally {sandbox.openRegisterSearchHit = original; view.remove(); h.restore();}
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

async function removeVisitQuote() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const value = "🍀手書き\n朝に支援\n職員の加筆\n夜に確認";
  const row = {patient_id: 1, visit_id: 7, visit_version: 3, record_id: 11, version: 4, status: "confirmed",
    visit_kind: "pharmacy.home_visit", visit_status: "done", visit_date: "2026-12-10", actual_start_time: null,
    patient_specific: "合成の確認", guidance: value};
  const source = (use_id, quote) => ({use_id, offset: [...value.slice(0, value.indexOf(quote))].length,
    length: [...quote].length, visit_id: 7, fact_id: use_id, fact_version: 1, start: 0, end: [...quote].length,
    source_kind: "memo", source_version: 1, source_id: 3, target_version: 2});
  const impact = {patient_id: 1, purpose: "record", status: "confirmed", target_id: 11, version: 4, field: "guidance",
    value, sources: [source(5, "朝に支援"), source(6, "夜に確認")], premises: [], prescriptions: [], reasons: ["撤回"]};
  h.answers["hc/pharmacy/hearing-reuse"] = {patient_id: 1, visit: {visit_id: 7, version: 3}, items: [impact]};
  h.answers["hc/visits"] = {items: [row]};
  h.writes["pharmacy/visit-record.correct"] = () => ({ok: false, data: {error: "version_conflict"}});
  const limits = Object.fromEntries(h.run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
  const parts = visitParts();
  const form = parts.keep(sandbox.visitRecordForm(1, row, row, limits, () => {}));
  document.body.append(form);
  try {
    const panel = form.querySelector(".hearing-impacts"), input = form.querySelector('[name="guidance"]');
    const submit = () => form.onsubmit({preventDefault() {}});
    const remove = () => button(panel, "この引用を外す").onclick();
    panel.open = true;
    await panel.ontoggle();
    remove();
    assert.equal(input.value, value, "the editor draft retains the unmodified field");
    assert.ok(sandbox.hasEditors(form));
    button(panel, "選択を取り消す").onclick();
    assert.ok(!sandbox.hasEditors(form));
    input.value += "加筆";
    remove();
    assert.equal(input.hidden, false);
    input.value = value;
    remove();
    form.querySelector('[name="reason"]').value = "発言の訂正";
    h.review(() => false);
    await submit();
    assert.equal(h.posts.length, 0);
    assert.ok(sandbox.hasEditors(form));
    h.review(() => {h.model.actor = 2; return true;});
    await submit();
    assert.equal(h.posts.length, 0);
    h.model.actor = 1;
    h.review(() => true);
    await Promise.all([submit(), submit()]);
    assert.equal(h.posts.length, 1);
    const [op, body] = h.posts[0];
    assert.equal(op, "api/hc/pharmacy/visit-record.correct");
    assert.equal(body.values.guidance, "🍀手書き\n職員の加筆\n夜に確認");
    assert.deepEqual(body.removed_hearing_uses, [5]);
    assert.equal(body.expected_version, 4);
    assert.equal(body.expected_visit_version, 3);
    assert.equal(row.guidance, value);
  } finally {
    sandbox.trackEditor(form, false);
    parts.close();
    form.remove();
    h.restore();
  }
}

async function removeReportQuote() {
  for (const rewritten of [false, true]) await reportQuoteAction(rewritten);
}

async function reportQuoteAction(rewritten) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const value = "🍀手書き\n引用\n加筆\n引用";
  const record = {patient_id: 1, document_id: 4, visit_id: 7, kind: "pharmacy.visit_report", version: 3,
    values: {key_message: value}, recipient: {organization_id: 2, relation: "physician"}};
  const form = sandbox.el("form"), input = sandbox.el("textarea", null, "", {value}), save = sandbox.el("button");
  form.append(input, save);
  document.body.append(form);
  const entry = {item: "key_message", type: "multiline", label: "伝えたいこと", max_length: 500};
  const editors = new Map([[entry.item, {input, entry, updateOrigin() {}}]]);
  const removals = sandbox.hearingRemovals(form, record, key => editors.get(key)?.input, () => true);
  sandbox.documentSaving({live: {record}, form, editors, removals, save, onDirty() {}, here: () => true,
    intent: () => () => true, problems: {show: rows => rows.length}});
  const row = {patient_id: 1, document_id: 4, target_id: 4, version: 3, recipient_organization_id: 2,
    recipient_relation: "physician", purpose: "doctor", field: entry.item, value};
  const source = {use_id: 7, visit_id: 7, offset: 5, length: 2, start: 0, end: 2, fact_id: 4};
  const choice = (from, item) => removals.choice(from, item, () => true);
  try {
    assert.equal(choice({...row, confirmed_version: 1}, source), null);
    assert.equal(choice({...row, status: "removed"}, source), null);
    assert.equal(choice({...row, patient_id: 2}, source), null);
    assert.equal(choice({...row, recipient_organization_id: 3}, source), null);
    assert.equal(choice({...row, document_id: 5}, source), null);
    assert.equal(choice({...row, version: 2}, source).querySelector("button"), null);
    assert.equal(choice(row, {...source, offset: null}).querySelector("button"), null);
    const first = choice(row, source), last = choice(row, {...source, use_id: 9, offset: 11});
    form.append(first, last);
    first.querySelector("button").onclick();
    assert.equal(removals.text(entry.item, input), "🍀手書き\n加筆\n引用");
    last.querySelector("button").onclick();
    assert.equal(removals.text(entry.item, input), "🍀手書き\n加筆");
    first.querySelector("button").onclick();
    if (rewritten) {
      const link = choice(row, {...source, offset: null, length: null, rewritten: true, use_id: 15});
      assert.equal(choice(row, {...source, rewritten: true}).querySelector("button"), null);
      form.append(link);
      const select = button(link, "本文を残して関連を外す");
      select.onclick();
      assert.match(content(link), /分けて保存/);
      last.querySelector("button").onclick();
      select.onclick();
      assert.equal(removals.text(entry.item, input), value);
      assert.ok(sandbox.hasEditors(form));
      button(link, "選択を取り消す").onclick();
      assert.ok(!sandbox.hasEditors(form));
      select.onclick();
    }
    for (const [key, changed] of [["patient", 2], ["actor", 2], ["readOnly", true]]) {
      const before = h.model[key];
      h.model[key] = changed;
      await save.onclick();
      assert.equal(h.posts.length, 0);
      h.model[key] = before;
    }
    h.writes["document.save"] = () => ({ok: false, data: {error: "version_conflict"}});
    await Promise.all([save.onclick(), save.onclick()]);
    assert.equal(h.posts.length, 1);
    assert.deepEqual(h.posts[0][1].removed_hearing_uses, rewritten ? [15] : [9]);
    assert.deepEqual(h.posts[0][1].values, {key_message: rewritten ? value : "🍀手書き\n引用\n加筆"});
    assert.equal(input.value, value);
    assert.equal(save.disabled, true);
    assert.ok(button(form, "文書を読み直す"));
  } finally {sandbox.trackEditor(form, false); form.remove(); h.restore();}
}

async function chooseRemovedAgain() {
  await scenario(async ({h, view, data}) => {
    const use = {status: "saved", purpose: "doctor", target_id: 4, field: "key_message", start: 6, end: 10};
    data.history.push(use);
    button(view, "引用する　朝に支援").onclick();
    const save = button(view, "下書きに追記");
    await save.onclick();
    assert.equal(h.posts.length, 0);
    use.removed = true;
    button(view, "引用する　朝に支援").onclick();
    h.review(() => false);
    await save.onclick();
    assert.equal(h.reviews.length, 1);
  });
}

module.exports = [promiseNeedsFollowUpUse, clerkRecordAfterVisitChange, missedBeforeVisitChange, removeReportQuote, chooseRemovedAgain, removeVisitQuote, compareOnly, refusedQuote, outcomeUnknown, remountAfterUnknown, changingActor, editionAndRecipient, automaticReportHistory].map(test => whenPharmacy(collected("聞き取りを反映する欄の確認 " + test.name, test)));
