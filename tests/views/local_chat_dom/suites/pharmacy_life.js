"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, settle, find, findAll, button} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);
async function living() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const route = "hc/pharmacy/life-support", day = "2026-12-21";
    const rule = {patient_id: 1, rule_id: 5, version: 1, current: true, starts_on: day, ends_on: "", weekdays: [0, 1],
      scene: "lunch", time_band: "irregular", place: "合成施設", role: "carry", supporter: "合成 一郎", source: "家族から"};
    const closure = {day, status: "confirmed", kind: "closed", current: true, reason: "合成の休業",
      exception_id: 3, version: 1, rule_id: 5, rule_version: 1, scene: "lunch", place: "合成施設", role: "carry"};
    const data = {exceptions: [closure], changes: [closure], patient_id: 1, day, rules: [rule], items: [rule], supporters: [], facts: [], external: [], revision: 5};
    h.answers[route] = params => ({...data, day: params.day || day, items: params.day ? [] : [{...rule, supporter: "", changed: true, exceptions: [closure]}], exceptions: params.day ? [] : [closure]});
    const panel = run("pharmacyLife")(1, () => true);
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /昼食.*不定.*合成施設.*持参.*合成 一郎/);
    assert.match(content(panel), /担当未確認.*通常の分担.*通所休業（確定）/s);
    assert.match(content(panel), /この変更を取り消す/);
    const morning = {...rule, scene: "breakfast", role: "check", rule_id: 6};
    data.rules.push(morning, {...morning, role: "prepare", rule_id: 7});
    h.answers[route] = params => ({...data, day: params.day || day, items: params.day ? [] : data.rules, exceptions: []});
    const ordered = run("pharmacyLife")(1, () => true);
    ordered.open = true; await ordered.ontoggle();
    assert.deepEqual(findAll(ordered, n => n.tagName === "h4").map(n => n.textContent), ["朝食", "昼食"]);
    assert.deepEqual(findAll(ordered, n => n.tagName === "strong").slice(0, 3).map(n => n.textContent),
      ["準備　合成 一郎", "確認　合成 一郎", "持参　合成 一郎"]);
    assert.match(content(ordered), /表示日（月）/);
    find(panel, n => n.textContent === "翌日" && n.tagName === "button").onclick();
    await settle();
    assert.equal(h.reads.at(-1)[1].day, "2026-12-22");
    assert.match(content(panel), /この日の分担は登録されていません/);
    find(panel, n => n.tagName === "button" && n.textContent === "分担を追加").onclick();
    await settle();
    assert.equal(findAll(panel, n => n.name === "weekday").length, 7);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成 一郎/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function movedSchedule() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const day = "2026-12-21", rule = {patient_id: 1, rule_id: 3, version: 1, current: true, starts_on: day, ends_on: "",
      weekdays: [], scene: "lunch", time_band: "noon", place: "通所先", role: "carry", supporter: "合成 一郎",
      external_id: 8, external_version: 1, stale: true, unconfirmed: true};
    const item = {...rule, supporter: "", supporter_kind: "unknown", supporter_id: null, exceptions: []};
    h.answers["hc/pharmacy/life-support"] = {patient_id: 1, day, revision: 13, rules: [rule], supporters: [],
      facts: [], external: [], changes: [], exceptions: [], items: [item]};
    const panel = run("pharmacyLife")(1, () => true);
    panel.open = true; await panel.ontoggle();
    const title = find(panel, n => n.tagName === "strong");
    const current = title.parentNode;
    assert.match(content(title), /持参.*担当未確認/);
    assert.doesNotMatch(content(current), /合成 一郎/);
    const warning = current.querySelector(".state-note");
    assert.match(content(warning), /外部予定が変わりました。今の分担を確認/);
    assert.equal(warning.closest("details"), panel);
    assert.match(content(panel), /登録時の分担.*合成 一郎/);
    assert.match(content(current), /予定 8 ・ 第1版/);
    const none = {...item, role: "none"};
    assert.match(run("lifeTitle")(none), /支援の有無を確認/);
    assert.doesNotMatch(run("lifeTitle")(none), /支援なし/);
    assert.match(run("lifeTitle")({...none, supporter_kind: "none"}), /支援なし/);
    assert.equal(h.reads.length, 1);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function closedPeriod() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-only";
    const day = "2026-12-21", rule = {patient_id: 1, rule_id: 3, version: 1, current: false, starts_on: day, ends_on: "",
      weekdays: [0], scene: "lunch", time_band: "noon", place: "合成施設", role: "carry", supporter: "合成 一郎"};
    const changed = {...rule, rule_id: 4, version: 2, current: true, ends_on: day};
    const closure = {day, status: "confirmed", kind: "closed", current: true, stale: true, reason: "合成休業",
      exception_id: 9, version: 1, rule_id: 3, rule_version: 1, scene: "lunch", place: "合成施設", role: "carry"};
    h.answers["hc/pharmacy/life-support"] = {patient_id: 1, day, revision: 13, rules: [changed, rule], supporters: [],
      facts: [], external: [], changes: [closure], exceptions: [closure], items: [{...changed, supporter: "", changed: true, exceptions: [closure]}]};
    h.writes["pharmacy/life-exception.save"] = () => ({ok: true, data: {record: {patient_id: 1, exception_id: 10, version: 2}}});
    const panel = run("pharmacyLife")(1, () => true);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /この変更を取り消す/);
    find(panel, n => n.tagName === "button" && n.textContent === "この変更を取り消す").onclick();
    await settle();
    find(panel, n => n.name === "reason").value = "合成の取消";
    await find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
    await settle();
    const sent = h.posts[0][1];
    assert.equal(sent.supersedes, 9);
    assert.equal(sent.values.rule_id, 3);
    assert.equal(sent.values.rule_version, 1);
    assert.equal(sent.values.status, "cancelled");
  } finally {sandbox.newRequestKey = key; h.restore();}
}

