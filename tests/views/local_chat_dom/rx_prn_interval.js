"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, settle} = require("./runtime");
const {rxChecked, rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness, RX_TEST_PRN} = require("./rx_support");
const {whenPharmacy, collected} = require("./registry");

const hours = "min_interval_hours", minutes = "min_interval_minutes";
const instruction = interval => ({kind: "schedule", status: "confirmed", targets: [{scope: "line", number: 1}],
  origin: {kind: "manual"}, value: {pattern: "prn_conditional", condition: "合成条件", ...interval}});
const record = interval => rxPreviousRecord({lines: [rxElectronicLine("合成頓用薬", {form: "2", comment: "補足には90分"})],
  rp_numbers: [1], prep_groups: [], mixes: [], direction_masters: {[RX_TEST_PRN.code]: RX_TEST_PRN},
  instructions: interval ? [instruction(interval)] : []});
const comparison = {status: "uncomparable", items: [{kind: "schedule", status: "uncomparable",
  uncomparable_axes: ["prn"], prn_intervals: {before: {[hours]: 1}, after: {[minutes]: 30}},
  previous_positions: [1], current_positions: [1]}]};

async function checkMinuteControls() {
  const h = rxWorkspaceHarness();
  h.answers["hc/pharmacy/sources"] = {prn_interval_minutes: true};
  const form = h.run("rxForm")(1, record(), () => {});
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const set = (name, value) => {
      const control = field(name);
      assert.ok(control, name);
      control.value = value;
      control.onchange?.();
    };
    const unit = next => set("min_interval_unit", next);
    const apply = () => button(editor, "指示を反映").click();
    const value = () => JSON.parse(JSON.stringify(grid.collectInstructions()[0].value));
    grid.openInstruction("schedule", grid.rows()[0]);
    set("status", "confirmed");
    set("pattern", "prn_conditional");
    set("condition", "合成条件");
    assert.equal(field(hours).value, "");
    unit(minutes);
    assert.equal(field(minutes).value, "");
    apply();
    assert.deepEqual(value(), instruction({}).value);
    const edit = () => grid.instructionTarget(1).click();
    edit();
    set(hours, "１");
    unit(minutes);
    assert.equal(field(hours), null);
    assert.equal(field(minutes).value, "");
    assert.match(content(editor), /変更前は１時間/);
    apply();
    assert.equal(document.activeElement, field(minutes));
    assert.equal(editor.hidden, false);
    unit(hours);
    assert.equal(field(hours).value, "１");
    assert.equal(field(hours).getAttribute("aria-invalid"), null);
    apply();
    assert.deepEqual(value(), instruction({[hours]: 1}).value);
    edit();
    unit(minutes);
    const input = field(minutes);
    input.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
    input.value = "３０";
    h.press(form, "Enter", {isComposing: true, keyCode: 229});
    apply();
    assert.equal(editor.hidden, false);
    input.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
    apply();
    assert.deepEqual(value(), instruction({[minutes]: 30}).value);
    for (const part of [hours, minutes]) {
      h.run("rxProblems")(form, ["instructions.1." + part]).find(p => p.text.includes("最短間隔")).open();
      assert.equal(document.activeElement, field(minutes));
      assert.equal(field(minutes).value, "30");
      button(editor, "やめる").click();
    }
    for (const n of [59, 60, 90, 43200]) {
      edit();
      field(minutes).value = " " + n + " ";
      field(minutes).dispatchEvent(new StubEvent("input", {bubbles: true, inputType: "insertFromPaste"}));
      apply();
      assert.deepEqual(value(), instruction({[minutes]: n}).value);
      assert.ok(content(grid.instructionTarget(1)).includes("最短間隔 " + n + "分"));
    }
    edit();
    for (const bad of ["0", "1.5", "43201", "90分", "-1"]) {
      set(minutes, bad);
      apply();
      assert.equal(editor.hidden, false);
      assert.equal(document.activeElement, field(minutes));
    }
    set("max_per_day", "4");
    set(minutes, "480");
    apply();
    assert.equal(editor.hidden, false);
    assert.match(content(editor), /最短間隔と1日の上限/);
    set(minutes, "479");
    apply();
    assert.equal(value()[minutes], 479);
    edit();
    unit(hours);
    set("max_per_day", "");
    set(hours, "721");
    apply();
    assert.equal(editor.hidden, false);
    set(hours, "720");
    apply();
    assert.deepEqual(value(), instruction({[hours]: 720}).value);
    await form.onsubmit({preventDefault() {}});
    assert.ok(h.posts.length);
    assert.ok(h.posts.every(([, body]) => !Object.hasOwn(body.values, "prn_interval_minutes")));
  } finally {form.remove(); h.restore();}
}

