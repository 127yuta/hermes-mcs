"use strict";
// 夜間・休日の当番（#695）: 「今日」の当番カードと事業所の月の表のDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness(attrs = {}) {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, asked: [], answers: {}};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}, {staff_id: 2, name: "合成 職員", active: true}],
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

async function checkDutyNowCardEmpty() {
  const h = harness();
  try {
    h.answers["hc/duty-now"] = () => ({now: [], next: [], phone: "", at: "2026-03-02T20:00", pending_swaps: []});
    const box = run("dutyNowCard")({aborted: false});
    h.host.append(box);
    await settle();
    const text = content(box);
    assert.match(text, /当番が決まっていません/, "an empty roster is told, never rounded to anyone");
    assert(!box.querySelectorAll("a").some(node => String(node.href || "").startsWith("tel:")), "no phone without the office setting");
  } finally { h.restore(); }
}

async function checkDutyNowCardRowsAndPhone() {
  const h = harness();
  try {
    h.answers["hc/duty-now"] = () => ({
      now: [{kind: "night", seq: 1, staff_id: 2, staff_name: "合成 職員", start_at: "2026-03-02T17:00", end_at: "2026-03-03T08:30"}],
      next: [{kind: "night", seq: 1, staff_id: 1, staff_name: "合成 管理者", start_at: "2026-03-03T17:00", end_at: "2026-03-04T08:30"}],
      phone: "06-0000-0000", at: "2026-03-02T20:00", pending_swaps: [{swap_id: 1}]});
    const box = run("dutyNowCard")({aborted: false});
    h.host.append(box);
    await settle();
    const text = content(box);
    assert.match(text, /合成 職員/, "the current duty names its staff");
    assert.match(text, /次の当番/, "the next duty is listed");
    const tel = box.querySelectorAll("a").find(node => String(node.href || "").startsWith("tel:"));
    assert(tel, "the office duty phone is a tel link");
    assert.equal(tel.href, "tel:0600000000", "the link carries only digits");
    assert.match(tel.textContent, /06-0000-0000/, "the shown number is the office setting");
    assert.match(text, /交代の申し出が 1 件/, "pending swaps are surfaced");
  } finally { h.restore(); }
}

async function checkDutyNowCardReadFailure() {
  const h = harness();
  try {
    h.answers["hc/duty-now"] = () => { throw new Error("合成の失敗"); };
    const box = run("dutyNowCard")({aborted: false});
    h.host.append(box);
    await settle();
    assert.match(content(box), /読み込めませんでした/, "a failed read is a problem, never an empty roster");
    assert(!/当番が決まっていません/.test(content(box)), "a failure never claims nobody is on duty");
  } finally { h.restore(); }
}

async function checkDutyMonthGrid() {
  const h = harness();
  try {
    const grid = {kinds: [{code: "night", label: "夜間", start_time: "17:00", end_time: "08:30", sort: 1, version: 1}],
      items: [{duty_id: 1, kind: "night", staff_id: 2, staff_name: "合成 職員", seq: 1,
        start_at: "2026-03-02T17:00", end_at: "2026-03-03T08:30", note: "", version: 1}],
      phone: "", consecutive_limit: 0, month: "2026-03"};
    h.answers["hc/duties"] = () => grid;
    h.answers["hc/duty-now"] = () => ({now: [], next: [], phone: "", at: "2026-03-02T20:00", pending_swaps: []});
      const shown = [];
    sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
    sandbox.shell = sandbox.shell || {};
    sandbox.shell.heading = () => {};
    await run("showDutyOffice")({month: "2026-03"});
    await settle();
    const page = shown[0];
    assert(page, "the office page is drawn");
    const cells = page.querySelectorAll(".duty-cell-editable");
    assert(cells.length > 0, "an administrator's cells are editable");
    const marked = page.querySelectorAll("td").find(td => content(td).includes("夜間"));
    assert(marked, "the grid marks the registered duty");
    const rows = content(page);
    assert.match(rows, /合成 職員/, "the rows list names the staff");
    assert.match(rows, /当番の種類/, "the kinds editor is offered to an administrator");
  } finally { h.restore(); delete sandbox.isAdmin; delete sandbox.hcMain; }
}

async function checkDutyMonthGridReadFailure() {
  const h = harness();
  try {
    h.answers["hc/duties"] = () => { throw new Error("合成の失敗"); };
    h.answers["hc/duty-now"] = () => ({now: [], next: [], phone: "", at: "2026-03-02T20:00", pending_swaps: []});
      const shown = [];
    sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
    sandbox.shell = sandbox.shell || {};
    sandbox.shell.heading = () => {};
    await run("showDutyOffice")({month: "2026-03"});
    await settle();
    assert.match(content(shown[0]), /読み込めませんでした/, "a failed read is shown as one");
  } finally { h.restore(); delete sandbox.isAdmin; delete sandbox.hcMain; }
}

module.exports = [
  collected("duty now card empty", checkDutyNowCardEmpty),
  collected("duty now card rows and phone", checkDutyNowCardRowsAndPhone),
  collected("duty now card read failure", checkDutyNowCardReadFailure),
  collected("duty month grid", checkDutyMonthGrid),
  collected("duty month grid read failure", checkDutyMonthGridReadFailure),
];
