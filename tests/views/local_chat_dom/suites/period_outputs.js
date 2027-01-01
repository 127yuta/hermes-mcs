"use strict";
// 週・月の訪問一覧の出力（#650）: 帳票の選択と送信のDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness() {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["hcPost", "hcOutput", "reviewAction"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {}, modules: [], write_level: "clinical_confirm", reports: {}}});
  home.dayStaff = {actor: 1, key: "all", visits: [], name: "全員"};
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

async function checkWeekMonthReportsOffered() {
  const h = harness();
  try {
    const form = run("dayOutputForm")("2026-06-17", null).box;
    h.host.append(form);
    const picker = form.querySelector("select");
    const values = Array.from(picker.children || []).map(one => one.value || one.textContent);
    const text = content(form);
    assert.match(text + values.join(","), /週の訪問一覧/, "the week report is offered");
    assert.match(text + values.join(","), /月の訪問一覧/, "the month report is offered");
    assert.match(text + values.join(","), /訪問一覧/, "the day list stays");
    // choose the week report and print: the request names weekly-visits with the shown day's scope
    picker.value = "weekly-visits";
    picker.onchange?.();
    const posts = [];
    sandbox.hcPost = async (op, body) => { posts.push({op, body}); return {title: "週の訪問の一覧", rows: [], columns: [], count: 0}; };
    const printButton = Array.from(form.querySelectorAll("button")).find(one => one.textContent.includes("印刷する"));
    assert(printButton, "the print button exists");
    printButton.onclick?.();
    await settle();
    const sent = posts.find(one => one?.body?.report);
    assert(sent, "printing posts the output request");
    if (sent) {
      assert.equal(sent.body.report, "weekly-visits", "the chosen report is sent");
      assert.equal(sent.body.scope.date, "2026-06-17", "the scope carries the shown day");
      assert(!("expected_visits" in sent.body), "a period report is not bound to the day list");
    }
  } finally { h.restore(); }
}

module.exports = [
  collected("week and month reports offered", checkWeekMonthReportsOffered),
];
