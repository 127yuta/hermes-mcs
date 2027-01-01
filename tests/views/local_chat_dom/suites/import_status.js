"use strict";
// 取込の状態（#632）のDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness(attrs = {}) {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "hcMain"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, asked: [], answers: {}};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {}, modules: [], write_level: "clinical_confirm"}, ...attrs});
  sandbox.api = async (route, params) => {
    h.asked.push([route, {...params}]);
    const answer = h.answers[route];
    if (answer instanceof Error) throw answer;
    return answer?.(params) ?? {};
  };
  sandbox.hcPost = async () => ({ok: true, record: {}});
  sandbox.reviewAction = async () => true;
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

function payload() {
  return {sources: [
    {source: "nsips:本店", last_received: 1767225600, batches: 3, held_batches: 1, invalid_batches: 0,
      hold_reasons: [{batch_id: 7, filename: "big.txt", state: "held", hold_reason: "too_large", received_at: 1767225600}],
      records: {unmatched: 2, ready: 1, reflected: 5}},
  ], unmatched_total: 2};
}

async function showOffice(h, data) {
  h.answers["hc/import-status"] = () => data;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showImportStatusOffice")();
  await settle();
  return shown[0];
}

async function checkStatusShown() {
  const h = harness();
  try {
    const page = await showOffice(h, payload());
    assert(page, "the office page is drawn");
    const text = content(page);
    assert.match(text, /nsips:本店/, "the source is named");
    assert.match(text, /受付 3件/, "the batch count is shown");
    assert.match(text, /結び待ち 2件/, "record states are counted in words");
    assert.match(text, /反映済み 5件/, "reflected records are counted");
    assert.match(text, /保留 1件/, "the held batch is told apart");
    assert.match(text, /big.txt — 保留（too_large）/, "the hold says its reason");
    assert.match(text, /結ばれていない記録が 2件/, "unmatched records point at the matching screen");
    assert.match(text, /中身はここには出しません/, "contents are never shown");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkEmptyStatus() {
  const h = harness();
  try {
    const page = await showOffice(h, {sources: [], unmatched_total: 0});
    assert.match(content(page), /まだファイルを受け取っていません/, "empty is told as empty");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkReadFailure() {
  const h = harness();
  try {
    const page = await showOffice(h, null);
    assert.match(content(page), /読み込めませんでした/, "a failed read is shown as one");
    assert(!/まだファイルを受け取っていません/.test(content(page)), "a failure never claims nothing arrived");
  } finally { h.restore(); delete sandbox.hcMain; }
}

module.exports = [
  collected("import status shown", checkStatusShown),
  collected("import status empty", checkEmptyStatus),
  collected("import status read failure", checkReadFailure),
];
