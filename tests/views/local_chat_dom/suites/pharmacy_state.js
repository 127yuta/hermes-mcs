"use strict";
// One patient, one scoped read; no confirmation is made by opening a source or its history.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const observation = {item: "nutrition", label: "食事・水分", observed_day: null, observed_text: "先月",
  subject_label: "本人", text: "合成の食事記録", profession: "看護師", source_label: "過去の記録の引用",
  key: "a".repeat(64), version: 1, recorded_at: 1768006800, acquired_at: 1768454400,
  source: {kind: "post", message_id: 8, project_id: 11, revision: 1}};
const data = {patient_id: 7, items: [observation], rooms: {11: {analysis_label: "原文の解析待ち"}},
  available: true, status: "partial", conflicts: [], reviews: [], changes: []};

async function withReview(check) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), host = document.createElement("div");
  const before = Object.fromEntries(["meta", "enabled", "user", "actor", "staff", "resident", "readOnly", "patient", "scope",
    "scopeResolved", "editorDrafts", "modules"].map(key => [key, hc[key]]));
  const stubs = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const calls = [], writes = [];
  let answer = () => structuredClone(data);
  document.body.append(host);
  try {
    Object.assign(hc, {meta: {...hc.meta, write_level: "clinical_confirm"}, enabled: true, user: null, actor: 1, resident: true, readOnly: false, patient: 7, scope: "all",
      scopeResolved: null, editorDrafts: false, staff: [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}]});
    run("stopPatientReads()");
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/pharmacy/state-review");
      calls.push(params);
      return answer(params);
    };
    sandbox.hcPost = async (op, body) => {
      writes.push([op, body]);
      return {patient_id: 7, key: body.key, version: body.expected_version, review_id: 8};
    };
    const show = async () => {
      const box = run("pharmacyStateReview")(7, () => true);
      host.replaceChildren(box);
      await settle();
      return box;
    };
    await check({hc, calls, writes, show, respond: fn => {answer = fn;}});
  } finally {
    host.remove();
    Object.assign(sandbox, stubs);
    Object.assign(hc, before);
  }
}

const checkConfirmation = () => withReview(async ({hc, calls, writes, show, respond}) => {
  const box = await show();
  assert.equal(calls.length, 1);
  assert.match(content(box), /先月（日付不明）[\s\S]*確認の記録なし/);
  assert.match(content(box), /原文の解析待ち/);
  const open = button(box, "原文を開く");
  respond(({detail}) => ({patient_id: 7, key: detail, original: {body_text: "合成原文の全文"}}));
  open.focus(); await open.onclick(); await settle();
  assert.match(content(box), /合成原文の全文/);
  button(box, "原文を閉じる").onclick();
  assert.equal(document.activeElement, open);
  assert.equal(writes.length, 0);
  button(box, "確認を記録").onclick();
  assert.ok(box.querySelector("form"));
  const target = box.querySelector('[name="target"]');
  target.value = "合成の対象範囲";
  hc.actor = 2;
  box.refreshActorRead();
  assert.equal(box.querySelector("form"), null);
  assert.doesNotMatch(content(box), /合成の食事記録|合成原文|合成の対象範囲/);
  assert.equal(writes.length, 0);
});

const checkRevocation = () => withReview(async ({hc, calls, show, respond}) => {
  hc.scope = "mine";
  hc.scopeResolved = {patients: [7], projects: [11]};
  const denied = () => {throw Object.assign(new Error("担当解除"), {code: "bad_scope"});};
  const prior = await show();
  respond(denied);
  await button(prior, "原文を開く").onclick(); await settle();
  assert.equal(calls.at(-1).scope, "mine");
  assert.equal(calls.at(-1).actor, 1);
  assert.match(content(prior), /閲覧範囲が変わりました/);
  assert.doesNotMatch(content(prior), /合成の食事記録/);
  respond(() => structuredClone(data));
  const box = await show();
  button(box, "確認を記録").onclick();
  const form = box.querySelector("form");
  for (const [key, value] of Object.entries({decision: "family", target: "朝食", informant: "長女", place: "自宅",
    scene: "breakfast", role: "assist"})) form.querySelector('[name="' + key + '"]').value = value;
  let submitted;
  sandbox.reviewAction = async () => true;
  sandbox.hcPost = async (op, body) => {submitted = [op, body.scope]; denied();};
  await form.onsubmit({preventDefault() {}}); await settle();
  assert.deepEqual(submitted, ["pharmacy/state.confirm", "mine"]);
  assert.match(content(box), /閲覧範囲が変わりました/);
  assert.doesNotMatch(content(box), /合成の食事記録|長女/);
  assert.equal(box.querySelector("form"), null);
});

