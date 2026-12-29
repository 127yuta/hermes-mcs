"use strict";
// The section uses the real scope guards and read generations. Nothing leaves the test page.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, button, settle, Element} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");

const sources = ["records", "prescriptions", "chat"];

function answer({source, detail, cursor, q}, revision = "a") {
  const text = q + " 0.5mgは中止していません。";
  const row = {id: 1, version: 3, field: "確認結果", at: "2026-12-12", recorded_at: 1797033600,
    excerpt: text, source_span: [0, q.length], match_text: q,
    detail: detail || source + (cursor || "first"), project_id: 11};
  if (detail) row.original = [{label: "確認結果", text}];
  return {patient_id: 7, revision, source, state: "ok", items: [row], next_cursor: cursor ? null : "second"};
}
async function withSearch(check) {
  const hc = vm.runInContext("hc", sandbox), previous = {...hc};
  const saved = {patientApi: sandbox.patientApi, invalidatePatient: sandbox.invalidatePatient};
  const calls = [], state = {answer, closed: false, invalidated: false, tab: "overview"};
  Object.assign(hc, {patient: 7, actor: 1, scope: "all", enabled: true, user: null,
    meta: {...hc.meta, modules: [{name: "pharmacy"}]}});
  sandbox.patientApi = async (kind, params) => {
    calls.push([kind, params]);
    return state.answer(params);
  };
  sandbox.invalidatePatient = () => {state.invalidated = true;};
  const view = sandbox.patientEvidenceSection({patient_id: 7, name: "合成 花子"}, () => hc.patient === 7 && state.tab === "overview",
    () => {state.closed = true;});
  const {box, input} = view;
  document.body.append(box);
  const form = box.querySelector("form"), output = box.querySelector(".search-output");
  const type = value => {input.value = value; input.oninput(); input.dispatchEvent(new sandbox.Event("input"));};
  const submit = () => form.onsubmit({preventDefault() {}});
  try {
    await check({hc, state, calls, type, submit, output, ...view});
  } finally {
    view.cancel();
    box.remove();
    Object.assign(hc, previous);
    Object.assign(sandbox, saved);
  }
}
async function navigate() {
  await withSearch(async ({input, output, calls, type, submit, back, state}) => {
    state.answer = params => params.source === "chat" ? {...answer(params), state: "missing", items: []} : answer(params);
    input.dispatchEvent(new sandbox.Event("compositionstart"));
    type("合成薬");
    await submit();
    input.dispatchEvent(new sandbox.Event("compositionend"));
    assert.equal(calls.length, 0);
    await Promise.all([submit(), submit()]);
    assert.deepEqual(calls.map(([, params]) => params.source), sources);
    assert.ok(calls.every(([kind, values]) => kind === "search-all" && values.patient === 7 && values.actor === 1));
    assert.deepEqual(output.querySelectorAll(".search-group").map(node => node.getAttribute("aria-label")),
      ["訪問記録", "処方行", "MCS投稿"]);
    assert.match(content(output), /取得できません/);
    const first = output.querySelector(".search-hit");
    state.answer = answer;
    await button(output, "もう一度取得").onclick();
    assert.deepEqual(calls.map(([, params]) => params.source), [...sources, "chat"]);
    assert.equal(output.querySelector(".search-hit"), first);
    await button(output, "次のページ").onclick();
    assert.deepEqual(calls.map(([, params]) => params.source), [...sources, "chat", "records"]);
    assert.equal(calls.at(-1)[1].cursor, "second");
    const hit = output.querySelector(".search-hit");
    output.scrollTop = 80;
    await hit.onclick();
    assert.equal(calls.at(-1)[1].detail, "recordssecond");
    assert.match(content(output), /0\.5mgは中止していません/);
    assert.equal(back(), true);
    await settle();
    assert.equal(document.activeElement, output.querySelector(".search-hit"));
    assert.equal(output.scrollTop, 80);
    assert.equal(input.value, "合成薬");
    assert.ok(button(output, "前のページ"));
    state.answer = params => answer(params, "b");
    await output.querySelector(".search-hit").onclick();
    assert.match(content(output), /もう一度検索/);
    assert.doesNotMatch(content(output), /0\.5mg/);
  });
}
async function filters() {
  await withSearch(async ({state, box, output, calls, type, submit}) => {
    const [, from, to] = box.querySelectorAll("input");
    const kind = box.querySelector("select");
    assert.deepEqual(kind.options.map(option => option.value), ["all", ...sources]);
    assert.match(content(output), /確定した訪問記録.*取り消していない処方.*本人の部屋.*MCS投稿/);
    assert.doesNotMatch(content(output), /課題/);
    type("　 ");
    await submit();
    type("合成薬 中止");
    from.value = "2024-01-01";
    to.value = "2026-12-31";
    await submit();
    assert.match(content(output), /731日以内/);
    assert.equal(calls.length, 0);
    from.value = "2026-12-01";
    kind.value = "prescriptions";
    kind.onchange();
    state.answer = params => ({...answer(params), items: [], next_cursor: null});
    await submit();
    assert.deepEqual(calls.map(([, params]) => params.source), ["prescriptions"]);
    assert.match(content(output), /一致する記録はありません/);
    assert.doesNotMatch(content(output), /取得できません|中止した/);
    state.answer = () => {throw Object.assign(new Error(), {code: "bad_search_filter", status: 400});};
    await submit();
    assert.match(content(output), /開始日、終了日、種類を選び直して検索/);
    assert.doesNotMatch(content(output), /もう一度取得|一致する記録はありません/);
    assert.equal(from.value, "2026-12-01");
    assert.equal(kind.value, "prescriptions");
    assert.equal(calls.length, 2);
  });
}
async function ledgerFailure() {
  await withSearch(async ({state, type, submit, output, calls}) => {
    state.answer = params => {
      if (params.source !== "chat") throw Object.assign(new Error(), {status: 503});
      return answer(params);
    };
    type("合成の確認");
    await submit();
    assert.equal(output.querySelectorAll(".search-hit").length, 1);
    assert.equal((content(output).match(/取得できませんでした/g) || []).length, 2);
    assert.doesNotMatch(content(output), /一致する記録はありません/);
    await output.querySelector(".search-hit").onclick();
    assert.equal(calls.at(-1)[1].detail, "chatfirst");
    assert.match(content(output), /0\.5mgは中止していません/);
  });
}
async function pendingChatReturn() {
  await withSearch(async ({hc, box, state, type, submit, calls, input, output, back}) => {
    const pending = [];
    state.answer = params => params.source === "chat" ?
      new Promise(resolve => pending.push(() => resolve(answer({...params, q: "遅れて届いた投稿"})))) : answer(params);
    type("合成の確認");
    const firstRead = submit();
    await settle();
    assert.equal(pending.length, 1);
    assert.match(content(output), /検索しています/);
    const kind = box.querySelector("select");
    const first = output.querySelector(".search-hit");
    output.scrollTop = 73;
    await first.onclick();
    assert.equal(calls.at(-1)[1].detail, "recordsfirst");
    const oldBack = button(output, "検索結果に戻る");
    assert.equal(back(), true);
    await settle();
    assert.equal(pending.length, 2);
    assert.equal(input.value, "合成の確認");
    assert.equal(kind.value, "all");
    assert.equal(state.tab, "overview");
    assert.equal(output.scrollTop, 73);
    assert.equal(document.activeElement, output.querySelector(".search-hit"));
    kind.value = "prescriptions";
    kind.onchange();
    type("新しい処方");
    await submit();
    await oldBack.onclick();
    assert.equal(calls.at(-1)[1].source, "prescriptions");
    assert.equal(output.querySelectorAll(".search-hit").length, 1);
    const count = calls.length;
    await output.querySelector(".search-hit").onclick();
    const previousBack = button(output, "検索結果に戻る");
    hc.patient = 8;
    box.checkScope();
    pending.forEach(resolve => resolve());
    await firstRead;
    await settle();
    hc.patient = 7;
    await previousBack.onclick();
    assert.equal(calls.length, count + 1);
    assert.equal(input.value, "");
    assert.equal(output.children.length, 0);
    assert.equal(back(), false);
    assert.ok(state.closed);
  });
}
async function stalePlace() {
  for (const leave of [
    ({hc}) => {hc.scope = "home"; hc.scopeResolved = {patients: [7], projects: [11]};},
    ({hc}) => {hc.user = {staff_id: 1};},
    ({state}) => {state.tab = "visits";},
  ]) {
    await withSearch(async context => {
      const {box, calls, input, output, state, submit, type} = context;
      type("合成の確認");
      await submit();
      await output.querySelector(".search-hit").onclick();
      const oldBack = button(output, "検索結果に戻る"), count = calls.length;
      leave(context);
      box.checkScope();
      await oldBack.onclick();
      assert.equal(calls.length, count);
      assert.equal(input.value, "");
      assert.equal(output.children.length, 0);
      assert.ok(state.closed);
    });
  }
}
async function races() {
  await withSearch(async ({hc, state, box, input, type, submit, output}) => {
    const late = [];
    state.answer = params => new Promise(resolve => late.push(() => resolve(answer(params))));
    type("古い検索");
    const old = submit();
    type("新しい検索");
    state.answer = answer;
    await submit();
    late.forEach(done => done());
    await old;
    assert.match(content(output), /新しい検索/);
    assert.doesNotMatch(content(output), /古い検索/);
    hc.actor = 2;
    box.checkScope();
    assert.equal(input.value, "");
    assert.ok(state.closed);
    assert.equal(output.children.length, 0);
  });
  await withSearch(async ({hc, state, input, type, submit, output}) => {
    type("患者切替");
    const pending = submit();
    hc.patient = 8;
    await pending;
    assert.equal(input.value, "");
    assert.ok(state.closed);
    assert.equal(output.children.length, 0);
  });
  await withSearch(async ({box, state, input, type, submit, output}) => {
    const previous = vm.runInContext("closingSession", sandbox);
    try {
      type("職員認証終了");
      await submit();
      vm.runInContext("closingSession = true", sandbox);
      box.checkScope();
      assert.ok(state.closed);
      assert.equal(input.value, "");
      assert.equal(output.children.length, 0);
    } finally {
      vm.runInContext("closingSession = " + Boolean(previous), sandbox);
    }
  });
  await withSearch(async ({state, input, type, submit, output}) => {
    type("閲覧終了");
    state.answer = params => {
      if (params.source === "chat") throw Object.assign(new Error(), {status: 403});
      return answer(params);
    };
    await submit();
    assert.ok(state.closed && state.invalidated);
    assert.equal(input.value, "");
    assert.equal(output.children.length, 0);
  });
}
async function planSearch() {
  const hc = vm.runInContext("hc", sandbox), previous = {...hc}, api = sandbox.patientApi;
  const browser = {window: sandbox.window, fitReviewViewport: sandbox.fitReviewViewport}, query = document.querySelector;
  const dialogs = {showModal: Element.prototype.showModal, close: Element.prototype.close};
  const host = document.createElement("div"), calls = [];
  document.body.append(host);
  try {
    document.querySelector = selector => host.querySelector(selector);
    sandbox.window = new EventTarget();
    sandbox.fitReviewViewport = () => null;
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose();};
    Object.assign(hc, {patient: 7, patientIdentity: {patient_id: 7, name: "合成 花子"},
      scope: "all", enabled: true, actor: 1, user: null, meta: {...hc.meta, modules: [{name: "pharmacy"}]}});
    sandbox.patientApi = async (route, params) => {calls.push(params); return answer(params);};
    for (const status of ["new", "draft", "confirmed"]) {
      const plan = status === "new" ? null : {plan_id: 1, version: 3, patient_id: 7, status};
      const screen = new AbortController();
      const current = Object.assign(() => !screen.signal.aborted, {signal: screen.signal});
      const form = sandbox.carePlanForm(7, plan, {management: 300}, () => {}, current);
      host.replaceChildren(form);
      const input = form.querySelector("textarea");
      input.value = "保存前の合成入力";
      const open = form.querySelectorAll("button").find(node => content(node).includes("この患者の記録を検索"));
      open.onclick();
      const box = host.querySelector(".patient-evidence"), query = box.querySelector(".search-input");
      assert.equal(form.querySelector("dialog"), null, "search stays outside plan validation and draft capture");
      assert.equal(calls.length, 0);
      query.value = "合成薬";
      query.oninput();
      await box.querySelector("form").onsubmit({preventDefault() {}});
      assert.deepEqual(calls.map(params => params.source), sources);
      assert.ok(calls.every(p => p.patient === 7 && p.actor === 1));
      calls.length = 0;
      hc.patient = 8;
      box.checkScope();
      assert.equal(query.value, "");
      assert.equal(host.querySelector("dialog"), null);
      open.onclick();
      assert.equal(host.querySelector("dialog"), null);
      assert.equal(input.value, "保存前の合成入力");
      hc.patient = 7;
      open.onclick();
      screen.abort();
      assert.equal(host.querySelector("dialog"), null);
      assert.equal(document.activeElement === open, false);
    }
  } finally {
    host.remove();
    Object.assign(hc, previous);
    Object.assign(Element.prototype, dialogs);
    Object.assign(sandbox, browser);
    document.querySelector = query;
    sandbox.patientApi = api;
  }
}
module.exports = [
  whenPharmacy(collected("plan creation, draft and revision keep evidence separate and patient-bound", planSearch)),
  whenPharmacy(collected("patient evidence IME, independent pages, return and revision", navigate)),
  whenPharmacy(collected("patient evidence date limits and empty source", filters)),
  whenPharmacy(collected("patient evidence available chat during ledger search failure", ledgerFailure)),
  whenPharmacy(collected("patient evidence return before MCS completes and new filters", pendingChatReturn)),
  whenPharmacy(collected("patient evidence place belongs to one scope, session and tab", stalePlace)),
  whenPharmacy(collected("patient evidence ignores delayed replies and forgets revoked results", races)),
];
