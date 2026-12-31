"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle, StubEvent} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxFillLine, rxOfficial, rxChecked, rxOutlookReply,
  RX_TEST_AM, RX_TEST_MEALS} = require("../rx_support");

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

async function deniedImpact() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    let invalid = 0, reject;
    panel.onReferenceInvalid = () => invalid++;
    h.answers[route] = {...data, earlier: false, items: [old]};
    h.answers["hc/pharmacy/change-impact"] = () => new Promise((_ok, fail) => {reject = fail;});
    const impact = () => panel.querySelectorAll("details").find(node => content(node).includes("処方の変更で見直す箇所"));
    const denied = () => reject(Object.assign(new Error(), {code: "project_not_allowed"}));
    await open(panel);
    panel.querySelector(".rx-change-original").open = true;
    const stale = open(impact());
    await open(panel);
    denied();
    await stale;
    assert.equal(invalid, 0);
    assert.match(content(panel), /合成の理由で開始/);
    const current = open(impact());
    denied();
    await current;
    assert.equal(invalid, 1);
    assert.equal(panel.open, false);
    assert.doesNotMatch(content(panel), /合成医師|合成の理由|合成薬|変更理由を追加/);
    assert.equal(panel.querySelector(".rx-change-original"), null);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function applicationSite() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeReasons(1, 2, 3, 1);
  document.body.append(panel);
  try {
    const injection = {usage: "合成用法", route: "intravenous", administration: "合成指示", timings: [], per_day: 2};
    assert.match(sandbox.rxReasonUsage(injection), /経路 .*投与方法 合成指示.*1日2回/);
    assert.equal(sandbox.rxReasonUsage({...injection, unreadable_direction: true}), "用法を読み取れません");
    const cream = text => ({drug_name: "合成軟膏", usage: "1日1回 塗布", line_kind: "topical", dosage: {amount: "10", unit: "g"},
      direction: {form: "3", supplements: [{kind: "6", text}]}});
    const before = {...past, line: cream("左上腕")}, after = {...selected, line: cream("右上腕")};
    h.answers[route] = {...data, selected: after, items: [{...old, change_kind: "direction", pair: {before, after}}],
      choices: [{...before, ...before.line}]};
    await open(panel);
    assert.match(content(panel.querySelector(".rx-change-directions")), /変更前.*部位 左上腕.*変更後.*部位 右上腕/s);
    button(panel, "変更理由を追加").click();
    await settle();
    const form = panel.querySelector("form");
    for (const [key, value] of Object.entries({change_kind: "direction", previous: "2:1:1",
      reason_kind: "unknown", confirmation: "pending"})) form.querySelector('[name="' + key + '"]').value = value;
    form.querySelector('[name="previous"]').onchange();
    assert.match(content(form), /部位 左上腕/);
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    const review = Object.fromEntries(h.reviews[0].fields);
    assert.match(review["変更前"], /部位 左上腕/);
    assert.match(review["変更後"], /部位 右上腕/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}


const prescriptions = "hc/pharmacy/prescriptions";
const medPlan = {position: 1, role: "temporary", relation: "total", previous: {prescription_id: 31, version: 2, position: 1},
  timings: ["morning"], starts_on: "2027-01-06", ends_on: "2027-01-08", evidence: "prescription", confirmation: "confirmed"};
function medicationCase(items = [medPlan], pharmacist = true, lines, extra = {}) {
  const h = rxWorkspaceHarness({pharmacist});
  const first = rxElectronicLine("合成薬Ａ", {unit: "カプセル", timings: ["morning"]});
  const second = rxElectronicLine("合成薬Ｂ", {drug_code: "690000002", timings: ["morning"]});
  lines ??= [first, second];
  const rx = rxPreviousRecord({prescription_id: 42, issued_on: "2027-01-06", lines,
    rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [], ...(items.length && {medication_changes: items}), ...extra});
  const prior = {...rx, prescription_id: 31, version: 2, issued_on: "2027-01-01", rp_numbers: [1],
    lines: [{...first, dosage: {...first.dosage, amount: "2"}}]};
  delete prior.medication_changes;
  const ref = (r, i) => ({prescription_id: r.prescription_id, version: r.version, issued_on: r.issued_on, position: i, line: r.lines[i - 1]});
  const detail = on => ({patient_id: 1, prescription_id: 42, version: rx.version, current_version: rx.version, historical: false, voided: false,
    on, lines: lines.map((_, i) => ref(rx, i + 1)), withdrawals: [], events: items.map((item, i) => ({
      prescription_id: 42, version: rx.version, number: i + 1, item, before: item.previous ?
        ref(item.previous.prescription_id ? prior : rx, item.previous.position) : null, after: item.position ? ref(rx, item.position) : null,
      issues: [], timings: {morning: {state: "active", applies: "after"}, evening: {state: "awaiting_resume", applies: "review"}}}))});
  h.answers[prescriptions] = p => p.part ? detail(p.on) : {items: [rx, prior], previous: [prior], more: false};
  h.writes["pharmacy/prescription.preview"] = request => request.review_carryover ?
    {ok: true, data: {carryover_review: null}} : rxChecked(request, {
    paper_origin: request.values.paper_origin,
    medication_changes: request.values.medication_changes, medication_withdrawals: request.values.medication_withdrawals});
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  const grid = form.grid, med = grid.medication;
  const field = key => med.panel.querySelector('[name="med_' + key + '"]');
  const set = values => {
    for (const [key, value] of Object.entries(values)) {
      const input = field(key);
      input.value = value;
      input.onchange?.();
    }
  };
  return {h, form, grid, med, rx, prior, detail, field, set, submit: () => form.onsubmit({preventDefault() {}}),
    done: () => {form.remove(); h.restore();}};
}

async function medicationCorrectionNotice() {
  const {h, grid, med, form, submit, done} = medicationCase([medPlan], false);
  try {
    await settle();
    const status = form.querySelector(".rx-read-status"), next = form.querySelector(".rx-read-next");
    const summary = form.querySelector(".form-problems"), target = () => med.targets()[0];
    const notice = "薬剤師の訂正が必要";
    const find = query => h.run("rxBatchMatches")(grid, h.run("rxProblems")(form), query, true);
    const [a, b] = grid.rows();
    const result = find("合成薬A");
    assert.equal(result.shown.size, 1);
    assert.ok(result.shown.has(a) && result.matches[0].issue.input === target());
    assert.match(result.matches[0].label, /合成薬Ａ.*薬剤師に訂正を依頼/);
    assert.equal(find("合成薬Ｂ").matches.length, 0);
    assert.equal(status.getAttribute("aria-label"), notice);
    assert.equal(status.dataset.missingCount, "0");
    assert.ok(summary.hidden && !med.canSubmit());
    for (const size of ["short", "long"]) {
      assert.equal(next.querySelector(".rx-read-" + size).textContent, "対象の薬へ");
      assert.equal(status.querySelector(".rx-read-" + size).textContent, notice);
    }
    assert.equal(next.getAttribute("aria-keyshortcuts"), "F8 Shift+F8");
    assert.match(next.getAttribute("aria-label"), /対象の薬へ.*1行目.*確定権限のある薬剤師/);
    next.click();
    assert.ok(document.activeElement === target());
    assert.match(document.getElementById(target().getAttribute("aria-describedby")).textContent, /薬剤師に訂正を依頼/);
    assert.match(content(form.querySelector(".rx-read-bar").querySelector(".sr-only")), /^薬剤師の訂正が必要.*1行目/);
    button(form, "注意事項に戻る").click();
    assert.ok(document.activeElement === next);
    await submit();
    assert.equal(summary.getAttribute("aria-label"), "保存前の確認事項（1か所）");
    const link = summary.querySelector("button");
    link.click();
    assert.ok(document.activeElement === target());
    h.press(form, "Escape");
    assert.ok(document.activeElement === link);

    const amount = grid.rows()[1].inputs.amount;
    h.type(form, "", amount);
    assert.equal(status.getAttribute("aria-label"), notice + "・要入力1件");
    assert.equal(status.dataset.missingCount, "1");
    const hits = find("");
    assert.equal(hits.unbound, 0);
    assert.equal(hits.matches.length, 2);
    assert.equal(hits.shown.size, 2);
    assert.ok(hits.shown.has(a) && hits.shown.has(b));
    assert.ok(find("合成薬Ｂ").matches[0].issue.input === amount);
    assert.match(hits.matches[0].label, /薬剤師に訂正を依頼/);
    h.press(form, "F8");
    assert.ok(document.activeElement === amount);
    h.press(form, "F8", {shiftKey: true});
    assert.ok(document.activeElement === target());
    h.type(form, "1", amount);
    assert.equal(status.getAttribute("aria-label"), notice);
    h.type(form, "3", grid.rows()[0].inputs.amount);
    assert.equal(status.getAttribute("aria-label"), notice);
    assert.equal(find("合成薬Ａ").matches.length, 0);
    assert.equal(find("").shown.size, 0);
    assert.ok(find("").matches[0].issue.input === target());
    await submit();
    assert.match(content(summary), /対象行が変わりました。.*薬剤師に訂正を依頼/);
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {done();}
}

async function medicationCorrectionPreview() {
  const request = "確定権限のある薬剤師に訂正を依頼してください。";
  const ordinary = "必要な欄を入力すると、前回との違いが表示されます。";
  for (const pharmacist of [false, true]) {
    const {h, grid, form, done} = medicationCase([medPlan], pharmacist);
    try {
      await settle();
      const hint = () => form.querySelector(".rx-outlook").querySelector("p").textContent;
      const amount = grid.rows()[1].inputs.amount;
      const change = async value => {h.type(form, value, amount); h.flush(); await settle();};
      await change("");
      assert.ok(hint().includes(pharmacist ? ordinary : request));
      assert.match(hint(), /剤1 薬剤2　1日量/);
      assert.match(hint(), /F8/);
      const move = () => {
        const label = hint();
        h.press(form, "F8");
        if (document.activeElement === amount) assert.match(label, /次の確認先は剤1 薬剤2　1日量/);
        else {
          assert.ok(!pharmacist && document.activeElement === grid.medication.targets()[0]);
          assert.match(label, /次の確認先は1行目　対象の薬/);
        }
        return document.activeElement;
      };
      const first = move();
      if (!pharmacist) assert.notEqual(first, move());
      const compared = () => h.posts.some(([path]) => path.endsWith("prescription.preview"));
      assert.ok(!compared());
      await change("1");
      assert.equal(compared(), pharmacist);
      if (!pharmacist) {
        assert.ok(hint().includes(request));
        assert.match(hint(), /次の確認先は1行目　対象の薬/);
        assert.doesNotMatch(hint(), /1日量/);
      }
      assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
    } finally {done();}
  }
}

async function medicationCorrectionSearch() {
  const hold = {relation: "hold", previous: medPlan.previous, starts_on: medPlan.starts_on,
    evidence: "prescription", confirmation: "confirmed"};
  const local = {...hold, previous: {position: 2}};
  const {h, grid, med, form, done} = medicationCase([medPlan, local, hold], false);
  try {
    await settle();
    const [a, b] = grid.rows();
    const find = query => h.run("rxBatchMatches")(grid, h.run("rxProblems")(form), query, true);
    const all = find("");
    assert.equal(all.shown.size, 2);
    assert.equal(all.matches.length, 3);
    assert.ok(all.matches[0].row === a && all.matches[1].row === b);
    assert.ok(!all.matches[2].row && all.matches[2].issue.input === med.targets()[2]);
    assert.equal(find("合成薬Ａ").matches.length, 1, "the prior prescription has the same ordinal and name");
    assert.ok(find("690000002").matches[0].row === b);
    a.before(b);
    grid.edited();
    const moved = find("合成薬Ａ").matches[0];
    assert.ok(moved.row === a && moved.issue.input === med.targets()[0]);
    assert.match(moved.label, /合成薬Ａ.*2行目/);
    grid.removeRow(b);
    assert.equal(find("合成薬Ｂ").matches.length, 0);
    assert.equal(find("合成薬Ａ").matches.length, 1);
    assert.equal(find("").shown.size, 1);
    assert.ok(!med.canSubmit());
  } finally {done();}
}

async function medicationCorrectionFinder() {
  const item = {...medPlan, relation: "replace", previous: {position: 2}};
  const {h, grid, med, form, done} = medicationCase([item], false);
  const create = document.createElement, active = document.activeElement;
  let dialog;
  try {
    document.createElement = tag => {
      const node = create(tag);
      if (tag === "dialog") {
        node.showModal = () => {dialog = node; node.open = true;};
        node.close = () => {node.open = false; node.onclose?.();};
      }
      return node;
    };
    await settle();
    form.querySelector(".rx-page-find").click();
    const status = dialog.querySelector(".rx-find-status");
    const statusText = () => dialog.querySelector(".rx-find-status").children.map(node => node.textContent).join("");
    assert.equal(status.getAttribute("role"), "status");
    assert.equal(statusText(), "2薬 / 全2薬　非表示0薬");
    const filter = dialog.querySelector(".rx-batch-check").querySelector("input");
    filter.checked = true;
    filter.listeners.change();
    assert.equal(statusText(), "2薬 / 全2薬　非表示0薬　薬剤師の訂正が必要　表示1件");
    assert.match(statusText(), /2薬 \/ 全2薬.*表示1件/);
    const caption = () => dialog.querySelector(".rx-batch-caption");
    assert.ok(caption().querySelectorAll(".rx-find-count").some(node => node.textContent === "要入力0件"));
    h.type(dialog, "合成薬Ｂ", dialog.querySelector("input"));
    assert.match(content(dialog), /1薬 \/ 全2薬.*表示1件.*合成薬Ｂ/s);
    button(dialog, "移動").click();
    assert.ok(document.activeElement === med.targets()[0]);
    button(form, "検索結果に戻る").click();
    assert.equal(dialog.querySelector("input").value, "合成薬Ｂ");
    assert.ok(document.activeElement === dialog.querySelector(".rx-batch-choices"));
    h.type(form, "3", grid.rows()[0].inputs.amount);
    assert.ok(button(dialog, "移動").disabled);
    assert.equal(content(caption()), "");
    assert.match(statusText(), /0薬 \/ 全2薬.*表示0件/);
    h.type(form, "", grid.rows()[1].inputs.amount);
    assert.ok(button(dialog, "移動").disabled, "a different matching field must not replace the original selection");
    assert.deepEqual(dialog.querySelector(".rx-find-status").querySelectorAll(".rx-find-count").map(node => node.textContent),
      ["1薬 / 全2薬", "非表示1薬", "薬剤師の訂正が必要・", "要入力1件", "（明細1件・", "受付とメモ0件）", "表示1件"]);
    assert.equal(statusText(),
      "1薬 / 全2薬　非表示1薬　薬剤師の訂正が必要・要入力1件（明細1件・受付とメモ0件）　表示1件　" +
      "修正した項目は現在の検索結果にありません。");
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    if (dialog?.open) dialog.close();
    document.createElement = create;
    document.activeElement = active;
    done();
  }
}

async function medicationCorrectionAuthority() {
  const other = {...medPlan, position: 2, confirmation: "pending", evidence: "change_reason", reason_id: 11, reason_version: 2};
  const {h, grid, med, form, done} = medicationCase([medPlan, other]);
  try {
    await settle();
    const status = form.querySelector(".rx-read-status"), next = form.querySelector(".rx-read-next");
    assert.equal(status.getAttribute("aria-label"), "要入力0件");
    assert.ok(next.hidden && med.canSubmit());
    h.model.meta.write_level = "nonclinical";
    grid.refreshProblems();
    assert.ok(!med.canSubmit());
    assert.equal(status.getAttribute("aria-label"), "薬剤師の訂正が必要（2件）");
    assert.match(next.getAttribute("aria-label"), /1行目 対象の薬へ/);
    assert.match(form.querySelector(".rx-read-prev").getAttribute("aria-label"), /2行目 対象の薬へ/);
    h.model.meta.write_level = "clinical_confirm";
    grid.refreshProblems();
    assert.equal(status.getAttribute("aria-label"), "要入力0件");
    assert.ok(next.hidden && med.canSubmit());
  } finally {done();}
}

async function medicationEditorBlocksJump() {
  const packing = {kind: "packing", status: "confirmed", origin: {kind: "manual"},
    targets: [{scope: "line", number: 1}], timings: ["morning"], value: {method: "separate", reason: "timing"}};
  const {h, grid, med, form, done} = medicationCase([medPlan], true, undefined, {instructions: [packing]});
  try {
    await settle();
    med.targets()[0].click();
    await settle();
    const editing = med.editing;
    assert.ok(editing);
    form.querySelector('[data-rx-view="dose"]').click();
    button(form.querySelector(".rx-view-body"), "追加指示1").click();
    assert.ok(!grid.instructionInput, "another instruction stays closed while a medication change is being edited");
    assert.equal(med.editing, editing);
    assert.match(content(form), /「やめる」を選んでから、別の指示を開いてください/);
  } finally {done();}
}

async function medicationCorrection() {
  const {h, grid, med, set, field, form, submit, done} = medicationCase();
  try {
    await settle();
    assert.equal(med.panel.dataset.noDraft, "true");
    assert.equal(h.reads.filter(([, params]) => params.part === "medication-changes").length, 0);
    med.targets()[0].click();
    await settle();
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /旧指示.*2カプセル.*今回.*1カプセル/s);
    set({relation: "replace", ends_on: ""});
    button(form, "訂正して反映").click();
    assert.equal(document.activeElement, field("ends_on"));
    assert.ok(form.draftRestoreBlock());
    set({relation: "add", ends_on: medPlan.ends_on});
    button(form, "訂正して反映").click();
    assert.equal(form.draftRestoreBlock(), "");
    assert.equal(med.collect().medication_changes[0].relation, "add");
    assert.equal(med.collect().medication_withdrawals[0].reason, "correction");
    assert.equal(grid.rows()[0].inputs.amount.value, "1");
    h.review(options => {
      const jumps = options.controls.find(node => node.className === "rx-review-jumps");
      button(jumps, "薬の変更1を直す").click();
      return null;
    });
    await submit();
    await settle();
    assert.equal(h.reviews.length, 1);
    const text = h.reviews[0].controls.map(content).join(" ");
    assert.match(text, /併用追加.*2カプセル.*1カプセル.*変更1を訂正.*変更後の総量/s);
    assert.match(text, /服用期間の確定が解除/);
    assert.equal(document.activeElement, field("previous"));
    assert.equal(field("relation").value, "add");
    h.answers["hc/pharmacy/change-impact"] = {patient_id: 1, prescription_id: 42, version: 3,
      origin: {kind: "update", at: 1797000000}, items: []};
    const impact = med.panel.querySelector(".actor-restricted");
    set({ends_on: "2027-01-09"});
    await open(impact);
    button(impact, "薬の変更に戻る").click();
    assert.equal(document.activeElement, field("previous"));
    assert.equal(field("ends_on").value, "2027-01-09");
    button(med.panel, "やめる").click();
    h.review(options => options.collect());
    await submit();
    assert.equal(h.updated().length, 1);
    const submitted = h.updated()[0][1];
    assert.equal(submitted.expected_version, 3);
    assert.equal(submitted.expected_digest, "b".repeat(64));
    assert.deepEqual(submitted.values.medication_changes, [{...medPlan, relation: "add"}]);
    assert.deepEqual(submitted.values.medication_withdrawals, [{number: 1, reason: "correction"}]);
    assert.equal(med.collect().medication_changes[0].relation, "add");
    assert.equal(med.collect().medication_withdrawals, undefined);
    assert.equal(h.reviews.length, 2, "one review per submission");
  } finally {done();}
}

async function medicationPeriodNotice() {
  const plan = {...medPlan, relation: "replace"};
  const hold = {relation: "hold", previous: {position: 2}, starts_on: medPlan.starts_on,
    timings: [], evidence: "prescription", confirmation: "confirmed"};
  for (const [edit, kept, warn] of [
    ["retarget", false, true],
    ["reorder", true, false], ["reorder", false, true], ["reorder", undefined, true],
    ["period", false, true], ["target", false, true], ["memo", true, false], ["department", false, false],
  ]) {
    const {h, grid, med, set, form, submit, done} = medicationCase([edit === "retarget" ? hold : plan]);
    try {
      await settle();
      const preview = h.writes["pharmacy/prescription.preview"];
      h.writes["pharmacy/prescription.preview"] = body => {
        const reply = preview(body);
        if (!body.review_carryover && kept !== undefined) {
          Object.assign(reply.data, {period_confirmation_kept: kept, carryover_invalidated: false});
        }
        return reply;
      };
      if (edit === "reorder" || edit === "retarget") {
        const [a, b] = grid.rows();
        a.before(b);
        grid.edited();
        if (edit === "reorder") assert.equal(med.collect().medication_changes[0].position, 2);
        else assert.equal(med.collect().medication_changes[0].previous.position, 1);
      }
      if (edit === "period" || edit === "target" || edit === "retarget") {
        med.targets()[0].click();
        await settle();
        set(edit === "period" ? {ends_on: "2027-01-09"} : {previous: JSON.stringify({position: 2})});
        button(form, "訂正して反映").click();
        assert.equal(med.collect().medication_withdrawals?.[0].reason, "correction", edit);
        if (edit === "retarget") assert.deepEqual(structuredClone(med.collect().medication_changes[0]), hold);
      } else if (edit === "memo" || edit === "department") {
        h.type(form, "合成の訂正", form.querySelector(edit === "memo" ? '[name="note"]' : '[name="department"]'));
      }
      h.review(() => false);
      await submit();
      assert.equal(h.reviews.length, 1, edit);
      const {fields, controls} = h.reviews[0];
      const period = fields.find(([key]) => key === "訂正後の服用期間")?.[1];
      assert.equal(period, kept === undefined ? undefined : kept ? "確定済みのままです。" : "処方全体が確定待ちに戻ります。", edit);
      const text = controls.map(content).join(" ");
      assert.match(text, /薬の変更1/);
      assert.equal(text.includes("服用期間の確定が解除"), warn, edit + " kept=" + kept);
      assert.equal(h.updated().length, 0);
    } finally {done();}
  }
}

async function medicationCorrectionUndo() {
  const hold = {relation: "hold", previous: medPlan.previous, starts_on: medPlan.starts_on,
    timings: [], evidence: "prescription", confirmation: "confirmed"};
  for (const item of [medPlan, hold]) for (const undo of ["reapply", "editor", "list"]) {
    const {h, med, set, form, submit, done} = medicationCase([item]);
    try {
      await settle();
      const edit = async () => {med.targets()[0].click(); await settle();};
      await edit();
      set({relation: item === medPlan ? "add" : "stop"});
      button(form, "訂正して反映").click();
      assert.equal(med.collect().medication_withdrawals[0].reason, "correction");
      if (undo === "list") button(form, "変更1の訂正を取り消す").click();
      else {
        await edit();
        if (undo === "reapply") {
          set({relation: item.relation});
          button(form, "変更を反映").click();
        } else {
          assert.doesNotMatch(content(med.panel.querySelector(".rx-med-actions")), /この変更を外す|撤回/);
          button(form, "この訂正を取り消す").click();
        }
      }
      assert.ok(!med.editing);
      assert.equal(document.activeElement, med.targets()[0]);
      assert.deepEqual(JSON.parse(JSON.stringify(med.collect())), {medication_changes: [item]}, undo);
      assert.doesNotMatch(content(med.panel), /取り消す/);
      await edit();
      assert.match(content(med.panel.querySelector(".rx-med-actions")), /この変更を撤回.*対象違いで撤回/s);
      button(med.panel, "やめる").click();
      await submit();
      const review = h.reviews[0].controls.map(content).join(" ");
      assert.match(review, /薬の変更1/);
      assert.doesNotMatch(review, /変更1を訂正|変更1を撤回|服用期間の確定が解除/);
      const values = h.updated()[0][1].values;
      assert.deepEqual(values.medication_changes, [item]);
      assert.equal(values.medication_withdrawals, undefined);
    } finally {done();}
  }
}

async function medicationCorrectionTargets() {
  const local = {...medPlan, previous: {position: 2}, relation: "replace"};
  const {h, grid, med, set, form, submit, done} = medicationCase([local, medPlan]);
  try {
    await settle();
    med.targets()[1].click();
    button(form, "対象違いで撤回").click();
    med.targets()[0].click();
    set({relation: "switch", ends_on: ""});
    button(form, "訂正して反映").click();
    const [a, b] = grid.rows();
    a.before(b);
    grid.edited();
    med.targets()[0].click();
    set({relation: "replace", ends_on: "2027-01-09"});
    button(form, "変更を反映").click();
    assert.equal(med.collect().medication_withdrawals.length, 2, "the end still differs");
    med.targets()[0].click();
    set({ends_on: local.ends_on});
    button(form, "変更を反映").click();
    assert.deepEqual(JSON.parse(JSON.stringify(med.collect())), {
      medication_changes: [{...local, position: 2, previous: {position: 1}}],
      medication_withdrawals: [{number: 2, reason: "wrong_target"}]});
    button(form, "変更2の対象違いを取り消す").click();
    med.targets()[0].click();
    set({starts_on: "2027-01-07"});
    button(form, "訂正して反映").click();
    grid.removeRow(b);
    med.targets()[0].click();
    button(form, "この訂正を取り消す").click();
    assert.equal(med.collect().medication_changes[0], null, "undo must not adopt a new occupant");
    assert.equal(med.collect().medication_withdrawals, undefined);
    await submit();
    assert.equal(h.reviews.length, 0);
    med.targets()[0].click();
    button(form, "この変更を撤回").click();
    await submit();
    const values = h.updated()[0][1].values;
    assert.deepEqual(values.medication_changes, [medPlan]);
    assert.deepEqual(values.medication_withdrawals, [{number: 1, reason: "withdrawn"}]);
  } finally {done();}
}

async function medicationDoseBinding() {
  for (const amount of ["1.0", "０１．００"]) {
    const {h, grid, med, form, rx, field, submit, done} = medicationCase();
    try {
      await settle();
      const input = grid.rows()[0].inputs.amount;
      h.type(form, amount, input);
      assert.deepEqual(JSON.parse(JSON.stringify(med.collect())), {medication_changes: [medPlan]});
      med.targets()[0].click();
      await settle();
      assert.equal(field("relation").value, "total");
      assert.ok(field("evidence").options.some(o => o.value === "change_reason"));
      assert.ok(content(med.panel.querySelector(".rx-med-pair")).includes(amount + "カプセル"));
      button(form, "訂正して反映").click();
      assert.equal(med.collect().medication_withdrawals, undefined);
      h.writes["pharmacy/prescription.preview"] = request => rxChecked(request, {
        lines: rx.lines, medication_changes: request.values.medication_changes});
      await submit();
      assert.equal(h.reviews.length, 1);
      assert.match(h.reviews[0].controls.map(content).join(" "), /変更後の総量.*2カプセル.*1カプセル/s);
      const values = h.updated()[0][1].values;
      assert.equal(values.lines[0].dosage.amount, amount);
      assert.deepEqual(values.medication_changes, [medPlan]);
      assert.equal(values.medication_withdrawals, undefined);
    } finally {done();}
  }
  const {h, grid, med, form, submit, done} = medicationCase();
  try {
    await settle();
    for (const amount of ["1.01", "1e0", "①", "1.", "１／１", "1.000001"]) {
      h.type(form, amount, grid.rows()[0].inputs.amount);
      assert.equal(med.collect().medication_changes[0], null, amount);
      await submit();
      assert.match(content(form), /対象行が変わりました/);
    }
    assert.equal(h.reviews.length, 0);
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

async function medicationDoseDetails() {
  const line = rxElectronicLine("合成薬Ａ", {entry: RX_TEST_MEALS, amount: "2", single: "2/3", unit: "mg"});
  Object.assign(line.dosage, {standard_unit: "g", conversion: "0.001"});
  const {h, grid, med, form, done} = medicationCase([medPlan], true, [line]);
  try {
    await settle();
    const [row] = grid.rows();
    h.type(form, "ｍｇ", row.inputs.unit);
    h.type(form, "０２／０３", row.more.single);
    h.type(form, "ｇ", row.more.standard_unit);
    h.type(form, "0.001004", row.more.conversion);
    assert.equal(med.collect().medication_changes[0]?.position, 1);
    assert.equal(row.more.single.value, "０２／０３");
    assert.equal(row.more.conversion.value, "0.001004");
    h.type(form, "0.001005", row.more.conversion);
    assert.equal(med.collect().medication_changes[0], null, "a different rounded conversion changes the dose");
    h.type(form, "0.001", row.more.conversion);
    h.type(form, "1/3", row.more.single);
    assert.equal(med.collect().medication_changes[0], null);
  } finally {done();}
}

async function medicationBinding() {
  const item = {...medPlan, relation: "replace", previous: {position: 2}};
  const {h, grid, form, med, submit, done} = medicationCase([item]);
  try {
    await settle();
    const [a, b] = grid.rows();
    h.type(form, "０１．００", b.inputs.amount);
    a.before(b);
    grid.edited();
    assert.equal(med.collect().medication_changes[0].position, 2);
    assert.equal(med.collect().medication_changes[0].previous.position, 1);
    const spare = grid.insertRow(grid.rpOf(b), null, b);
    assert.equal(med.collect().medication_changes[0].position, 2, "unnamed drugs are never wire positions");
    grid.removeRow(spare);
    h.type(form, "3", a.inputs.amount);
    await submit();
    assert.equal(h.reviews.length, 0);
    assert.equal(h.updated().length, 0);
    assert.match(content(form), /対象行が変わりました/);
    h.type(form, "1", a.inputs.amount);
    assert.equal(med.collect().medication_changes[0].position, 2);
    grid.removeRow(b);
    await submit();
    assert.equal(h.reviews.length, 0);
    med.targets()[0].click();
    await settle();
    assert.equal(med.panel.querySelector('[name="med_previous"]'), null, "do not offer replacement rows for an invalid binding");
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /旧指示.*合成薬Ｂ.*今回.*合成薬Ａ/s);
    button(form, "対象違いで撤回").click();
    assert.equal(med.collect().medication_changes.length, 0);
    assert.equal(med.collect().medication_withdrawals[0].reason, "wrong_target");
    button(form, "変更1の対象違いを取り消す").click();
    assert.equal(med.collect().medication_changes[0], null, "a new occupant cannot inherit the removed row");
    med.targets()[0].click();
    button(form, "この変更を撤回").click();
    await submit();
    assert.deepEqual(h.updated()[0][1].values.medication_changes, []);
    assert.deepEqual(h.updated()[0][1].values.medication_withdrawals, [{number: 1, reason: "withdrawn"}]);
  } finally {done();}
}

async function medicationReturnAfterEdit() {
  const {h, grid, med, form, field, set, rx, done} = medicationCase([], false);
  const remember = node => {
    assert.ok(document.activeElement === node);
    node.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
  };
  try {
    await settle();
    button(form, "処方内容").click();
    const previous = {prescription_id: 31, version: 2, issued_on: "2027-01-01"};
    const refs = rx.lines.map((line, i) => ({position: i + 1, rp_no: line.rp_no, bucket: "dispensing_changed",
      drug_name: line.drug_name, source: {...previous, position: i + 1}, basis_kinds: ["one_pack"]}));
    h.writes["pharmacy/prescription.preview"] = request => rxChecked(request, {
      medication_changes: request.values.medication_changes, medication_withdrawals: request.values.medication_withdrawals,
      previous, comparison_state: "ok", line_pairs: [[1, 1], [2, 2]],
      marks: {lines: [], missing: [], groups: [], mixes: []},
      entry_summary: {status: "ready", dispensing: {show_comparison: true, changed_count: 2},
        references: {dispensing_changed: refs}},
    });
    med.open(grid.rows()[1]);
    set({role: "unknown", relation: "unknown", evidence: "unknown", pending_reason: "relation"});
    button(form, "変更を反映").click();
    h.flush(); await settle();
    for (const action of ["変更を反映", "やめる"]) {
      med.targets()[0].click();
      remember(field("previous"));
      button(form.querySelector(".rx-med-editor"), action).click();
      const origin = med.targets()[0];
      remember(origin);
      h.flush(); await settle();
      const before = JSON.stringify(grid.collect()), calls = h.posts.length;
      const summary = form.querySelector(".rx-entry-summary");
      assert.match(content(summary), /変更 2薬/);
      button(summary, "変更 2薬").click();
      assert.ok(document.activeElement === grid.rows()[0].inputs.drug_name);
      button(form.querySelector(".rx-change-tour"), "次へ").click();
      assert.ok(document.activeElement === grid.rows()[1].inputs.drug_name);
      button(form, "元の位置へ").click();
      assert.ok(document.activeElement === origin, action);
      assert.equal(JSON.stringify(grid.collect()), before);
      assert.equal(h.posts.length, calls);
    }
  } finally {done();}
}

async function medicationFromMenu() {
  const {h, grid, med, form, field, set, submit, done} = medicationCase([], false);
  try {
    await settle();
    assert.equal(med.collect().medication_changes, undefined);
    grid.rows()[0].inputs.drug_name.focus();
    h.press(form, "Enter", {altKey: true});
    h.press(form, "r");
    assert.equal(document.activeElement, field("previous"));
    assert.ok(!field("confirmation").options.some(o => o.value === "confirmed"));
    assert.ok(!field("evidence").options.some(o => o.value === "change_reason"));
    set({role: "unknown", relation: "unknown", evidence: "unknown"});
    button(form, "変更を反映").click();
    assert.equal(document.activeElement, field("pending_reason"));
    set({pending_reason: "relation"});
    button(form, "変更を反映").click();
    button(form, "中止・休止を指定").click();
    button(form, "履歴から選ぶ").click();
    await settle();
    assert.ok(field("previous").options.some(o => o.value === JSON.stringify(medPlan.previous)));
    set({previous: JSON.stringify(medPlan.previous), relation: "hold", evidence: "prescription",
      starts_on: "2027-01-06", ends_on: "2027-01-08", confirmation: "conflict", pending_reason: "conflict"});
    button(form, "変更を反映").click();
    assert.equal(grid.rows().length, 2);
    assert.equal(med.collect().medication_changes[1].position, undefined);
    await submit();
    const values = h.updated()[0][1].values;
    assert.deepEqual(values.medication_changes, [
      {position: 1, role: "unknown", relation: "unknown", evidence: "unknown", timings: [], confirmation: "pending", pending_reason: "relation"},
      {previous: medPlan.previous, relation: "hold", evidence: "prescription", timings: [], starts_on: "2027-01-06",
        ends_on: "2027-01-08", confirmation: "conflict", pending_reason: "conflict"}]);
    assert.equal(values.lines.length, 2);
  } finally {done();}
}

async function medicationPeriodReview() {
  const hold = {previous: medPlan.previous, relation: "hold", timings: ["morning"], starts_on: "2027-01-07",
    ends_on: "2027-01-08", evidence: "prescription", confirmation: "confirmed"};
  const b = rxElectronicLine("合成薬Ｂ", {drug_code: "690000002", timings: ["morning"],
    started_on: "2027-01-06", ended_on: "2027-01-12"});
  const {h, rx, form, done} = medicationCase([hold], true, [b], {period_confirmed_at: null, period_confirmed_by: null});
  const view = h.run("rxReadView")(rx);
  document.body.append(view);
  try {
    await settle();
    const original = structuredClone(rx), requests = h.reads.length;
    h.review(() => false);
    await button(form, "服用期間を確定する（薬剤師）").onclick();
    assert.equal(h.reviews.length, 1);
    const {title, controls} = h.reviews[0];
    assert.equal(title, "保存済みの服用期間を確認");
    const review = document.createElement("div");
    review.append(...controls);
    for (const parent of [view, review]) {
      const note = parent.querySelector(".rx-med-note"), panel = parent.querySelector(".rx-dose-table");
      assert.ok(note && !panel.contains(note), "the target and period are visible without opening the timing table");
      assert.match(content(note), /旧指示.*処方31・第2版・1行目.*一時休止・確認済み.*2027-01-07から.*2027-01-08まで.*朝.*今回の処方.*再開には別の指示/s);
      assert.doesNotMatch(content(note), /合成薬Ｂ/, "the same ordinal in a different edition is not the held medicine");
      await open(panel);
      assert.match(content(panel), /合成薬Ｂ/);
      assert.equal(content(parent).match(/一時休止/g)?.length, 1);
    }
    const pending = {...hold, previous: {position: 1}, confirmation: "pending", pending_reason: "period"};
    const local = h.run("rxReadView")({...rx, medication_changes: [pending]});
    assert.match(content(local.querySelector(".rx-med-note")), /1行目.*合成薬Ｂ.*一時休止・未確認（適用期間）/);
    assert.equal(h.run("rxReadView")({...rx, void_kind: "wrong_patient"}).querySelector(".rx-med-note"), null);
    assert.equal(h.reads.length, requests);
    assert.deepEqual(h.posts.map(([path]) => path), ["api/hc/pharmacy/prescription.preview"]);
    assert.deepEqual(rx, original);
  } finally {view.remove(); done();}
}

async function medicationPeriodReason() {
  const hold = {previous: medPlan.previous, relation: "hold", timings: ["morning"], starts_on: "2027-01-07",
    ends_on: "2027-01-08", evidence: "change_reason", reason_id: 11, reason_version: 1, confirmation: "confirmed"};
  const b = rxElectronicLine("合成薬Ｂ", {drug_code: "690000002", timings: ["morning"],
    started_on: "2027-01-06", ended_on: "2027-01-12"});
  const {h, rx, form, detail, done} = medicationCase([hold], true, [b], {period_confirmed_at: null, period_confirmed_by: null});
  const review = document.createElement("dialog"), accept = document.createElement("button");
  accept.type = "submit";
  document.body.append(review);
  try {
    await settle();
    const original = structuredClone(rx);
    const history = h.run("rxReadView")(rx);
    assert.match(content(history.querySelector(".rx-med-note")), /記録時.*一時休止・確認済み/);
    h.review(({controls}) => {accept.disabled = false; review.replaceChildren(...controls, accept); return false;});
    const confirm = button(form, "服用期間を確定する（薬剤師）");
    for (const scenario of ["available", "withdrawn", "another edition", "failed", "changed patient"]) {
      let reply;
      h.answers[prescriptions] = p => {
        assert.equal(p.part, "medication-changes");
        assert.equal(p.id, rx.prescription_id);
        assert.equal(p.version, rx.version);
        const page = detail(p.on);
        if (scenario === "withdrawn") {
          page.events[0].issues = ["reason_unavailable"];
          page.events[0].timings.morning = {state: "unavailable", applies: "review"};
        }
        if (scenario === "another edition") page.current_version++;
        return new Promise((resolve, reject) => {reply = () => scenario === "failed" ? reject(new Error()) : resolve(page);});
      };
      await confirm.onclick();
      const note = review.querySelector(".rx-med-note");
      assert.match(content(note), /照合中/);
      assert.equal(accept.disabled, true);
      assert.equal(note.querySelector("strong").getAttribute("role"), "status");
      if (scenario === "changed patient") h.model.patient++;
      reply();
      await settle();
      assert.equal(accept.disabled, scenario !== "available", scenario);
      const text = content(note);
      assert.match(text, /旧指示.*処方31・第2版・1行目.*記録時.*一時休止・確認済み.*2027-01-07から.*2027-01-08まで.*朝.*変更理由11・第1版/s);
      assert.doesNotMatch(text, /合成薬Ｂ/);
      if (scenario === "available") assert.match(text, /変更理由を照合しました/);
      else if (scenario === "withdrawn") assert.match(text, /現在は要確認.*変更理由.*確定できません/s);
      else if (scenario === "changed patient") assert.doesNotMatch(text, /照合しました/);
      else assert.match(text, /変更理由を照合できません/);
    }
    assert.ok(h.posts.every(([path, body]) => path.endsWith("prescription.preview") && body.review_carryover));
    assert.deepEqual(rx, original);
    // A separate terminal can withdraw the reason after a successful read.
    h.model.patient = rx.patient_id;
    h.answers[prescriptions] = p => p.part ? detail(p.on) : {items: [rx]};
    h.review(({controls}) => {accept.disabled = false; review.replaceChildren(...controls, accept); return true;});
    const operation = "pharmacy/prescription.confirm-periods";
    h.writes[operation] = () => ({ok: false, status: 409,
      data: {error: "version_conflict", fields: ["medication_changes.1.reason_id"]}});
    const before = h.reads.length;
    await confirm.onclick();
    await settle();
    const message = content(form.querySelector(".rx-period-status"));
    assert.match(message, /薬の変更1.*変更理由.*服用期間.*確定.*訂正/);
    assert.doesNotMatch(message, /患者情報/);
    assert.deepEqual(h.posts.filter(([path]) => !path.endsWith("prescription.preview")).map(([path]) => path), ["api/hc/" + operation]);
    assert.ok(!h.reads.slice(before).some(([path, p]) =>
      path === "hc/patient" || path === prescriptions && !p.part));
    assert.equal(confirm.disabled, false);
    assert.deepEqual(rx, original);
  } finally {review.remove(); done();}
}

async function medicationPeriodPrevious() {
  const hold = {previous: medPlan.previous, relation: "hold", timings: ["morning"], starts_on: "2027-01-07",
    ends_on: "2027-01-08", evidence: "prescription", confirmation: "confirmed"};
  const start = {position: 1, role: "new", relation: "none", timings: [], starts_on: "2027-01-06",
    evidence: "prescription", confirmation: "confirmed"};
  const b = rxElectronicLine("合成薬Ｂ", {drug_code: "690000002", started_on: "2027-01-06", ended_on: "2027-01-12"});
  const {h, form, detail, done} = medicationCase([start, hold], true, [b], {period_confirmed_at: null, period_confirmed_by: null});
  const review = document.createElement("dialog");
  document.body.append(review);
  try {
    await settle();
    const confirm = button(form, "服用期間を確定する（薬剤師）");
    const operation = "pharmacy/prescription.confirm-periods";
    h.writes[operation] = () => ({ok: false, status: 409,
      data: {error: "version_conflict", fields: ["medication_changes.2.previous"]}});
    const before = h.reads.length;
    for (const issue of ["previous_changed", "unreadable_direction", "unflagged", null]) {
      const changed = !!issue;
      h.answers[prescriptions] = p => {
        assert.equal(p.part, "medication-changes");
        const page = detail(p.on);
        if (issue && issue !== "unflagged") page.events[1].issues = [issue];
        if (issue === "unreadable_direction" || issue === "unflagged") {
          page.events[1].before.line = {...page.events[1].before.line, timings: null, unreadable_direction: true};
        }
        return page;
      };
      h.review(async ({controls}) => {
        const accept = document.createElement("button");
        accept.type = "submit";
        review.replaceChildren(...controls, accept);
        await settle();
        const [first, second] = review.querySelectorAll(".rx-med-note");
        assert.doesNotMatch(content(first), /要確認|旧指示/);
        assert.match(content(second), changed ? /薬の変更2.*現在は要確認.*旧指示.*確定できません/ : /旧指示を照合しました/);
        if (issue === "unreadable_direction" || issue === "unflagged") {
          assert.match(content(second), /旧指示の用法.*読み取れ/);
          assert.doesNotMatch(content(second), /照合しました/);
        }
        assert.equal(accept.disabled, changed);
        return !accept.disabled;
      });
      await confirm.onclick();
      assert.equal(h.posts.filter(([path]) => !path.endsWith("prescription.preview")).length, changed ? 0 : 1);
    }
    assert.equal(h.reads.length - before, 4, "one scoped read per dialog, no patient or version reload after conflict");
    const message = content(form.querySelector(".rx-period-status"));
    assert.match(message, /薬の変更2.*旧指示.*服用期間.*確定できません.*訂正/);
    assert.doesNotMatch(message, /患者情報|薬の変更1|変更理由/);
  } finally {review.remove(); done();}
}

async function medicationPeriodLocalTiming() {
  const hold = {previous: {position: 1}, relation: "hold", timings: [], starts_on: "2027-01-07",
    evidence: "prescription", confirmation: "confirmed"};
  const line = rxElectronicLine("合成薬Ａ", {timings: ["morning", "evening"], per_day: 1, started_on: "2027-01-06"});
  const {h, rx, form, detail, done} = medicationCase([hold], true, [line], {period_confirmed_at: null, period_confirmed_by: null});
  const review = document.createElement("dialog");
  document.body.append(review);
  try {
    await settle();
    const original = structuredClone(rx);
    h.answers[prescriptions] = p => {
      assert.equal(p.part, "medication-changes");
      const page = detail(p.on);
      page.events[0].issues = ["unreadable_direction"];
      return page;
    };
    h.review(async ({controls}) => {
      const accept = document.createElement("button");
      accept.type = "submit";
      review.replaceChildren(...controls, accept);
      await settle();
      const status = review.querySelector(".rx-med-note").querySelector("strong");
      assert.equal(status.getAttribute("role"), "status");
      assert.match(content(status), /薬の変更1.*現在は要確認.*旧指示の用法や服用時点.*確定できません/);
      assert.equal(accept.disabled, true);
      return false;
    });
    const before = h.reads.length;
    await button(form, "服用期間を確定する（薬剤師）").onclick();
    assert.equal(h.reads.length, before + 1);
    assert.ok(h.posts.every(([path, body]) => path.endsWith("prescription.preview") && body.review_carryover));
    assert.deepEqual(rx, original);
  } finally {review.remove(); done();}
}

async function medicationHistory() {
  const {h, rx, detail, done} = medicationCase();
  const view = h.run("rxReadView")(rx);
  document.body.append(view);
  try {
    const panel = view.querySelector(".rx-med-details");
    await open(panel);
    assert.match(content(panel), /照合日の服用時点.*朝.*適用中.*今回.*夕.*再開待ち.*要確認.*記録時の指示.*確認済み.*旧指示.*2カプセル.*今回.*1カプセル/s);
    const date = panel.querySelector("input");
    date.value = "2027-01-09";
    date.listeners.input({});
    assert.doesNotMatch(content(panel), /適用中/);
    h.answers[prescriptions] = p => {
      const data = detail(p.on);
      if (p.version === 2) return {...data, version: 2, historical: true, events: [],
        lines: data.lines.map(line => ({...line, version: 2}))};
      data.withdrawals = [{version: 2, number: 1, reason: "correction"}];
      data.events[0].issues = ["previous_changed", "reason_unavailable"];
      data.events[0].timings.morning = {state: "unavailable", applies: "review"};
      return data;
    };
    button(panel, "この日で照合").click();
    await settle();
    assert.match(content(panel), /2027-01-09.*旧指示の版.*変更理由を再確認.*参照不能.*要確認/s);
    button(panel, "第2版・変更1（訂正）の記録を見る").click();
    await settle();
    assert.match(content(panel), /第2版（当時の記録）/);
    assert.doesNotMatch(content(panel), /適用中|再開待ち/);
    const verify = h.run("rxMedicationDetail");
    for (const change of [data => data.patient_id++, data => data.current_version++, data => data.events[0].before.position++,
      data => {data.lines[0] = data.lines[1];}, data => {data.events = [];}, data => data.events[0].before.version++]) {
      const data = detail("2027-01-09");
      change(data);
      assert.throws(() => verify(rx, data, 3, data.on), /版と薬の行/);
    }
    assert.deepEqual(h.posts, []);
  } finally {view.remove(); done();}
}

async function medicationGuard() {
  const {h, rx, grid, med, form, submit, done} = medicationCase();
  try {
    await settle();
    h.type(form, "確認用", form.querySelector('[name="note"]'));
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body);
    await submit();
    assert.equal(h.reviews.length, 0, "a preview that lost a decision cannot be confirmed");
    assert.equal(h.updated().length, 0);
    assert.equal(med.collect().medication_changes[0].relation, "total");
    const matches = h.run("rxMatchesReview"), checked = rxChecked({values: rx}, {medication_changes: [medPlan]}).data;
    assert.equal(matches(rx, checked), true);
    assert.equal(matches({...rx, medication_changes: []}, checked), false);
    const copy = h.run("rxForm")(1, rx, () => {}, {copiedFrom: {id: 42, version: 3, patient: h.patient}});
    assert.equal(copy.grid.medication.collect().medication_changes, undefined);
    const stale = h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
    assert.equal(stale(["medication_changes.1.previous"]).length, 1);
    med.targets()[0].click();
    button(form, "この変更を撤回").click();
    assert.equal(stale(["medication_changes.1.previous"]).length, 0);
    button(form, "変更1の撤回を取り消す").click();
    const before = h.reads.length;
    let resolve;
    h.answers[prescriptions] = () => new Promise(done => {resolve = done;});
    grid.medication.open(grid.rows()[1]);
    button(form, "履歴から選ぶ").click();
    h.model.patient = 2;
    resolve({items: [{...rx, prescription_id: 71, lines: [rxElectronicLine("別患者の合成薬")]}]});
    await settle();
    assert.equal(h.reads.length, before + 1);
    assert.doesNotMatch(content(med.panel), /別患者の合成薬/);
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

// Linking the reason recorded for edition 1 creates edition 2. The reason's
// archived position is not a position in edition 2, even for the same course.
function linkedMedicationCase(plan = medPlan) {
  const item = {...plan, evidence: "change_reason", reason_id: 11, reason_version: 1};
  const test = medicationCase([item], true, undefined, {version: 2});
  const {h, rx, prior, detail} = test;
  const before = item.previous ? {...detail("").events[0].before, position: 7} : null;
  const after = {...detail("").lines[0], position: 4};
  const reason = {reason_id: 11, version: 1, state: "historical", prescription_version: 1, position: 6,
    change_kind: before ? "decrease" : "start", reason_kind: "assessment", confirmation: "confirmed", assessment: "合成の見立て",
    pair: {before, after: {...after, version: 1, position: 6, line: {...after.line, rp_no: 2}}}};
  const current = {...reason, reason_id: 12, state: "current", prescription_version: 2, position: 4, pair: {before, after}};
  const history = {patient_id: 1, prescription_id: rx.prescription_id, version: 2, current_version: 2,
    voided: false, current_lines: [after], items: [reason, {...reason, reason_id: 13}]};
  h.answers[route] = p => p.prescription === prior.prescription_id ?
    {...history, prescription_id: prior.prescription_id, current_lines: [before], items: []} : history;
  return {...test, item, history, reason, current};
}

async function medicationRetainedReason() {
  for (const amount of ["1", "1.0", "０１．００"]) {
    const {h, grid, med, form, field, rx, item, submit, done} = linkedMedicationCase();
    try {
      await settle();
      h.type(form, amount, grid.rows()[0].inputs.amount);
      med.targets()[0].click();
      await settle();
      assert.equal(field("reason").value, "11", amount);
      assert.deepEqual(field("reason").options.map(o => o.value), ["", "11"]);
      const display = med.panel.querySelector(".rx-med-reason-detail");
      assert.equal(display.textContent, field("reason").options[1].textContent);
      assert.match(display.textContent, /理由11・第1版.*減量.*薬剤師の評価.*確認済み/);
      assert.doesNotMatch(content(med.panel), /合成の見立て/);
      button(form, "訂正して反映").click();
      assert.ok(!med.editing);
      h.writes["pharmacy/prescription.preview"] = request => rxChecked(request, {
        lines: rx.lines, medication_changes: request.values.medication_changes});
      await submit();
      const values = h.updated()[0][1].values;
      assert.deepEqual(values.medication_changes, [item]);
      assert.equal(values.medication_withdrawals, undefined);
      assert.equal(values.lines[0].dosage.amount, amount);
    } finally {done();}
  }
}

const startPlan = {position: 1, role: "new", relation: "none", timings: [], starts_on: medPlan.starts_on, confirmation: "confirmed"};

async function medicationStartReason() {
  const {med, form, field, item, done} = linkedMedicationCase(startPlan);
  try {
    await settle();
    med.targets()[0].click();
    await settle();
    assert.equal(field("reason").value, "11");
    assert.match(med.panel.querySelector(".rx-med-reason-detail").textContent, /開始/);
    button(form, "訂正して反映").click();
    assert.ok(!med.editing);
    assert.deepEqual(JSON.parse(JSON.stringify(med.collect())), {medication_changes: [item]});
  } finally {done();}
}

async function medicationLateOriginal() {
  for (const plan of [startPlan, medPlan]) {
    const {h, med, form, field, set, item, current, history, prior, submit, done} = linkedMedicationCase(plan);
    try {
      history.items.push({...current, version: 2}, {...current, reason_id: 14});
      await settle();
      const read = h.answers[prescriptions];
      for (const action of ["clear", "switch", "previous", "replace"]) {
        // The comparison can supply the old row before the saved decision arrives.
        await med.compare(prior, new Map([[prior.prescription_id, prior]]), () => true);
        let finish;
        h.answers[prescriptions] = p => p.part ? new Promise(resolve => {finish = () => resolve(read(p));}) : read(p);
        med.targets()[0].click();
        set({evidence: "prescription"});
        assert.equal(field("evidence").parentNode.firstElementChild.textContent, "今回の処方");
        set({evidence: "change_reason"});
        await settle();
        const evidence = field("evidence").parentNode.firstElementChild;
        assert.equal(evidence.textContent, "登録済みの変更理由");
        assert.equal(evidence.getAttribute("aria-hidden"), "true");
        assert.deepEqual(field("reason").options.map(o => o.value), ["", "12", "14"], plan.relation + " " + action);
        set({reason: "14"});
        set({reason: "12"});
        if (action === "clear") set({reason: ""});
        if (action === "switch") set({evidence: "prescription"});
        if (action === "previous") set({previous: plan.previous ? "" : JSON.stringify(medPlan.previous)});
        finish();
        await settle();
        const selected = action === "replace" ? "12" : "";
        assert.equal(field("reason").value, selected, plan.relation + " " + action);
        assert.equal(field("evidence").value, action === "switch" ? "prescription" : "change_reason");
        const text = med.panel.querySelector(".rx-med-reason-detail").textContent;
        assert.equal(text, field("reason").options.find(o => o.value === selected).textContent);
        if (action !== "replace") {
          if (action === "clear") {
            button(form, "訂正して反映").click();
            assert.equal(document.activeElement, field("reason"));
          }
          button(form, "やめる").click();
        }
      }
      h.answers[prescriptions] = read;
      button(form, "訂正して反映").click();
      assert.ok(!med.editing);
      await submit();
      const values = h.updated()[0][1].values;
      assert.deepEqual(values.medication_changes, [{...item, reason_id: 12, reason_version: 2}]);
      assert.deepEqual(values.medication_withdrawals, [{number: 1, reason: "correction"}]);
    } finally {done();}
  }
}

async function medicationWaitingForRow() {
  const {h, med, field, set, history, current, done} = linkedMedicationCase();
  try {
    history.items.push(current);
    await settle();
    const read = h.answers[prescriptions];
    let finish;
    h.answers[prescriptions] = p => new Promise(resolve => {finish = () => resolve(read(p));});
    med.targets()[0].click();
    set({evidence: "prescription"});
    set({evidence: "change_reason"});
    assert.ok(!h.reads.some(([path]) => path === route), "do not match an unresolved prescription row");
    finish();
    await settle();
    assert.deepEqual(field("reason").options.map(o => o.value), ["", "11", "12"]);
    assert.equal(field("reason").value, "");
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

async function medicationReasonLookupOrder() {
  for (const plan of [startPlan, medPlan]) {
    const {h, med, field, set, history, current, prior, done} = linkedMedicationCase(plan);
    try {
      history.items.push(current);
      await settle();
      await med.compare(prior, new Map([[prior.prescription_id, prior]]), () => true);
      const read = h.answers[route];
      let finish;
      h.answers[route] = p => p.prescription === history.prescription_id ?
        new Promise(resolve => {finish = () => resolve(read(p));}) : read(p);
      med.targets()[0].click();
      await settle();
      const initial = finish;
      set({evidence: "prescription"});
      set({evidence: "change_reason"});
      const reread = finish;
      assert.notEqual(reread, initial);
      reread();
      await settle();
      assert.equal(field("reason").value, "", "only the initial lookup may preselect the saved reason");
      set({reason: "12"});
      initial();
      await settle();
      assert.equal(field("reason").value, "12");
      assert.match(med.panel.querySelector(".rx-med-reason-detail").textContent, /理由12・第1版/);
      set({previous: plan.previous ? "" : JSON.stringify(medPlan.previous)});
      const other = finish;
      set({previous: plan.previous ? JSON.stringify(plan.previous) : ""});
      finish();
      await settle();
      assert.equal(field("reason").value, "");
      set({reason: "12"});
      other();
      await settle();
      assert.equal(field("reason").value, "12");
      assert.equal(h.updated().length, 0);
    } finally {done();}
  }
}

async function medicationReasonCorrection() {
  const {h, grid, med, form, field, set, history, current, item, done} = linkedMedicationCase();
  try {
    history.items.unshift(current);
    await settle();
    med.targets()[0].click();
    await settle();
    assert.equal(field("reason").value, "11");
    set({starts_on: "2027-01-07"});
    button(form, "訂正して反映").click();
    assert.equal(document.activeElement, field("reason"));
    assert.match(content(med.panel), /登録時の変更理由/);
    assert.equal(med.collect().medication_withdrawals, undefined);
    set({reason: "12"});
    assert.match(med.panel.querySelector(".rx-med-reason-detail").textContent, /理由12・第1版.*確認済み/);
    button(form, "訂正して反映").click();
    assert.equal(med.collect().medication_changes[0].reason_id, 12);
    assert.equal(med.collect().medication_withdrawals[0].reason, "correction");
    button(form, "変更1の訂正を取り消す").click();
    med.open(grid.rows()[0]);
    await button(form, "履歴から選ぶ").onclick();
    set({previous: JSON.stringify(item.previous), evidence: "change_reason"});
    await settle();
    assert.deepEqual(field("reason").options.map(o => o.value), ["", "12"]);
    assert.equal(field("reason").value, "");
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

async function medicationInvalidReason() {
  const {h, med, form, field, set, history, reason, detail, done} = linkedMedicationCase();
  try {
    await settle();
    const {before, after} = reason.pair;
    for (const invalid of [{state: "withdrawn"}, {state: "unavailable"}, {version: 2}, {reason_id: 13},
      {pair: {before: {...before, position: 8}, after}}, {pair: {before, after: {...after, version: 2}}},
      {pair: {before, after: {...after, line: {...after.line, dosage: {...after.line.dosage, amount: "1.01"}}}}}]) {
      history.items = [{...reason, ...invalid}];
      med.targets()[0].click();
      await settle();
      assert.equal(field("reason").value, "");
      button(form, "訂正して反映").click();
      assert.equal(document.activeElement, field("reason"));
      button(form, "やめる").click();
    }
    history.items = [reason];
    h.answers[prescriptions] = p => {
      const data = detail(p.on);
      data.events[0].issues = ["reason_unavailable"];
      return data;
    };
    med.targets()[0].click();
    await settle();
    assert.equal(field("reason").value, "");
    set({previous: ""});
    await settle();
    assert.doesNotMatch(med.panel.querySelector(".rx-med-reason-detail").textContent, /理由11/);
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

async function medicationReasonPair() {
  const {h, med, grid, field, set, done, rx, prior, form} = medicationCase([]);
  try {
    await settle();
    const source = (rx, position) => ({prescription_id: rx.prescription_id, version: rx.version, position,
      issued_on: rx.issued_on, line: rx.lines[0]});
    const before = source(prior, 7), after = source(rx, 4);
    const withAmount = amount => ({...after, line: {...after.line, dosage: {...after.line.dosage, amount}}});
    const reason = {state: "current", reason_id: 11, version: 2, change_kind: "decrease",
      reason_kind: "explicit", confirmation: "confirmed", pair: {before, after}, source_quote: "合成の原文"};
    h.answers[route] = p => {
      const target = p.prescription === 31 ? before : withAmount("1.0");
      return {patient_id: 1, prescription_id: p.prescription, version: target.version, current_version: target.version,
        current_lines: [target], items: [reason, {...reason, reason_id: 12, pair: {before: {...before, position: 1}, after}},
          {...reason, reason_id: 13, state: "withdrawn"}, {...reason, reason_id: 14, pair: {before, after: {...after, version: 1}}},
          {...reason, reason_id: 15, pair: {before, after: withAmount("1.01")}},
          {...reason, reason_id: 16, pair: {before, after: withAmount("1e0")}}]};
    };
    h.type(form, "０１．００", grid.rows()[0].inputs.amount);
    med.open(grid.rows()[0]);
    assert.ok(field("evidence").options.some(o => o.value === "change_reason"));
    button(form, "履歴から選ぶ").click();
    await settle();
    set({previous: JSON.stringify(medPlan.previous), role: "continue", relation: "resume", confirmation: "confirmed",
      starts_on: "2027-01-06", first_timing: "morning", evidence: "change_reason"});
    await settle();
    assert.deepEqual(field("reason").options.map(o => o.value), ["", "11"]);
    assert.doesNotMatch(content(med.panel), /合成の原文/);
    set({reason: "11"});
    field("timings").checked = true;
    button(form, "変更を反映").click();
    assert.equal(document.activeElement, field("first_timing"));
    field("timings").checked = false;
    med.panel.querySelectorAll('[name="med_timings"]')[1].checked = true;
    button(form, "変更を反映").click();
    h.type(form, "1", grid.rows()[0].inputs.amount);
    const change = med.collect().medication_changes[0];
    assert.deepEqual(JSON.parse(JSON.stringify(change)), {position: 1, role: "continue", relation: "resume",
      previous: medPlan.previous, starts_on: "2027-01-06", first_timing: "morning", evidence: "change_reason",
      reason_id: 11, reason_version: 2, confirmation: "confirmed", timings: ["morning"]});
    h.model.meta.write_level = "nonclinical";
    assert.ok(h.run("rxProblems")(form).some(problem => problem.text.includes("確定権限")));
  } finally {done();}
}

async function medicationPriorEdition() {
  const {h, grid, med, form, field, set, rx, prior, detail, submit, done} = medicationCase([]);
  try {
    await settle();
    const before = {...detail("").lines[0], version: 1, line: prior.lines[0]};
    const kept = {...detail("").lines[1], version: 1};
    const after = {...detail("").lines[0], position: 4};
    const previous = {prescription_id: 42, version: 1, position: 1};
    const ref = JSON.stringify(previous);
    const read = () => button(form, "旧版を読む").onclick();
    const has = key => field("previous").options.some(option => option.value === JSON.stringify(key));
    let head = rx.version;
    h.answers[prescriptions] = p => p.part ?
      {...detail(p.on), current_version: head, version: 1, historical: true, lines: [before, kept]} :
      {items: [rx, {...rx, version: 4}], more: false};
    button(form, "中止・休止を指定").click();
    await button(form, "履歴から選ぶ").onclick();
    assert.ok(!has({...previous, version: 4}));
    const requests = h.reads.length;
    for (const edition of ["0", "1.5", "3", "4"]) {
      set({edition});
      await read();
      assert.equal(h.reads.length, requests, "only an earlier edition can be requested");
    }
    set({edition: "1"});
    head++;
    await read();
    assert.ok(!has(previous), "a changed head requires a new review");
    head--;
    await read();
    assert.ok(has(previous));
    assert.ok(!has({...previous, position: 2}), "a retained row must be selected in the current input");
    assert.ok(has({position: 2}));
    const reason = {state: "current", reason_id: 11, version: 2, change_kind: "decrease", confirmation: "confirmed",
      reason_kind: "assessment", pair: {before, after}};
    h.answers[route] = p => ({patient_id: 1, prescription_id: 42, version: p.version, current_version: 3,
      voided: false, current_lines: [after], items: [reason, {...reason, state: "historical", reason_id: 12,
        change_kind: "stop", pair: {before, after: null}}, {...reason, reason_id: 13, state: "withdrawn"},
        {...reason, reason_id: 14, pair: {before: {...before, version: 2}, after}}]});
    set({previous: ref, relation: "stop", starts_on: "2027-01-06", evidence: "change_reason", confirmation: "confirmed"});
    await settle();
    assert.deepEqual(field("reason").options.map(o => o.value), ["", "12"]);
    set({reason: "12"});
    button(form, "変更を反映").click();
    assert.equal(med.collect().medication_changes[0].previous.version, 1);
    med.targets()[0].click();
    button(form, "この変更を外す").click();
    med.open(grid.rows()[0]);
    assert.ok(!has({position: 1}), "the same input row cannot point to itself");
    set({edition: "1"});
    await read();
    set({previous: ref, role: "continue", relation: "total", starts_on: "2027-01-06", evidence: "change_reason",
      confirmation: "confirmed"});
    await settle();
    assert.deepEqual(field("reason").options.map(o => o.value), ["", "11"]);
    set({reason: "11"});
    button(form, "変更を反映").click();
    await submit();
    const item = h.updated()[0][1].values.medication_changes[0];
    assert.deepEqual(item.previous, previous);
    assert.deepEqual([item.position, item.reason_id, item.reason_version], [1, 11, 2]);
  } finally {done();}
}

async function medicationEdition({h, form, med, field, set, detail, rx}, source, expected, target) {
  const old = position => ({prescription_id: rx.prescription_id, version: 1, position});
  h.answers[prescriptions] = p => p.version === 1 ? {...detail(p.on), historical: true, version: 1, events: [],
    lines: source.map((line, i) => ({...old(i + 1), line}))} : detail(p.on);
  if (target) med.open(target);
  else button(form, "中止・休止を指定").click();
  set({edition: "1"});
  await button(form, "旧版を読む").onclick();
  const refs = field("previous").options.filter(o => o.value).map(o => JSON.parse(o.value));
  assert.deepEqual(refs.filter(ref => ref.version === 1), expected.map(old));
  assert.equal(field("previous").value, "", "reading an edition must not select a duplicate");
  return refs.filter(ref => ref.version === rx.version).map(ref => ref.position);
}

async function medicationDuplicateEdition() {
  const a = rxElectronicLine("合成薬Ａ", {timings: ["morning"]});
  const b = rxElectronicLine("合成薬Ｂ", {drug_code: "690000002", timings: ["morning"]});
  const test = medicationCase([], true, [a, {...a}, b]);
  const {h, form, grid, med, rx, set, submit, done} = test;
  try {
    await settle();
    const [first, second, other] = grid.rows();
    const old = position => ({prescription_id: rx.prescription_id, version: 1, position});
    let source = rx.lines;
    const read = (expected, target) => medicationEdition(test, source, expected, target);
    const cancel = () => button(med.panel, "やめる").click();
    await read([]);
    cancel();
    await read([2], second);
    cancel();
    source = [a, {...a, rp_no: 2}, {...b, rp_no: 2}];
    await read([1, 2]);
    cancel();
    source = [{...a, mix_no: 1}, a, {...b, mix_no: 1}];
    await read([1, 2]);
    cancel();
    source = [a, b];
    await read([1]);
    cancel();
    source = rx.lines;
    second.before(other);
    grid.edited();
    await read([1, 2]); // The unique third drug has moved but is still present.
    cancel();
    grid.removeRow(other);
    grid.removeRow(second);
    assert.equal(grid.rows()[0], first);
    source = [a, {...a}];
    await read([1, 2]);
    assert.doesNotMatch(content(med.panel), /今回の行を選んでください/);
    set({previous: JSON.stringify(old(2)), relation: "hold", starts_on: medPlan.starts_on,
      evidence: "prescription", confirmation: "confirmed"});
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /第1版.*2行目.*薬品行なし/s);
    button(form, "変更を反映").click();
    await submit();
    const [item] = h.updated()[0][1].values.medication_changes;
    assert.deepEqual(item.previous, old(2));
    assert.equal(item.position, undefined);
  } finally {done();}
}

async function medicationPaperEdition() {
  const a = rxElectronicLine("合成薬Ａ");
  const decision = {position: 1, role: "new", relation: "none", timings: [], starts_on: medPlan.starts_on,
    evidence: "prescription", confirmation: "confirmed"};
  const paper = ids => ({paper_origin: {trace: {row_ids: ids, excluded: [1, 2, 3].filter(n => !ids.includes(n))}}});
  const packing = {kind: "packing", origin: {kind: "manual"}, status: "confirmed",
    targets: [{scope: "line", number: 1}], value: {method: "separate"}};
  // Edition 1 retained paper rows 1 and 3. In the correction, row 1 took the directions of deleted row 3.
  const old = [rxElectronicLine("合成薬Ａ", {amount: "2"}), {...a, rp_no: 2}];
  for (const [items, extra, expected] of [
    [[decision], paper([1]), [1, 2]], [[], {...paper([1]), instructions: [packing]}, [1, 2]],
    [[], paper([1]), [1]], [[decision], paper([null]), [1]], [[decision], {}, [1]],
  ]) {
    const test = medicationCase(items, true, [a], extra);
    const {h, form, set, rx, submit, done} = test;
    try {
      await settle();
      assert.deepEqual(await medicationEdition(test, old, expected), [], "the registered row still has its own origin");
      if (!items.length || !expected.includes(2)) continue;
      const removed = {prescription_id: rx.prescription_id, version: 1, position: 2};
      set({previous: JSON.stringify(removed), relation: "hold", starts_on: medPlan.starts_on,
        evidence: "prescription", confirmation: "confirmed"});
      button(form, "変更を反映").click();
      await submit();
      const values = h.updated()[0][1].values;
      assert.deepEqual(values.paper_origin.trace, paper([1]).paper_origin.trace);
      assert.deepEqual(values.medication_changes.map(item => item.previous), [undefined, removed]);
      assert.ok(!("origin_position" in values.lines[0]));
    } finally {done();}
  }
  // Display ordinals 1 and 2 in edition 1 are paper rows 1 and 3. Either may now be the sole row.
  const identical = [{...a, origin_position: 1}, {...a, rp_no: 2, origin_position: 3}];
  for (const items of [[], [decision]]) {
    for (const [kept, removed] of [[1, 2], [3, 1]]) {
      const test = medicationCase(items, true, [a], paper([kept]));
      try {
        await settle();
        assert.deepEqual(await medicationEdition(test, identical, [removed]), []);
        assert.ok(test.field("previous").options.some(o => o.value === JSON.stringify({position: 1})));
      } finally {test.done();}
    }
  }
  // Of two identical registered lines only the retained paper row is still bound.
  for (const removed of [1, 2]) {
    const test = medicationCase([{...decision, position: 3 - removed}], true, [a, {...a}], paper([1, 3]));
    try {
      await settle();
      test.grid.removeRow(test.grid.rows()[removed - 1]);
      assert.deepEqual(await medicationEdition(test, old, [1, 2]), [removed]);
    } finally {test.done();}
  }
  const timed = rxElectronicLine("合成薬Ａ", {entry: RX_TEST_MEALS, amount: "3", portions: ["1.5", "0.5", "1"],
    portion_codes: ["C1", "C2", "C3"]});
  // An edition without a paper trace still has its own ordered timing codes.
  const legacy = medicationCase([], true, [timed], paper([1]));
  try {
    await settle();
    assert.deepEqual(await medicationEdition(legacy, [timed], []), []);
    button(legacy.med.panel, "やめる").click();
    assert.deepEqual(await medicationEdition(legacy, [{...timed, portion_codes: ["C2", "C1", "C3"]}], [1]), []);
  } finally {legacy.done();}
  // A copy with ordered timing codes follows its own registration positions, not the source paper.
  for (const items of [[], [decision]]) {
    const test = medicationCase(items, true, [timed], {copied_from: 31});
    try {
      await settle();
      test.h.type(test.form, "1.50", test.grid.rows()[0].portions[0]);
      if (items.length) assert.equal(test.med.collect().medication_changes[0]?.position, 1);
      assert.deepEqual(await medicationEdition(test, [timed], items.length ? [1] : []), []);
    } finally {test.done();}
  }
}

async function medicationEquivalentDoses() {
  const a = rxElectronicLine("合成薬Ａ", {started_on: "2027-01-01", ended_on: "2027-01-07"});
  for (const [amount, second, expected, registered] of [
    ["1", a, [1], []], ["０１．００", a, [1], []], ["1.0", a, [1], []], ["1.01", a, [], [1, 2]],
    ["1.0", {...a, rp_no: 2, started_on: "2027-01-02"}, [], []],
    ["1.0", {...a, rp_no: 2, ended_on: "2027-01-08"}, [], []],
  ]) {
    const test = medicationCase([], true, [a, {...second}]);
    const {h, form, grid, rx, set, submit, done} = test;
    try {
      await settle();
      h.type(form, amount, grid.rows()[1].inputs.amount);
      assert.deepEqual(await medicationEdition(test, [a], expected), registered, amount);
      if (amount !== "1.0" || !expected.length) continue;
      const old = {prescription_id: rx.prescription_id, version: 1, position: 1};
      set({previous: JSON.stringify(old), relation: "hold", starts_on: medPlan.starts_on,
        evidence: "prescription", confirmation: "confirmed"});
      button(form, "変更を反映").click();
      h.writes["pharmacy/prescription.preview"] = request => rxChecked(request, {
        lines: [a, a], medication_changes: request.values.medication_changes});
      await submit();
      const values = h.updated()[0][1].values;
      assert.deepEqual(values.medication_changes[0].previous, old);
      assert.equal(values.lines[1].dosage.amount, amount, "comparison must not rewrite the entered amount");
    } finally {done();}
  }
}

async function medicationReviewComparison() {
  const hold = {previous: {position: 1}, relation: "hold", starts_on: medPlan.starts_on, timings: [],
    evidence: "prescription", confirmation: "confirmed"};
  const other = {...hold, previous: {position: 2}, relation: "stop"};
  for (const scenario of ["during", "after", "patient", "deleted", "reordered", "reloaded"]) {
    const {h, med, grid, form, field, rx, prior, detail, submit, done} = medicationCase([hold, other]);
    try {
      await settle();
      const [a, b] = grid.rows();
      a.before(b);
      grid.edited();
      // The shared fake DOM leaves old parent links on replaceChildren. Disconnect this list as Chrome does.
      const list = med.panel.querySelector(".rx-med-list"), replace = list.replaceChildren;
      list.replaceChildren = function(...nodes) {
        for (const child of [...this.children]) child.remove();
        replace.call(this, ...nodes);
      };
      let reply;
      h.answers[prescriptions] = p => p.part ? detail(p.on) :
        new Promise(resolve => {reply = () => resolve({items: [prior]});});
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
        medication_changes: body.values.medication_changes, previous: prior});
      h.review(async options => {
        const jumps = options.controls.find(node => node.className === "rx-review-jumps");
        const jump = button(jumps, "薬の変更1を直す");
        if (scenario === "patient") h.model.patient = 2;
        if (scenario === "deleted") grid.removeRow(a);
        if (scenario === "reordered") med.load({...rx, medication_changes: [other, hold]});
        if (scenario === "reloaded") med.load({...rx});
        if (scenario !== "after") {
          reply();
          await settle();
        }
        jump.click();
        return null;
      });
      await submit();
      assert.equal(h.reviews.length, 1);
      assert.equal(h.updated().length, 0);
      if (scenario === "after") {
        assert.equal(field("relation").value, "hold");
        reply();
        await settle();
      }
      if (["during", "after"].includes(scenario)) {
        assert.match(content(med.panel), /同じ薬の指示を照合/);
        assert.equal(document.activeElement.name, "med_previous");
        assert.equal(field("relation").value, "hold");
        assert.equal(field("previous").value, JSON.stringify({position: 2}));
        assert.match(content(med.panel.querySelector(".rx-med-pair")), /合成薬Ａ/);
      } else {
        assert.ok(!med.editing, scenario);
        if (scenario === "patient") assert.doesNotMatch(content(med.panel), /同じ薬の指示を照合/);
      }
    } finally {done();}
  }
}

async function medicationInjection() {
  const hold = {previous: medPlan.previous, relation: "hold", starts_on: medPlan.starts_on, timings: [],
    evidence: "prescription", confirmation: "confirmed"};
  const {h, rx, med, prior, detail, field, submit, done} = medicationCase([hold]);
  const view = h.run("rxReadView")(rx);
  document.body.append(view);
  try {
    prior.lines[0] = rxElectronicLine("合成注射薬", {form: "5", unit: "袋", route: "intravenous", administration: "合成の投与方法"});
    const directions = /経路 静脈.*投与方法 合成の投与方法/s;
    med.targets()[0].click();
    await settle();
    assert.match(content(field("previous")), directions);
    assert.match(content(med.panel.querySelector(".rx-med-pair")), directions);
    button(med.panel, "やめる").click();
    h.review(() => false);
    await submit();
    assert.match(h.reviews[0].controls.map(content).join(" "), directions);
    const panel = view.querySelector(".rx-med-details");
    await open(panel);
    assert.match(content(panel), directions);
    for (const key of ["route", "administration"]) {
      const data = detail("2027-01-06");
      data.lines[0].line = {...data.lines[0].line, [key]: prior.lines[0][key]};
      assert.throws(() => h.run("rxMedicationDetail")(rx, data, 3, data.on), /版と薬の行/);
    }
  } finally {view.remove(); done();}
}

async function medicationInjectionOverlap() {
  const line = rxElectronicLine("合成注射薬", {form: "5", unit: "袋", route: "intravenous", administration: "合成の投与方法"});
  const {h, grid, med, prior, field, done} = medicationCase([], true, [line]);
  try {
    await settle();
    const other = {...prior, lines: [structuredClone(line)]};
    const compare = () => med.compare(other, new Map([[other.prescription_id, other]]), () => true);
    const hint = () => med.panel.querySelector(".rx-med-hints").querySelector("button");
    const inputs = grid.rpOf(grid.rows()[0]).inputs;
    await compare();
    assert.ok(!hint());
    for (const [key, value, expected] of [["route", "subcutaneous", /旧指示.*静脈.*今回.*皮下/s],
      ["administration", "合成の別の方法", /旧指示.*合成の投与方法.*今回.*合成の別の方法/s]]) {
      inputs[key].value = value;
      await compare();
      assert.ok(hint(), key);
      hint().click();
      assert.match(content(med.panel.querySelector(".rx-med-pair")), expected);
      assert.equal(field("relation").value, "");
      button(med.panel, "やめる").click();
      inputs[key].value = line[key];
      await compare();
      assert.ok(!hint());
    }
    assert.equal(med.collect().medication_changes, undefined);
  } finally {done();}
}

const morningEvening = {code: "1012040400000000", name: "１日２回朝夕食後　服用", forms: ["1"], per_day: 2,
  timings: ["morning", "evening"]};
const morningNoon = {...morningEvening, code: "1012004400000000", name: "１日２回朝昼食後　服用", timings: ["morning", "noon"]};
const beforeBreakfast = {...RX_TEST_AM, code: "1011000100000000", name: "１日１回朝食前　服用", timings: ["morning"]};
const afterBreakfast = {...RX_TEST_AM, timings: ["morning"]};
const afterDinner = {...RX_TEST_AM, code: "1011040000000000", name: "１日１回夕食後　服用", timings: ["evening"]};
const drops = entry => rxElectronicLine("合成薬Ａ", {form: "4", entry, unit: "mL", days: 7});

const oralLiquid = rxElectronicLine("合成薬Ａ", {entry: afterBreakfast, unit: "mL"});

async function medicationTemporaryEntry(earlier = rxElectronicLine("合成薬Ａ", {timings: ["morning"]})) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const prior = rxPreviousRecord({issued_on: "2027-01-01", lines: [earlier],
    rp_numbers: [1], prep_groups: [], mixes: [], direction_masters: {[afterBreakfast.code]: afterBreakfast}});
  const {prescription_id, version, issued_on} = prior;
  const ref = {prescription_id, version, issued_on};
  h.answers[prescriptions] = {items: [prior], previous: [], more: false};
  h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([beforeBreakfast, afterBreakfast, afterDinner]);
  h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, body.values.prescription_kind === "temporary" ?
    {comparison_state: "temporary", medication_previous: ref} : {previous: ref});
  const form = h.run("rxForm")(1, null, () => {});
  document.body.append(form);
  try {
    await settle();
    h.type(form, "2027-01-06", form.querySelector('[name="issued_on"]'));
    h.type(form, prior.institution, form.querySelector('[name="institution"]'));
    h.type(form, prior.department, form.querySelector('[name="department"]'));
    const isDrops = earlier.direction.form === "4";
    const row = await rxFillLine(h, form, isDrops ? drops(afterDinner) :
      rxElectronicLine("合成薬Ａ", {entry: beforeBreakfast, unit: earlier.dosage.unit}));
    const med = form.grid.medication;
    const hint = () => med.panel.querySelector(".rx-med-hints").querySelector("button");
    const update = async (input, value) => {h.type(form, value, input); h.flush(); await settle();};
    const kind = form.querySelector('[name="prescription_kind"]');
    await update(kind, "temporary");
    if (isDrops) {
      assert.match(content(form.querySelector(".rx-outlook")), /臨時.*同じ薬の指示だけ/);
      assert.ok(!hint(), "morning and evening oral drops do not overlap");
      assert.deepEqual([...h.run("rxMedicationRows")(form.grid)[0].slots], ["evening"]);
      const daily = h.run("rxDoseProjection")(form.grid.displayRx()).rows[0];
      assert.equal(daily.reason, "内服滴剤");
      assert.ok(!daily.slots);
      assert.deepEqual([...form.grid.collect().lines[0].timings], []);
      await rxFillLine(h, form, drops(beforeBreakfast), row);
      await update(kind, "temporary");
    }
    assert.ok(hint(), "a morning dose before breakfast can overlap one after breakfast");
    hint().click();
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /旧指示.*朝食後.*今回.*朝食前/s);
    assert.equal(med.panel.querySelector('[name="med_relation"]').value, "");
    button(med.panel, "やめる").click();
    assert.equal(document.activeElement, row.inputs.drug_name);
    await rxFillLine(h, form, isDrops ? drops(afterBreakfast) : rxElectronicLine("合成薬Ａ", {unit: earlier.dosage.unit}), row);
    const days = form.grid.rpOf(row).inputs.days;
    await update(days, "07");
    assert.match(content(form.querySelector(".rx-outlook")), /臨時.*同じ薬の指示だけ/);
    assert.ok(!hint(), "the same course needs no decision when only the spelling differs");
    await update(days, "3");
    assert.ok(hint(), "day counts can differ before dates are known");
    await update(kind, "regular");
    assert.match(content(form.querySelector(".rx-outlook")), /薬剤・調製欄に変更なし/);
    assert.ok(!hint(), "an ordinary renewal can change the number of days");
    await update(kind, "temporary");
    assert.ok(hint(), "recheck the cached prior when switching back to temporary");
    if (earlier.dosage.unit === "mL") {
      await rxFillLine(h, form, isDrops ? oralLiquid : drops(afterBreakfast), row);
      row.amountCheck.click();
      await update(kind, "temporary");
      assert.match(content(form.querySelector(".rx-outlook")), /臨時.*同じ薬の指示だけ/);
      assert.ok(hint(), "1 mL per day and 1 mL in total require a comparison");
      hint().click();
      assert.match(content(med.panel.querySelector(".rx-med-pair")), isDrops ?
        /旧指示.*全量 1mL.*今回.*1日量 1mL/s : /旧指示.*1日量 1mL.*今回.*全量 1mL/s);
      assert.equal(med.panel.querySelector('[name="med_relation"]').value, "");
      button(med.panel, "やめる").click();
    }
    assert.equal(med.collect().medication_changes, undefined);
    assert.equal(h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function medicationTemporaryPreview() {
  const period = {started_on: "2027-01-07", ended_on: "2027-01-13"};
  const daily = rxElectronicLine("合成薬Ａ", {timings: ["morning"], ...period});
  const morningDrops = {...drops(afterBreakfast), ...period}, eveningDrops = {...drops(afterDinner), ...period};
  const asNeeded = rxElectronicLine("合成薬Ａ", {form: "2"});
  const spaced = {...daily, interval_days: 2, started_on: "2027-01-01"};
  const twice = (entry, started_on, ended_on) => rxElectronicLine("合成薬Ａ", {entry, amount: "6", interval_days: 2, started_on, ended_on});
  const injection = rxElectronicLine("合成注射薬", {form: "5", unit: "袋", route: "intravenous",
    started_on: "2027-01-01", ended_on: "2027-01-13"});
  const supplement = {...daily.direction, supplements: [{kind: "3", text: "隔日"}]};
  const unlisted = name => rxElectronicLine("合成薬Ａ", {entry: {code: "0X0XXXXXXXXX0000", name}, per_day: 1});
  const once = {...unlisted("合成用法"), ...period};
  const clock = text => rxElectronicLine("合成薬Ａ", {
    entry: {code: "1031Z00000000000", name: "１日１回決まった時刻に　服用", per_day: 1}, supplements: [{kind: "5", text}]});
  for (const [name, earlier, next, pattern] of [
    ["different code, same morning", daily, {...daily, usage: beforeBreakfast.name,
      direction: {...daily.direction, code: beforeBreakfast.code}}, /旧指示.*朝食後.*今回.*朝食前/s],
    ["daily to total", {...oralLiquid, ...period}, morningDrops, /旧指示.*1日量 1mL.*今回.*全量 1mL/s],
    ["total to daily", morningDrops, {...oralLiquid, ...period}, /旧指示.*全量 1mL.*今回.*1日量 1mL/s],
    ["different basis without a shared time", {...oralLiquid, ...period}, eveningDrops, null],
    ["drops without a shared time", morningDrops, eveningDrops, null],
    ["drops with a shared time", morningDrops, {...drops(beforeBreakfast), ...period}, /旧指示.*朝食後.*今回.*朝食前/s],
    ["old master edition", {...morningDrops, direction: {...morningDrops.direction, edition: "20200101"}},
      eveningDrops, /旧指示.*朝食後.*今回.*夕食後/s],
    ["inconsistent count", {...morningDrops, per_day: 2}, eveningDrops, /旧指示.*朝食後.*今回.*夕食後/s],
    ["unlisted directions", unlisted("合成指示 朝食前"), unlisted("合成指示 朝食後"), /旧指示.*朝食前.*今回.*朝食後/s],
    ["daily count only", once, {...once, per_day: 2}, /旧指示.*1日1回.*今回.*1日2回/s],
    ["same count without times", once, {...once}, null],
    ["never infer disjoint times from text", unlisted("合成指示 朝食後"), unlisted("合成指示 夕食後"), /旧指示.*朝食後.*今回.*夕食後/s],
    ["different clocks", clock("朝7時"), clock("朝9時"), /旧指示.*朝7時.*今回.*朝9時/s],
    ["same clock", clock("朝7時"), clock("朝7時"), null],
    ["start only", {...daily, started_on: "2027-01-06"}, daily, /旧指示.*2027-01-06.*今回.*2027-01-07/s],
    ["end only", {...daily, ended_on: "2027-01-14"}, daily, /旧指示.*2027-01-14.*今回.*2027-01-13/s],
    ["as-needed count only", {...asNeeded, times: 3}, asNeeded, /旧指示.*3回分.*今回.*5回分/s],
    ["interval only", spaced, daily, /旧指示.*間隔 2日.*今回/s],
    ["supplement only", {...daily, direction: supplement}, daily, /旧指示.*隔日.*今回/s],
    ["shared morning", twice(morningNoon, "2027-01-01", "2027-01-13"), twice(morningEvening, "2027-01-07", "2027-01-19"),
      /旧指示.*朝昼.*今回.*朝夕/s],
    ["route only", injection, {...injection, started_on: "2027-01-07", route: "subcutaneous"}, /旧指示.*静脈.*今回.*皮下/s],
    ["daily spelling", {...daily, interval_days: 1}, daily, null],
    ["no shared time", {...spaced, timings: ["evening"]}, daily, null],
    ["ended yesterday", {...spaced, days: 3, started_on: "2027-01-02", ended_on: "2027-01-06"}, daily, null],
    ["starts on last day", {...spaced, days: 4, ended_on: "2027-01-07"}, daily, /間隔 2日/],
  ]) {
    const {h, grid, med, form, field, prior, done} = medicationCase([], true, [next], {
      prescription_kind: "temporary", direction_masters: {[morningEvening.code]: morningEvening, [afterBreakfast.code]: afterBreakfast,
        [afterDinner.code]: afterDinner, [beforeBreakfast.code]: beforeBreakfast}});
    try {
      await settle();
      const old = {...prior, lines: [earlier], prescription_kind: "regular",
        direction_masters: {[morningNoon.code]: morningNoon, [afterBreakfast.code]: afterBreakfast}};
      const {prescription_id, version, issued_on} = old;
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
        comparison_state: "temporary", previous: null, medication_previous: {prescription_id, version, issued_on}});
      h.answers[prescriptions] = {items: [old]};
      h.type(form, next.dosage.amount, grid.rows()[0].inputs.amount);
      h.flush();
      await settle();
      assert.ok(h.reads.some(([path, p]) => path === prescriptions && p.id === prescription_id && p.patient === 1), name);
      assert.match(content(form.querySelector(".rx-outlook")), /臨時.*同じ薬の指示だけ/);
      const hint = med.panel.querySelector(".rx-med-hints").querySelector("button");
      assert.equal(!!hint, !!pattern, name);
      if (hint) {
        hint.click();
        assert.equal(document.activeElement, field("previous"));
        assert.equal(field("previous").value, JSON.stringify({prescription_id, version, position: 1}));
        assert.equal(field("relation").value, "");
        assert.match(content(med.panel.querySelector(".rx-med-pair")), pattern);
        button(med.panel, "やめる").click();
        assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
      }
      assert.equal(med.collect().medication_changes, undefined);
      assert.equal(h.updated().length, 0);
    } finally {done();}
  }
}

async function medicationMasterTimings() {
  const evening = morningEvening, noon = morningNoon;
  for (const spacing of [{}, {interval_days: 2}, {supplements: [{kind: "3", text: "隔日"}]}]) {
    const line = rxElectronicLine("合成薬Ａ", {entry: evening, amount: "6", ...spacing,
      started_on: "2027-01-07", ended_on: spacing.interval_days ? "2027-01-19" : "2027-01-13"});
    const {h, grid, med, prior, field, done} = medicationCase([], true, [line], {direction_masters: {[evening.code]: evening}});
    try {
      await settle();
      if (Object.keys(spacing).length) {
        const projected = h.run("rxDoseProjection")(grid.displayRx()).rows[0];
        assert.equal(projected.reason, "隔日・間隔指定");
        assert.ok(!projected.slots, "an interval is never presented as a daily course");
      }
      assert.deepEqual([...h.run("rxMedicationRows")(grid)[0].slots], evening.timings);
      for (const [name, entry, timings, expected] of [
        ["different master times with one shared time", noon, [], true],
        ["same master times", evening, [], false],
        ["matching explicit times override the other master", noon, ["evening", "morning"], false],
        ["no shared time", noon, ["noon", "bedtime"], false],
      ]) {
        const earlier = rxElectronicLine("合成薬Ａ", {entry, amount: "6", timings, ...spacing,
          started_on: "2027-01-01", ended_on: spacing.interval_days ? "2027-01-13" : "2027-01-07"});
        const other = {...prior, lines: [earlier], direction_masters: {[entry.code]: entry}};
        const before = structuredClone(other);
        await med.compare(other, new Map([[other.prescription_id, other]]), () => true);
        const match = med.panel.querySelector(".rx-med-hints").querySelector("button");
        assert.equal(!!match, expected, name);
        if (match) {
          match.click();
          assert.match(content(med.panel.querySelector(".rx-med-pair")), /旧指示.*朝昼.*今回.*朝夕/s);
          assert.equal(field("relation").value, "");
          button(med.panel, "やめる").click();
        }
        assert.deepEqual(other, before);
        assert.deepEqual([...grid.collect().lines[0].timings], []);
        assert.equal(med.collect().medication_changes, undefined);
      }
    } finally {done();}
  }
}

async function medicationPortionSpelling() {
  const line = rxElectronicLine("合成薬Ａ", {entry: RX_TEST_MEALS, timings: ["evening", "morning", "noon"],
    amount: "6", portions: ["1", "2", "3"], portion_codes: ["C1", "", "C3"]});
  const {h, form, grid, med, rx, submit, done} = medicationCase([medPlan], true, [line]);
  try {
    await settle();
    const first = grid.rows()[0].portions[0], original = structuredClone(line);
    h.type(form, "０１．００", first);
    med.targets()[0].click();
    await settle();
    const coded = /０１．００錠（時点コード C1）・2錠（時点コード 空欄）・3錠（時点コード C3）/;
    assert.match(content(med.panel.querySelector(".rx-med-pair")), coded);
    button(med.panel, "やめる").click();
    const view = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    view("dose");
    assert.match(content(form.querySelector(".rx-view-body")), coded);
    view("order");
    h.writes["pharmacy/prescription.preview"] = request => rxChecked(request, {
      lines: rx.lines, medication_changes: request.values.medication_changes});
    h.review(() => false);
    await submit();
    const entry = h.reviews[0].controls.find(node => node.className === "rx-change-entry");
    assert.match(content(entry), /1錠（時点コード C1）・2錠（時点コード 空欄）・3錠（時点コード C3）/);
    assert.equal(first.value, "０１．００");
    assert.equal(grid.collect().lines[0].portion_codes, undefined);
    assert.deepEqual(JSON.parse(JSON.stringify(med.collect())), {medication_changes: [medPlan]});
    for (const amount of ["1.01", "1e0", "①", ""]) {
      h.type(form, amount, first);
      view("dose");
      assert.doesNotMatch(content(form.querySelector(".rx-view-body")), /時点コード/);
      view("order");
      assert.equal(med.collect().medication_changes[0], null, amount);
    }
    assert.deepEqual(line, original);
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

async function medicationOverlapTimings() {
  const meals = ["morning", "noon", "evening"], stored = [...meals].sort();
  const portions = ["1", "2", "3"], codes = ["C1", "", "C3"];
  const line = rxElectronicLine("合成薬Ａ", {entry: RX_TEST_MEALS, timings: stored, amount: "6", portions, portion_codes: codes});
  const {h, form, grid, med, prior, done} = medicationCase([], true, [line]);
  try {
    await settle();
    h.type(form, "０１．００", grid.rows()[0].portions[0]);
    for (const [name, changes, expected] of [
      ["stored order", {}, false],
      ["display order", {timings: meals}, false],
      ["same amounts", {dosage: {...line.dosage, portions: ["1.0", "２.０", "3"]}}, false],
      ["different time", {timings: ["bedtime", "morning", "noon"]}, true],
      ["different portions", {dosage: {...line.dosage, portions: ["3", "2", "1"]}}, true],
      ["different portion codes", {portion_codes: ["C1", "C3", ""]}, true],
      ["non-overlapping", {timings: ["bedtime"], per_day: 1}, false],
    ]) {
      const other = {...prior, lines: [{...line, ...changes}]};
      const original = JSON.stringify(other);
      await med.compare(other, new Map([[other.prescription_id, other]]), () => true);
      assert.equal(!!med.panel.querySelector(".rx-med-hints").querySelector("button"), expected, name);
      assert.equal(JSON.stringify(other), original);
      assert.deepEqual(Array.from(grid.collect().lines[0].timings), meals);
      assert.equal(grid.rows()[0].portions[0].value, "０１．００");
      assert.equal(med.collect().medication_changes, undefined);
    }
  } finally {done();}
}

async function medicationOverlapTargets() {
  const lines = Array.from({length: 60}, (_, i) =>
    rxElectronicLine("見本薬" + (i + 1), {rp_no: 1 + Math.floor(i / 4), timings: ["morning"]}));
  const small = medicationCase([], true, lines.slice(0, 4));
  try {
    await settle();
    const {med, prior} = small;
    const hints = med.panel.querySelector(".rx-med-hints");
    const buttons = hints.querySelectorAll("button");
    assert.equal(buttons.length, 3);
    buttons[1].focus();
    const compare = () => med.compare(prior, new Map([[prior.prescription_id, prior]]), () => true);
    await compare();
    assert.equal(hints.querySelectorAll("button").length, 4);
    assert.ok(hints.querySelector("details").open);
    assert.equal(document.activeElement, hints.querySelectorAll("button")[2]);
    await med.compare(null, new Map(), () => true);
    assert.equal(document.activeElement, hints.querySelectorAll("button")[1]);
    const outside = small.grid.rows()[0].inputs.drug_name;
    outside.focus();
    await compare();
    assert.equal(document.activeElement, outside);
    assert.ok(!hints.querySelector("details").open);
  } finally {small.done();}
  const {med, grid, field, done} = medicationCase([], true, lines);
  try {
    await settle();
    const hints = med.panel.querySelector(".rx-med-hints");
    const disclosure = hints.querySelector("details");
    assert.ok(!disclosure.open);
    assert.equal(disclosure.querySelector("summary").textContent, "同じ薬の指示を照合　59行");
    disclosure.open = true;
    assert.equal(med.collect().medication_changes, undefined);
    const targets = disclosure.querySelector(".rx-med-targets");
    assert.equal(targets.getAttribute("aria-label"), "同じ薬の指示を照合　59行");
    const actions = targets.querySelectorAll("button");
    assert.equal(actions.length, 59);
    assert.equal(actions[0].textContent, "2行目 見本薬2");
    assert.equal(actions[58].getAttribute("aria-label"), "60行目 見本薬60　同じ薬の指示を照合");
    actions[58].click();
    assert.equal(document.activeElement, field("previous"));
    assert.equal(field("relation").value, "");
    button(med.panel, "やめる").click();
    assert.equal(document.activeElement, grid.rows()[59].inputs.drug_name);
    assert.equal(med.collect().medication_changes, undefined);
  } finally {done();}
}

async function medicationOverlap() {
  const {h, grid, med, form, field, set, prior, done} = medicationCase([]);
  try {
    await settle();
    const compare = async amount => {
      h.type(form, amount, grid.rows()[0].inputs.amount);
      h.flush();
      await settle();
    };
    let version = 1;
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
      previous: {prescription_id: prior.prescription_id, version, issued_on: prior.issued_on}});
    h.answers[prescriptions] = {items: [{...prior, version, lines: [{...prior.lines[0], drug_code: "690000099"}]}]};
    await compare("4");
    assert.equal(med.panel.querySelector(".rx-med-hints").children.length, 0, "a name alone never identifies a product");
    version = prior.version;
    h.answers[prescriptions] = {items: [{...prior, version: 3}]};
    await compare("5");
    assert.match(content(med.panel), /前回の薬を照合できません/);
    let resolve;
    h.answers[prescriptions] = () => new Promise(done => {resolve = done;});
    await compare("6");
    h.answers[prescriptions] = {items: [prior]};
    h.type(form, "０２．００", grid.rows()[0].inputs.amount);
    await med.compare(prior, new Map([[prior.prescription_id, prior]]), () => true);
    assert.equal(med.panel.querySelector(".rx-med-hints").children.length, 0, "a spelling change alone is not an overlap");
    await compare("3");
    resolve({items: [{...prior, patient_id: 2}]});
    await settle();
    assert.doesNotMatch(content(med.panel), /前回の薬を照合できません/);
    assert.ok(h.reads.some(([path, p]) => path === prescriptions && p.id === 31 && p.patient === 1));
    const match = med.panel.querySelector(".rx-med-hints").querySelector("button");
    assert.ok(match);
    assert.equal(med.collect().medication_changes, undefined);
    match.click();
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /旧指示.*2カプセル.*今回.*3カプセル/s);
    assert.equal(field("role").value, "");
    assert.equal(field("relation").value, "");
    set({role: "bridge", relation: "add", evidence: "prescription", confirmation: "confirmed", starts_on: "2027-01-06"});
    h.type(form, "合成薬Ｃ", grid.rows()[0].inputs.drug_name);
    button(form, "変更を反映").click();
    assert.equal(med.collect().medication_changes, undefined, "an editor cannot bind a replacement row");
    button(form, "やめる").click();
    button(form, "中止・休止を指定").click();
    set({previous: JSON.stringify({position: 2}), relation: "stop", starts_on: "2027-01-06",
      ends_on: "2027-01-07", evidence: "prescription", confirmation: "confirmed"});
    button(form, "変更を反映").click();
    assert.equal(document.activeElement, field("ends_on"));
    set({ends_on: ""});
    button(form, "変更を反映").click();
    const [a, b] = grid.rows();
    a.before(b);
    assert.deepEqual(JSON.parse(JSON.stringify(med.collect().medication_changes)), [{relation: "stop", previous: {position: 1},
      starts_on: "2027-01-06", evidence: "prescription", confirmation: "confirmed", timings: []}]);
  } finally {done();}
}

const transfer = {relation: "care_transfer", position: 1, starts_on: "2027-01-20",
  timings: [], confirmation: "confirmed", evidence: "pharmacist"};

async function medicationTransfer() {
  const same = rxElectronicLine("合成錠Ａ", {timings: ["morning"]});
  const {h, form, grid, med, set, field, submit, done} = medicationCase([], true, [same, {...same, drug_code: "690000002"}]);
  try {
    await settle();
    const [a, b] = grid.rows();
    med.open(a);
    assert.equal(field("role").value, "");
    set({previous: JSON.stringify({position: 2}), starts_on: "2027-01-01", relation: "switch", role: "care_transfer"});
    assert.equal(field("transfer_on").value, "", "a different instruction cannot supply the effective date");
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /対象薬.*合成錠Ａ.*1行目/s);
    assert.doesNotMatch(content(med.panel.querySelector(".rx-med-pair")), /旧指示|2行目/);
    button(form, "変更を反映").click();
    assert.equal(document.activeElement, field("transfer_on"));
    assert.equal(field("transfer_on").getAttribute("aria-invalid"), "true");
    assert.equal(med.collect().medication_changes, undefined);
    set({transfer_on: transfer.starts_on});
    button(form, "変更を反映").click();
    assert.equal(document.activeElement, med.targets()[0]);
    assert.deepEqual(structuredClone(med.collect()), {medication_changes: [transfer]});
    a.before(b);
    grid.edited();
    assert.deepEqual(structuredClone(med.collect()), {medication_changes: [{...transfer, position: 2}]});
    med.open(a);
    set({role: "care_transfer", transfer_on: transfer.starts_on});
    button(form, "変更を反映").click();
    assert.match(content(med.panel), /指定済みの変更/);
    button(med.panel, "やめる").click();
    await submit();
    assert.equal(h.updated().length, 1);
    const sent = h.updated()[0][1].values;
    assert.equal(sent.lines[1].drug_code, same.drug_code);
    assert.deepEqual(sent.medication_changes, [{...transfer, position: 2}]);
    assert.equal(sent.medication_withdrawals, undefined);
    const review = h.reviews[0].controls.map(content).join(" ");
    assert.match(review, /転院（次回要確認）.*発効日 2027-01-20.*薬剤師が指定.*対象薬.*2行目/s);
  } finally {done();}
}

async function medicationTransferPeriod() {
  const drug = rxElectronicLine("合成薬Ａ", {rp_no: 1, days: 28, timings: ["morning"]});
  const second = {...drug, rp_no: 2, days: 14};
  const {h, form, grid, med, field, set, submit, done} =
    medicationCase([transfer], true, [drug, {...second, drug_code: "690000002"}]);
  try {
    await settle();
    const first = grid.rps()[0].inputs;
    h.type(form, "21", first.days);
    h.type(form, "2027-01-12", first.started_on);
    assert.deepEqual(structuredClone(med.collect().medication_changes), [transfer]);
    med.targets()[0].click();
    assert.equal(field("transfer_on").value, transfer.starts_on);
    assert.match(content(med.panel.querySelector(".rx-med-pair")), /21日/);
    set({transfer_on: "2027-01-23"});
    button(med.panel, "訂正して反映").click();
    med.targets()[0].click();
    button(med.panel, "この訂正を取り消す").click();
    assert.deepEqual(structuredClone(med.collect().medication_changes), [transfer]);
    h.type(form, "9", grid.rows()[0].inputs.amount);
    assert.equal(med.collect().medication_changes[0], null);
    await submit();
    assert.equal(h.updated().length, 0);
  } finally {done();}
  for (const [items, lines] of [[[transfer], [drug, second]], [[medPlan], [drug]]]) {
    const test = medicationCase(items, true, lines);
    try {
      await settle();
      test.h.type(test.form, "21", test.grid.rps()[0].inputs.days);
      assert.equal(test.med.collect().medication_changes[0], null);
      await test.submit();
      assert.equal(test.h.updated().length, 0);
    } finally {test.done();}
  }
}

async function medicationTransferCorrection() {
  const {h, form, grid, med, set, field, submit, done} = medicationCase([transfer]);
  try {
    await settle();
    med.targets()[0].click();
    assert.equal(document.activeElement, field("transfer_on"));
    assert.equal(field("transfer_on").value, transfer.starts_on);
    assert.equal(field("previous"), null);
    assert.equal(field("role"), null);
    set({transfer_on: "2027-01-22"});
    button(form, "訂正して反映").click();
    assert.deepEqual(structuredClone(med.collect()), {medication_changes: [{...transfer, starts_on: "2027-01-22"}],
      medication_withdrawals: [{number: 1, reason: "correction"}]});
    med.targets()[0].click();
    button(form, "この訂正を取り消す").click();
    assert.deepEqual(structuredClone(med.collect()), {medication_changes: [transfer]});
    med.targets()[0].click();
    button(form, "この変更を撤回").click();
    assert.deepEqual(structuredClone(med.collect()), {medication_changes: [], medication_withdrawals: [{number: 1, reason: "withdrawn"}]});
    button(form, "変更1の撤回を取り消す").click();
    grid.removeRow(grid.rows()[0]);
    await submit();
    assert.equal(h.updated().length, 0);
    assert.equal(med.collect().medication_changes[0], null);
    med.targets()[0].click();
    await settle();
    assert.equal(field("transfer_on"), null);
    assert.match(content(med.panel), /対象薬.*合成薬Ａ/s);
    button(form, "対象違いで撤回").click();
    await submit();
    const sent = h.updated()[0][1].values;
    assert.deepEqual(sent.medication_changes, []);
    assert.deepEqual(sent.medication_withdrawals, [{number: 1, reason: "wrong_target"}]);
    assert.equal(sent.lines[0].drug_name, "合成薬Ｂ");
  } finally {done();}
}

async function medicationTransferRestore(otherRow) {
  const same = rxElectronicLine("合成錠Ａ", {timings: ["morning"]});
  const {h, form, med, grid, set, field, submit, done} = medicationCase([transfer], true,
    [same, {...same, drug_code: "690000002"}]);
  try {
    await settle();
    const [a, b] = grid.rows();
    med.targets()[0].click();
    button(form, "この変更を撤回").click();
    const stale = button(form, "変更1の撤回を取り消す");
    med.open(otherRow ? b : a);
    set({role: "care_transfer", transfer_on: "2027-01-23"});
    button(form, "変更を反映").click();
    a.before(b);
    grid.edited();
    const added = {...transfer, starts_on: "2027-01-23", position: otherRow ? 1 : 2};
    const pending = {medication_changes: [added], medication_withdrawals: [{number: 1, reason: "withdrawn"}]};
    stale.click();
    assert.deepEqual(structuredClone(med.collect()), pending);
    button(form, "変更1の撤回を取り消す").click();
    if (!otherRow) {
      assert.deepEqual(structuredClone(med.collect()), pending);
      const notice = med.panel.querySelector(".rx-med-list").querySelector(".hc-caution");
      assert.equal(notice.getAttribute("role"), "alert");
      assert.ok(document.activeElement === notice);
      assert.match(content(notice), /2行目.*2027-01-23.*この変更を外す.*撤回を取り消し/s);
      med.targets()[0].click();
      assert.equal(field("transfer_on").value, added.starts_on);
      button(form, "この変更を外す").click();
      button(form, "変更1の撤回を取り消す").click();
    }
    const restored = {...transfer, position: 2};
    const expected = {medication_changes: otherRow ? [restored, added] : [restored]};
    assert.deepEqual(structuredClone(med.collect()), expected);
    assert.equal(document.activeElement, med.targets()[0]);
    assert.doesNotMatch(content(med.panel), /この変更を外す|取り消す/);
    med.targets()[0].click();
    set({transfer_on: "2027-01-25"});
    button(form, "訂正して反映").click();
    button(form, "変更1の訂正を取り消す").click();
    assert.deepEqual(structuredClone(med.collect()), expected);
    await submit();
    assert.deepEqual(h.updated()[0][1].values.medication_changes, expected.medication_changes);
    assert.equal(h.updated()[0][1].values.medication_withdrawals, undefined);
  } finally {done();}
}

async function medicationTransferRestoreScope() {
  const {h, form, med, grid, rx, done} = medicationCase([transfer]);
  try {
    await settle();
    med.targets()[0].click();
    button(form, "対象違いで撤回").click();
    const undo = button(form, "変更1の対象違いを取り消す");
    const pending = {medication_changes: [], medication_withdrawals: [{number: 1, reason: "wrong_target"}]};
    for (const [owner, key, value] of [[rx, "version", rx.version + 1], [h.model.staff[0], "qualifications", ["core.clerk"]],
      [h.model, "resident", false], [form, "actorTurn", form.actorTurn + 1]]) {
      const old = owner[key];
      owner[key] = value;
      undo.click();
      assert.deepEqual(structuredClone(med.collect()), pending, key);
      owner[key] = old;
    }
    grid.removeRow(grid.rows()[0]);
    button(form, "変更1の対象違いを取り消す").click();
    assert.match(content(med.panel), /対象薬が変わりました/);
    assert.deepEqual(structuredClone(med.collect()), pending);
    assert.equal(h.updated().length, 0);
  } finally {done();}
}

async function medicationTransferScope() {
  for (const clerk of [false, true]) {
    const {h, grid, med, set, field, form, submit, done} = medicationCase(clerk ? [transfer] : [], !clerk);
    try {
      await settle();
      med.open(grid.rows()[1]);
      if (clerk) {
        assert.ok(!field("role").options.some(o => o.value === "care_transfer"));
        button(med.panel, "やめる").click();
        med.targets()[0].click();
        await settle();
        assert.match(content(med.panel), /薬剤師の確定権限/);
        assert.equal(field("transfer_on"), null);
        assert.doesNotMatch(content(med.panel), /訂正して反映|この変更を撤回/);
        button(med.panel, "やめる").click();
        assert.equal(med.canSubmit(), false);
        await submit();
      } else {
        set({role: "care_transfer", transfer_on: transfer.starts_on});
        h.model.staff[0].qualifications = ["core.clerk"];
        button(med.panel, "変更を反映").click();
        assert.equal(med.collect().medication_changes, undefined);
        assert.match(content(med.panel), /権限が変わりました/);
      }
      assert.equal(h.updated().length, 0);
    } finally {done();}
  }
}

async function medicationTransferHistory() {
  const {h, rx, detail, done} = medicationCase([transfer]);
  const view = h.run("rxReadView")(rx);
  document.body.append(view);
  try {
    h.answers[prescriptions] = p => {
      const page = detail(p.on);
      page.events[0].timings = Object.fromEntries(["waking", "morning", "noon", "evening", "bedtime"]
        .map(slot => [slot, {state: "unaffected", applies: "none"}]));
      return page;
    };
    const note = view.querySelector(".rx-med-note");
    assert.match(content(note), /1行目.*合成薬Ａ.*転院（次回要確認）.*発効日 2027-01-20.*薬剤師が指定/s);
    const panel = view.querySelector(".rx-med-details");
    await open(panel);
    assert.match(content(panel), /朝.*対象外.*該当なし.*記録時の指示.*転院（次回要確認）.*発効日 2027-01-20.*対象薬.*合成薬Ａ/s);
    assert.doesNotMatch(content(panel), /指示不明|関係不明|根拠不明|旧指示|中止|複製|薬の役割|未取得|再開待ち/);
    assert.ok(!panel.querySelector(".rx-change-entry").querySelector(".hc-caution"));
    // Only the dated copy check decides which rows to hold, not the presence of a saved transfer.
    const row = (i, status, reasons) => ({status, position: i + 1, line: rx.lines[i],
      checks: [{status, timing: "morning", reasons}]});
    const exceptions = h.run("rxRegularExceptions");
    const eligible = row(0, "eligible", []);
    assert.equal(exceptions({...rx, issues: [], rows: [eligible]}).length, 0);
    const held = row(0, "review", ["care_transfer"]);
    assert.deepEqual(Array.from(exceptions({...rx, issues: [], rows: [held, row(1, "eligible", [])]})),
      ["保留　元の1行目 合成薬Ａ（転院のため次回要確認）"]);
    held.transfer_on = "2027-01-20";
    held.checks.push({...held.checks[0], timing: "evening"});
    const transferNotice = () => exceptions({...rx, issues: [], rows: [held, row(1, "eligible", [])]}).join(" ");
    assert.doesNotMatch(transferNotice(), /発効日|薬剤師が指定/);
    held.transfer_evidence = "pharmacist";
    assert.equal(transferNotice(), "保留　元の1行目 合成薬Ａ（転院のため次回要確認　発効日 2027-01-20　薬剤師が指定）");
    held.transfer_on = "2027-02-30";
    assert.doesNotMatch(transferNotice(), /発効日|薬剤師が指定/);
    for (const bad of [{starts_on: "2027-02-30"}, {evidence: null}, {confirmation: "pending"}]) {
      assert.doesNotMatch(h.run("rxMedicationTerms")({relation: "care_transfer", starts_on: "2027-01-20",
        evidence: "pharmacist", confirmation: "confirmed", ...bad}), /発効日|薬剤師が指定/);
    }
    assert.deepEqual(Array.from(exceptions({...rx, issues: [], rows: [row(0, "excluded", ["temporary"]), row(1, "excluded", ["stop"])]})),
      ["除外　元の1行目 合成薬Ａ（臨時薬）", "除外　元の2行目 合成薬Ｂ（中止）"]);
    assert.deepEqual(h.posts, []);
  } finally {view.remove(); done();}
}

async function medicationTransferOutlook(inherited = false) {
  const {h, form, done} = medicationCase(inherited ? [] : [transfer]);
  try {
    await settle();
    const preview = h.writes["pharmacy/prescription.preview"];
    let override = {};
    h.writes["pharmacy/prescription.preview"] = body => {
      const result = preview(body);
      if (body.next_regular_outlook) {
        const view = rxOutlookReply(body);
        view.current[0].text = "今回の朝は一包化。次回は要確認";
        Object.assign(view.details[0], {label: "次回要確認", classification: "needs_recheck_next",
          reasons: ["care_transfer"], transfer_on: transfer.starts_on, transfer_evidence: "pharmacist"}, override);
        result.data.next_regular_outlook = view;
      }
      return result;
    };
    const outlook = form.querySelector(".rx-next-regular");
    await open(outlook);
    assert.match(content(outlook), /合成薬Ａ.*次回要確認.*今回の朝は一包化.*転院（発効日 2027-01-20、薬剤師が指定）.*合成薬Ｂ.*次回に照合する/s);
    assert.doesNotMatch(content(outlook), /中止|今回で終了|次回は要確認|根拠を確認してください/);
    const invalid = [{transfer_evidence: undefined}, {transfer_evidence: "prescription"},
      {transfer_on: "2027-02-30"}, {position: 2}];
    if (!inherited) invalid.push({transfer_on: "2027-01-21"});
    for (override of invalid) {
      await open(outlook);
      assert.match(content(outlook), /見通しを取得できません/);
      assert.doesNotMatch(content(outlook), /転院|発効日|薬剤師が指定/);
    }
    assert.equal(h.updated().length, 0);
  } finally {done();}
}


async function medicationWithdrawalLeaveReview() {
  const {h, form, med, done} = medicationCase();
  try {
    await settle();
    assert.equal(form.leaveReview(), null);
    med.targets()[0].click();
    button(form, "この変更を撤回").click();
    const review = form.leaveReview();
    assert.equal(review.fields[0][1], "薬ごとの変更1項目");
    assert.match(content(review.controls[0]), /薬ごとの変更の撤回/);
    let left = false;
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.match(document.activeElement.textContent, /変更1の撤回を取り消す/);
    document.activeElement.click();
    assert.equal(form.leaveReview(), null);
  } finally {done();}
}

module.exports = [
  whenPharmacy(collected("1871 転院を明示した薬だけを並べ替え後の行と発効日で登録する", medicationTransfer)),
  whenPharmacy(collected("1871 転院の発効日を訂正し、対象を失った指定は別の薬へ移さず撤回する", medicationTransferCorrection)),
  whenPharmacy(collected("1871 日数・期間の訂正後も一意な薬の転院だけを保持する", medicationTransferPeriod)),
  whenPharmacy(collected("1871 撤回後に同じ行へ加えた転院の指定を残し、元に戻す手順を示す", () => medicationTransferRestore(false))),
  whenPharmacy(collected("1871 別行の同名薬の転院を残して元の指定に戻す", () => medicationTransferRestore(true))),
  whenPharmacy(collected("1871 転院の撤回を取り消す前に版・権限・画面・対象を照合する", medicationTransferRestoreScope)),
  whenPharmacy(collected("1871 事務と権限変更後の転院の指定・訂正を防ぐ", medicationTransferScope)),
  whenPharmacy(collected("1871 転院は服用時点に影響せず、前回の定期で保留の指定がある行だけに理由を示す", medicationTransferHistory)),
  whenPharmacy(collected("1871 転院の発効日と根拠を次回要確認の薬にだけ示す", medicationTransferOutlook)),
  whenPharmacy(collected("1871 写し元の薬に対して取得できた転院の根拠を表示する", () => medicationTransferOutlook(true))),
  whenPharmacy(collected("1793 薬剤師の訂正と未入力を別に示し、対象と一覧を往復する", medicationCorrectionNotice)),
  whenPharmacy(collected("1793 前回との比較を保留した理由を訂正権限と未入力に応じて示す", medicationCorrectionPreview)),
  whenPharmacy(collected("1793 訂正が必要な薬を今回の行だけで検索し、並べ替え後も同じ変更を示す", medicationCorrectionSearch)),
  whenPharmacy(collected("1793 同じ処方の新旧2薬から一つの変更を開き、検索結果へ戻る", medicationCorrectionFinder)),
  whenPharmacy(collected("1793 確定権限に応じて確認済みの変更と理由付きの変更を区別する", medicationCorrectionAuthority)),
  whenPharmacy(collected("1793 薬の変更を閉じて比較した後もその薬の操作に戻る", medicationReturnAfterEdit)),
  whenPharmacy(collected("1760 reopen a saved reason without withdrawing the unchanged judgment", medicationRetainedReason)),
  whenPharmacy(collected("1760 retain a start reason without a previous prescription", medicationStartReason)),
  whenPharmacy(collected("1760 a late original cannot reset an edited, cleared or switched reason", medicationLateOriginal)),
  whenPharmacy(collected("1760 resume a lookup that needed the old row without restoring a cleared selection", medicationWaitingForRow)),
  whenPharmacy(collected("1760 only the initial lookup restores the saved reason and stale replies are ignored", medicationReasonLookupOrder)),
  whenPharmacy(collected("1760 only a current reason can support a revised or new judgment", medicationReasonCorrection)),
  whenPharmacy(collected("1760 never restore a withdrawn or unavailable reason", medicationInvalidReason)),
  whenPharmacy(collected("1760 preserve a registered total across dose spellings and reject changed or ambiguous amounts", medicationDoseBinding)),
  whenPharmacy(collected("1760 compare fractional single doses, units and conversion at preview precision", medicationDoseDetails)),
  whenPharmacy(collected("1760 distinguish the retained paper row from a deleted row in an earlier edition", medicationPaperEdition)),
  whenPharmacy(collected("1760 use the reviewed dosage when counting repeated courses", medicationEquivalentDoses)),
  whenPharmacy(collected("1760 compare repeated courses by edition, occurrence and layout", medicationDuplicateEdition)),
  whenPharmacy(collected("1760 correct only the reviewed change while comparison arrives", medicationReviewComparison)),
  whenPharmacy(collected("1760 stop a removed dose or use an exact earlier-to-current reason", medicationPriorEdition)),
  whenPharmacy(collected("1760 recheck a reason before confirming the saved periods", medicationPeriodReason)),
  whenPharmacy(collected("1760 recheck the previous edition before and during period confirmation", medicationPeriodPrevious)),
  whenPharmacy(collected("1760 recheck the previous line kept in the same prescription before confirmation", medicationPeriodLocalTiming)),
  whenPharmacy(collected("1760 new temporary prescriptions compare official directions and course length separately from regular renewals", medicationTemporaryEntry)),
  whenPharmacy(collected("1760 compare daily and total amounts for a new temporary prescription", () => medicationTemporaryEntry(oralLiquid))),
  whenPharmacy(collected("1760 compare oral drops by their times without adding them to the daily table", () => medicationTemporaryEntry(drops(afterBreakfast)))),
  whenPharmacy(collected("1760 temporary preview offers a separate reference only for overlapping changed directions", medicationTemporaryPreview)),
  whenPharmacy(collected("1760 compare changed injection routes and methods on the same row", medicationInjectionOverlap)),
  whenPharmacy(collected("1760 retain the injection route and method through each review", medicationInjection)),
  whenPharmacy(collected("1760 an explicit resumption uses only an exact current reason pair", medicationReasonPair)),
  whenPharmacy(collected("照合候補の件数と対象を示し、末尾の薬に戻る", medicationOverlapTargets)),
  whenPharmacy(collected("1760 product overlap offers comparison only, stop follows the old row", medicationOverlap)),
  whenPharmacy(collected("1760 compare timing sets but keep portions and their codes in order", medicationOverlapTimings)),
  whenPharmacy(collected("1760 compare times resolved by the display master without recording them", medicationMasterTimings)),
  whenPharmacy(collected("1760 keep ordered portion codes across equivalent dose spellings", medicationPortionSpelling)),
  whenPharmacy(collected("1760 show an old-only hold beside the saved timing table before confirming periods", medicationPeriodReview)),
  whenPharmacy(collected("1731 薬の変更を編集中は表から別の指示を開かない", medicationEditorBlocksJump)),
  whenPharmacy(collected("1760 correct a total to an addition and review the exact pair", medicationCorrection)),
  whenPharmacy(collected("1754 訂正後の服用期間と薬ごとの解除の注意をそろえる", medicationPeriodNotice)),
  whenPharmacy(collected("1760 restore a registered decision without a correction or withdrawal", medicationCorrectionUndo)),
  whenPharmacy(collected("1760 undo only the matching correction across row moves and removals", medicationCorrectionTargets)),
  whenPharmacy(collected("1760 preserve both rows across reordering and require explicit withdrawal", medicationBinding)),
  whenPharmacy(collected("1760 unresolved instruction and old-only hold stay separate", medicationFromMenu)),
  whenPharmacy(collected("1760 day and edition specific timing history", medicationHistory)),
  whenPharmacy(collected("1760 reject a changed echo, stale rows and stale patient reads", medicationGuard)),
  whenPharmacy(collected("1596 a denied impact retires its reason and original", deniedImpact)),
  whenPharmacy(collected("1596 compare and review topical sites", applicationSite)),
  whenPharmacy(collected("1596 compare lines and return from the exact original", originalReturn)),
  whenPharmacy(collected("1596 withdraw only the selected historical reason", withdrawPastReason)),
  whenPharmacy(collected("1596 exact prior line, observation and quote", pastReason)),
  whenPharmacy(collected("1596 original wording and pharmacist handoff", editReason)),
  whenPharmacy(collected("1989 withdrawal is one outside-draft item and undoing it clears the review", medicationWithdrawalLeaveReview)),
];
