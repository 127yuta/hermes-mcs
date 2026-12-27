"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/wishes";
const fact = {patient_id: 1, version: 1, fact_id: 9, subject: "patient", speaker: "family",
  speaker_name: "合成家族甲", quote: "本人が自分でできると言っていた", certainty: "reported", source_kind: "memo",
  source_id: 6, source_version: 1, visit_id: 3, purposes: ["profile", "plan", "doctor"]};

async function checkWishSources() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.pharmacyWishes(1, () => true);
  document.body.append(view);
  try {
    h.answers[route] = {patient_id: 1, revision: 8, items: [{...fact, response: "stated", wish_id: 8, active: true,
      fact_version: 1, author: "合成職員", created_at: 1767800000, sharing: "unknown", purposes: ["profile"]}]};
    const panel = view.querySelector("details");
    assert.deepEqual(h.reads, []);
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /合成家族甲/);
    assert.match(content(panel), /本人に再確認が必要/);
    assert.doesNotMatch(content(panel), /本人から直接聴取/);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const pending = panel.ontoggle();
    h.model.actor = 2;
    panel.refreshActor();
    finish({patient_id: 1, revision: 8, items: [fact]});
    await pending;
    assert.doesNotMatch(content(view), /合成家族甲/);
    assert.deepEqual(h.posts, []);
  } finally {view.remove(); h.restore();}
}

async function wishSelection() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.pharmacyWishes(1, () => true);
  document.body.append(view);
  try {
    h.answers[route] = p => ({patient_id: 1, revision: 0, items: p.select ? [fact] : []});
    const panel = view.querySelector("details");
    panel.open = true;
    await panel.ontoggle();
    button(panel, "希望を記録").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, value] of Object.entries({response: "stated", fact: "9", sharing: "internal"})) {
      const input = form.querySelector('[name="' + key + '"]');
      input.value = value;
      input.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    }
    const external = form.querySelector('[name="doctor"]');
    assert.equal(external.parentNode.hidden, true);
    assert.match(content(form.querySelector(".rx-content")), /対象[\s\S]*本人[\s\S]*発言者[\s\S]*合成家族甲・伝聞/);
    form.querySelector('[name="plan"]').checked = true;
    h.writes["pharmacy/wish.record"] = () => ({ok: true, data: {record: {actor: 1, patient_id: 1, wish_id: 21, version: 1}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, 1);
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/wish.record");
    assert.equal(body.values.fact_id, 9);
    assert.equal(body.values.fact_version, 1);
    assert.deepEqual([...body.values.purposes], ["plan"]);
    assert.equal(body.values.quote, undefined);
    assert.equal(body.values.speaker, undefined);
  } finally {view.remove(); h.restore();}
}

