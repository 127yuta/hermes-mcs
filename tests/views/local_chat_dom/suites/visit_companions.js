"use strict";
// 同行する職員（#1188）: 訪問の編集での選択と、時間表・一覧・予定チェックの表示。完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox), plain = value => JSON.parse(JSON.stringify(value));
const DAY = "2026-06-16", person = {patient_id: 4, name: "合成 太郎"};
const planned = {patient_id: 4, visit_id: 17, visit_date: DAY, start_time: "10:00", staff_id: 1, status: "planned", kind: "core.other",
  note: "", version: 3, round_id: null, series_id: null, actual_start_time: null, actual_end_time: null, actual_end_next_day: null};
const joint = {...planned, companions: [{staff_id: 3, role: "記録", name: "合成 丙"}, {staff_id: 2, role: "", name: "合成 乙"}]};
const boxes = form => form.querySelectorAll("input").filter(input => input.name === "attendee");
const input = (form, name) => form.querySelector(`[name="${name}"]`);
const staffTo = (form, id) => {input(form, "staff_id").value = id; input(form, "staff_id").dispatchEvent(new sandbox.Event("change", {bubbles: true}));};

const withStaff = check => async () => {
  const hc = run("hc"), keys = ["actor", "staff", "readOnly", "scope", "dayStaff", "notice", "routes"];
  const before = Object.fromEntries(keys.map(key => [key, hc[key]]));
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const posts = [], previews = [], reviews = [];
  let version = planned.version;
  try {
    Object.assign(hc, {actor: 1, scope: "all", readOnly: false, dayStaff: null, notice: null, routes: false,
      staff: ["甲", "乙", "丙"].map((name, i) => ({staff_id: i + 1, active: true, name: `合成 ${name}`, qualifications: []}))});
    sandbox.api = async (path, params) => {
      if (path !== "hc/visit-move-preview") return saved.api(path, params);
      previews.push(params);
      return {preview: {patient_id: 4, visit_id: params.id ?? null, version: params.id ? version : null, visit_date: params.visit_date,
        staff_id: Number(params.staff_id), start_time: params.start_time, kind: params.kind}, warnings: [], same_day: [], day_token: "day", warning_token: "with"};
    };
    sandbox.reviewAction = async options => {reviews.push(options); return true;};
    sandbox.hcPost = async (op, body) => {
      posts.push(plain(body));
      version = body.expected_version + 1;
      return {record: {...planned, ...body.values, version}, warnings: []};
    };
    await check({hc, posts, previews, reviews});
  } finally {
    Object.assign(sandbox, saved);
    Object.assign(hc, before);
  }
};
const submit = form => form.onsubmit({preventDefault() {}});

async function checkChoice({posts, previews, reviews}) {
  const form = run("patientVisitForm")(person, planned, async () => {});
  const [lead, second, third] = boxes(form);
  assert.equal(second.closest("fieldset").querySelector("legend").textContent, "同行する職員");
  assert.deepEqual([lead, second, third].map(box => box.type), ["checkbox", "checkbox", "checkbox"], "native controls: Tab and Space reach them");
  assert.deepEqual([lead, second, third].map(box => Boolean(box.closest("label").hidden)), [true, false, false], "the visit's own staff is not offered");
  await submit(form);
  assert.equal("companions" in posts[0].values, false, "a visit without companions is saved as before");
  second.checked = true;
  await submit(form);
  assert.deepEqual(posts[1].values.companions, [{staff_id: 2, role: ""}]);
  assert.equal(previews[0].companions, "2", "the check before saving knows who goes along");
  assert.equal(posts[1].expected_warning_token, "with");
  assert.match(JSON.stringify(reviews[0].fields), /合成 甲　同行 合成 乙/);
  second.checked = false;
  await submit(form);
  assert.deepEqual(posts[2].values.companions, [], "a form left open after a save can remove them again");
  assert.equal(previews[1].companions, "none");
}

async function checkExisting({posts}) {
  const form = run("patientVisitForm")(person, joint, async () => {});
  assert.deepEqual(boxes(form).map(box => box.checked), [false, true, true]);
  input(form, "note").value = "合成のメモ";
  await submit(form);
  assert.deepEqual(posts[0].values.companions, [{staff_id: 3, role: "記録"}, {staff_id: 2, role: ""}], "order and role stay; no name is sent");
}

