"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const BODY = "🌱自分で管理したい、来月から朝の準備が難しい。";
const event = {preventDefault() {}};
const change = (field, value) => {
  field.value = value;
  field.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
};
async function withHearing(test) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const visit = {visit_id: 7, patient_id: 1, kind: "pharmacy.home_visit", status: "planned", visit_date: "2026-12-10", version: 3};
  const source = {visit_id: 7, source_kind: "memo", source_id: 8, source_version: 8, field: "body", label: "訪問メモ",
    source_digest: "a".repeat(64), body: BODY, ranges: [[0, [...BODY].length]], recorded_at: 1796870000, written_by: 1};
  const data = {visit: {...visit}, patient_id: 1, sources: [source], items: []};
  const before = {hearingOrganization: sandbox.hearingOrganization, navBadgesStale: sandbox.navBadgesStale};
  // Other suites can mount the shell. Its two badge reads after every write do not belong to a hearing.
  sandbox.navBadgesStale = () => {};
  sandbox.hearingOrganization = () => document.createElement("div");
  h.answers["hc/pharmacy/hearings"] = () => data;
  const panel = sandbox.hearingPanel(visit, () => true);
  document.body.append(panel);
  try {
    assert.deepEqual([h.reads.length, h.posts.length], [0, 0]);
    panel.open = true;
    await panel.ontoggle();
    const choices = panel.querySelector(".hearing-choices");
    assert.ok(choices, content(panel));
    choices.open = true;
    const select = (from, to) => {
      const original = choices.querySelector(".hearing-source");
      original.open = true;
      const text = original.querySelector("textarea");
      text.selectionStart = from;
      text.selectionEnd = to;
      button(original, "選択した部分を使う").onclick();
      return choices.querySelectorAll(".hearing-selection").at(-1);
    };
    const form = choices.querySelector("form");
    await test({h, panel, data, visit, source, select, form});
  } finally {
    for (const node of sandbox.editingControls(panel)) sandbox.trackEditor(node, false);
    panel.remove(); Object.assign(sandbox, before); h.restore();
  }
}

async function pickTwo() {
  await withHearing(async ({h, data, panel, select, form}) => {
    const first = select(2, BODY.indexOf("、")), second = select(BODY.indexOf("、") + 1, BODY.length - 1);
    change(first.querySelector('[name="speaker"]'), "patient");
    change(second.querySelector('[name="speaker"]'), "family");
    change(second.querySelector('[name="kind"]'), "plan");
    change(second.querySelector('[name="starts_on"]'), "2027-01-01");
    assert.ok(sandbox.hasEditors(panel));
    assert.equal(h.posts.length, 0);
    panel.open = false;
    await panel.ontoggle();
    panel.open = true;
    await panel.ontoggle();
    assert.equal(h.reads.length, 1, "folding or returning cannot discard a selection");
    const applied = [];
    h.writes["pharmacy/hearing.save"] = body => {
      applied.push(body);
      data.items = body.facts.map((r, i) => ({...r, patient_id: 1, visit_id: 7, fact_id: i + 1, version: 1,
        quote: [...BODY].slice(r.start, r.end).join("")}));
      return {ok: true, data: {record: {patient_id: 1, visit_id: 7, visit_version: 3, fact_ids: [1, 2]}}};
    };
    await Promise.all([form.onsubmit(event), form.onsubmit(event)]);
    await settle();
    assert.equal(applied.length, 1);
    const [a, b] = applied[0].facts;
    assert.deepEqual([a.start, a.end, a.speaker, b.speaker, b.kind, b.starts_on], [1, 9, "patient", "family", "plan", "2027-01-01"]);
    assert.ok(!JSON.stringify(applied[0]).includes("管理したい"), "only references are posted");
    assert.deepEqual(b.purposes, [], "no use is selected for a family statement");
    assert.match(content(panel), /自分で管理したい/);
    assert.ok(!sandbox.hasEditors(panel));
  });
}

async function missingReply() {
  await withHearing(async ({h, panel, data, select, form}) => {
    select(2, 5);
    h.writes["pharmacy/hearing.save"] = body => {
      data.items = [{...body.facts[0], patient_id: 1, visit_id: 7, fact_id: 8, version: 1, quote: "自分で"}];
      return {unknown: true};
    };
    await form.onsubmit(event);
    assert.match(content(panel), /保存結果が分かりません/);
    await form.onsubmit(event);
    assert.equal(h.posts.length, 1);
    button(panel, "保存結果の確認に戻る").onclick();
    assert.equal(document.activeElement, button(panel, "保存できたか確かめる"));
    await button(panel, "保存できたか確かめる").onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    assert.ok(!sandbox.hasEditors(panel));
  });
}

async function retireHearing() {
  for (const key of ["actor", "patient", "visit_id", "version"]) await withHearing(async ({h, panel, visit, select, form}) => {
    select(2, 5);
    let answer;
    h.writes["pharmacy/hearing.save"] = () => new Promise(resolve => {answer = resolve;});
    const waiting = form.onsubmit(event);
    await settle();
    if (key in visit) visit[key]++; else h.model[key]++;
    answer({ok: true, data: {record: {patient_id: 1, visit_id: 7, visit_version: 3, fact_ids: [1]}}});
    await waiting;
    assert.equal(panel.open, false);
    assert.doesNotMatch(content(panel), /自分で|準備|保存しました/);
    assert.equal(h.reads.length, 1, JSON.stringify(h.reads));
    assert.equal(h.posts.length, 1);
  });
}

