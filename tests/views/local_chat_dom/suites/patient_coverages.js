"use strict";
// 保険の期間（#1186）: 職種モジュールが保険の欄を出さない事業所の登録・訂正と、拒否・未移行・読取り失敗の表示。完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, find, findAll, settle, pharmacyLoaded} = require("../runtime");
const {rxWorkspaceHarness} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const run = code => vm.runInContext(code, sandbox), plain = value => JSON.parse(JSON.stringify(value));
const ADD = "＋ 保険の期間を登録する";
const patient = {patient_id: 7, name: "合成 花子"};
const input = (node, name) => node.querySelector(`[name="${name}"]`);
const answer = (items = [], more = {}) => ({items, pending: false, kinds: {medical: "医療保険", care: "介護保険"},
  methods: {card: "被保険者証"}, care_levels: ["", "要介護1", "要介護2"], ...more});
const period = more => ({coverage_id: 5, patient_id: 7, version: 3, kind: "care", care_level: "要介護1", started_on: "2026-01-01",
  ended_on: "", cert_valid_until: "", confirmed_on: "2026-01-01", confirmed_method: "card", note: "", ...more});

const withSection = check => async () => {
  const hc = run("hc"), keys = ["enabled", "actor", "readOnly", "scope", "scopeResolved", "patient", "patientIdentity", "notice"];
  const before = Object.fromEntries(keys.map(key => [key, hc[key]]));
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "showNotice"].map(key => [key, sandbox[key]]));
  const focused = document.activeElement, host = document.createElement("div");
  const h = {host, page: answer(), asked: [], posts: [], reviews: [], refusal: null, stored: null};
  document.body.append(host);
  h.open = async () => {
    host.replaceChildren(run("coverageSection")(patient, () => true));
    await settle();
    return host;
  };
  h.fill = (form, values) => {
    for (const [key, value] of Object.entries(values)) input(form, key).value = value;
    input(form, "kind").onchange();
  };
  h.submit = async form => {await form.onsubmit({preventDefault() {}}); await settle();};
  try {
    Object.assign(hc, {enabled: true, actor: 1, readOnly: false, scope: "all", scopeResolved: null, patient: 7,
      patientIdentity: patient, notice: null});
    sandbox.showNotice = () => {};
    sandbox.api = async (path, params) => {
      h.asked.push(plain([path, params]));
      if (h.page instanceof Error) throw h.page;
      return h.page;
    };
    sandbox.reviewAction = async options => {h.reviews.push(options); return true;};
    sandbox.hcPost = async (op, body) => {
      h.posts.push(plain([op, body]));
      if (h.refusal) throw Object.assign(new Error(run("HC_ERRORS")[h.refusal]), {code: h.refusal, fields: []});
      h.page = answer([h.stored]);
      return {record: h.stored};
    };
    await check(h);
  } finally {
    for (const editor of sandbox.editingControls(host)) sandbox.trackEditor(editor, false);
    host.remove();
    document.activeElement = focused;
    Object.assign(sandbox, saved);
    Object.assign(hc, before);
  }
};
// A read that answers only when it is told to.
function heldReads(h) {
  const waiting = [];
  sandbox.api = () => new Promise(resolve => {waiting.push(() => resolve(h.page));});
  return async () => {waiting.shift()(); await settle();};
}
const ENTRY = {kind: "care", care_level: "要介護1", started_on: "2026-01-01", ended_on: "", cert_valid_until: "",
  confirmed_on: "2026-01-01", confirmed_method: "card", note: "合成のメモ"};

async function checkRegisterAndCorrect(h) {
  const host = await h.open();
  assert.deepEqual(h.asked, [["hc/coverages", {patient: 7}]]);
  assert.match(content(host.querySelector(".period-current")), /未登録/);
  await button(host, ADD).onclick();
  h.fill(host.querySelector("form"), ENTRY);
  h.stored = period({note: ENTRY.note});
  await h.submit(host.querySelector("form"));
  assert.deepEqual(h.posts, [["coverage.create", {values: {patient_id: 7, ...ENTRY}}]]);
  assert.match(content(host.querySelector(".period-current")), /介護保険 ・ 要介護1/, "the list is read again after a save");
  assert.equal(host.querySelector("form"), null);
  await button(host, "修正する").onclick();
  h.fill(host.querySelector("form"), {care_level: "要介護2"});
  h.stored = period({care_level: "要介護2", version: 4});
  await h.submit(host.querySelector("form"));
  assert.deepEqual(h.posts[1], ["coverage.update", {id: 5, expected_version: 3, values: {...ENTRY, care_level: "要介護2"}}]);
  await button(host, "終了日を入れる").onclick();
  host.querySelector('[name="ended_on"]').value = "2026-01-31";
  await h.submit(host.querySelector("form"));
  assert.deepEqual(h.posts[2], ["coverage.update", {id: 5, expected_version: 4, values: {ended_on: "2026-01-31"}}]);
  const reviewed = h.reviews.flatMap(({fields}) => fields.map(([name]) => name));
  assert.equal(h.reviews.length, 3);
  assert.equal(reviewed.includes("請求・集金"), false, "no module holds a claim here, so none is announced");
}

async function checkRefusalsKeepInput(h) {
  for (const code of ["coverage_overlap", "coverage_migration_pending", "version_conflict"]) {
    h.page = answer(); h.refusal = null;
    const host = await h.open(), sent = h.posts.length;
    await button(host, ADD).onclick();
    const form = host.querySelector("form");
    h.fill(form, ENTRY);
    h.refusal = code;
    await h.submit(form);
    assert.equal(h.posts.length, sent + 1, code);
    assert.equal(host.querySelector("form"), form, code);
    for (const [key, value] of Object.entries(ENTRY)) assert.equal(input(form, key).value, value, `${code}: ${key}`);
    if (code === "version_conflict") assert.ok(button(form, "画面を更新する"));
    else assert.ok(content(form).includes(run("HC_ERRORS")[code]), code);
  }
}

