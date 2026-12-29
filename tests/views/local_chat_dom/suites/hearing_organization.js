"use strict";
// The human-selected U1 span always owns navigation and editing. The optional index is separate.
const assert = require("node:assert/strict");
const {sandbox, button, document, content, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/hearing-organization";

async function withPanel(check) {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  const visit = {patient_id: 1, visit_id: 8, version: 3}, ref = {fact_id: 14, version: 2};
  const row = {...ref, patient_id: 1, visit_id: 8, purposes: ["organize"], quote: "自宅から電話はしない。"};
  const answer = {patient_id: 1, visit_id: 8, version: 3, staff_id: 1, state: "available",
    matches: [{...ref, words: ["自宅", "電話"]}], items: [{...ref, headings: ["連絡"]}]};
  const el = h.run("el");
  const source = el("details", null, "hc-details", el("summary", "家族から ・ 本人について ・ 2026-12-01"),
    el("p", row.quote, "hc-memo-old"));
  source.dataset.hearingFact = String(row.fact_id);
  source.dataset.hearingVersion = String(row.version);
  const input = el("textarea"), panel = h.run("hearingOrganization")(1, visit, () => h.model.patient === 1, [row]);
  host.append(source, input, panel);
  document.body.append(host);
  try {
    assert.deepEqual(h.reads, []);
    const open = async () => {panel.open = true; await panel.ontoggle(); await settle();};
    h.answers[route] = answer;
    await check({h, panel, open, source, input, answer, visit});
    assert.ok(h.reads.every(([key, params]) => key === route && params.visit === 8 && params.patient === 1 && params.version === 3));
    assert.deepEqual(h.posts, []);
  } finally {
    host.remove();
    h.restore();
  }
}

const delayed = () => withPanel(async ({h, panel, open, source, input, answer, visit}) => {
  let finish;
  h.answers[route] = () => new Promise(resolve => {finish = resolve;});
  const first = open();
  await settle();
  input.focus();
  input.value = "職員が手入力した未保存の内容";
  finish(answer);
  await first;
  assert.equal(document.activeElement, input);
  assert.equal(input.value, "職員が手入力した未保存の内容");
  assert.match(content(panel), /原文にある言葉[\s\S]*自宅・電話[\s\S]*整理の候補[\s\S]*連絡/);
  const jump = panel.querySelectorAll("button")[1];
  jump.click();
  assert.equal(document.activeElement, source.querySelector("summary"));
  assert.equal(source.open, true);
  button(source, "見出しに戻る").click();
  assert.equal(document.activeElement, jump);
  jump.click();
  assert.equal(h.reads.length, 1);
  source.open = false;
  source.dataset.hearingVersion = "3";
  button(source, "見出しに戻る").click();
  assert.notEqual(document.activeElement, jump);
  jump.click();
  assert.equal(source.open, false);
  source.dataset.hearingVersion = "2";
  for (const change of [() => {h.model.patient = 2;}, () => {h.model.actor = 2;}, () => {visit.version = 4;},
                        () => {panel.invalidateHearing();}]) {
    const pending = open();
    await settle();
    change();
    finish(answer);
    await pending;
    assert.doesNotMatch(content(panel), /自宅・電話|整理の候補|連絡/);
    h.model.patient = 1;
    h.model.actor = 1;
    visit.version = 3;
  }
  assert.equal(input.value, "職員が手入力した未保存の内容");
});

const unavailable = () => withPanel(async ({h, panel, open, answer, source}) => {
  for (const [state, text] of [["disabled", "無効"], ["partial", "完了できません"], ["empty", "候補はありません"],
                               ["pending", "まだ終わっていません"]]) {
    h.answers[route] = {...answer, state, items: []};
    await open();
    assert.ok(content(panel).includes(text));
    assert.match(content(panel), /自宅・電話/);
    assert.doesNotMatch(content(panel), /連絡/);
  }
  h.answers[route] = () => {throw new Error("合成の切断");};
  await open();
  assert.match(content(panel), /接続を確認/);
  assert.doesNotMatch(content(panel), /候補はありません|無効|自宅・電話/);
  h.answers[route] = {...answer, items: [{fact_id: 95, version: 2, headings: ["古い候補"]}]};
  await open();
  assert.match(content(panel), /画面を更新/);
  assert.doesNotMatch(content(panel), /古い候補/);
  assert.match(content(source), /自宅から電話はしない。/);
});

const fallback = () => withPanel(async ({h, input}) => {
  const target = document.createElement("div"), box = document.createElement("div");
  target.className = "previsit-parts";
  box.append(target);
  document.body.append(box);
  try {
    const defer = h.run("deferBriefDigest");
    for (const [state, text] of [["disabled", "無効"], ["pending", "まだ"], ["partial", "完了できません"], ["empty", "ありません"]]) {
      target.replaceChildren();
      input.focus();
      defer(box, {digest_state: state}, {}, [], () => true);
      assert.equal(content(target), "");
      await settle();
      assert.ok(content(target).includes(text));
      assert.equal(document.activeElement, input);
    }
    target.replaceChildren();
    defer(box, {digest_state: "empty"}, {}, [], () => false);
    await settle();
    assert.equal(content(target), "");
    assert.deepEqual(h.reads, []);
  } finally {box.remove();}
});

async function optionalVisitDigest() {
  const h = rxWorkspaceHarness({pharmacist: true}), el = h.run("el"), defer = h.model.modules.pharmacy.deferBriefDigest;
  assert.equal(defer, h.run("deferBriefDigest"));
  const fixed = el("button", "合成の未解決事項"), area = el("div", null, "previsit-parts", fixed);
  const box = el("div", null, "", area);
  const link = {project_id: 11, kind: "patient_room", comparison_key: "confirmed", project_ids: [11, 12],
    comparison_visit: {visit_id: 8, version: 3}};
  const snapshot = {generation_id: "g"};
  const base = {patient_id: 1, mcs: link, snapshot, data: {snapshot, digest_state: "partial", project_ids: [11, 12]}};
  const start = () => defer(box, {digest_state: "deferred", snapshot}, {}, [], () => true, {id: 1, link});
  document.body.append(box);
  try {
    let release;
    h.answers["hc/sheet-brief"] = () => new Promise(resolve => {release = resolve;});
    fixed.focus();
    start();
    await settle();
    assert.equal(content(area).trim(), "合成の未解決事項");
    assert.equal(h.reads.length, 1);
    const [, params] = h.reads[0];
    assert.deepEqual([params.patient, params.project, params.visit, params.compare, params.digest], [1, 11, 8, "confirmed", "only"]);
    release(base);
    await settle();
    assert.match(content(area), /完了できません/);
    assert.equal(document.activeElement, fixed);
    area.replaceChildren(fixed);
    for (const changed of [{patient_id: 2}, {mcs: {...link, comparison_key: "changed"}},
      {mcs: {...link, comparison_visit: {visit_id: 8, version: 4}}}, {data: {...base.data, project_ids: [11]}},
      {snapshot: {generation_id: "g2"}, data: {...base.data, snapshot: {generation_id: "g2"}}}]) {
      start();
      await settle();
      release({...base, ...changed});
      await settle();
      assert.equal(content(area).trim(), "合成の未解決事項");
    }
    start();
    await settle();
    h.model.actor = 2;
    release(base);
    await settle();
    assert.equal(content(area).trim(), "合成の未解決事項");
    h.model.actor = 1;
    h.model.scope = "mine";
    const count = h.reads.length;
    start();
    await settle();
    assert.equal(h.reads.length, count);
    h.model.scope = "all";
    h.answers["hc/sheet-brief"] = () => {throw new Error("合成の切断");};
    start();
    await settle();
    assert.match(content(area), /接続を確認/);
    assert.doesNotMatch(content(area), /引用はありません/);
    assert.deepEqual(h.posts, []);
  } finally {box.remove(); h.restore();}
}

async function manualSave() {
  const before = sandbox.navBadgesStale;
  const submitted = [];
  try {
    sandbox.navBadgesStale = () => {};
    for (const state of ["disabled", "pending", "partial", "empty", "available", "delayed", "invalid"]) {
      const h = rxWorkspaceHarness({pharmacist: true});
      const visit = {visit_id: 7, patient_id: 1, kind: "pharmacy.home_visit", status: "planned", visit_date: "2026-12-10", version: 3};
      const source = {visit_id: 7, source_kind: "memo", source_id: 8, source_version: 8, field: "body", label: "訪問メモ",
        source_digest: "a".repeat(64), body: "自宅から電話はしない。", ranges: [[0, 10]], recorded_at: 1796870000, written_by: 1};
      const ref = {fact_id: 9, version: 1};
      const row = {...ref, ...source, patient_id: 1, quote: source.body, start: 0, end: 10, purposes: ["organize"],
        observed_on: visit.visit_date, speaker: "patient", subject: "patient", kind: "statement", certainty: "direct"};
      const data = {visit, patient_id: 1, items: [row], sources: [source]};
      h.answers["hc/pharmacy/hearings"] = () => data;
      const answer = {patient_id: 1, visit_id: 7, version: 3, staff_id: 1, state: state === "delayed" ? "available" : state,
        matches: [{...ref, words: ["電話"]}], items: ["available", "delayed"].includes(state) ? [{...ref, headings: ["連絡"]}] : []};
      let finish;
      h.answers[route] = state === "delayed" ? () => new Promise(resolve => {finish = () => resolve(answer);}) : answer;
      h.writes["visit_memo.add"] = body => {
        data.items = [];
        data.sources = [{...source, source_id: 10, source_version: 10, body: body.body}];
        return {ok: true, data: {record: {memo_id: 10, supersedes: 8, visit_id: 7, patient_id: 1, written_by: 1, body: body.body}}};
      };
      const panel = sandbox.hearingPanel(visit, () => true);
      document.body.append(panel);
      try {
        panel.open = true;
        await panel.ontoggle();
        const addon = panel.querySelector(".hearing-organization");
        assert.equal(h.reads.length, 1);
        panel.querySelector(".hearing-choices").open = true;
        addon.open = true;
        const pending = addon.ontoggle();
        await settle();
        const input = panel.querySelector(".hc-memo-text");
        input.value = "手入力したメモ";
        input.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
        await button(panel, "メモを保存").onclick();
        finish?.();
        await pending;
        await settle();
        assert.ok(addon.hidden);
        assert.doesNotMatch(content(panel), /整理の候補/);
        assert.equal(panel.querySelector(".hc-memo-text").value, input.value);
        assert.equal(h.posts.length, 1);
        submitted.push(h.posts[0]);
      } finally {panel.remove(); h.restore();}
    }
    for (const payload of submitted) assert.deepEqual(payload, submitted[0]);
    assert.equal(submitted[0][0], "api/hc/visit_memo.add");
    assert.equal(submitted[0][1].expected_memo_id, 8);
    assert.equal(submitted[0][1].expected_visit_version, 3);
  } finally {sandbox.navBadgesStale = before;}
}

module.exports = [
  whenPharmacy(collected("1599 keep the fixed list live while checking optional citations", optionalVisitDigest)),
  whenPharmacy(collected("1599 manual save keeps the same receipt with or without organization", manualSave)),
  whenPharmacy(collected("1599 do not move an editor on late completion", delayed)),
  whenPharmacy(collected("1599 separate partial, disabled and network failure", unavailable)),
  whenPharmacy(collected("1599 append an optional index after fixed visit rows", fallback))
];