async function checkSamePerson({posts, previews}) {
  const form = run("patientVisitForm")(person, joint, async () => {});
  staffTo(form, "2");
  const box = boxes(form)[1];
  assert.equal(Boolean(box.closest("label").hidden), false, "the conflicting choice stays in sight");
  await submit(form);
  assert.equal(posts.length + previews.length, 0);
  assert.equal(box.getAttribute("aria-invalid"), "true");
  assert.match(content(box.closest("fieldset")), /訪問する職員と同じ人です。同行から外すか/);
  staffTo(form, "1");
  sandbox.hcPost = async () => {throw Object.assign(new Error("合成"), {code: "invalid_fields", fields: ["companions"]});};
  await submit(form);
  await settle();
  assert.match(content(box.closest("fieldset")), /同行する職員が現在も選べるか/);
}

async function checkMove() {
  const editor = run("moveEditor")(joint);
  const staff = input(editor.box, "staff_id");
  staff.value = "2";
  assert.equal(editor.collect(), null);
  assert.match(content(editor.feedback), /この訪問に同行しています/);
}

async function checkDay({hc}) {
  const row = (id, staff, extra = {}) => ({...planned, visit_id: id, patient_id: id, patient_name: `合成 患者${id}`, staff_id: staff,
    staff_name: `合成 ${" 甲乙丙"[staff]}`, ...extra});
  const items = [row(1, 1, {companions: [{staff_id: 2, role: "", name: "合成 乙"}]}), row(2, 2)];
  const day = who => {
    hc.dayStaff = {actor: 1, key: who};
    const board = run("dayBoard")(DAY, {items, events: []}, {items: []});
    return {cards: board.querySelectorAll(".visit-card").map(content), counts: content(board.querySelector(".day-filters").querySelector(".chips"))};
  };
  const all = day("all"), mate = day(2), lead = day(1), other = day(3);
  assert.equal(all.cards.length, 2, "a joint visit is one card");
  assert.match(all.cards[0], /担当 合成 甲[^]*同行 合成 乙/);
  assert.doesNotMatch(all.cards[1], /同行/);
  assert.match(all.counts, /予定 2/);
  assert.doesNotMatch(all.counts, /同行/);
  assert.equal(mate.cards.length, 2);
  assert.match(mate.counts, /予定 1[^]*同行 1/);
  assert.equal(lead.cards.length, 1);
  assert.match(lead.counts, /予定 1/);
  assert.doesNotMatch(lead.counts, /同行/);
  assert.equal(other.cards.length, 0);

  const grid = (rows, who) => run("timeGrid")(DAY, run("visitGridRows")(rows, rows, who), [], []);
  const table = grid(items, "all"), entries = table.querySelectorAll(".time-grid-visit");
  assert.deepEqual(entries.map(entry => entry.gridKey), ["visit:1", "visit:2", "visit:1:2"], "one entry in each person's column");
  assert.match(content(entries[2]), /同行/);
  assert.equal(content(grid([items[1]], "all")), content(run("timeGrid")(DAY, [items[1]], [], [])), "without companions nothing changes");
  assert.equal(run("scheduleDayRows")([{...items[0], companions: [{staff_id: 1}]}], "visit", DAY), null, "a companion who is the staff member is no answer");
}

async function checkFinding() {
  const data = {visits: {1: joint, 2: {...planned, visit_id: 2, staff_id: 2}}};
  const explain = (rule, visits, staff_id) => run("checkExplanation")({rule, visits, detail: {staff_id, times: []}}, data);
  assert.match(explain("staff_time_overlap", [1, 2], 2), /^合成 乙の訪問時間が、同行を含めて/);
  assert.equal(explain("staff_time_overlap", [2, 2], 2), "同じ担当者の訪問時間が重なっています。");
}

module.exports = [
  collected("choosing who goes along", withStaff(checkChoice)),
  collected("companions already on a visit", withStaff(checkExisting)),
  collected("a companion made the staff member", withStaff(checkSamePerson)),
  collected("moving a visit to its companion", withStaff(checkMove)),
  collected("a joint visit on the day", withStaff(checkDay)),
  collected("a finding about a companion", withStaff(checkFinding)),
];