async function compareWishes() {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.pharmacyWishes(1, () => true);
  document.body.append(view);
  try {
    const stated = {...fact, observed_on: "2026-12-10", response: "stated", active: true, wish_id: 9, fact_version: 1,
      author: "合成職員", created_at: 1767800000, sharing: "unknown", purposes: ["profile"]};
    const own = {...stated, wish_id: 8, speaker: "patient", speaker_name: "", certainty: "direct", quote: "自分で管理したい"};
    const family = {...stated, wish_id: 7, subject: "family", subject_name: "合成家族乙", speaker_name: "合成家族乙",
      certainty: "direct", quote: "家族と一緒に管理したい"};
    h.answers[route] = {patient_id: 1, revision: 9, items: [stated, own, family,
      {...stated, wish_id: 6, response: "deferred", quote: "保留の発言"},
      {...stated, wish_id: 5, response: "unasked", quote: null, observed_on: null},
      {...stated, wish_id: 4, stale: true, quote: "失効した原文"},
      {...stated, wish_id: 3, response: "withdrawn", quote: "撤回前の発言"},
      {...stated, wish_id: 2, certainty: "direct", quote: "家族から聞いた本人の話"},
      {...stated, wish_id: 1, response: "withdrawn", stale: true, quote: "撤回後に訂正した言葉"}]};
    const panel = view.querySelector("details");
    panel.open = true;
    await panel.ontoggle();
    const rows = panel.querySelectorAll(".rx-record");
    const labels = [...rows].map(row => content(row.querySelector("summary")));
    assert.equal(labels.length, 9);
    assert.match(labels[0], /本人[\s\S]*伝聞[\s\S]*希望あり[\s\S]*発言者　家族・合成家族甲/);
    assert.equal(content(rows[0]).split(fact.quote).length, 2);
    assert.match(content(rows[0]), /本人に再確認が必要/);
    assert.match(labels[1], /本人[\s\S]*直接[\s\S]*2026-12-10[\s\S]*自分で管理したい/);
    assert.match(labels[2], /家族・合成家族乙[\s\S]*直接[\s\S]*家族と一緒に管理したい/);
    assert.match(labels[3], /回答を保留/);
    assert.match(labels[4], /未聴取/);
    assert.doesNotMatch(labels[4], /直接|伝聞/);
    assert.match(labels[5], /要再確認/);
    assert.doesNotMatch(content(rows[5]), /失効した原文/);
    assert.match(labels[6], /撤回/);
    assert.doesNotMatch(labels[6], /撤回前の発言/);
    assert.match(labels[7], /本人に再確認が必要/);
    assert.match(labels[7], /発言者　家族・合成家族甲・直接/);
    assert.doesNotMatch(labels[7], /本人\s*直接/);
    assert.match(labels[8], /撤回/);
    assert.match(content(rows[8].querySelector(".state-note")), /撤回/);
    assert.doesNotMatch(content(rows[8]), /撤回後に訂正した言葉/);
    assert.equal(h.reads.length, 1);
    assert.deepEqual(h.posts, []);
  } finally {view.remove(); h.restore();}
}