async function checkCapabilityAndReview() {
  const h = rxWorkspaceHarness();
  try {
    for (const enabled of [undefined, false, "true", true]) {
      h.answers["hc/pharmacy/sources"] = {prn_interval_minutes: enabled};
      const saved = record({[minutes]: 30}), form = h.run("rxForm")(1, saved, () => {});
      document.body.append(form);
      await settle();
      const grid = form.grid;
      assert.match(content(grid.instructionTarget(1)), /最短間隔 30分/);
      assert.match(content(h.run("rxReadView")(saved)), /最短間隔 30分/);
      assert.match(h.run("dtScheduleText")({mark: "point", schedules: [{status: "confirmed", ...saved.instructions[0].value}]}),
        /最短間隔 30分/);
      if (enabled !== true) {
        grid.instructionTarget(1).click();
        assert.ok(!grid.instructionInput);
        assert.match(content(grid.instructionPanel), /分指定の最短間隔を保存できません/);
        await form.onsubmit({preventDefault() {}});
        assert.equal(h.posts.length, 0);
        assert.equal(grid.collectInstructions()[0].value[minutes], 30);
      } else {
        grid.instructionTarget(1).click();
        assert.equal(form.querySelector('[name="ix_min_interval_minutes"]').value, "30");
        button(grid.instructionPanel, "指示を反映").click();
        await form.onsubmit({preventDefault() {}});
        await settle();
        const sent = h.updated()[0][1];
        assert.equal(sent.values.prn_interval_minutes, true);
        assert.deepEqual(sent.values.instructions[0].value, saved.instructions[0].value);
        assert.equal(sent.expected_version, saved.version);
        assert.ok(h.reviews[0].controls.some(node => content(node).includes("最短間隔 30分")) ||
          JSON.stringify(h.reviews[0].fields).includes("最短間隔 30分"));
        assert.match(content(grid.instructionComparisonList(comparison)), /前回 1時間 → 今回 30分/);
        const diffs = [];
        h.run("rxDispensingInstructionItems")(comparison, diffs, []);
        assert.match(content(diffs[0]), /処方 1時間 → 調剤 30分/);
      }
      form.remove();
    }
  } finally {h.restore();}
}

