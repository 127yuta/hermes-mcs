"use strict";
const assert = require("node:assert/strict");
const {document, content, settle} = require("./runtime");
const {RX_TEST_MEALS, RX_TEST_PRN, rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness, rxChecked, rxOfficial} = require("./rx_support");
const {whenPharmacy, collected} = require("./registry");

const drug = "合成同名散 5mg";
const prn = (fields = {}) => rxElectronicLine(drug, {form: "2", amount: "2", unit: "包", times: 10, ...fields});
const schedule = (number, value, fields = {}) => ({kind: "schedule", status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "line", number}], value: {pattern: "prn_conditional", ...value}, ...fields});
const limits = {condition: "疼痛時", max_times: 5, max_per_day: 3, min_interval_hours: 6};
const prescription = (lines, fields) => rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no),
  prep_groups: [], mixes: [], direction_masters: {[RX_TEST_MEALS.code]: RX_TEST_MEALS, [RX_TEST_PRN.code]: RX_TEST_PRN}, ...fields});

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
    const rules = root.querySelectorAll(".rx-view-rule");
    assert.equal(rules.length, rx.instructions.length - 1);
    assert.match(content(rules[3]), /追加指示4.*PCA.*17分/s);
    assert.match(content(root.querySelector(".rx-injections")), /追加指示5.*注射だけの条件/s);
    assert.doesNotMatch(content(root.querySelector(".rx-view-rules")), /注射だけの条件/);
    const days = content(root.querySelector(".rx-schedule-view"));
    assert.match(days, /剤6.*2日ごと.*開始日が未定です/s);
    assert.doesNotMatch(days, /PCA|17分|注射だけの条件/);
    a.querySelector(".rx-view-drug").click();
    right.querySelector("button").click();
    assert.equal(jumps[0].row.line, rx.lines[2]);
    assert.equal(jumps[1].number, 3);
    h.model.patient++;
    right.querySelector("button").click();
    assert.equal(jumps.length, 2);
    assert.deepEqual(rx, before);
    const mixed = structuredClone(rx);
    mixed.instructions[0] = schedule(3, {condition: "合成条件", min_interval_minutes: 30});
    mixed.instructions[3].value.lockout_minutes = 30;
    h.run("rxDrawDoseView")(root, mixed, "dose");
    const [minute, ...others] = root.querySelectorAll(".rx-prn");
    assert.match(content(minute), /最短間隔 30分/);
    assert.doesNotMatch(content(minute), /PCA|注射だけ/);
    for (const item of others) assert.doesNotMatch(content(item), /最短間隔 30分/);
    assert.match(content(root.querySelector(".rx-view-rules")), /PCA.*30分/s);
    assert.match(content(root.querySelector(".rx-injections")), /追加指示5.*注射だけの条件/s);
    assert.doesNotMatch(content(root.querySelector(".rx-view-rules")), /注射だけの条件/);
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
    for (const minutes of [30, 59, 60, 90, 43200]) {
      const text = show(schedule(1, {condition: "合成", min_interval_minutes: minutes}));
      assert.ok(text.includes("最短間隔 " + minutes + "分"));
      assert.doesNotMatch(text, /時間|分指定・要確認|制限なし/);
    }
    assert.match(show(schedule(1, {condition: "合成", max_per_day: 4, min_interval_minutes: 480})),
      /最短間隔と1日上限が合いません.*照会/);
    for (const interval of [{min_interval_minutes: 43201}, {min_interval_hours: 1.5}, {min_interval_minutes: 15, min_interval_hours: 2}]) {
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
    const other = show(schedule(2, limits, {stale: "course"}), prn(), {lines: [prn(), prn({rp_no: 2})]});
    assert.match(other, /記録なし/);
    assert.doesNotMatch(other, /対象や期間を特定できない/);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkPrnUnreadableCorrection() {
  const h = rxWorkspaceHarness();
  try {
    const line = prn({unreadable_direction: true, direction: null, usage: "読み取れなかった保存文"});
    const record = prescription([line], {instructions: []}), saved = structuredClone(record);
    const history = h.run("rxReadView")(record).querySelector(".rx-dose-table");
    history.open = true;
    history.ontoggle();
    assert.match(content(history), /頓服・条件不明.*原本.*用法を読み取れません/s);
    assert.doesNotMatch(content(history), /保存文|入力中の用法|用法未選択|候補/);

    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const {grid} = form, [rp] = grid.rps(), {usage} = rp.inputs;
    assert.equal(usage.value, "");
    h.type(form, "2", rp.inputs.form);
    h.type(form, "発熱時", usage);
    rp.querySelector(".rx-supplements").querySelector("button").click();
    h.type(form, "訂正時の補足", rp.directions.supplements.fields[0].input);
    grid.loadInstructions([schedule(1, limits)]);
    const before = JSON.stringify(grid.collect());
    // A browser blurs the usage field before the view button acts, which closes its picker.
    usage.dispatchEvent({type: "blur"});
    form.querySelector('[data-rx-view="dose"]').click();
    const item = form.querySelector(".rx-view-body").querySelector(".rx-prn");
    assert.match(content(item.firstChild), /頓服・用法未選択/);
    assert.doesNotMatch(content(item.firstChild), /疼痛時|発熱時/);
    assert.match(content(item.querySelector(".rx-prn-dose")), /用法を候補から選んでください。.*原本/s);
    assert.match(content(item.querySelector(".rx-view-caption")), /入力中の用法 発熱時.*訂正時の補足.*履歴の用法を読み取れません/s);
    assert.match(content(item.querySelector(".rx-prn-rule")), /頓服・疼痛時.*最短間隔 6時間.*1日上限 3回.*追加指示1/s);
    assert.doesNotMatch(content(item), /保存文/);
    item.querySelector(".rx-view-drug").click();
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === usage));
    await form.onsubmit({preventDefault() {}});
    assert.equal(usage.value, "発熱時");
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    usage.focus();
    h.type(form, RX_TEST_PRN.code);
    h.press(form, "Enter");
    await settle();
    assert.equal(rp.values().direction.code, RX_TEST_PRN.code);
    form.querySelector('[data-rx-view="dose"]').click();
    const selected = form.querySelector(".rx-view-body").querySelector(".rx-prn");
    assert.match(content(selected.firstChild), /頓服・疼痛時/);
    assert.doesNotMatch(content(selected), /用法未選択|入力中の用法|用法を読み取れません|保存文/);
    assert.equal(h.posts.length, 0);
    assert.deepEqual(record, saved);
  } finally {h.restore();}
}