async function memoChanged() {
  await withHearing(async ({h, panel}) => {
    let release;
    h.writes["visit_memo.add"] = body => new Promise(resolve => {
      release = () => resolve({ok: true, data: {record: {memo_id: 9, supersedes: 8, visit_id: 7, patient_id: 1,
        written_by: 1, body: body.body}}});
    });
    const area = panel.querySelector(".hc-memo-text");
    change(area, "合成の訂正");
    panel.querySelector(".hearing-choices").ontoggle();
    assert.equal(panel.querySelector(".hearing-memo").open, true);
    const saving = button(panel, "メモを保存").onclick();
    change(area, "合成の訂正中の加筆");
    release();
    await saving;
    assert.equal(area.value, "合成の訂正中の加筆");
    assert.match(content(panel), /追記を保存/);
    assert.ok(sandbox.hasEditors(panel));
    assert.equal(panel.querySelector(".hearing-source"), null);
    assert.equal(h.reads.length, 1, JSON.stringify(h.reads));
    assert.equal(h.posts[0][1].expected_memo_id, 8);
    assert.equal(h.posts[0][1].expected_visit_version, 3);
  });
}

async function foldedUncertainSave() {
  await withHearing(async ({h, panel, form, select}) => {
    select(2, 5);
    let release;
    h.writes["pharmacy/hearing.save"] = () => new Promise(resolve => {release = resolve;});
    const waiting = form.onsubmit(event);
    await settle();
    panel.open = false; await panel.ontoggle();
    release({unknown: true}); await waiting;
    panel.open = true; await panel.ontoggle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.reads.length, 1);
    assert.match(content(panel), /保存結果が分かりません/);
    assert.ok(sandbox.hasEditors(panel));
  });
}

async function correctionPurposes() {
  await withHearing(async ({h, source, form}) => {
    const prior = {...source, version: 2, fact_id: 11, start: 1, end: 9, speaker: "family", subject: "patient",
      certainty: "direct", kind: "statement", purposes: ["record", "doctor"]};
    const make = (start, operation = "supersedes") => {
      const card = sandbox.hearingSelection(source, start, 9, prior, operation, () => {});
      form.append(card);
      return card;
    };
    const card = make(1);
    assert.deepEqual([...card.values().purposes], prior.purposes);
    assert.match(content(card), /訂正前.*訪問記録、医師への報告/s);
    change(card.querySelector('[name="reason"]'), "日付の確認");
    assert.deepEqual([...card.values().purposes], prior.purposes);
    for (const input of card.querySelectorAll('[name="purpose"]')) input.checked = ["record", "plan"].includes(input.value);
    assert.match(card.review()[1], /外す使い道.*医師への報告/s);
    assert.match(card.review()[1], /追加する使い道.*計画書/s);
    change(card.querySelector('[name="speaker"]'), "patient");
    assert.deepEqual([...card.values().purposes], []);
    assert.match(card.review()[1], /閲覧のみ/);
    assert.match(card.review()[1], /外す使い道.*訪問記録、医師への報告/s);
    assert.deepEqual([...make(2).values().purposes], []);
    assert.deepEqual([...make(1, "supplements").values().purposes], []);
    h.model.staff[0].qualifications = ["core.clerk"];
    assert.deepEqual([...make(1).values().purposes], ["record"]);
    assert.equal(h.posts.length, 0);
  });
}

async function peopleScopeAndReturn() {
  await withHearing(async ({h, panel, select, form}) => {
    const choices = panel.querySelector(".hearing-choices");
    choices.ontoggle();
    assert.equal(panel.querySelector(".hearing-memo").open, false);
    const card = select(2, 5);
    const speaker = card.querySelector('[name="speaker"]'), subject = card.querySelector('[name="subject"]');
    assert.equal(document.activeElement, speaker);
    assert.equal(choices.querySelector(".hearing-source").open, false);
    assert.match(content(card.querySelector(".hearing-scope")), /閲覧のみ/);
    change(speaker, "patient");
    change(subject, "patient");
    const aliases = card.querySelector(".hearing-names");
    assert.equal(aliases.open, false);
    change(speaker, "family");
    assert.equal(aliases.open, true);
    change(card.querySelector('[name="speaker_name"]'), "母");
    change(subject, "other");
    change(subject, "patient");
    assert.equal(card.values().speaker_name, "母");
    assert.equal(card.values().subject_name, "");
    const doctor = card.querySelectorAll('[name="purpose"]').find(i => i.value === "doctor");
    doctor.checked = true;
    doctor.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    assert.match(content(card.querySelector(".hearing-scope")), /医師への報告/);
    assert.doesNotMatch(content(card.querySelector(".hearing-scope")), /ケアマネ/);
    const end = card.querySelector('[name="ends_on"]');
    change(card.querySelector('[name="starts_on"]'), "2027-03-01");
    change(end, "2027-02-01");
    await form.onsubmit(event);
    assert.equal(document.activeElement, end);
    assert.match(content(form), /開始日以降/);
    speaker.focus();
    button(form, "未保存の入力に戻る").onclick();
    assert.equal(document.activeElement, end);
    assert.deepEqual([h.reads.length, h.posts.length], [1, 0]);
  });
}

module.exports = [peopleScopeAndReturn, pickTwo, correctionPurposes, missingReply, retireHearing, memoChanged, foldedUncertainSave].map(test =>
  whenPharmacy(collected("聞き取りの部分選択・再確認 " + test.name, test)));
