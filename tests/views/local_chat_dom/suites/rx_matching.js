"use strict";
// The chart and operator can change while a post or a save confirmation is open.
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/matching";
const row = {patient_id: 1, inquiry_id: 5, version: 2, kind: "inquiry", category: "other",
  content: "合成の照会", channel: "ict", status: "sent", sent_at: "2026-02-03T10:00", to_whom: "合成医師"};
const origin = {at: row.sent_at, by: "合成薬局", text: "合成薬Ａの照会", key: "r"};
const item = {key: "a".repeat(64), kind: "answer", at: "2026-02-03T10:12", by: "合成医師", text: "合成薬Ａを減量しました。",
  answered_at: "2026-02-03T10:12", answer_source: "MCS 投稿 12（合成医師）"};
const linked = {patient_id: 1, inquiry_id: 5, version: 2, state: "ok", days: 1, origin, choices: [origin],
  items: [{at: row.sent_at, by: "合成看護師", text: "承知しました。", kind: "receipt"}, item]};
const pick = "回答欄に日時と根拠を入れる";

async function replyForm() {
  const h = rxWorkspaceHarness({pharmacist: true}), root = sandbox.inquiryEntry(row, () => {});
  document.body.append(root);
  try {
    const panel = root.querySelector(".review-evidence");
    h.answers[route] = params => params.key ? {patient_id: 1, inquiry_id: 5, item} : linked;
    assert.deepEqual(h.reads, []);
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /受け取りの記載あり.*回答の候補/s);
    assert.equal(panel.querySelectorAll("button").filter(b => content(b) === pick).length, 1);
    button(panel, pick).click();
    await settle();
    const form = panel.querySelector("form");
    for (const key of ["answered_at", "answer_source"]) {
      const input = form.querySelector('[name="' + key + '"]');
      assert.equal(input.readOnly, true);
      assert.equal(input.value, item[key]);
    }
    const answer = form.querySelector('[name="answer"]');
    assert.equal(answer.value, "");
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.reviews, []);
    assert.deepEqual(h.posts, []);
    answer.value = "合成の要点";
    h.review(() => {h.model.patient = 2; return true;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.deepEqual(h.posts, []);
    h.model.patient = 1;
    h.review(() => {h.model.actor = 2; return true;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 2);
    assert.deepEqual(h.posts, []);
    panel.refreshActor();
    assert.doesNotMatch(content(panel), /合成の要点|合成薬Ａを減量/);
  } finally {root.remove(); h.restore();}
}

async function matchingDelayedResult() {
  const h = rxWorkspaceHarness({pharmacist: true}), root = document.createElement("div");
  document.body.append(root);
  try {
    const panel = sandbox.rxMentionReview(1);
    root.append(panel);
    assert.deepEqual(h.reads, []);
    let release;
    h.answers[route] = () => new Promise(resolve => {release = resolve;});
    panel.open = true;
    const pending = panel.ontoggle();
    h.model.scope = "mine";
    release({patient_id: 1, latest: {issued_on: "2026-02-03"}, items: [
      {name: "合成薬Ｂ", reason: "stop", matches: [], decision: "other"}]});
    await pending;
    assert.doesNotMatch(content(panel), /合成薬Ｂ/);
    h.model.scope = "all";
    h.answers[route] = {patient_id: 1, state: "missing", items: []};
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /合成薬Ｂ/);
    const saved = sandbox.inquiryReplyEvidence({...row, version: 3});
    root.append(saved);
    h.answers[route] = {patient_id: 1, inquiry_id: 5, version: 3, state: "ok", item};
    saved.open = true;
    await saved.ontoggle();
    assert.match(content(saved), /合成薬Ａを減量/);
    h.answers[route] = {patient_id: 1, inquiry_id: 5, version: 3, state: "changed"};
    await saved.ontoggle();
    assert.match(content(saved), /照合できません/);
    assert.doesNotMatch(content(saved), /合成薬Ａを減量/);
    assert.deepEqual(h.posts, []);
  } finally {root.remove(); h.restore();}
}

