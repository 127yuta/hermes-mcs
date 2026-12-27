"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/change-reasons";
const selected = {prescription_id: 2, version: 3, position: 1, issued_on: "2026-10-03", institution: "合成医院",
  line: {drug_name: "合成薬10mg", dose: "1錠", usage: "朝", days: 7}};
const past = {...selected, version: 1, line: {...selected.line, drug_name: "合成薬5mg"}};
const old = {reason_id: 1, version: 1, position: 1, prescription_version: 1, reason_kind: "explicit", change_kind: "start",
  confirmation: "confirmed", pair: {before: null, after: past}, state: "historical", speaker: "合成医師", stated_on: "2026-10-02",
  source_field: "answer", source_quote: "合成の理由", cause_id: 4, target_version: 2, recorder: "合成薬剤師", created_at: 1796000000};
const data = {patient_id: 1, prescription_id: 2, version: 3, current_version: 3, selected, items: [], head: 1,
  earlier: true, choices: [], sources: [{cause_id: 4, version: 2, inquiry_id: 3, answered_at: "2026-10-02T10:10",
    fields: {answer: "合成の理由で開始"}}], observations: [{kind: "use", result: "used", source_kind: "reported", informant: "合成家族"}]};
async function open(panel) {panel.open = true; await panel.ontoggle();}

async function pastReason() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    h.answers[route] = params => params.position ? data : {...data, items: [old], current_lines: [selected],
      past_observations: [{...data.observations[0], prescription_version: 1, position: 1, drug_name: "合成薬5mg", evidence: "当時の伝聞"}]};
    assert.deepEqual(h.reads, []);
    await open(panel);
    assert.match(content(panel), /理由は見つかりません.*回答日時.*実施の記載.*合成家族/s);
    assert.doesNotMatch(content(panel), /合成の理由|合成薬5mg/);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /当時の変更理由.*合成医師.*合成薬5mg.*合成の理由で開始.*現在の処方.*合成薬10mg/s);
    assert.match(content(panel), /旧版の実施確認と再評価.*第1版・1行目.*合成薬5mg.*当時の伝聞/s);
    assert.equal(h.reads.length, 2);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function originalReturn() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    const row = {...old, state: "current", prescription_version: 3, change_kind: "increase", pair: {before: past, after: selected}};
    h.answers[route] = {...data, items: [row]};
    await open(panel);
    const card = panel.querySelector(".rx-change-entry"), original = card.querySelector(".rx-change-original");
    assert.match(content(card), /合成の理由.*合成医師.*照会・提案3.*第2版.*変更前.*合成薬5mg.*変更後.*合成薬10mg/s);
    assert.match(content(original), /回答の原文.*合成の理由で開始/s);
    assert.ok(!original.open);
    original.open = true;
    button(original, "変更理由に戻る").click();
    assert.equal(original.open, false);
    assert.equal(document.activeElement, original.querySelector("summary"));
    assert.equal(h.reads.length, 1);
    for (const patch of [{target_version: 1}, {source_quote: "別の引用"}, {state: "unavailable"}, {state: "withdrawn"}]) {
      h.answers[route] = {...data, items: [{...row, ...patch}]};
      await open(panel);
      assert.doesNotMatch(content(panel), /合成の理由|別の引用|回答の原文|合成医師/);
      assert.match(content(panel), /再確認が必要|撤回済み/);
    }
    h.answers[route] = {...data, items: [{...row, reason_kind: "unknown", cause_id: null, source_field: "", source_quote: ""}]};
    await open(panel);
    assert.match(content(panel), /理由の記録なし/);
    assert.equal(panel.querySelector(".rx-change-original"), null);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function editReason() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    h.answers[route] = {...data, choices: [1, 2].map(version => ({...past, ...past.line, version}))};
    await open(panel);
    button(panel, "変更理由を追加").click();
    await settle();
    const form = panel.querySelector("form");
    const fill = (key, value) => {form.querySelector('[name="' + key + '"]').value = value;};
    const submit = () => form.onsubmit({preventDefault() {}});
    for (const [key, value] of Object.entries({change_kind: "start", reason_kind: "explicit", confirmation: "pending",
      basis: "4:answer", source_quote: "推測", speaker: "合成医師", stated_on: "2026-10-02"})) fill(key, value);
    await submit();
    assert.deepEqual(h.reviews, []);
    fill("source_quote", "合成の理由");
    fill("change_kind", "decrease");
    fill("previous", "2:1:1");
    h.review(() => {h.model.actor = 2; return true;});
    await submit();
    assert.equal(h.reviews.length, 1);
    assert.match(Object.fromEntries(h.reviews[0].fields)["変更前"], /処方2・第1版/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function withdrawPastReason() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    let withdrawn = false;
    h.answers[route] = params => {
      const state = {...data, head: withdrawn ? 2 : 1};
      return params.position ? state : {...state, items: [withdrawn ? {...old, state: "withdrawn"} : old], current_lines: [selected]};
    };
    h.writes["pharmacy/change-reason.remove"] = body => {
      assert.equal(body.id, 1);
      assert.equal(body.expected_version, 1);
      assert.equal(body.withdrawal, "合成の訂正");
      withdrawn = true;
      return {ok: true, data: {record: {patient_id: 1, actor: h.model.actor, reason_id: 1, version: 2, cancelled_at: 1797000000,
        prescription_id: 2, prescription_version: 1, position: 1}}};
    };
    await open(panel);
    await open(panel.querySelector("details"));
    button(panel, "この理由を撤回").click();
    await settle();
    const form = panel.querySelector("form");
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts, []);
    form.querySelector('[name="withdrawal"]').value = "合成の訂正";
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.match(Object.fromEntries(h.reviews[0].fields)["処方行"], /処方2・第1版.*合成薬5mg/);
    assert.equal(h.posts.length, 1);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /撤回済み/);
    assert.doesNotMatch(content(panel), /この理由を撤回/);
    h.model.readOnly = true;
    withdrawn = false;
    await open(panel);
    await open(panel.querySelector("details"));
    assert.doesNotMatch(content(panel), /この理由を撤回|変更理由を追加/);
  } finally {panel.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("1596 compare lines and return from the exact original", originalReturn)),
  whenPharmacy(collected("1596 withdraw only the selected historical reason", withdrawPastReason)),
  whenPharmacy(collected("1596 exact prior line, observation and quote", pastReason)),
  whenPharmacy(collected("1596 original wording and pharmacist handoff", editReason)),
];