async function checkStaleCapability() {
  const h = rxWorkspaceHarness();
  let finish;
  h.answers["hc/pharmacy/sources"] = () => new Promise(resolve => {finish = resolve;});
  const form = h.run("rxForm")(1, record({[hours]: 1}), () => {});
  document.body.append(form);
  try {
    await settle();
    h.model.patient = 2;
    finish({prn_interval_minutes: true});
    await settle();
    h.model.patient = 1;
    form.grid.instructionTarget(1).click();
    assert.equal(form.querySelector('[name="ix_min_interval_unit"]'), null);
    assert.equal(form.querySelector('[name="ix_min_interval_hours"]').value, "1");
    button(form.grid.instructionPanel, "指示を反映").click();
    assert.deepEqual(JSON.parse(JSON.stringify(form.grid.collectInstructions())), [instruction({[hours]: 1})]);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkOpenIntervalCapability() {
  const h = rxWorkspaceHarness(), source = "hc/pharmacy/sources";
  let answer;
  h.answers[source] = () => new Promise(resolve => {answer = resolve;});
  const form = h.run("rxForm")(1, record({[hours]: 1}), () => {});
  // Only a registered operator reloads the sources after the switch.
  h.model.staff.push({staff_id: 2, name: "合成 二郎", active: true, qualifications: ["core.clerk"]});
  document.body.append(form);
  try {
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const unit = () => field("min_interval_unit");
    const apply = () => button(editor, "指示を反映").click();
    grid.instructionTarget(1).click();
    assert.equal(unit(), null);
    const input = field(hours);
    input.focus();
    h.type(form, "２", input);
    answer({prn_interval_minutes: true});
    await settle();
    assert.equal(unit().value, hours);
    assert.equal(document.activeElement, input);
    assert.equal(input.value, "２");
    unit().value = minutes;
    unit().onchange();
    h.type(form, "３０", field(minutes));
    h.answers[source] = () => {throw new Error("合成の取得失敗");};
    h.model.actor = 2;
    form.refreshActor();
    assert.equal(unit(), null);
    assert.equal(field(minutes), input);
    assert.equal(input.readOnly, true);
    await settle();
    assert.equal(unit(), null);
    assert.equal(input.value, "３０");
    assert.match(content(editor), /変更前は２時間.*読み取り専用/);
    apply();
    assert.equal(editor.hidden, false);
    assert.equal(grid.collectInstructions()[0].value[hours], 1);
    h.answers[source] = {prn_interval_minutes: true};
    await button(form.querySelector(".rx-source-picker"), "もう一度読み込む").onclick();
    assert.equal(unit().value, minutes);
    assert.equal(input.readOnly, false);
    assert.equal(input.value, "３０");
    assert.doesNotMatch(content(editor), /読み取り専用/);
    // A successful capability read cannot authorize the previous operator's open selection.
    apply();
    assert.match(content(editor), /指示の入力中に処方が変わりました/);
    assert.equal(grid.collectInstructions()[0].value[hours], 1);
    button(editor, "やめる").click();
    grid.instructionTarget(1).click();
    unit().value = minutes;
    unit().onchange();
    h.type(form, "３０", field(minutes));
    apply();
    assert.deepEqual(JSON.parse(JSON.stringify(grid.collectInstructions()[0].value)), instruction({[minutes]: 30}).value);

    grid.instructionTarget(1).click();
    unit().focus();
    h.model.actor = 1;
    h.answers[source] = {};
    form.refreshActor();
    await settle();
    assert.equal(unit(), null);
    assert.equal(document.activeElement, field(minutes));
    assert.equal(field(minutes).readOnly, true);
    button(editor, "この指示を外す").click();
    assert.equal(editor.hidden, false);
    assert.equal(grid.collectInstructions()[0].value[minutes], 30);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkMinuteRemoval() {
  const h = rxWorkspaceHarness(), saved = record({[minutes]: 30});
  h.answers["hc/pharmacy/sources"] = {prn_interval_minutes: true};
  const form = h.run("rxForm")(1, saved, () => {});
  // Only a registered operator reloads the sources after the switch.
  h.model.staff.push({staff_id: 2, name: "合成 二郎", active: true, qualifications: ["core.clerk"]});
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const edit = () => grid.instructionTarget(1).click();
    const remove = () => button(editor, "この指示を外す").click();
    const unchanged = () => {
      assert.equal(editor.hidden, false);
      assert.equal(grid.collectInstructions()[0].value[minutes], 30);
      assert.equal(document.activeElement, editor.querySelector('[name="ix_scope"]'));
      assert.match(content(editor), /指示の入力中に処方が変わりました/);
    };
    edit();
    h.answers["hc/pharmacy/sources"] = () => {throw new Error("合成の取得失敗");};
    h.model.actor = 2;
    form.refreshActor();
    await settle();
    remove();
    assert.match(content(editor), /分指定の最短間隔を保存できません/);
    h.answers["hc/pharmacy/sources"] = {prn_interval_minutes: true};
    await button(form.querySelector(".rx-source-picker"), "もう一度読み込む").onclick();
    assert.equal(grid.prnMinutes, true);
    assert.doesNotMatch(content(editor), /分指定の最短間隔を保存できません/);
    button(editor, "指示を反映").click();
    unchanged();
    remove();
    unchanged();
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length + h.reviews.length, 0);
    button(editor, "やめる").click();
    edit();
    h.model.meta.write_level = "read_only";
    remove();
    unchanged();
    h.model.meta.write_level = "clinical_confirm";
    button(editor, "やめる").click();
    edit();
    saved.version++;
    remove();
    unchanged();
    button(editor, "やめる").click();
    edit();
    remove();
    assert.equal(editor.hidden, true);
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    const sent = h.updated()[0][1];
    assert.equal(sent.expected_version, saved.version);
    assert.equal(sent.values.prn_interval_minutes, true);
    assert.deepEqual(sent.values.instructions, []);
  } finally {form.remove(); h.restore();}
}

async function checkMinuteRecovery() {
  for (const failed of [false, true]) {
    const h = rxWorkspaceHarness(), source = "hc/pharmacy/sources";
    let answer;
    h.answers[source] = () => {
      if (failed) throw new Error("合成の取得失敗");
      return new Promise(resolve => {answer = resolve;});
    };
    const form = h.run("rxForm")(1, record({[minutes]: 30}), () => {});
    document.body.append(form);
    try {
      await settle();
      const summary = form.querySelector(".form-problems"), add = form.querySelector(".rx-ix-add");
      const issued = form.querySelector('[name="issued_on"]');
      if (failed) h.type(form, "", issued);
      await form.onsubmit({preventDefault() {}});
      assert.match(content(summary), /分指定の最短間隔を保存できません/);
      assert.equal(add.getAttribute("aria-invalid"), "true");
      const enabled = {prn_interval_minutes: true};
      if (failed) {
        h.answers[source] = enabled;
        await button(form.querySelector(".rx-source-picker"), "もう一度読み込む").onclick();
      } else answer(enabled);
      await settle();
      assert.equal(form.grid.prnMinutes, true);
      assert.equal(add.getAttribute("aria-invalid"), null);
      assert.equal(add.getAttribute("aria-describedby"), null);
      assert.doesNotMatch(content(form), /分指定の最短間隔を保存できません/);
      assert.equal(summary.hidden, !failed);
      assert.equal(form.dataset.rxStatus, failed ? "invalid" : "saved");
      if (failed) {
        assert.match(content(summary), /1か所.*処方日を入力/s);
        assert.equal(issued.getAttribute("aria-invalid"), "true");
      } else assert.equal(document.activeElement, form.querySelector(".rx-person"));
      assert.equal(h.posts.length + h.reviews.length, 0);
      assert.equal(form.grid.collectInstructions()[0].value[minutes], 30);
      if (failed) continue;

      // An unrelated field rejected by the server stays marked across a temporary loss of support.
      h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
        data: {error: "invalid_fields", fields: ["lines.1.dosage.amount"]}});
      await form.onsubmit({preventDefault() {}});
      const amount = form.grid.rows()[0].inputs.amount, picker = form.querySelector(".rx-source-picker");
      amount.focus();
      h.answers[source] = {};
      await picker.reload();
      assert.match(content(summary), /2か所.*分指定の最短間隔を保存できません.*小数5桁/s);
      h.answers[source] = enabled;
      await picker.reload();
      assert.equal(document.activeElement, amount);
      assert.equal(amount.getAttribute("aria-invalid"), "true");
      assert.match(content(summary), /1か所.*小数5桁/s);
      assert.equal(h.updated().length + h.reviews.length, 0);
    } finally {form.remove(); h.restore();}
  }
}

