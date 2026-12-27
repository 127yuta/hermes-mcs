"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find, findAll} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);
async function daily() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const route = "hc/pharmacy/life-timeline", day = "2026-12-21";
    const event = {event_id: 1, version: 1, day, timing: "noon", kind: "carry", source: "通所先から確認",
      prescription_id: 3, prescription_version: 4, position: 2, actor_name: "合成 職員", created_at: 1700000000};
    const row = {day, events: [event], observations: [], uses: [], rules: [], reports: [], scene: "lunch", timing: "noon", drug_name: "合成錠", prescription_id: 3, prescription_version: 4,
      position: 2, start: day, end: "2026-12-24", dose: "合成1錠", usage: "昼食後"};
    h.answers[route] = params => ({patient_id: 1, day: params.day || day, unmatched: [], rules: [], exceptions: [],
      items: params.day ? [] : [row, {...row, events: [], drug_name: "合成別薬", scene: "unknown", reason: "開始日不明"}]});
    const panel = run("pharmacyLifeTimeline")(1, () => true);
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /昼食.*時刻・担当未確認.*合成錠.*昼食後.*第4版.*2行目.*定時予定に置けない薬.*合成別薬/s);
    assert.doesNotMatch(content(panel), /12:00|服用済み|未服用/);
    assert.match(content(panel), /準備.*未確認.*持参.*通所先から確認.*介助.*未確認.*実際の使用.*未確認.*本人や持参先/s);
    const pick = find(panel, n => n.tagName === "select");
    pick.value = "lunch"; pick.onchange();
    assert.doesNotMatch(content(panel), /合成別薬/);
    assert.deepEqual(findAll(panel, n => n.tagName === "dt").map(n => n.textContent).filter(
      t => ["準備", "持参", "介助", "実際の使用"].includes(t)), ["準備", "持参", "介助", "実際の使用"]);
    assert.equal(h.reads.length, 1);
    find(panel, n => n.textContent === "翌日" && n.tagName === "button").onclick();
    await settle();
    assert.equal(h.reads.at(-1)[1].day, "2026-12-22");
    assert.equal(find(panel, n => n.tagName === "select").value, "lunch");
    assert.match(content(panel), /対応する処方を確認できません/);
    find(panel, n => n.textContent === "前日" && n.tagName === "button").onclick();
    await settle();
    const separate = run("pharmacyLifeTimeline")(1, () => true);
    separate.open = true; await separate.ontoggle();
    find(separate, n => n.tagName === "button" && n.textContent.startsWith("準備・持参")).onclick();
    await settle();
    const input = find(separate, n => n.name === "source");
    input.value = "合成の入力中";
    h.model.patient = 2;
    separate.refreshActorRead();
    assert.equal(find(separate, n => n.name === "source") == null, true);
    assert.doesNotMatch(content(separate), /合成錠|通所先/);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成錠|昼食/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function detached() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-only";
    const event = {event_id: 17, version: 2, patient_id: 1, day: "2026-12-21", timing: "noon", kind: "carry",
      source: "旧版の持参", prescription_id: 3, prescription_version: 4, position: 2, rule_id: 5, rule_version: 2,
      actor_name: "合成 職員", created_at: 1700000000};
    const route = "hc/pharmacy/life-timeline";
    h.answers[route] = {patient_id: 1, day: event.day, revision: "original", rules: [], exceptions: [], items: [],
      unmatched: [{kind: "event", record: event}], event_history: [{...event, event_id: 9, version: 1, source: "訂正前の出所"}]};
    h.writes["pharmacy/life-event.save"] = () => ({ok: true, data: {record: {patient_id: 1, event_id: 18, version: 3}}});
    const panel = run("pharmacyLifeTimeline")(1, () => true);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /旧版の持参.*この日の訂正・取消履歴.*訂正前の出所/s);
    for (const cancel of [false, true]) {
      find(panel, n => n.tagName === "button" && n.textContent === (cancel ? "記録を取り消す" : "記録を訂正")).onclick();
      await settle();
      const source = find(panel, n => n.name === "source");
      assert.equal(source.value, cancel ? "" : event.source);
      assert.ok(!find(panel, n => n.name === "action"));
      source.value = cancel ? "取消理由" : "訂正した出所";
      await find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
      await settle();
      const sent = h.posts.at(-1)[1];
      assert.equal(sent.supersedes, 17);
      assert.equal(sent.expected_version, 2);
      assert.equal(sent.revision, "original");
      assert.equal(sent.values.cancelled, cancel);
      for (const k of ["day", "kind", "timing", "prescription_id", "prescription_version", "position", "rule_id", "rule_version"])
        assert.equal(sent.values[k], event[k]);
    }
    assert.equal(h.posts.length, 2);
    h.model.patient = 2;
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /旧版の持参|訂正前の出所/);
  } finally {sandbox.newRequestKey = key; h.restore();}
}
module.exports = [whenPharmacy(collected("1593 keeps scene across dates without assigning a clock", daily)),
  whenPharmacy(collected("1593 corrects a detached event without changing the original edition", detached))];