async function heldMedication() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxMentionReview(1);
  document.body.append(panel);
  try {
    const latest = {prescription_id: 3, issued_on: "2026-02-01", institution: "合成医院", version: 3};
    const source = {project_id: 11, post_id: 12, date: "2026-02-03", key: "k", reason: "before_issued",
      event_day: "2026-01-25", name: "合成薬A錠", matches: [{...latest, position: 1, days: 7, name: "合成薬A錠5mg"}]};
    h.answers[route] = params => params.key ? {patient_id: 1, key: source.key, original: {
      project_id: 11, message_id: 12, posted_at_ts: 1767337200, sender_name: "合成医", body_text: "合成の投稿原文"}} :
      {patient_id: 1, state: "ok", latest, items: [], held: [source,
        {...source, key: "t", reason: "time_unknown", event_day: null},
        {...source, key: "r", reason: "route_unknown"}]};
    const rx = {...latest, patient_id: 1, lines: [{drug_name: "合成薬A錠5mg", usage: "合成の用法", days: 7}]};
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /保留.*交付日より前/);
    assert.match(content(panel), /投稿日 2026-02-03/);
    assert.match(content(panel), /保留.*変更日を特定できません/);
    assert.match(content(panel), /保留.*処方に投与経路の記載がありません/);
    assert.equal(button(panel, "照合結果を記録"), null);
    const [post, prescription] = panel.querySelectorAll(".review-evidence");
    post.open = prescription.open = true;
    await post.ontoggle();
    await prescription.ontoggle();
    assert.match(content(post), /合成の投稿原文/);
    assert.match(content(prescription), /合成の用法/);
    rx.version++;
    await prescription.ontoggle();
    assert.doesNotMatch(content(prescription), /合成の用法/);
    for (const [reason, expected] of [["strength_unknown", /投稿と処方の規格を照合できません/],
      ["unreadable_direction", /処方の用法を読み取れません/]]) {
      source.reason = reason;
      await panel.ontoggle();
      assert.match(content(panel), expected);
      assert.equal(button(panel, "照合結果を記録"), null);
    }
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function phoneAnswerRace() {
  for (const timing of ["select", "submit"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const host = document.createElement("div"), root = sandbox.inquiryEntry(row, () => {});
    root.open = true;
    host.append(root);
    document.body.append(host);
    try {
      const panel = root.querySelector(".review-evidence");
      let phone = false;
      h.answers[route] = params => {
        if (phone) throw Object.assign(new Error(), {code: "version_conflict"});
        return params.key ? {patient_id: 1, inquiry_id: 5, item} : linked;
      };
      h.answers["hc/pharmacy/inquiries"] = {items: [{...row, version: 3, answer: "合成の電話回答",
        answered_at: "2026-02-03T10:31", answer_source: "電話"}]};
      panel.open = true;
      await panel.ontoggle();
      if (timing === "select") phone = true;
      button(panel, pick).click();
      await settle();
      if (timing === "submit") {
        const form = panel.querySelector("form");
        h.type(form, "合成の未保存要点", form.querySelector('[name="answer"]'));
        h.writes["pharmacy/inquiry.answer"] = () => ({ok: false, data: {error: "version_conflict"}});
        phone = true;
        await form.onsubmit({preventDefault() {}});
      }
      assert.equal(host.querySelector(".rx-record").open, true);
      assert.match(content(host), /合成の電話回答/);
      assert.match(content(host), /第3版/);
      assert.doesNotMatch(content(host), /合成の未保存要点|合成薬Ａを減量|回答の記録なし/);
      assert.equal(host.querySelector("form"), null);
      assert.equal(h.posts.length, timing === "select" ? 0 : 1);
    } finally {host.remove(); h.restore();}
  }
}

async function existingAnswerCorrection() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const root = sandbox.inquiryEntry({...row, version: 4, answered_at: "2026-02-03T10:31",
    answer_source: "電話", answer: "合成の電話回答", reason: "前回の訂正理由"}, () => {});
  document.body.append(root);
  try {
    assert.equal(button(root, pick), null);
    button(root, "回答を訂正").click();
    await settle();
    const form = root.querySelector("form");
    const reason = form.querySelector('[name="reason"]');
    assert.equal(reason.value, "");
    form.querySelector('[name="answer"]').value = "合成の訂正回答";
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.reviews, []);
    assert.equal(document.activeElement, reason);
    reason.value = "合成の聞き違い";
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    const fields = Object.fromEntries(h.reviews[0].fields);
    assert.equal(fields["回答要点の訂正"], "合成の電話回答 → 合成の訂正回答");
    assert.equal(fields["訂正理由（必須）"], reason.value);
    assert.equal(fields["回答日時の訂正"], undefined);
    assert.deepEqual(h.posts, []);
  } finally {root.remove(); h.restore();}
}

async function uncertainReplyCount() {
  const h = rxWorkspaceHarness({pharmacist: true}), root = sandbox.inquiryEntry(row, () => {});
  document.body.append(root);
  try {
    const panel = root.querySelector(".review-evidence");
    const unknown = {kind: "unknown", at: item.at, by: item.by, text: "合成の未解析投稿"};
    h.answers[route] = {...linked, ambiguous: true, items: [linked.items[0], unknown], answer_count: 0};
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /どの照会への返事か特定できない/);
    assert.match(content(panel), /受け取りの記載あり/);
    assert.doesNotMatch(content(panel), /回答の候補　[0-9]+件|返事の記載が見つかりません/);
    assert.equal(button(panel, pick), null);
    h.answers[route] = {...linked, items: [...linked.items, unknown, {...item, key: "b"}], answer_count: 2};
    await panel.ontoggle();
    assert.match(content(panel), /回答の候補　2件/);
    assert.equal(panel.querySelectorAll("button").filter(b => content(b) === pick).length, 2);
    assert.deepEqual(h.posts, []);
  } finally {root.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("717 unknown targets outside the answer count", uncertainReplyCount)),
  whenPharmacy(collected("717 correction reason and changed fields", existingAnswerCorrection)),
  whenPharmacy(collected("717 current phone answer replaces late candidate", phoneAnswerRace)),
  whenPharmacy(collected("715 held evidence without adoption", heldMedication)),
  whenPharmacy(collected("717 reply source and chart guard", replyForm)),
  whenPharmacy(collected("715 717 stale medication and reply evidence", matchingDelayedResult)),
];