async function checkMinutePreviewRecovery() {
  for (const failed of [false, true]) {
    const h = rxWorkspaceHarness(), saved = record({[minutes]: 30}), source = "hc/pharmacy/sources";
    const enabled = {prn_interval_minutes: true}, answers = [];
    let ready;
    h.answers[source] = () => {
      if (failed) throw new Error("合成の取得失敗");
      return new Promise(resolve => {ready = resolve;});
    };
    h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve => {
      answers.push(() => resolve(rxChecked(body, {previous: {issued_on: "2026-11-01"},
        comparison_state: "ok", instruction_comparison: comparison})));
    });
    const form = h.run("rxForm")(1, saved, () => {});
    document.body.append(form);
    try {
      await settle();
      const issued = form.querySelector('[name="issued_on"]'), box = form.grid.instructionComparisonBox;
      h.type(form, "2026-11-21", issued);
      h.flush(); await settle();
      assert.equal(h.posts.length, 0);
      assert.match(content(form.querySelector(".rx-outlook")), /比較を保留/);
      if (failed) {
        h.answers[source] = enabled;
        await button(form.querySelector(".rx-source-picker"), "もう一度読み込む").onclick();
      } else ready(enabled);
      await settle();
      h.flush(); await settle();
      assert.equal(answers.length, 1);
      const [[, sent]] = h.posts;
      assert.equal(sent.expected_version, saved.version);
      assert.equal(sent.values.issued_on, "2026-11-21");
      assert.equal(sent.values.prn_interval_minutes, true);
      assert.equal(sent.values.instructions[0].value[minutes], 30);
      assert.match(content(form.querySelector(".rx-outlook")), /計算しています/);
      if (failed) {
        h.type(form, "2026-11-22", issued);
        answers[0](); await settle();
        assert.equal(box.hidden, true);
        h.flush(); await settle();
        assert.equal(h.posts[1][1].values.issued_on, "2026-11-22");
      } else {
        // Another capability read must not duplicate a comparison already under way.
        const picker = form.querySelector(".rx-source-picker");
        h.answers[source] = {};
        await picker.reload();
        h.answers[source] = enabled;
        await picker.reload();
        assert.equal(answers.length, 1);
      }
      answers.at(-1)(); await settle();
      assert.match(content(box), /前回 1時間 → 今回 30分/);
      assert.equal(h.posts.length, failed ? 2 : 1);
      assert.equal(h.reviews.length, 0);
    } finally {form.remove(); h.restore();}
  }
}