async function checkPrnRetainedUsage() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [rxElectronicLine(drug, {entry: RX_TEST_MEALS, amount: "3", unit: "包"})];
    const form = h.run("rxForm")(1, prescription(lines, {instructions: []}), () => {});
    await settle();
    const {grid} = form, [rp] = grid.rps(), [row] = grid.rows();
    h.type(form, "2", rp.inputs.form);
    h.type(form, "", rp.inputs.days);
    h.type(form, "10", rp.inputs.times);
    h.type(form, "2", row.inputs.amount);
    row.amountCheck.click();
    assert.equal(row.amountCheck, null);
    assert.equal(rp.directions.selected().code, RX_TEST_MEALS.code);
    const before = JSON.stringify(grid.collect());
    form.querySelector('[data-rx-view="dose"]').click();
    const item = form.querySelector(".rx-view-body").querySelector(".rx-prn");
    assert.match(content(item.firstChild), /頓服・用法要確認/);
    assert.doesNotMatch(content(item.firstChild), /朝昼夕食後/);
    assert.match(content(item.querySelector(".rx-prn-dose")), /用法と剤形が一致しません/);
    assert.match(content(item.querySelector(".rx-view-caption")), /入力中の用法 １日３回朝昼夕食後/);
    item.querySelector(".rx-view-drug").click();
    assert.equal(document.activeElement, row.inputs.drug_name);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkPrnOriginalText() {
  const h = rxWorkspaceHarness();
  try {
    const entry = {code: "0X0XXXXXXXXX0000", name: "毎日朝昼夕食後に1錠ずつ服用"};
    const lines = [rxElectronicLine(drug, {entry, amount: "3", unit: "包"})];
    const form = h.run("rxForm")(1, prescription(lines, {instructions: []}), () => {});
    await settle();
    const {grid} = form, [rp] = grid.rps(), [row] = grid.rows(), {usage, days, times} = rp.inputs;
    const switchTo = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    assert.equal(rp.values().direction.code, entry.code);
    h.type(form, "2", rp.inputs.form);
    h.type(form, "", days);
    h.type(form, "10", times);
    h.type(form, "2", row.inputs.amount);
    row.amountCheck.click();
    assert.equal(usage.value, entry.name);
    assert.equal(rp.values().direction.code, "", "original text accepted for another form is now a draft");
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === usage));
    // Returning to the original form restores the cleared choice while the text is untouched.
    h.type(form, "1", rp.inputs.form);
    assert.equal(rp.values().direction.code, entry.code);
    assert.ok(rp.querySelector(".rx-usage-retry").hidden);
    h.type(form, "2", rp.inputs.form);
    assert.equal(rp.values().direction.code, "");
    switchTo("dose");
    const item = form.querySelector(".rx-view-body").querySelector(".rx-prn");
    assert.match(content(item.firstChild), /頓服・用法未選択/);
    assert.doesNotMatch(content(item.firstChild), /毎日朝昼夕/);
    assert.match(content(item.querySelector(".rx-view-caption")), /入力中の用法 毎日朝昼夕/);
    item.querySelector(".rx-view-drug").click();
    // Editing the text discards the restoration candidate even if typed back.
    h.type(form, "編集した用法", usage);
    h.type(form, entry.name, usage);
    h.type(form, "1", rp.inputs.form);
    assert.equal(rp.values().direction.code, "", "edited usage text never restores the previous form's choice");
    h.type(form, "2", rp.inputs.form);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([]);
    usage.focus();
    h.type(form, "合成の症状がある時");
    h.press(form, "Enter");
    await settle();
    rp.querySelector(".rx-usage-other").click();
    assert.equal(rp.values().direction.code, entry.code);
    assert.ok(!h.run("rxProblems")(form).some(issue => issue.input === usage));
    switchTo("dose");
    assert.match(content(form.querySelector(".rx-view-body").querySelector(".rx-prn").firstChild),
      /頓服・合成の症状がある時/);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function prnDraft(h, record = null, draft = null) {
  const form = h.run("rxForm")(1, record, () => {});
  const rows = h.run("rxDraftRows")(form, form.grid);
  const field = form.querySelector('[name="rx_rows"]');
  if (draft !== null) {
    assert.ok(field.draftAccept(draft));
    field.value = draft;
    field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
  }
  return {form, snapshot: () => {rows.sync(); return field.value;}};
}