async function editWish(mode) {
  const h = rxWorkspaceHarness({pharmacist: true}), view = sandbox.pharmacyWishes(1, () => true);
  document.body.append(view);
  try {
    const own = {...fact, fact_id: 6, wish_id: 8, fact_version: 1, speaker: "patient", speaker_name: "",
      response: "stated", quote: "自分で管理したい", certainty: "direct", active: true, stale: false,
      purposes: ["profile", "doctor"], available_purposes: fact.purposes, summary: "本人の希望の要約",
      author: "合成職員", created_at: 1767800000, sharing: "selected"};
    const stale = {...own, quote: null, summary: "", stale: true, active: false, available_purposes: null};
    const panel = view.querySelector("details");
    const query = [];
    let release;
    h.answers[route] = p => {
      query.push(p);
      if (p.id && mode === "denied") throw Object.assign(new Error(), {status: 403});
      const current = mode === "stale" || mode === "withdraw" || mode === "overlap" && p.select ||
        mode === "closed-stale" && p.select || mode === "late-stale" && p.id && !p.select ||
        mode === "reopen" && query.length > 2 ? stale : own;
      const data = {patient_id: 1, revision: 8, items: p.select ? [fact] : [p.id ? current : own], current: p.id ? current : null};
      if ((mode === "overlap" || mode === "closed-stale") && p.select ||
          (mode === "late" || mode === "late-stale") && p.id && !p.select) {
        return new Promise(resolve => {release = () => resolve(data);});
      }
      return data;
    };
    panel.open = true;
    await panel.ontoggle();
    const row = panel.querySelector(".rx-record");
    row.open = true;
    if (mode === "closed-stale") {
      const edit = button(row, "希望を変更");
      edit.click();
      edit.click();
      assert.equal(row.querySelectorAll("form").length, 0);
      release();
      await settle();
      assert.doesNotMatch(content(panel), /自分で管理したい|本人の希望の要約/);
      assert.match(content(panel), /原記録が変わり/);
      assert.equal(panel.querySelectorAll("form").length, 0);
      return;
    }
    if (mode === "overlap" || mode === "late" || mode === "late-stale") {
      button(row, "希望を撤回").click();
      await settle();
      if (mode === "overlap") assert.ok(row.querySelector('[name="reason"]'));
      button(row, "希望を変更").click();
      await settle();
      if (mode === "overlap") {
        assert.equal(row.querySelectorAll("form").length, 0);
        release();
        await settle();
        assert.doesNotMatch(content(panel), /自分で管理したい|本人の希望の要約/);
        assert.match(content(panel), /原記録が変わり/);
      } else {
        const edited = row.querySelector('[name="summary"]');
        edited.value = "新しい入力";
        edited.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
        release();
        await settle();
        assert.equal(row.querySelectorAll("form").length, 1);
        assert.ok(row.querySelector('[name="summary"]') === edited);
        assert.equal(edited.value, "新しい入力");
        if (mode === "late-stale") assert.match(content(panel), /原記録が変わりました。入力を確認してから画面を更新してください/);
      }
      return;
    }
    button(row, mode === "withdraw" ? "希望を撤回" : "希望を変更").click();
    await settle();
    if (mode === "stale" || mode === "withdraw" || mode === "denied") {
      assert.doesNotMatch(content(panel), /自分で管理したい|本人の希望の要約/);
      if (mode !== "denied") assert.match(content(panel), /原記録が変わり/);
      assert.equal(query.at(-1).id, 8);
      assert.equal(query.at(-1).revision, 8);
      return;
    }
    const form = row.querySelector("form"), field = key => form.querySelector('[name="' + key + '"]');
    if (mode === "reopen") {
      const edit = button(row, "希望を変更");
      edit.click();
      edit.click();
      await settle();
      assert.equal(query.length, 3);
      assert.doesNotMatch(content(panel), /自分で管理したい|本人の希望の要約/);
      assert.match(content(panel), /原記録が変わり/);
      return;
    }
    assert.equal(field("doctor").checked, true);
    assert.equal(field("doctor").dataset.draftChoice, "true");
    assert.equal(field("doctor").draftAccept(false), true);
    assert.equal(field("doctor").draftAccept(true), false);
    assert.equal(field("plan").dataset.draftChoice, undefined);
    assert.equal(field("summary").value, own.summary);
    if (mode === "busy") {
      field("summary").value = "入力中の希望";
      field("summary").dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      button(row, "希望を変更").click();
      button(row, "希望を変更").click();
      button(row, "希望を撤回").click();
      await settle();
      assert.match(content(row), /この希望に未保存の入力があります/);
      assert.equal(query.length, 2);
      assert.equal(row.querySelectorAll("form").length, 1);
      assert.equal(field("summary").value, "入力中の希望");
      return;
    }
    const source = field("fact");
    source.value = "9";
    const captured = [];
    form.addEventListener("input", () => captured.push(field("summary").value));
    if (mode === "own-summary") field("summary").value = "今回入力した別の要約";
    source.dispatchEvent(Object.assign(new sandbox.Event("input", {bubbles: true}), {draftRestored: mode !== "input"}));
    source.dispatchEvent(Object.assign(new sandbox.Event("change", {bubbles: true}), {draftRestored: mode !== "input"}));
    const expected = mode === "own-summary" ? "今回入力した別の要約" : "";
    assert.deepEqual(captured, [expected]);
    assert.equal(field("summary").value, expected);
    assert.equal(field("doctor").checked, false);
    assert.equal(field("sharing").value, "unknown");
    assert.match(content(form.querySelector(".rx-content")), /合成家族甲/);
  } finally {
    for (const node of sandbox.editingControls(view)) sandbox.trackEditor(node, false);
    view.remove(); h.restore();
    assert.deepEqual(h.posts, []);
  }
}

module.exports = [whenPharmacy(collected("1594 wish sources invalidate on actor change", checkWishSources)),
  whenPharmacy(collected("1594 本人・家族の直接の希望と伝聞を原文の重複なしで比較", compareWishes)),
  whenPharmacy(collected("1594 selection cannot broaden permissions", wishSelection))];
for (const mode of ["input", "restored", "own-summary", "stale", "withdraw", "denied", "busy", "overlap", "late", "closed-stale", "late-stale", "reopen"]) {
  module.exports.push(whenPharmacy(collected("1594 編集時に発言と共有範囲を再照合 " + mode, () => editWish(mode))));
}