async function checkMinutePreviewScope() {
  const source = "hc/pharmacy/sources", enabled = {prn_interval_minutes: true};
  for (const change of ["patient", "actor", "level", "version", "stale", "date", "empty", "pending"]) {
    const h = rxWorkspaceHarness(), saved = record({[minutes]: 30}), reads = [];
    h.answers[source] = () => new Promise(resolve => reads.push(resolve));
    const form = h.run("rxForm")(1, saved, () => {});
    document.body.append(form);
    try {
      await settle();
      const picker = form.querySelector(".rx-source-picker"), issued = form.querySelector('[name="issued_on"]');
      h.type(form, "2026-11-21", issued);
      h.flush(); await settle();
      assert.equal(h.posts.length, 0);
      if (change === "patient") h.model.patient = 2;
      if (change === "actor") {
        h.model.actor = 2; form.refreshActor();
        h.model.actor = 1; form.refreshActor();
      }
      if (change === "level") h.model.meta.write_level = "read_only";
      if (change === "version") saved.version++;
      if (change === "stale") picker.reload();
      if (change === "date" || change === "empty") h.type(form, change === "date" ? "2026-11-22" : "", issued);
      let finish;
      h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve => {
        finish = () => resolve(rxChecked(body, {instruction_comparison: comparison}));
      });
      const latest = reads.pop();
      latest(change === "stale" ? {prn_interval_minutes: false} : enabled);
      for (const resolve of reads) resolve(enabled);
      await settle();
      if (change === "date") assert.equal(h.posts.length, 0, "the newer edit still owns its timer");
      if (change === "stale" || change === "patient") assert.equal(form.grid.prnMinutes, false);
      h.flush(); await settle();
      if (change === "date" || change === "pending") {
        assert.equal(h.posts.length, 1);
        assert.equal(h.posts[0][1].values.issued_on, issued.value);
        if (change === "pending") saved.version++;
        finish(); await settle();
        assert.equal(form.grid.instructionComparisonBox.hidden, change === "pending");
      } else assert.equal(h.posts.length, 0, change);
    } finally {form.remove(); h.restore();}
  }
}

module.exports = [
  whenPharmacy(collected("1733 分指定の復旧では再編集と患者・職員・権限・版・取得順を照合する", checkMinutePreviewScope)),
  whenPharmacy(collected("1733 分指定の取得待ちと失敗から復旧したら最新の処方日で前回差を計算する", checkMinutePreviewRecovery)),
  whenPharmacy(collected("1733 操作者や処方の版が変わった指示は反映も削除もせず、開き直して確認する", checkMinuteRemoval)),
  whenPharmacy(collected("1733 分指定の提供状態を取得できたら、保存を妨げていたエラーだけを解消する", checkMinuteRecovery)),
  whenPharmacy(collected("1733 編集中も提供状態に従い、操作者変更と取得失敗をまたいで最短間隔を保つ", checkOpenIntervalCapability)),
  whenPharmacy(collected("1733 患者を切り替えた後の遅い応答で分指定を開かず、時間指定を保つ", checkStaleCapability)),
  whenPharmacy(collected("1733 最短間隔は単位を変えたら再入力し、取消・未指定・上限・変換中を区別する", checkMinuteControls)),
  whenPharmacy(collected("1733 対応する画面だけで訂正し、確認・前回差・履歴・手帳の単位を保つ", checkCapabilityAndReview)),
];
