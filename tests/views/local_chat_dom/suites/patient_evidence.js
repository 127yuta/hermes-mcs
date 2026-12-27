"use strict";
// The section uses the real scope guards and read generations. Nothing leaves the test page.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, button, settle} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");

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
  const calls = [], state = {answer, closed: false, invalidated: false};
  Object.assign(hc, {patient: 7, actor: 1, scope: "all", enabled: true, user: null});
  sandbox.patientApi = async (kind, params) => {
    calls.push([kind, params]);
    return state.answer(params);
  };
  sandbox.invalidatePatient = () => {state.invalidated = true;};
  const view = sandbox.patientEvidenceSection({patient_id: 7, name: "合成 花子"}, () => hc.patient === 7,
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
    assert.equal(calls.length, 4);
    assert.ok(calls.every(([kind, values]) => kind === "search-all" && values.patient === 7 && values.actor === 1));
    assert.match(content(output), /取得できません/);
    const first = output.querySelector(".search-hit");
    state.answer = answer;
    await button(output, "もう一度取得").onclick();
    assert.equal(calls.length, 5);
    assert.equal(output.querySelector(".search-hit"), first);
    await button(output, "次のページ").onclick();
    assert.equal(calls.length, 6);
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
  });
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
module.exports = [
  whenPharmacy(collected("patient evidence IME, independent pages, return and revision", navigate)),
  whenPharmacy(collected("patient evidence date limits and empty source", filters)),
  whenPharmacy(collected("patient evidence ignores delayed replies and forgets revoked results", races)),
];