async function checkPrnUnverifiedUsage() {
  const h = rxWorkspaceHarness();
  try {
    const line = rxElectronicLine(drug, {entry: RX_TEST_MEALS, amount: "3", unit: "包",
      supplements: [{kind: "5", text: "合成の補足"}]});
    const unselected = (form, text) => {
      const rp = form.grid.rps()[0];
      assert.equal(rp.values().direction.code, "");
      assert.equal(rp.inputs.usage.value, text);
      assert.ok(h.run("rxProblems")(form).some(issue => issue.input === rp.inputs.usage));
      form.querySelector('[data-rx-view="dose"]').click();
      const item = form.querySelector(".rx-view-body").querySelector(".rx-prn");
      assert.match(content(item.firstChild), /頓服・用法未選択/);
      assert.doesNotMatch(content(item.firstChild), /朝昼夕食後|疼痛時/);
      assert.match(content(item.querySelector(".rx-prn-dose")), /1回量 2包.*交付 10回分.*用法を候補から選んでください/s);
      const caption = content(item.querySelector(".rx-view-caption"));
      assert.ok(caption.includes("入力中の用法 " + text) && caption.includes("合成の補足"));
      item.querySelector(".rx-view-drug").click();
    };
    for (const [edition, master] of [["20240401", RX_TEST_MEALS], [line.direction.edition, null],
      [line.direction.edition, {...RX_TEST_MEALS, forms: []}]]) {
      const record = prescription([{...line, direction: {...line.direction, edition}}],
        {instructions: [], direction_masters: master ? {[master.code]: master} : {}});
      const saved = structuredClone(record), {form, snapshot} = prnDraft(h, record);
      await settle();
      const [rp] = form.grid.rps(), [row] = form.grid.rows(), {form: kind, usage, days, per_day, times} = rp.inputs;
      h.type(form, "1", kind);
      assert.equal(rp.values().direction.code, RX_TEST_MEALS.code);
      assert.equal(rp.values().direction.edition, edition);
      h.type(form, "2", kind);
      assert.equal(days.value, "7");
      assert.equal(per_day.value, "3");
      assert.ok(!rp.querySelector(".rx-usage-retry").hidden);
      assert.match(content(rp.querySelector(".rx-usage-status")), /用法を再検索/);
      h.type(form, "", days);
      h.type(form, "", per_day);
      h.type(form, "10", times);
      h.type(form, "2", row.inputs.amount);
      row.amountCheck.click();
      unselected(form, line.usage);
      // A draft from before the fix kept the old code when only the form changed.
      const oldDraft = JSON.parse(snapshot());
      oldDraft[1][0][6] = false;
      unselected(prnDraft(h, record, JSON.stringify(oldDraft)).form, line.usage);
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
      usage.focus();
      h.type(form, RX_TEST_PRN.code);
      h.press(form, "Enter");
      await settle();
      assert.equal(rp.values().direction.code, RX_TEST_PRN.code);
      assert.equal(rp.values().direction.edition, line.direction.edition);
      assert.ok(!h.run("rxProblems")(form).some(issue => issue.input === usage));
      form.querySelector('[data-rx-view="dose"]').click();
      assert.match(content(form.querySelector(".rx-view-body").querySelector(".rx-prn").firstChild), /頓服・疼痛時/);
      unselected(prnDraft(h, record, snapshot()).form, RX_TEST_PRN.name);
      assert.deepEqual(record, saved);
    }
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkPrnRestoredOriginal(reselect = false) {
  const h = rxWorkspaceHarness();
  try {
    const first = prnDraft(h);
    h.type(first.form, "1", first.form.grid.rps()[0].inputs.form);
    h.type(first.form, drug, first.form.grid.rows()[0].inputs.drug_name);
    const {form} = prnDraft(h, null, first.snapshot());
    const rp = form.grid.rps()[0], {form: kind, usage} = rp.inputs;
    assert.equal(kind.value, "1");
    const original = "毎日朝昼夕食後に1錠ずつ服用";
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([]);
    usage.focus();
    h.type(form, original);
    h.press(form, "Enter");
    await settle();
    rp.querySelector(".rx-usage-other").click();
    assert.equal(rp.values().direction.code, "0X0XXXXXXXXX0000");
    if (reselect) {
      h.type(form, "", kind);
      assert.equal(rp.values().direction.code, "");
      const retry = rp.querySelector(".rx-usage-retry");
      assert.ok(!retry.hidden);
      retry.click();
      await settle();
      rp.querySelector(".rx-usage-other").click();
      assert.equal(rp.values().direction.code, "0X0XXXXXXXXX0000");
    }
    h.type(form, "2", kind);
    assert.equal(usage.value, original);
    assert.equal(rp.values().direction.code, "", "restored regular use must not become a PRN condition");
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === usage));
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

// One instruction can cover several PRN medicines; returning must land on the pressed link.
async function checkPrnReturnToLink() {
  for (const count of [1, 2]) {
    const h = rxWorkspaceHarness();
    const lines = Array.from({length: count}, () => prn());
    const rule = schedule(1, limits, {targets: [{scope: "rp", number: 1}]});
    const form = h.run("rxForm")(1, prescription(lines, {instructions: [rule]}), () => assert.fail("navigation cannot save"));
    document.body.append(form);
    try {
      await settle();
      const body = form.querySelector(".rx-view-body");
      const links = () => body.querySelectorAll(".rx-prn-source").map(source => source.querySelector("button"));
      form.querySelector('[data-rx-view="dose"]').click();
      assert.equal(links().length, count);
      links()[count - 1].click();
      assert.ok(form.grid.instructionInput);
      form.querySelector(".rx-input-back").click();
      assert.ok(document.activeElement === links()[count - 1], "focus returns to the pressed link (" + count + " medicines)");
      assert.doesNotMatch(content(form), /対象の薬か指示が変わりました/);
    } finally {form.remove(); h.restore();}
  }
}

// Pressing the link of the instruction already being edited returns to its editor.
// Only another instruction waits, and its request ends when the editor is closed.
async function checkPrnReopenWhileEditing() {
  const h = rxWorkspaceHarness();
  const rules = [1, 2].map(number => schedule(number, limits, {targets: [{scope: "rp", number}]}));
  const lines = [prn(), {...prn(), rp_no: 2}];
  const form = h.run("rxForm")(1, prescription(lines, {instructions: rules}), () => assert.fail("navigation cannot save"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form;
    const body = form.querySelector(".rx-view-body");
    const links = () => body.querySelectorAll(".rx-prn-source").map(source => source.querySelector("button"));
    const notice = () => form.querySelectorAll(".hc-caution").find(node => node.getAttribute("role") === "status" &&
      node.parentNode.className.split(" ").includes("rx-next"));
    const press = index => {
      form.querySelector('[data-rx-view="dose"]').click();
      links()[index].click();
    };
    press(0);
    const editor = grid.instructionInput;
    assert.ok(editor);
    for (const turn of [1, 2]) {
      form.querySelector(".rx-input-back").click();
      press(0);
      assert.ok(grid.instructionInput === editor && document.activeElement === editor, "the same editor, turn " + turn);
      assert.ok(notice().hidden);
    }
    form.querySelector(".rx-input-back").click();
    press(1);
    assert.ok(grid.instructionInput === editor && !notice().hidden);
    assert.match(notice().textContent, /別の指示を開いてください/);
    press(0);
    assert.ok(document.activeElement === editor && notice().hidden, "opening the edited instruction answers the request");
    form.querySelector(".rx-input-back").click();
    press(1);
    assert.ok(!notice().hidden);
    editor.closest("fieldset").querySelectorAll("button").find(node => node.textContent === "やめる").click();
    assert.ok(!grid.instructionInput && notice().hidden, "closing the editor ends the request");
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkPrnChangeOfForm() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [{single: "1"}, {portions: ["0.5", "1", "1.5"]}, {}].map(fields =>
      rxElectronicLine(drug, {entry: RX_TEST_MEALS, amount: "3", unit: "包", ...fields}));
    const form = h.run("rxForm")(1, prescription(lines, {instructions: []}), () => {});
    await settle();
    const {grid} = form, [rp] = grid.rps(), rows = grid.rows(), {usage, days, times} = rp.inputs;
    // A browser blurs the usage field before the view button acts, which closes its picker.
    const switchTo = key => {
      usage.dispatchEvent({type: "blur"});
      form.querySelector('[data-rx-view="' + key + '"]').click();
    };
    h.type(form, "2", rp.inputs.form);
    h.type(form, "", days);
    h.type(form, "10", times);
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_PRN]);
    usage.focus();
    h.type(form, RX_TEST_PRN.code);
    h.press(form, "Enter");
    await settle();
    for (const row of rows) {
      h.type(form, "2", row.inputs.amount);
      row.amountCheck.click();
      assert.equal(row.amountCheck, null);
    }
    for (const picked of [true, false]) {
      if (!picked) h.type(form, "発熱時", usage);
      assert.equal(rp.values().direction.code, picked ? RX_TEST_PRN.code : "");
      const before = JSON.stringify(grid.collect());
      switchTo("dose");
      const entries = form.querySelector(".rx-view-body").querySelectorAll(".rx-prn");
      assert.equal(entries.length, 3);
      for (const [i, item] of entries.entries()) {
        const dose = item.querySelector(".rx-prn-dose"), heading = content(item.firstChild);
        assert.deepEqual(dose.querySelectorAll("strong").map(content), ["1回量 2包", "交付 10回分"]);
        if (i < 2) {
          const warning = content(dose.querySelector(".hc-caution"));
          assert.match(warning, /内服の内訳.*要確認/);
          assert.match(warning, i ? /不均等 0\.5包・1包・1\.5包/ : /1回量 1包/);
          assert.doesNotMatch(content(item.querySelector(".rx-view-caption")), /1回量 1包|不均等/);
        } else assert.doesNotMatch(content(item), /内服の内訳/);
        assert.doesNotMatch(content(item), /用法と剤形が一致しません/);
        if (picked) assert.match(heading, /頓服・疼痛時/);
        else {
          assert.match(heading, /頓服・用法未選択/);
          assert.doesNotMatch(heading, /発熱時|疼痛時/);
          assert.match(content(item), /用法を候補から選んでください。.*入力中の用法 発熱時/s);
        }
      }
      entries[0].querySelector(".rx-view-drug").click();
      assert.equal(document.activeElement, rows[0].inputs.drug_name);
      assert.equal(JSON.stringify(grid.collect()), before);
      const problems = h.run("rxProblems")(form);
      for (const [row, input, message] of [
        [rows[0], rows[0].more.single, "頓服では内訳の1回量を空にしてください。"],
        [rows[1], rows[1].portions[0], "1回量の併記・不均等量は内服のみです。"],
      ]) {
        const [target, text] = row.doseProblems()[0];
        assert.equal(target, input);
        assert.equal(text, message);
        assert.equal(problems.find(issue => issue.input === input)?.text, message);
      }
      assert.equal(rows[2].doseProblems().length, 0);
      assert.ok(!problems.some(issue => rows.some(row => issue.input === row.inputs.amount)));
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.posts.length, 0);
    }
    // The same free text can be explicitly chosen as the original wording.
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([]);
    usage.focus();
    h.type(form, "発熱時");
    h.press(form, "Enter");
    await settle();
    rp.querySelector(".rx-usage-other").click();
    h.type(form, "", rows[0].more.single);
    for (const field of rows[1].portions) h.type(form, "", field);
    switchTo("dose");
    const body = form.querySelector(".rx-view-body");
    assert.match(content(body), /頓服・発熱時/);
    assert.doesNotMatch(content(body), /用法未選択|入力中の用法|内服の内訳/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkPrnReviewStates() {
  const h = rxWorkspaceHarness();
  try {
    const unknown = schedule(1, {}, {status: "unknown", value: undefined, ends_on: "2026-12-08"});
    const known = schedule(1, {...limits, condition: "夜間の発熱時"}, {starts_on: "2026-12-09"});
    const open = panel => {panel.open = true; panel.ontoggle(); return panel.querySelector(".rx-prn");};
    for (const [fields, expected] of [
      [{instructions: []}, "記録なし"], [{instruction_state: "empty"}, "記録なし"],
      [{instruction_state: "cleared"}, "解除済み"], [{}, "有無は不明"],
      [{instruction_state: "unavailable", instructions: []}, "有無は不明"],
      [{instructions: [unknown, known]}, "指示ごとに確認"], [{instructions: [known, unknown]}, "指示ごとに確認"],
    ]) {
      const record = prescription([prn()], fields), form = h.run("rxForm")(1, record, () => {});
      await settle();
      const history = open(h.run("rxReadView")(record).querySelector(".rx-dose-table"));
      assert.equal(history.querySelector("button"), null);
      form.querySelector('[data-rx-view="dose"]').click();
      const live = form.querySelector(".rx-view-body").querySelector(".rx-prn");
      live.querySelector(".rx-view-drug").click();
      const index = fields.instructions?.indexOf(known) ?? -1;
      let review;
      h.review(({controls}) => {
        review = open(controls.find(n => n.matches(".rx-dose-table")));
        const target = index < 0 ? review.querySelector(".rx-view-drug") :
          review.querySelectorAll(".rx-prn-source")[index].querySelector("button");
        target.click();
        return false;
      });
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.ok(review, expected);
      for (const entry of [live, review, history]) {
        assert.ok(content(entry).includes(expected), content(entry));
        if (index < 0) {
          assert.equal(content(entry.querySelector(".rx-prn-limits")), content(history.querySelector(".rx-prn-limits")));
          continue;
        }
        assert.match(content(entry.firstChild), /頓服・指示ごとに確認/);
        assert.doesNotMatch(content(entry.firstChild), /疼痛時|夜間の発熱時/);
        const rules = entry.querySelectorAll(".rx-prn-rule");
        assert.match(content(rules[index]), /頓服・夜間の発熱時.*最短間隔 6時間.*2026-12-09/s);
        assert.match(content(rules[1 - index]), /不明.*2026-12-08/s);
        assert.doesNotMatch(content(rules[1 - index]), /発熱時|最短間隔|1日上限/);
        assert.match(content(entry.querySelector(".rx-view-caption")), /用法 疼痛時/);
      }
      const sent = h.posts.at(-1)[1].values;
      assert.ok(!Object.hasOwn(sent, "instruction_state"));
      if (index < 0) {
        assert.ok(!Object.hasOwn(sent, "instructions"));
        assert.equal(document.activeElement, form.grid.rows()[0].inputs.drug_name);
      } else {
        assert.equal(form.querySelector('[name="ix_condition"]').value, "夜間の発熱時");
      }
      form.remove();
    }
    assert.equal(h.created().length + h.updated().length, 0);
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
  whenPharmacy(collected("頓服の追加指示から入力欄へ移り、押したリンクに戻る", checkPrnReturnToLink)),
  whenPharmacy(collected("編集中の追加指示は開き直せ、別の指示の案内は編集を終えると消える", checkPrnReopenWhileEditing)),
  whenPharmacy(collected("頓服の薬別の1回量と剤の交付回分を指示ごとの条件・上限から区別する", checkPrnProjection)),
  whenPharmacy(collected("頓服の未記載・不明・失効・矛盾を補わず原本に戻す", checkPrnGaps)),
  whenPharmacy(collected("履歴で読めなかった頓服の訂正中も未選択の用法と追加指示を区別する", checkPrnUnreadableCorrection)),
  whenPharmacy(collected("頓服に切り替えた直後の内服用法を確定した使用条件にしない", checkPrnRetainedUsage)),
  whenPharmacy(collected("旧版や対応剤形を確認できない内服用法は頓服への変更時と下書き復元時に選び直す", checkPrnUnverifiedUsage)),
  whenPharmacy(collected("剤形を変更した原文用法は頓服で選び直すまで下書きに戻す", checkPrnOriginalText)),
  whenPharmacy(collected("内服の下書き復元後に選んだ原文を頓服へ引き継がない", checkPrnRestoredOriginal)),
  whenPharmacy(collected("剤形が空欄の時に選び直した原文を頓服へ引き継がない", () => checkPrnRestoredOriginal(true))),
  whenPharmacy(collected("頓服に切り替えた後の内服の内訳と候補未選択の用法を区別する", checkPrnChangeOfForm)),
  whenPharmacy(collected("頓服の指示の順と取得状態を入力・確認・履歴で照合し、確認から訂正に戻る", checkPrnReviewStates)),
  whenPharmacy(collected("頓服の読取・訂正・確認・登録・履歴・前回Doで単位と未確認を保つ", checkPrnReadSaveAndCopy)),
];
