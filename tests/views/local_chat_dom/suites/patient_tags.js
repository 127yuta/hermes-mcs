"use strict";
// A patient's tags: the chips on the lists, the sheet's card, a visit in progress and the office's list (#645).
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);
const plain = value => JSON.parse(JSON.stringify(value));
const chips = node => node.querySelectorAll(".chip").map(chip => chip.textContent);
const choice = (tag_id, name, more = {}) => ({tag_id, name, category: "other", visibility: "everywhere", version: 1, active: true, ...more});
const answer = more => ({patient_id: 7, tags: ["合成の鍵"], tag_ids: [1], limit: 2, revision: "9:1", choices: [
  choice(1, "合成の鍵", {visibility: "visit_sheet_only"}), choice(2, "合成の集金"), choice(3, "合成の連絡")], ...more});

async function withTags(check) {
  const home = run("hc"), saved = {...home}, host = document.createElement("div"), focused = document.activeElement;
  const before = Object.fromEntries(["api", "hcPost", "loadHcPatients", "showNotice"].map(key => [key, sandbox[key]]));
  const h = {host, asked: [], posts: [], page: answer(), refusal: null, listed: 0};
  document.body.append(host);
  try {
    Object.assign(home, {actor: 1, readOnly: false, meta: {...saved.meta, write_level: "nonclinical_write"}});
    sandbox.showNotice = () => {};
    sandbox.loadHcPatients = async () => {h.listed++;};
    sandbox.api = async (path, query) => {
      h.asked.push(plain([path, query || null]));
      if (h.page instanceof Error) throw h.page;
      return h.page;
    };
    sandbox.hcPost = async (op, body, {verify} = {}) => {
      h.posts.push(plain([op, body]));
      h.saving?.();
      if (h.refusal) throw h.refusal;
      const data = {record: h.stored};
      if (verify) assert.ok(verify(data));
      return data;
    };
    await check(h);
  } finally {
    for (const editor of sandbox.editingControls(host)) sandbox.trackEditor(editor, false);
    host.remove();
    document.activeElement = focused;
    Object.assign(sandbox, before);
    Object.assign(home, saved);
  }
}

async function checkChipsOnlyWhereSent() {
  assert.equal(sandbox.tagChips(undefined), null);
  assert.equal(sandbox.tagChips([]), null);
  const visit = {visit_id: 5, patient_id: 7, patient_name: "合成 花子", kind: "care", status: "planned", visit_date: "2026-12-23"};
  assert.ok(chips(sandbox.visitCard({...visit, tags: ["合成の集金"]})).includes("合成の集金"));
  assert.doesNotMatch(content(sandbox.visitCard(visit)), /タグ|該当なし/, "a visit without a tag claims nothing");
  const person = {patient_id: 7, name: "合成 花子", status: "active"};
  assert.ok(chips(sandbox.patientChoice({...person, tags: ["合成の集金"]}, false, () => {})).includes("合成の集金"));
  assert.doesNotMatch(content(sandbox.patientChoice(person, false, () => {})), /タグ|該当なし/);
}

async function checkSheetCard() {
  await withTags(async h => {
    const patient = {patient_id: 7, tags: ["合成の鍵"], care_started_on: null, care_ended_on: null, first_visit_on: "2026-12-03"};
    assert.equal(sandbox.patientTagCard({patient_id: 7}, () => true), null, "an answer without tags draws no card");
    const box = sandbox.patientTagCard(patient, () => true);
    h.host.append(box);
    assert.deepEqual(chips(box), ["合成の鍵"]);
    assert.match(content(box), /開始日\s*2026年12月3日\([^)]*\)（初回の訪問日）/);
    assert.doesNotMatch(content(box), /終了日/);
    assert.deepEqual(h.asked, [], "the choices are read when the editor opens");
    const own = sandbox.patientTagCard({...patient, tags: [], care_started_on: "2026-01-05", care_ended_on: "2026-06-30"}, () => true);
    assert.match(content(own), /タグ未登録[\s\S]*2026年1月5日[\s\S]*2026年6月30日/);
    assert.doesNotMatch(content(own), /初回の訪問日|該当なし/);
    const ended = {...patient, care_ended_on: "2026-11-30"};
    const conflict = sandbox.patientTagCard(ended, () => true);
    assert.match(content(conflict), /開始日\s*要確認[\s\S]*初回の訪問日\s*2026年12月3日[\s\S]*終了日\s*2026年11月30日/);
    assert.doesNotMatch(content(conflict), /開始日\s*2026/);
    for (const valid of [{...ended, first_visit_on: null}, {...ended, first_visit_on: ended.care_ended_on},
      {...ended, care_started_on: "2026-11-01"}, {...ended, care_ended_on: null}]) {
      assert.doesNotMatch(content(sandbox.patientTagCard(valid, () => true)), /要確認/);
    }

    button(box, "タグを変更").onclick(); await settle();
    assert.deepEqual(h.asked, [["hc/patient-tags", {patient: 7}]]);
    const form = box.querySelector("form"), boxes = form.querySelectorAll("input");
    assert.match(content(form), /合成の鍵（訪問票だけ）/);
    assert.deepEqual(boxes.map(input => Boolean(input.checked)), [true, false, false]);
    const submit = () => form.onsubmit({preventDefault() {}});
    boxes[1].checked = boxes[2].checked = true;
    await submit();
    assert.deepEqual(h.posts, [], "more than the limit is not sent");
    assert.match(content(form), /タグは2個までです/);
    boxes[0].checked = false;
    h.stored = answer({tags: ["合成の集金", "合成の連絡"], tag_ids: [2, 3], revision: "9:2,3"});
    let tone;
    h.saving = () => {tone = form.querySelector(".state-note").dataset.tone; document.activeElement = document.body;};
    await submit(); await settle();
    assert.equal(tone, "draft", "the message says that saving is under way");
    assert.equal(document.activeElement, button(box, "タグを変更"));
    assert.deepEqual(h.posts, [["patient-tags.save", {patient: 7, tag_ids: [2, 3], expected_revision: "9:1"}]]);
    assert.deepEqual(chips(box), ["合成の集金", "合成の連絡"]);
    assert.equal(h.listed, 1, "the list beside the sheet carries tags too");
  });
}