async function focusAndDeferredRefresh() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-focus";
    const day = "2026-12-21";
    const rule = {patient_id: 1, rule_id: 5, version: 1, current: true, starts_on: day, ends_on: "",
      weekdays: [0, 1], scene: "lunch", time_band: "clock", at_time: "12:00", place: "合成施設",
      role: "carry", supporter: "合成 一郎", supporter_kind: "staff", source: "家族から"};
    const data = {patient_id: 1, day, revision: 5, rules: [rule], items: [rule], supporters: [], facts: [],
      external: [], changes: [], exceptions: []};
    h.answers["hc/pharmacy/life-support"] = params => ({...data, day: params.day || day, items: params.day && params.day !== day ? [] : [rule]});
    h.writes["pharmacy/life-rule.save"] = () => ({ok: true, data: {record: {patient_id: 1, rule_id: 6, version: 1}}});
    const panel = run("pharmacyLife")(1, () => true);
    document.body.append(panel);
    panel.open = true; await panel.ontoggle();
    const nextBtn = find(panel, n => n.tagName === "button" && n.textContent === "翌日");
    nextBtn.focus(); nextBtn.onclick();
    await settle();
    assert.equal(sandbox.document.activeElement?.textContent, "翌日");
    const prevBtn = find(panel, n => n.tagName === "button" && n.textContent === "前日");
    prevBtn.focus(); prevBtn.onclick();
    await settle();
    assert.equal(sandbox.document.activeElement?.textContent, "前日");

    // Preserve unsaved input in one editor while saving another.
    find(panel, n => n.tagName === "button" && n.textContent === "分担を追加").onclick();
    find(panel, n => n.tagName === "button" && n.textContent === "この日だけ変更").onclick();
    await settle();
    const addInput = find(panel, n => n.name === "place");
    addInput.value = "未保存の場所";
    addInput.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    const excForm = findAll(panel, n => n.tagName === "form")[0];
    excForm.querySelector('[name="kind"]').value = "closed";
    excForm.querySelector('[name="reason"]').value = "合成休業";
    h.writes["pharmacy/life-exception.save"] = () => ({ok: true, data: {record: {patient_id: 1, exception_id: 12, version: 1}}});
    await excForm.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(addInput.value, "未保存の場所");
    assert.match(content(panel), /表示の更新を保留しています/);
    for (const node of sandbox.editingControls(panel)) sandbox.trackEditor(node, false);
    panel.remove();
  } finally {sandbox.newRequestKey = key; h.restore();}
}

