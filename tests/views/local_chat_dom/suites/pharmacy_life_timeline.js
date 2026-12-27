"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, settle, find, findAll} = require("../runtime");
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

async function unmatchedNavigationAndFocus() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-nav";
    const route = "hc/pharmacy/life-timeline", day = "2026-12-21";
    const event = {event_id: 42, version: 1, patient_id: 1, day, timing: "evening", kind: "assist",
      source: "未対応の介助記録", prescription_id: 10, prescription_version: 2, position: 5,
      actor_name: "合成 職員", created_at: 1700000000};
    const outcome = {outcome_id: 41, version: 1, patient_id: 1, inquiry_id: 9, inquiry_version: 1,
      prescription_id: 10, position: 5, drug_name: "合成夕薬E錠", kind: "use", result: "used",
      source_kind: "direct", stale: false, observed_at: day + "T19:00", informant: "本人",
      evidence: "夕食後に服用を確認", created_at: 1700000000};
    const staleObs = {observation_id: 43, version: 1, patient_id: 1, visit_id: 3, visit_version: 1,
      current: true, stale: true, witnessed: false, recorded_visit_date: day, visit_date: day,
      place: "薬箱", place_kind: "box", starts_on: day, ends_on: day, timing: "evening",
      source: "family", result: "unclear", observed_at: day + "T16:00", actor_name: "合成 職員",
      created_at: 1700000000, targets: [{prescription_id: 10, prescription_version: 1, position: 5, drug_name: "合成夕薬E錠", stale: true}]};
    const rowA = {day, events: [], observations: [], uses: [], rules: [], reports: [], scene: "breakfast",
      timing: "morning", drug_name: "合成朝薬A錠", prescription_id: 10, prescription_version: 2, position: 1,
      start: day, end: "2026-12-24", dose: "1錠", usage: "朝食後"};
    const rowE = {day, events: [], observations: [], uses: [], rules: [], reports: [], scene: "dinner",
      timing: "evening", drug_name: "合成夕薬E錠", prescription_id: 10, prescription_version: 2, position: 5,
      start: day, end: "2026-12-24", dose: "1錠", usage: "夕食後"};
    const data = {patient_id: 1, day, revision: "rev-1", rules: [], exceptions: [], items: [rowA, rowE],
      unmatched: [{kind: "outcome", record: outcome}, {kind: "event", record: event}, {kind: "observation", record: staleObs}],
      event_history: []};
    h.answers[route] = params => ({...data, day: params.day || day, items: params.day && params.day !== day ? [] : data.items,
      unmatched: params.day && params.day !== day ? [] : data.unmatched});
    h.writes["pharmacy/life-event.save"] = body => {
      const v = body.values;
      if (body.supersedes === 42) {
        data.unmatched = data.unmatched.filter(u => !(u.kind === "event" && u.record.event_id === 42));
      } else {
        rowE.events.push({event_id: 50, version: 1, kind: v.kind, source: v.source, prescription_id: v.prescription_id,
          prescription_version: v.prescription_version, position: v.position, day: v.day, timing: v.timing,
          actor_name: "合成 職員", created_at: 1700000100});
      }
      data.revision = "rev-" + (h.posts.length + 1);
      return {ok: true, data: {record: {patient_id: 1, event_id: body.supersedes ? 51 : 50, version: (body.expected_version || 0) + 1}}};
    };
    const panel = run("pharmacyLifeTimeline")(1, () => true);
    document.body.append(panel);
    panel.open = true; await panel.ontoggle();
    // Initial read stays at 1.
    assert.equal(h.reads.length, 1);
    assert.match(content(panel), /時点や使用回との対応が未確認（3件）/);
    const barJump = find(panel, n => n.tagName === "button" && n.textContent === "未確認の記録へ移動");
    assert.ok(barJump, "missing top unmatched jump button");
    barJump.onclick();
    assert.match(sandbox.document.activeElement?.textContent || "", /時点や使用回との対応が未確認（3件）/);
    const backTop = find(panel, n => n.tagName === "button" && n.textContent === "場面の一覧へ戻る");
    assert.ok(backTop, "missing back-to-scenes button");
    backTop.onclick();
    assert.equal(sandbox.document.activeElement, barJump);

    // Order E shows only current-edition matches (2, excluding stale observation).
    const hasClass = (n, name) => String(n.className || "").split(/\s+/).includes(name);
    const orders = findAll(panel, n => hasClass(n, "life-order"));
    assert.equal(findAll(orders[0], n => n.tagName === "button" && n.textContent.includes("この薬の未確認記録を見る")).length, 0);
    const jumpE = find(orders[1], n => n.tagName === "button" && n.textContent.includes("この薬の未確認記録を見る（2件）"));
    assert.ok(jumpE, "missing drug E unmatched button");
    jumpE.onclick();
    assert.equal(sandbox.document.activeElement?.tagName, "summary");
    assert.match(sandbox.document.activeElement.textContent, /合成夕薬E錠/);
    const backE = find(panel, n => n.tagName === "button" && n.textContent.includes("元の薬へ戻る（夕食 ・ 合成夕薬E錠）"));
    assert.ok(backE, "missing back-to-drug button");
    backE.onclick();
    assert.equal(sandbox.document.activeElement, jumpE);

    // Save event on drug E returns focus and saved note to drug E.
    find(orders[1], n => n.tagName === "button" && n.textContent.startsWith("準備・持参")).onclick();
    await settle();
    const formE = orders[1].querySelector("form");
    formE.querySelector('[name="action"]').value = "assist/";
    formE.querySelector('[name="source"]').value = "夕食後の介助を確認";
    await formE.onsubmit({preventDefault() {}});
    await settle();
    const nextOrders = findAll(panel, n => hasClass(n, "life-order"));
    assert.ok(nextOrders[1].contains(sandbox.document.activeElement), "focus did not return to drug E");
    assert.match(content(nextOrders[1]), /記録を保存しました/);

    // Correct unmatched event keeps focus on unmatched heading while remaining > 0.
    const unmatchedSection = find(panel, n => hasClass(n, "life-unmatched"));
    find(unmatchedSection, n => n.tagName === "button" && n.textContent === "記録を訂正").onclick();
    await settle();
    const uForm = unmatchedSection.querySelector("form");
    uForm.querySelector('[name="source"]').value = "訂正済みの介助記録";
    await uForm.onsubmit({preventDefault() {}});
    await settle();
    assert.match(sandbox.document.activeElement?.textContent || "", /時点や使用回との対応が未確認（2件）/);

    // Day controls restore focus to the clicked button.
    const nextBtn = find(panel, n => n.tagName === "button" && n.textContent === "翌日");
    nextBtn.focus(); nextBtn.onclick();
    await settle();
    assert.equal(sandbox.document.activeElement?.textContent, "翌日");
    // Empty unmatched hides bar and drug jump button.
    assert.equal(find(panel, n => n.tagName === "button" && n.textContent === "未確認の記録へ移動"), null);
    const prevBtn = find(panel, n => n.tagName === "button" && n.textContent === "前日");
    prevBtn.focus(); prevBtn.onclick();
    await settle();
    assert.equal(sandbox.document.activeElement?.textContent, "前日");

    // Do not steal focus when moved outside during async reload.
    let release;
    const outside = sandbox.document.createElement("button");
    document.body.append(outside);
    h.answers[route] = params => new Promise(done => {release = () => done({...data, day: params.day || day});});
    const reloadBtn = find(panel, n => n.tagName === "button" && n.textContent === "この日の記録を再読込");
    reloadBtn.focus();
    reloadBtn.onclick();
    outside.focus();
    release();
    await settle();
    assert.equal(sandbox.document.activeElement, outside);
    outside.remove();

    // Unsaved input protection: single blocked notice with return button, cleared after discarding.
    h.answers[route] = () => ({...data});
    find(panel, n => n.tagName === "button" && n.textContent === "この日の記録を再読込").onclick();
    await settle();
    const order0 = findAll(panel, n => hasClass(n, "life-order"))[0];
    find(order0, n => n.tagName === "button" && n.textContent.startsWith("準備・持参")).onclick();
    await settle();
    const srcInput = order0.querySelector('[name="source"]');
    srcInput.value = "未保存の入力";
    srcInput.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    find(panel, n => n.tagName === "button" && n.textContent === "翌日").onclick();
    const returnBtn = find(panel, n => n.tagName === "button" && n.textContent === "未保存の入力に戻る");
    assert.ok(returnBtn, "missing return-to-editor button");
    returnBtn.onclick();
    assert.equal(sandbox.document.activeElement, srcInput);
    // Notice inside life-date must stay empty (unified notice).
    assert.equal(content(find(panel, n => hasClass(n, "life-date")).querySelector(".state-note")), "");

    // Actor/patient switch clears saved/resume state.
    h.model.patient = 2;
    panel.refreshActorRead();
    panel.remove();
  } finally {sandbox.newRequestKey = key; h.restore();}
}