const checkLate = () => withReview(async ({hc, show, respond}) => {
  let finish;
  respond(() => new Promise(resolve => {finish = resolve;}));
  const box = await show();
  hc.scope = "mine";
  box.refreshActor();
  finish(data);
  await settle();
  assert.doesNotMatch(content(box), /先月|合成の食事記録/);
  hc.scope = "all";
  respond(() => ({...data, patient_id: 8}));
  assert.doesNotMatch(content(await show()), /先月|合成の食事記録/);
  respond(() => ({...data, view_key: "before"}));
  const prior = await show();
  respond(({detail}) => ({patient_id: 7, key: detail, view_key: "after", original: {body_text: "残った片方"}}));
  await button(prior, "原文を開く").onclick(); await settle();
  assert.doesNotMatch(content(prior), /残った片方|合成の食事記録/);
  assert.match(content(prior), /画面を更新/);
  respond(() => ({...data, status: "unavailable", items: []}));
  assert.match(content(await show()), /原資料を取得できません/);
  respond(() => ({...data, status: "empty", items: []}));
  assert.match(content(await show()), /表示できる過去の記録はありません/);
});

const checkVisit = () => withReview(async ({hc, writes}) => {
  const read = sandbox.api, meta = hc.meta, calls = [], host = document.createElement("div");
  const quote = "合成の固定引用", half = {message_id: 2, posted_at_ts: 1768006900, quotes: [quote], source: "合成", group: ""};
  const fixed = key => ({key, title: key, items: key === "signals" ? [] : [half], notes: [], page: 0, pages: 1,
    total: key === "signals" ? 0 : 1, shown: key === "signals" ? 0 : 1, empty: "確認できた範囲では該当なし。"});
  const mcs = {project_id: 11, kind: "patient_room", since: 1768006800,
    since_visit: {visit_id: 4, visit_date: "2026-01-10", kind: "care", start_time: "10:00"}};
  const basis = {...observation, confirmation: {value: "8", unit: "割", informant: "本人", method_label: "現認"}};
  const recent = {...basis, key: "b".repeat(64), confirmation: {...basis.confirmation, value: "3"}};
  const comparison = {...data, status: "ok", items: [basis, recent], baselines: [{key: "g", target: "合成朝食",
    active: {scope: {basis: {low: "8", high: "8", unit: "割"}, observations: [{key: basis.key}]}}}],
    changes: [{group: "g", current: recent.key, comparison: "changed", delta: "-5割", reason: "普段との差"}]};
  const digest = [{quote, refs: [{section: "changes", message_id: 2}, {section: "replies", message_id: 2}]}];
  const answer = {patient_id: 7, mcs, data: {since: mcs.since, snapshot: {generation_id: "a", generated_at: 1768300000},
    state_comparison: comparison, sections: ["changes", "signals", "replies"].map(fixed)}};
  document.body.append(host);
  try {
    const {stateBrief, deferBriefDigest} = hc.modules.pharmacy;
    hc.modules = {pharmacy: {stateBrief, deferBriefDigest}};
    hc.meta = {modules: [{name: "pharmacy"}], visit_kinds: {care: "訪問"}};
    let fail = false;
    sandbox.api = async (kind, params) => {
      if (hc.scope === "mine") assert.equal(params.scope, "mine");
      calls.push(kind);
      if (fail) throw new Error("取得失敗");
      return structuredClone(answer);
    };
    const visit = async project => {
      const box = vm.runInContext("previsitCheck", sandbox)({patient_id: 7, name: "合成患者"}, null, project, () => true);
      host.replaceChildren(box);
      box.open = true;
      await box.ontoggle(); await settle();
      return box;
    };
    for (const summaries of [undefined, digest]) {
      answer.data.digest = summaries;
      const box = await visit(11);
      assert.match(content(box), /普段 8割.*今回 3割/);
      assert.ok(!content(box).includes("確認を記録"));
      assert.equal(Boolean(box.querySelector(".brief-digest")), Boolean(summaries));
      assert.equal(box.querySelectorAll("section").filter(node => node.classList.contains("pharmacy-state")).length, 1);
      assert.match(content(box), /合成の固定引用/);
    }
    assert.deepEqual(calls, ["hc/sheet-brief", "hc/sheet-brief"]);
    hc.scope = "mine";
    hc.scopeResolved = {patients: [7], projects: [11]};
    delete answer.data.digest;
    const mine = await visit(11);
    assert.match(content(mine), /普段 8割.*今回 3割/);
    assert.equal(mine.querySelector(".brief-digest"), null);
    assert.match(content(mine.querySelectorAll("section").find(node => node.classList.contains("pharmacy-state")).querySelector("summary")), /普段 8割.*今回 3割.*-5割/s);
    assert.ok(button(mine, "今回の原文を開く"));
    const readBrief = sandbox.api;
    for (const replaced of [false, true]) {
      const scoped = await visit(11);
      let rejectRead;
      host.className = "visit-run";
      host.expireVisit = () => host.replaceChildren(sandbox.el("p", "訪問を終了"));
      sandbox.api = () => new Promise((_ok, reject) => {rejectRead = reject;});
      const opening = button(scoped, "今回の原文を開く").onclick();
      await settle();
      scoped.open = false;
      await scoped.ontoggle();
      sandbox.api = readBrief;
      if (replaced) {
        scoped.open = true;
        await scoped.ontoggle();
        await settle();
      }
      rejectRead(Object.assign(new Error(), {code: "bad_scope"}));
      await opening;
      if (replaced) assert.match(content(host), /合成の固定引用/);
      else assert.equal(content(host).trim(), "訪問を終了");
      host.className = "";
      delete host.expireVisit;
    }
    for (const code of ["bad_scope", "project_not_allowed"]) {
      const scoped = await visit(11);
      const post = scoped.querySelector('[data-post="2"]');
      assert.ok(post);
      sandbox.api = async (kind, params) => {
        assert.equal(kind, "hc/pharmacy/state-review");
        assert.equal(params.scope, "mine");
        throw Object.assign(new Error(), {code});
      };
      await button(scoped, "今回の原文を開く").onclick();
      assert.match(content(scoped), /閲覧範囲が変わりました/);
      assert.doesNotMatch(content(scoped), /普段 8割|合成患者|合成の固定引用|投稿を開く/);
      assert.equal(scoped.querySelector('[data-post="2"]'), null);
      sandbox.api = readBrief;
    }
    answer.data.state_comparison = {...data, status: "empty", items: [{...observation,
      witness: {observed_at: "2026-12-23T18:00"}, source: {kind: "observation"}, counterpart_missing: true}]};
    const orphan = await visit(11);
    assert.match(content(orphan), /再確認が必要な記録.*比較先を再確認/s);
    assert.doesNotMatch(content(orphan), /表示できる過去の記録はありません|確認を記録|確認の履歴を見る/);
    answer.data.state_comparison = {...comparison, changes: [{group: "g", current: null, comparison: "not_comparable",
      undated: [recent.key], reason: "観察日不明"}]};
    const unknown = await visit(11);
    assert.match(content(unknown), /比較不可.*観察日不明.*3割.*原文を開く/s);
    assert.doesNotMatch(content(unknown), /今回 3割|今回の原文を開く/);
    hc.scope = "all";
    answer.data.state_comparison = {patient_id: 7, status: "unavailable"};
    const unavailable = await visit(11);
    assert.match(content(unavailable), /普段との比較は未確認/);
    assert.match(content(unavailable), /合成の固定引用/);
    fail = true;
    assert.doesNotMatch(content(await visit(11)), /合成朝食|合成の固定引用|8割/);
    assert.doesNotMatch(content(await visit(null)), /合成朝食|合成の固定引用|8割/);
    assert.equal(writes.length, 0);
  } finally {
    host.remove();
    sandbox.api = read;
    hc.meta = meta;
  }
});