async function checkRefusedSave() {
  await withTags(async h => {
    const box = sandbox.patientTagCard({patient_id: 7, tags: []}, () => true);
    h.host.append(box);
    h.page = new Error("合成の失敗");
    button(box, "タグを変更").onclick(); await settle();
    assert.match(content(box), /タグを読み込めませんでした/);
    assert.equal(box.querySelector("form"), null);
    h.page = answer();
    await button(box, "もう一度読み込む").onclick(); await settle();
    const form = box.querySelector("form"), submit = () => form.onsubmit({preventDefault() {}});
    h.refusal = Object.assign(new Error("合成の拒否"), {code: "invalid_fields"});
    await submit();
    assert.equal(button(form, "保存").disabled, false, "a refused choice can be corrected");
    h.refusal = Object.assign(new Error("合成の競合"), {code: "version_conflict"});
    await submit();
    assert.match(content(form), /合成の競合/);
    assert.equal(form.querySelector(".state-note").dataset.tone, undefined);
    assert.equal(button(form, "保存").disabled, true, "an old choice is not sent again");
    document.activeElement = document.body;
    await button(form, "タグを更新する").onclick(); await settle();
    assert.equal(document.activeElement, box.querySelector("input"), "the focus continues at the new choices");
    assert.equal(h.asked.length, 3);
    assert.ok(!button(box, "保存").disabled);
  });
}

async function checkVisitLine() {
  await withTags(async h => {
    const visit = {visit_id: 5, patient_id: 7};
    const line = sandbox.visitTagLine(visit, () => true);
    await settle();
    assert.deepEqual(chips(line), ["合成の鍵"], "the visit shows what is limited to the visit sheet");
    h.page = answer({tags: [], tag_ids: []});
    const none = sandbox.visitTagLine(visit, () => true);
    await settle();
    assert.equal(content(none).trim(), "");
    h.page = answer({patient_id: 8});
    const other = sandbox.visitTagLine(visit, () => true);
    await settle();
    assert.deepEqual(chips(other), [], "another patient's answer is never shown");
    assert.match(content(other), /タグを読み込めませんでした/);
  });
}

async function checkOfficeList() {
  await withTags(async h => {
    h.page = {items: [choice(1, "合成の鍵", {visibility: "visit_sheet_only", category: "access"}), choice(2, "合成の集金", {active: false})]};
    const reader = sandbox.officeTagCard(() => true, false);
    await settle();
    assert.match(content(reader), /合成の鍵[\s\S]*入り方・訪問票だけに出す[\s\S]*合成の集金[\s\S]*無効/);
    assert.equal(reader.querySelectorAll("button").length, 0, "a reader only reads");
    const box = sandbox.officeTagCard(() => true, true);
    h.host.append(box);
    await settle();
    button(box, "＋ タグを追加").onclick();
    const form = box.querySelector("form"), field = name => form.querySelector(`[name="${name}"]`);
    assert.equal(field("name").maxLength, 12);
    assert.equal(field("visibility").value, "visit_sheet_only", "a new tag starts with the narrower choice");
    field("name").value = "合成の犬"; field("category").value = "safety";
    h.stored = choice(4, "合成の犬", {category: "safety", visibility: "visit_sheet_only"});
    h.saving = () => {document.activeElement = document.body;};
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(document.activeElement, button(box, "＋ タグを追加"));
    assert.deepEqual(h.posts.pop(), ["tag.create", {values: {name: "合成の犬", category: "safety", visibility: "visit_sheet_only"}}]);
    const opener = () => box.querySelectorAll("button").find(node => node.getAttribute("aria-label") === "変更　合成の鍵");
    const edit = opener();
    edit.onclick();
    const change = box.querySelector("li").querySelector("form");
    assert.equal(change.querySelector('[name="visibility"]'), null, "where a tag is shown cannot be widened later");
    change.querySelector('[name="active"]').checked = false;
    h.stored = choice(1, "合成の鍵", {version: 2, active: false});
    await change.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(h.posts.pop(), ["tag.update", {id: 1, values: {name: "合成の鍵", active: false}, expected_version: 1}]);
    assert.notEqual(opener(), edit, "the row was drawn anew");
    assert.equal(document.activeElement, opener(), "the focus continues at the button of the same row");
    // The focus counts as held inside the row's own form, not only on the page; the open form to add a tag does not count.
    const again = async lands => {
      opener().onclick();
      const next = box.querySelector("li").querySelector("form");
      h.saving = () => {document.activeElement = lands(next);};
      await next.onsubmit({preventDefault() {}}); await settle();
    };
    await again(next => next.querySelector('[name="name"]'));
    assert.equal(document.activeElement, opener());
    button(box, "＋ タグを追加").onclick();
    const typing = box.querySelector("form").querySelector('[name="name"]');
    await again(() => typing);
    assert.equal(document.activeElement, typing, "a reader who has moved on is left alone");
  });
}

module.exports = [
  collected("tag chips only where sent", checkChipsOnlyWhereSent),
  collected("tag card of the sheet", checkSheetCard),
  collected("tag save refused", checkRefusedSave),
  collected("tags during a visit", checkVisitLine),
  collected("tag list of the office", checkOfficeList),
];