async function preserveOnOtherEditorSave() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-preserve";
    const route = "hc/pharmacy/life-timeline", day = "2026-12-21";
    const base = {day, events: [], observations: [], uses: [], rules: [], reports: [], prescription_id: 10,
      prescription_version: 2, start: day, end: "2026-12-24", dose: "1錠", usage: "朝食後"};
    const data = {patient_id: 1, day, revision: "rev-1", rules: [], exceptions: [], unmatched: [],
      items: [{...base, position: 1, scene: "breakfast", timing: "morning", drug_name: "合成朝薬A錠"},
        {...base, position: 2, scene: "breakfast", timing: "morning", drug_name: "合成朝薬B錠"}]};
    h.answers[route] = data;
    h.writes["pharmacy/life-event.save"] = () => ({ok: true, data: {record: {patient_id: 1, event_id: 99, version: 1}}});
    const panel = run("pharmacyLifeTimeline")(1, () => true);
    document.body.append(panel);
    panel.open = true; await panel.ontoggle();
    const orders = findAll(panel, n => String(n.className || "").split(/\s+/).includes("life-order"));
    find(orders[0], n => n.tagName === "button" && n.textContent.startsWith("準備・持参")).onclick();
    find(orders[1], n => n.tagName === "button" && n.textContent.startsWith("準備・持参")).onclick();
    await settle();
    const inputA = orders[0].querySelector('[name="source"]');
    inputA.value = "薬Aの未保存入力";
    inputA.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    const formB = orders[1].querySelector("form");
    formB.querySelector('[name="action"]').value = "assist/";
    formB.querySelector('[name="source"]').value = "薬Bの保存";
    await formB.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(inputA.value, "薬Aの未保存入力");
    assert.match(content(panel), /表示の更新を保留しています/);
    assert.ok(find(panel, n => n.tagName === "button" && n.textContent === "生活と服薬の表示を更新する"));
    for (const node of sandbox.editingControls(panel)) sandbox.trackEditor(node, false);
    panel.remove();
  } finally {sandbox.newRequestKey = key; h.restore();}
}

module.exports = [whenPharmacy(collected("1593 keeps scene across dates without assigning a clock", daily)),
  whenPharmacy(collected("1593 corrects a detached event without changing the original edition", detached)),
  whenPharmacy(collected("1593 navigates unmatched records and restores focus", unmatchedNavigationAndFocus)),
  whenPharmacy(collected("1593 discloses deferred refresh when another order has unsaved input", preserveOnOtherEditorSave))];
