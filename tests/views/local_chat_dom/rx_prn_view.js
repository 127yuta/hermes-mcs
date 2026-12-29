"use strict";
const assert = require("node:assert/strict");
const {document, content, settle} = require("./runtime");
const {RX_TEST_PRN, rxElectronicLine, rxWorkspaceHarness, rxChecked} = require("./rx_support");
const {whenPharmacy, collected} = require("./registry");

const drug = "合成同名散 5mg";
const prn = (fields = {}) => rxElectronicLine(drug, {form: "2", amount: "2", unit: "包", times: 10, ...fields});
const schedule = (number, value, fields = {}) => ({kind: "schedule", status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "line", number}], value: {pattern: "prn_conditional", ...value}, ...fields});
const limits = {condition: "疼痛時", max_times: 5, max_per_day: 3, min_interval_hours: 6};

function checkPrnProjection() {
  const h = rxWorkspaceHarness();
  try {
    const long = "合成の長い条件を末尾まで確認する".repeat(6);
    const rx = {patient_id: 1, prescription_id: 3, version: 2,
      lines: [rxElectronicLine(drug, {timings: ["morning"]}), rxElectronicLine(drug, {rp_no: 2, days: 3, timings: ["morning"]}),
        prn({rp_no: 3, pack_exclusion: "light"}), prn({rp_no: 4, times: 5}),
        prn({rp_no: 4, times: 5, amount: "0.50", unit: "g", potency: "2"}),
        rxElectronicLine(drug, {rp_no: 5, form: "5", unit: "本"}),
        rxElectronicLine(drug, {rp_no: 6, form: "1", interval_days: 2, times: 4})],
      unverified_products: [3], instructions: [
        schedule(3, limits, {ends_on: "2026-12-03", timings: ["evening"]}),
        schedule(4, {...limits, condition: long + "左側"}, {starts_on: "2026-12-01", ends_on: "2026-12-10",
          targets: [{scope: "rp", number: 4}], origin: {kind: "prescription", id: 791, version: 9}}),
        schedule(4, {condition: long + "右側", max_per_day: 1, min_interval_hours: 24, start_basis: "specified_date",
          quantity: {amount: "1/2", unit: "g", meaning: "single", basis: "product"}},
          {starts_on: "2026-12-11", origin: {kind: "dispensing", id: 792, version: 4}}),
        {kind: "narcotic_pca", status: "confirmed", targets: [{scope: "line", number: 6}], value: {pca_status: "enabled",
          bolus: {amount: "0.07", unit: "mL", basis: "product", meaning: "single"}, lockout_minutes: 17}},
        {kind: "injection", status: "confirmed", targets: [{scope: "line", number: 6}],
          value: {interval: {pattern: "prn", condition: "注射だけの条件"}}},
      ]};
    const before = structuredClone(rx), root = document.createElement("div"), jumps = [];
    h.run("rxDrawDoseView")(root, rx, "dose", ref => jumps.push(ref));
    assert.equal(root.querySelector(".rx-dose-grid").querySelector("tbody").children.length, 2);
    assert.doesNotMatch(content(root.querySelector(".rx-dose-grid")), /交付|投与可能|頓服/);
    const items = root.querySelectorAll(".rx-prn");
    assert.equal(items.length, 3);
    const [a, b, c] = items;
    assert.match(content(a.querySelector(".rx-view-drug")), /剤3.*3行目.*合成同名散 5mg.*頓服・疼痛時/s);
    assert.match(content(a.querySelector(".rx-prn-dose")), /1回量 2包.*交付 10回分/s);
    assert.match(content(a.querySelector(".rx-prn-limits")), /最短間隔 6時間.*1日上限 3回.*投与可能回数 5回/s);
    assert.match(content(a), /追加指示1.*3行目.*夕.*開始日未記載〜2026-12-03.*根拠 手入力.*薬品未照合.*包外（遮光）/s);
    assert.match(content(b), /交付 5回分/);
    assert.deepEqual(b.querySelectorAll(".rx-prn-condition").map(n => n.textContent), ["頓服・" + long + "左側", "頓服・" + long + "右側"]);
    const [left, right] = b.querySelectorAll(".rx-prn-rule");
    assert.match(content(left), /1日上限 3回.*追加指示2.*剤4（4行目・5行目）.*2026-12-01〜2026-12-10.*根拠 前の処方（第9版）/s);
    assert.match(content(right), /右側.*24時間.*1日上限 1回.*開始の根拠 指定日.*指示量 1回 製剤量 1\/2g.*単位が異なります.*追加指示3.*2026-12-11.*根拠 調剤記録（第4版）/s);
    assert.match(content(c), /左側.*1回量 0\.50g（力価）.*交付 5回分/s);
    assert.doesNotMatch(content(c), /右側|追加指示3|1回量 2包/);
    for (const item of items) assert.doesNotMatch(content(item), /PCA|注射だけ|ロックアウト|0\.07|17分|791|792|日分|実績|残薬/);
    assert.match(content(root.querySelector(".rx-view-rules")), /PCA.*17分.*注射だけの条件/s);
    a.querySelector(".rx-view-drug").click();
    right.querySelector("button").click();
    assert.equal(jumps[0].row.line, rx.lines[2]);
    assert.equal(jumps[1].number, 3);
    h.model.patient++;
    right.querySelector("button").click();
    assert.equal(jumps.length, 2);
    assert.deepEqual(rx, before);
    const twins = [prn(), prn({rp_no: 2})];
    const draw = h.run("rxDrawDoseView");
    draw(root, {lines: twins, instructions: [schedule(1, limits), schedule(2, {...limits, condition: "発熱時"})]}, "dose");
    const [pain, fever] = root.querySelectorAll(".rx-prn");
    assert.match(content(pain.firstChild), /合成同名散 5mg.*頓服・疼痛時/s);
    assert.match(content(fever.firstChild), /合成同名散 5mg.*頓服・発熱時/s);
    assert.doesNotMatch(content(pain), /発熱時|追加指示2/);
    assert.doesNotMatch(content(fever.firstChild), /疼痛時/);
    assert.doesNotMatch(content(fever), /追加指示1/);
    draw(root, {lines: twins, instructions: [schedule(1, limits, {targets: [{scope: "prescription"}]})]}, "dose");
    for (const entry of root.querySelectorAll(".rx-prn")) {
      assert.match(content(entry), /追加指示1.*処方全体/s);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function checkPrnGaps() {
  const h = rxWorkspaceHarness();
  try {
    const root = document.createElement("div"), draw = h.run("rxDrawDoseView");
    const show = (rule, line = prn(), fields = {}) => {
      draw(root, {lines: [line], instructions: rule ? [rule] : [], ...fields}, "dose");
      const item = root.querySelector(".rx-prn");
      assert.equal(item.querySelector("button"), null);
      return content(item);
    };
    assert.match(show(), /頓服・疼痛時.*記録なし/s);
    assert.match(show(null, prn(), {instruction_state: "cleared"}), /解除済み/);
    assert.match(show(null, prn(), {instructions: undefined}), /有無は不明.*原本/);
    const missing = show(null, prn({amount: "", unit: "", usage: "", times: null, days: 3}));
    assert.match(missing, /用法未記載.*1回量 未記載.*単位未記載.*交付 未記載.*原本/s);
    assert.doesNotMatch(missing, /3回分|3日分|開始日|制限なし/);
    assert.match(show(null, prn({amount: "", unit: "包"})), /1回量 未記載（単位 包）/);
    assert.match(show(null, prn({amount: "0.20", unit: ""})), /1回量 0\.20（単位未記載）/);
    const fractional = show(null, prn({amount: "1/2", unit: "錠", total_quantity: 5, total_unit: "錠",
      supplements: [{kind: "5", text: "原文の続き"}], comment: "原文の間隔90分"}));
    assert.match(fractional, /1回量 1\/2錠.*総量 5錠.*原文の続き.*コメント 原文の間隔90分/s);
    assert.doesNotMatch(fractional, /時間|用法・1回量・交付回分を原本/);
    assert.match(show(null, prn({direction: null, dosage: null, dose: "旧記載", times: null, days: 3})), /交付 3回分.*旧記載/s);
    assert.match(show(null, prn({direction: null})), /1回量 未記載.*用量 2包/s);
    assert.match(show(null, prn({unreadable_direction: true})), /条件不明.*原本.*用法を読み取れません/s);
    assert.match(show(schedule(1, {condition: "条件のみ"})), /条件のみ.*最短間隔 未記載.*1日上限 未記載.*投与可能回数 未記載/s);
    assert.match(show(schedule(1, {max_per_day: 2})), /条件未記載.*1日上限 2回.*原本/s);
    assert.match(show(schedule(1, {...limits, quantity: {amount: "1", meaning: "single"}})), /指示量の単位が未記載.*原本/);
    assert.match(show(schedule(1, {...limits, min_interval_hours: 12})), /最短間隔と1日上限が合いません.*照会/);
    assert.match(show(schedule(1, {condition: "合成", max_per_day: 0, min_interval_hours: 0}), prn({times: 0})),
      /交付 0（要確認）.*最短間隔 0（要確認）.*1日上限 0（要確認）.*原本/s);
    for (const interval of [{min_interval_minutes: 90}, {min_interval_hours: 1.5}, {min_interval_minutes: 15, min_interval_hours: 2}]) {
      const text = show(schedule(1, {condition: "合成", ...interval}));
      assert.match(text, /最短間隔.*要確認.*原本.*照会/s);
      assert.doesNotMatch(text, /時間|制限なし/);
    }
    for (const [status, label] of [["unknown", "不明"], ["none", "指示なし"], ["omitted", "記載なし"], ["conflict", "矛盾あり"]]) {
      const text = show(schedule(1, limits, {status, value: undefined}));
      assert.ok(text.includes(label));
      if (["unknown", "conflict"].includes(status)) assert.match(text, /原本/);
      assert.doesNotMatch(text, /制限なし|最短間隔 6時間/);
    }
    for (const fields of [{unreadable_targets: true}, {instructions: [schedule(2, limits)]},
      {instructions: [schedule(1, limits, {stale: "course"})]}]) {
      const text = show(schedule(1, limits), prn(), fields);
      assert.match(text, /原本/);
      assert.doesNotMatch(text, /最短間隔 6時間|投与可能回数 5回/);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkPrnReadSaveAndCopy() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), area = document.createElement("div");
  try {
    const item = {read_id: "prn", source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null, checks: [],
      record: {issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
        lines: [prn({amount: "1", selection_digest: "d".repeat(64)})], product_units: {"1": "包"},
        direction_masters: {[RX_TEST_PRN.code]: RX_TEST_PRN}}};
    let saved;
    h.writes["pharmacy/prescription.create"] = ({values}) => {
      saved = {...values, prescription_id: 100, version: 1, entry_method: "read", dispensed_on: null,
        issued_on_basis: "rx_51", read_source_kind: "rx", read_source_version: "11", rp_numbers: [1]};
      return {ok: true, data: {record: saved}};
    };
    h.run("rxReadQueue")(area, [item], () => {}, () => true, 1);
    await settle();
    const form = area.querySelector("form"), grid = form.grid;
    h.type(form, "2", grid.rows()[0].inputs.amount);
    grid.loadInstructions([schedule(1, limits)], {mode: "create"});
    const before = JSON.stringify(grid.collect());
    const view = form => {
      form.querySelector('[data-rx-view="dose"]').click();
      return form.querySelector(".rx-view-body").querySelector(".rx-prn");
    };
    const open = panel => {panel.open = true; panel.ontoggle(); return content(panel.querySelector(".rx-prn"));};
    const expected = /1回量 2包.*交付 10回分.*最短間隔 6時間.*1日上限 3回.*投与可能回数 5回/s;
    const row = view(form);
    assert.match(content(row), expected);
    row.querySelector(".rx-view-drug").click();
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.equal(h.posts.length, 0);
    h.writes["pharmacy/prescription.preview"] = body => {
      const preview = rxChecked(body, {unverified_products: [1]});
      preview.data.header.issued_on_basis = "rx_51";
      return preview;
    };
    await form.onsubmit({preventDefault() {}});
    await settle();
    const review = open(h.reviews[0].controls.find(n => n.matches(".rx-dose-table")));
    assert.match(review, expected);
    assert.match(review, /薬品未照合/);
    assert.equal(h.created().length, 1);
    assert.deepEqual(saved.instructions, [schedule(1, limits)]);
    assert.equal(saved.lines[0].times, 10);
    assert.ok(!saved.lines[0].started_on && !saved.lines[0].days);
    assert.deepEqual(saved.lines[0].dosage, prn().dosage);
    assert.match(open(h.run("rxReadView")(saved).querySelector(".rx-dose-table")), expected);
    const copied = h.run("rxForm")(1, saved, () => {}, {copiedFrom: {id: 100, version: 1, issued_on: saved.issued_on}});
    await settle();
    const previous = content(view(copied));
    assert.match(previous, /前回Do.*再確認.*前の処方（第1版）/s);
    assert.doesNotMatch(previous, /最短間隔 6時間|1日上限 3回|投与可能回数 5回/);
    assert.equal(h.created().length, 1);
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("頓服の薬別の1回量と剤の交付回分を指示ごとの条件・上限から区別する", checkPrnProjection)),
  whenPharmacy(collected("頓服の未記載・不明・失効・矛盾を補わず原本に戻す", checkPrnGaps)),
  whenPharmacy(collected("頓服の読取・訂正・確認・登録・履歴・前回Doで単位と未確認を保つ", checkPrnReadSaveAndCopy)),
];