async function checkKnownOverlapIsNotSent(h) {
  h.page = answer([period({ended_on: "2026-01-31"})]);
  const host = await h.open();
  await button(host, ADD).onclick();
  const form = host.querySelector("form");
  h.fill(form, {...ENTRY, started_on: "2026-01-31"});
  await h.submit(form);
  assert.equal(h.posts.length + h.reviews.length, 0);
  assert.match(content(form), /2026-01-01 〜 2026-01-31 と重なります/);
  assert.equal(input(form, "started_on").value, "2026-01-31");
}

async function checkPendingAndFailureAreNotEmpty(h) {
  h.page = answer([], {pending: true});
  const waiting = await h.open();
  assert.match(content(waiting), pharmacyLoaded ? /薬局の記録の移行が済んでいません。薬局を有効にすると登録できます。/ : /以前の記録の移行が済んでいない/);
  assert.doesNotMatch(content(waiting), /未登録/);
  assert.equal(find(waiting, node => ["button", "input", "select", "textarea"].includes(node.tagName)), null, "nothing can be entered");
  h.page = new Error("合成の読取り失敗");
  const failed = await h.open();
  assert.match(content(failed), /医療保険・介護保険を読み込めませんでした/);
  assert.doesNotMatch(content(failed), /未登録/);
  assert.equal(button(failed, ADD), null);
  h.page = answer();
  await button(failed, "もう一度読み込む").onclick();
  await settle();
  assert.match(content(failed), /未登録/);
}

async function checkOneCardPerOffice() {
  const h = rxWorkspaceHarness();
  try {
    for (const [modules, own] of [[[{name: "pharmacy", label: "薬局"}], false], [[], true]]) {
      h.model.meta.modules = modules;
      h.reads.length = 0;
      const page = run("registerView")(1, {mcs: {project_id: null}, team: [], candidates: [], history: [], absences: [], register: {},
        patient: {...h.patient, conditions: [], keypersons: []}}, () => true);
      await settle();
      assert.equal(findAll(page, node => node.dataset?.registerSection === "coverage").length, 1);
      const read = h.reads.map(([path]) => path);
      assert.equal(read.includes("hc/coverages"), own);
      assert.equal(read.includes("hc/pharmacy/coverages"), !own);
    }
  } finally {h.restore();}
}

// Only the first read has nothing to show yet. After a save the list stays until its new content is read.
async function checkLoadingIsSaidOnce(h) {
  const LOADING = /医療保険・介護保険を読み込んでいます/, answerNext = heldReads(h), {host} = h;
  await h.open();
  assert.match(content(host), LOADING);
  assert.doesNotMatch(content(host), /未登録/, "an unread list is not an empty one");
  await answerNext();
  assert.doesNotMatch(content(host), LOADING);
  await button(host, ADD).onclick();
  h.fill(host.querySelector("form"), ENTRY);
  h.stored = period({note: ENTRY.note});
  const saving = h.submit(host.querySelector("form"));
  await settle();
  assert.equal(h.posts.length, 1);
  assert.doesNotMatch(content(host), LOADING, "the list is read again without the first message");
  await answerNext();
  await saving;
  assert.doesNotMatch(content(host), LOADING);
  assert.match(content(host.querySelector(".period-current")), /介護保険 ・ 要介護1/);
}

// 13: the same list separates the period in force on the shown day from future and ended periods.
async function checkCoveragePeriodStatuses() {
  const today = run("siteToday")();
  const shift = days => new Date(Date.parse(today + "T00:00:00Z") + days * 86400000).toISOString().slice(0, 10);
  const rows = [
    period({coverage_id: 11, started_on: shift(10), ended_on: ""}),
    period({coverage_id: 12, started_on: shift(-10), ended_on: shift(10)}),
    period({coverage_id: 13, started_on: shift(-30), ended_on: shift(-10)}),
  ];
  const view = run("periodList")(7, answer(rows), async () => {}, run("COVERAGE_PERIOD"));
  const entries = view.querySelectorAll(".period-entry");
  assert.equal(entries.length, 3);
  assert.match(content(view.querySelector(".period-current")), /介護保険 ・ 要介護1/);
  assert.match(content(entries[0]), /適用中[\s\S]*介護保険 ・ 要介護1/);
  assert.match(content(entries[1]), /開始前/);
  assert.match(content(entries[2]), /終了/);
  assert.equal((content(view).match(/適用中/g) || []).length, 1);
}

module.exports = [
  collected("1965-13 coverage periods separate current future and ended", checkCoveragePeriodStatuses),
  collected("checkCoverageLoadingIsSaidOnce", withSection(checkLoadingIsSaidOnce)),
  collected("checkCoverageRegisterAndCorrect", withSection(checkRegisterAndCorrect)),
  collected("checkCoverageRefusalsKeepInput", withSection(checkRefusalsKeepInput)),
  collected("checkCoverageKnownOverlapIsNotSent", withSection(checkKnownOverlapIsNotSent)),
  collected("checkCoveragePendingAndFailureAreNotEmpty", withSection(checkPendingAndFailureAreNotEmpty)),
  whenPharmacy(collected("checkOneCoverageCardPerOffice", checkOneCardPerOffice)),
];