async function dailyRefresh() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-daily";
    const route = "hc/pharmacy/life-support", day = "2026-12-21";
    const rule = {patient_id: 1, rule_id: 3, version: 1, current: true, starts_on: day, ends_on: "", weekdays: [0],
      scene: "lunch", time_band: "noon", place: "合成施設", role: "carry", supporter: "合成 一郎"};
    const future = {...rule, rule_id: 7, starts_on: "2026-12-28", place: "合成の次の期間"};
    const change = {day, rule_id: 3, rule_version: 1, exception_id: 8, version: 1, kind: "closed", current: true,
      scene: "lunch", role: "carry", place: rule.place, status: "confirmed", reason: "合成の休業"};
    const state = {patient_id: 1, day, revision: 15, facts: [], rules: [rule], exceptions: [change],
      items: [{...rule, changed: true, supporter: "", exceptions: [change]}]};
    h.answers[route] = params => params.view === "day" ? {...state, day_only: true} :
      {...state, supporters: [], external: [], changes: state.exceptions, rules: [future, ...state.rules]};
    const panel = sandbox.pharmacyLife(1, () => true);
    const toggle = (node, open) => {node.open = open; return node.ontoggle();};
    const history = () => find(panel, n => n.tagName === "details" && n.firstChild.textContent === "すべての期間と訂正履歴");
    await toggle(panel, true);
    assert.equal(h.reads.length, 1);
    assert.equal(h.reads[0][1].view, "day");
    assert.match(content(panel), /通所休業/);
    assert.doesNotMatch(content(panel), /合成の次の期間/);
    await toggle(history(), true);
    assert.deepEqual(h.reads[1], [route, {day, patient: 1}]);
    assert.match(content(history()), /合成の次の期間/);
    await toggle(history(), false);
    assert.doesNotMatch(content(panel), /合成の次の期間/);
    h.writes["pharmacy/life-exception.save"] = () => {
      Object.assign(state, {revision: 16, exceptions: [], items: [rule]});
      return {ok: true, data: {record: {patient_id: 1, exception_id: 9, version: 2}}};
    };
    button(panel, "この変更を取り消す").onclick();
    await settle();
    find(panel, n => n.name === "reason").value = "合成の取消";
    await panel.querySelector("form").onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts[0][1].revision, 15);
    assert.match(content(panel), /保存しました/);
    assert.doesNotMatch(content(panel), /通所休業/);
    await toggle(panel, false);
    Object.assign(state, {revision: 17, rules: [], items: []});
    await toggle(panel, true);
    assert.match(content(panel), /この日の分担は登録されていません/);
    assert.doesNotMatch(content(panel), /合成 一郎|合成の次の期間|保存しました/);
    assert.deepEqual(h.reads.map(([, params]) => params.view), ["day", undefined, "day", "day"]);
    button(panel, "分担を追加").onclick();
    await settle();
    assert.equal(h.reads.at(-1)[1].view, undefined, "period comparison includes other days");
    assert.equal(findAll(panel, n => n.name === "weekday").length, 7);
    await toggle(panel, false);
    await toggle(panel, true);
    h.answers[route] = () => {throw Object.assign(new Error(), {status: 403});};
    await toggle(history(), true);
    assert.match(content(panel), /閲覧権限/);
    assert.doesNotMatch(content(panel), /すべての期間|分担を追加|合成施設/);
    assert.equal(h.posts.length, 1);
  } finally {sandbox.newRequestKey = key; h.restore();}
}

async function changedDuringHistory() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const route = "hc/pharmacy/life-support", day = "2026-12-21";
    const data = {patient_id: 1, day, revision: 2, facts: [], rules: [], items: [], exceptions: []};
    for (const mismatch of [{revision: 3}, {patient_id: 2}, {day: "2026-12-22"}, {facts: [{quote: "合成の別の記録"}]}]) {
      h.answers[route] = params => params.view === "day" ? {...data, day_only: true} :
        {...data, ...mismatch, supporters: [], external: [], changes: []};
      const panel = sandbox.pharmacyLife(1, () => true);
      panel.open = true;
      await panel.ontoggle();
      button(panel, "分担を追加").onclick();
      await settle();
      assert.match(content(panel), /最新の記録を読み込んでください/);
      assert.doesNotMatch(content(panel), /合成の別の記録|開始日（必須）/);
      assert.equal(panel.querySelector("form"), null);
    }
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function overlapReview() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-life-overlap";
    h.review(() => false);
    const day = "2026-12-21";
    const rule = {patient_id: 1, rule_id: 1, version: 1, current: true, starts_on: day, ends_on: day,
      weekdays: [0], scene: "lunch", time_band: "noon", place: "合成施設", role: "carry",
      supporter_kind: "unknown", source: "家族から"};
    const next = {...rule, rule_id: 2, starts_on: "2026-12-28", ends_on: "", place: "合成通所先"};
    const rules = [rule, next, {...next, rule_id: 3, current: false}, {...next, rule_id: 4, weekdays: [1]},
      {...next, rule_id: 5, scene: "dinner"}, {...next, rule_id: 6, starts_on: "2026-12-29"}];
    h.answers["hc/pharmacy/life-support"] = {patient_id: 1, day, revision: 6, rules, items: [rule],
      supporters: [], facts: [], external: [], changes: [], exceptions: []};
    const panel = run("pharmacyLife")(1, () => true);
    panel.open = true; await panel.ontoggle();
    find(panel, n => n.tagName === "button" && n.textContent === "分担を訂正").onclick();
    await settle();
    find(panel, n => n.name === "ends_on").value = "2026-12-28";
    await find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
    await settle();
    const fields = h.reviews.at(-1).fields;
    const overlaps = fields.filter(([label]) => label === "期間が重なる分担");
    assert.equal(overlaps.length, 1);
    assert.match(overlaps[0][1], /合成通所先.*2026-12-28.*月/);
    assert.deepEqual(h.posts, []);
  } finally {sandbox.newRequestKey = key; h.restore();}
}

module.exports = [whenPharmacy(collected("1590 compares overlapping assignments before correction", overlapReview)),
  whenPharmacy(collected("1590 rechecks the day on reopen and save, loads all periods only on demand", dailyRefresh)),
  whenPharmacy(collected("1590 prevents mixing daily data with another history or source revision", changedDuringHistory)),
  whenPharmacy(collected("1590 keeps daily assignments independent of the patient profile", living)),
  whenPharmacy(collected("1590 separates the registered helper from an outdated assignment", movedSchedule)),
  whenPharmacy(collected("1590 cancels the original exception after the assignment period closes", closedPeriod)),
  whenPharmacy(collected("1590 restores day-control focus and discloses deferred refresh", focusAndDeferredRefresh))];
