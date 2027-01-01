"use strict";
// 職員の勤務の表（#656）: 事業所の月の表と割当の編集のDOM検査 — 完全合成。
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

function gridPayload() {
  const days = [];
  for (let day = 1; day <= 31; day++) days.push(`2026-12-${String(day).padStart(2, "0")}`);
  const cells = {};
  for (const member of [1, 2]) {
    for (const day of days) {
      const weekday = new Date(`${day}T00:00`).getDay();
      cells[`${member}:${day}`] = {kind: null, source: "default", working: weekday !== 0, version: 0, visits: 0};
    }
  }
  cells["2:2026-12-07"] = {kind: "off", source: "explicit", working: false, version: 3, visits: 1};
  cells["2:2026-12-08"] = {kind: null, source: "leave", working: false, version: 0, visits: 0};
  return {kinds: [
    {code: "day", label: "日勤", start_time: "", end_time: "", on_visit: 1, sort: 1, version: 1},
    {code: "am", label: "午前", start_time: "", end_time: "", on_visit: 1, sort: 2, version: 1},
    {code: "off", label: "休み", start_time: "", end_time: "", on_visit: 0, sort: 4, version: 1}],
    members: [{staff_id: 1, name: "合成 管理者"}, {staff_id: 2, name: "合成 職員"}],
    days, cells, cover: {"2026-12-09:pharmacy.pharmacist": 1, "2026-12-07:pharmacy.pharmacist": 1}, corrections: [
      {staff_id: 2, shift_date: "2026-12-07", kind: "off", note: "", version: 3}],
    month: "2026-12"};
}

async function showOffice(h, payload) {
  h.answers["hc/shifts"] = () => payload;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showShiftOffice")({month: "2026-12"});
  await settle();
  return shown[0];
}

function bodyRows(page) {
  const grid = page.querySelector(".shift-grid");
  return grid ? (grid.querySelector("tbody")?.children || []) : [];
}

async function checkShiftMonthGrid() {
  const h = harness();
  try {
    const page = await showOffice(h, gridPayload());
    assert(page, "the office page is drawn");
    const text = content(page);
    assert.match(text, /勤怠管理ではありません/, "the grid is introduced as an aid, never attendance");
    const rows = bodyRows(page);
    assert.equal(rows.length, 2, "one row per active member");
    const staffRow = rows[1];
    const off = staffRow.querySelectorAll("td")[6];  // 2026-12-07
    assert.match(content(off), /休み/, "the correction shows its kind label");
    assert.match(content(off), /1件/, "the day's planned visits are counted in the cell");
    assert.match(off.className, /shift-cell-off/, "a non-working day is visually told apart");
    const leave = staffRow.querySelectorAll("td")[7];  // 2026-12-08
    assert.match(content(leave), /休/, "a leave plan is marked without a correction");
    const plain = staffRow.querySelectorAll("td")[8];  // 2026-12-09, a derived Wednesday
    assert.equal(content(plain).trim(), "", "a day read from the weekday default stays blank");
    const editable = page.querySelectorAll(".duty-cell-editable");
    assert(editable.length > 0, "an administrator's cells are editable");
    assert.match(text, /勤務の種類/, "the kinds editor is offered to an administrator");
    assert.match(text, /の出勤/, "the qualification cover row is drawn on the same surface");
    const coverRow = page.querySelectorAll("tr").find(one => content(one).includes("の出勤"));
    assert(coverRow, "a cover row exists for a held qualification");
    assert.match(content(coverRow.querySelectorAll("td")[8]), /^1/, "the covered day counts the working holders");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkShiftCellEntryWritesCorrection() {
  const h = harness();
  try {
    const page = await showOffice(h, gridPayload());
    const rows = bodyRows(page);
    const plain = rows[0].querySelectorAll("td")[8];  // admin, 2026-12-09
    plain.onclick();
    await settle();
    const form = page.querySelector("form");
    assert(form, "the entry form opens from the cell");
    const ops = [];
    sandbox.hcPost = async (op, body) => { ops.push({op, body}); return {ok: true, record: {}}; };
    form.querySelector('[name="kind"]').value = "am";
    form.onsubmit?.({preventDefault() {}});
    await settle();
    const submitted = ops.find(one => one?.op === "shift.set");
    assert(submitted, "the correction is written with shift.set");
    assert.equal(submitted.body.staff_id, 1);
    assert.equal(submitted.body.date, "2026-12-09");
    assert.equal(submitted.body.expected_version, 0, "a day without a correction writes version 0");
    assert.equal(submitted.body.values.kind, "am");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkShiftCorrectionCellOffersClear() {
  const h = harness();
  try {
    const page = await showOffice(h, gridPayload());
    const rows = bodyRows(page);
    const off = rows[1].querySelectorAll("td")[6];
    off.onclick();
    await settle();
    const clear = page.querySelectorAll("button").find(node => node.textContent.includes("既定に戻す"));
    assert(clear, "a corrected day offers the return to the default reading");
    const ops = [];
    sandbox.hcPost = async (op, body) => { ops.push({op, body}); return {ok: true, record: {}}; };
    clear.onclick();
    await settle();
    const submitted = ops.find(one => one?.op === "shift.clear");
    assert(submitted, "the correction is cleared with its version");
    assert.equal(submitted.body.expected_version, 3);
    assert.equal(submitted.body.date, "2026-12-07");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkShiftGridReadFailure() {
  const h = harness();
  try {
    const page = await showOffice(h, null);
    assert.match(content(page), /読み込めませんでした/, "a failed read is shown as one");
    assert(!/0件/.test(content(page)), "a failure never claims empty rosters");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkShiftSeedWhenNoKinds() {
  const h = harness();
  try {
    const payload = gridPayload();
    payload.kinds = [];
    const page = await showOffice(h, payload);
    const text = content(page);
    assert.match(text, /勤務の種類がまだありません/, "an empty registry is told");
    const seed = page.querySelectorAll("button").find(node => node.textContent.includes("日勤・午前・午後・休みを登録"));
    assert(seed, "the four standard kinds can be registered explicitly");
    const ops = [];
    sandbox.hcPost = async (op, body) => { ops.push({op, body}); return {ok: true, record: {created: 4}}; };
    seed.onclick();
    await settle();
    assert(ops.some(one => one?.op === "shift-kind.seed"), "the seeding is a reviewed write");
  } finally { h.restore(); delete sandbox.hcMain; }
}

module.exports = [
  collected("shift month grid", checkShiftMonthGrid),
  collected("shift cell entry writes correction", checkShiftCellEntryWritesCorrection),
  collected("shift correction cell offers clear", checkShiftCorrectionCellOffersClear),
  collected("shift month grid read failure", checkShiftGridReadFailure),
  collected("shift seed when no kinds", checkShiftSeedWhenNoKinds),
];