const checkSourcePeriod = () => withReview(async ({show, respond, writes}) => {
  const first = {...observation, observed_day: "2026-12-03", observed_from: "2026-12-01", found_at: 1768454000,
    source: {...observation.source, kind: "attachment_ocr", attachment_id: 4, page: 2}, counterpart_missing: true};
  const check = {rows: [first.key], status: "stale", reason: "退院後に再確認", day: "2026-12-04",
    premise: {kind: "discharge", transition_id: 2, version: 3}};
  respond(() => ({...data, rooms: {11: {analysis_label: "解析完了", generated: 1768455000}},
    items: [first], reviews: [check]}));
  const text = content(await show());
  assert.match(text, /2026-12-01 〜 2026-12-03/);
  assert.match(text, /投稿 8・添付 4・2ページ/);
  assert.match(text, /部屋の解析状況.*解析完了.*概要作成/s);
  assert.match(text, /退院照合 2・第3版/);
  assert.match(text, /比較先を再確認/);
  assert.doesNotMatch(text, /undefined|生活の変更 2|この理由の確認を記録/);
  assert.equal(writes.length, 0);
});

const checkPublicationStates = () => withReview(async ({show, respond}) => {
  const withFresh = fresh => ({...data, rooms: {11: {analysis_label: "解析完了", ...fresh}}});
  const latest = 1768455000, prior = 1768454000;
  const display = async fresh => {
    respond(() => withFresh(fresh));
    return content(await show());
  };
  let text = await display({generated: latest, published: latest, publication: "published"});
  assert.match(text, /概要作成\s+2026\/1\/15 14:30:00\s+公開\s+2026\/1\/15 14:30:00/);
  assert.doesNotMatch(text, /未公開|公開\s+確認できません/);
  text = await display({generated: latest, published: prior, publication: "published"});
  assert.match(text, /最新の概要作成\s+2026\/1\/15 14:30:00（未公開）\s+公開中の版の作成\s+2026\/1\/15 14:13:20/);
  for (const published of [null, undefined, 0, "unreadable"]) {
    text = await display({generated: latest, published, publication: "published"});
    assert.match(text, /公開\s+公開済み（時刻不明）/);
    assert.doesNotMatch(text, /未公開|1970|unreadable/);
  }
  for (const published of [undefined, prior]) {
    text = await display({generated: latest, published, publication: "unpublished"});
    assert.match(text, /概要作成\s+2026\/1\/15 14:30:00\s+公開\s+未公開/);
    assert.doesNotMatch(text, /公開\s+不明|公開\s+2026|14:13:20/);
  }
  for (const state of [{}, {publication: null}, {publication: "unknown"}, {publication: "unavailable"},
    {publication: "future_state"}]) {
    text = await display({generated: latest, published: prior, ...state});
    assert.match(text, /公開\s+確認できません/);
    assert.doesNotMatch(text, /公開\s+2026|14:13:20|公開済み|公開中の版|未公開/);
  }
});

const checkUnchecked = () => withReview(async ({show, respond, writes}) => {
  const change = {group: null, current: observation.key, label: observation.label + "（対象：家族）",
    comparison: "unconfirmed", reason: "未確認の報告があります"};
  respond(() => ({...data, status: "ok", items: [{...observation, source_label: "直接の記録", confirmation: null}],
    baselines: [], changes: [change]}));
  const text = content(await show());
  assert.match(text, /食事・水分（対象：家族）　未確認.*基準なし.*値は未確認.*原文を開く/s);
  assert.doesNotMatch(text, /同じ条件|undefined/);
  assert.equal(writes.length, 0);
});

module.exports = [whenPharmacy(collected("state unchecked observation", checkUnchecked)),
  whenPharmacy(collected("state assigned reader and writer", checkRevocation)),
  whenPharmacy(collected("state observation provenance", checkSourcePeriod)), whenPharmacy(collected("state visit linked and unlinked", checkVisit)), whenPharmacy(collected("state active confirmation", checkConfirmation)),
  whenPharmacy(collected("state publication display", checkPublicationStates)),
  whenPharmacy(collected("state patient and range", checkLate))];
