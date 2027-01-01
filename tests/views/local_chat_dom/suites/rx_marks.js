"use strict";
const assert = require("node:assert/strict");
const {content, settle, button, document, listeners, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxChecked} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkEntrySummaryStates() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    const summary = form.querySelector(".rx-entry-summary"), row = form.grid.rows()[0];
    const show = async entry_summary => {
      h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {entry_summary});
      form.grid.changed();
      h.flush(); await settle();
      assert.equal(summary.querySelector("button"), null);
      assert.doesNotMatch(content(summary), /変更 0薬/);
      return content(summary);
    };
    const dispensing = {show_comparison: true, same_count: 4, changed_count: 0};
    const ready = {status: "ready", dispensing, administration: {status: "ready", individual_count: 1,
      start_date_groups: [{started_on: "2027-01-01", positions: [1, 2], rp_count: 1, show_year: true}]}};
    assert.match(await show(ready), /方法は前回どおり 4薬.*継続候補 2027\/1\/1から 1剤.*個別確認 1剤/s);
    ready.administration.start_date_groups[0].started_on = form.grid.rpOf(row).inputs.started_on.value;
    assert.match(await show(ready), /前回の続き 2026\/11\/20から 1剤/);
    for (const status of ["new_patient", "temporary_only", "no_comparison"]) {
      assert.equal(await show({status, dispensing: {show_comparison: false}}), "");
    }
    for (const [status, label] of [["loading", "照合中"], ["not_fetched", "未取得"], ["failed", "取得失敗"]]) {
      assert.match(await show({status}), new RegExp(label));
    }
    assert.equal(await show({...ready, disabled: true}), "");
    assert.equal(await show(undefined), "");
    const wrong = {position: 1, bucket: "dispensing_changed", rp_no: 1, drug_name: "別の薬"};
    assert.match(await show({...ready, dispensing: {...dispensing, same_count: 3, changed_count: 1},
      references: {dispensing_changed: [wrong]}}), /変更 1薬/);
    const prior = {source: {position: 2, version: 3}, drug_name: "合成薬E", label: "前回との対応未確定"};
    await show({...ready, previous_only: {total_count: 1, items: [prior]}});
    assert.match(content(summary), /方法は前回どおり 4薬.*前回分の確認 1件.*前回2行目 第3版.*合成薬E.*対応未確定/s);
    assert.doesNotMatch(content(summary), /中止/);
    const amount = row.inputs.amount, value = amount.value, other = form.grid.rows()[1].inputs.drug_name;
    const posts = h.posts.length;
    for (const corrected of [false, true]) {
      h.type(form, "", amount);
      form.listeners.pointerdown({pointerId: 1, button: 0, target: other});
      other.focus();
      h.flush(); await settle();
      assert.match(content(summary), /照合中/);
      if (corrected) h.type(form, value, amount);
      listeners.pointerup.at(-1)({type: "pointerup", pointerId: 1});
      h.flush(); await settle();
      if (corrected) assert.match(content(summary), /前回どおり/);
      else {
        assert.equal(content(summary), "");
        assert.match(content(form.querySelector(".rx-outlook")), /必要な欄を入力/);
        assert.ok(document.activeElement === other);
        assert.equal(h.posts.length, posts);
        h.type(form, value, amount);
        h.flush(); await settle();
      }
    }
    let release;
    h.writes["pharmacy/prescription.preview"] = sent => new Promise(resolve => {
      release = () => resolve(rxChecked(sent, {entry_summary: ready}));
    });
    form.grid.changed();
    h.flush(); await settle();
    assert.match(content(summary), /照合中/);
    h.type(form, "別の入力", row.more.comment);
    assert.match(await show({status: "failed"}), /取得失敗/);
    release(); await settle();
    assert.match(content(summary), /取得失敗/);
    assert.doesNotMatch(content(summary), /前回どおり/);
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkRemovedPreparationBasis() {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord({prep_groups: []});
  for (const line of record.lines) line.one_pack = false;
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const {grid} = form, [first, second] = grid.rows();
    const previous = {issued_on: "2026-10-01", prescription_id: 5, version: 2};
    const ref = {position: 1, rp_no: 1, bucket: "dispensing_changed", drug_name: record.lines[0].drug_name,
      source: {...previous, position: 2}, basis_kinds: ["one_pack", "processing"]};
    const prior = {kind: "one_pack", state: "missing", previous_number: 1, number: null, positions: [],
      previous_positions: [2], fields: [{key: "timings", label: "服用時点", before: "朝・夕", after: "（空）"}]};
    const marks = {lines: [], missing: [], groups: [prior, {...prior, previous_number: 2, previous_positions: [1]}], mixes: []};
    const instruction = {kind: "processing", status: "different", changed_axes: ["presence"],
      previous_positions: [2], current_positions: [], uncomparable_axes: []};
    const inspect = async line_pairs => {
      h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous, marks, line_pairs,
        comparison_state: "ok", differences: ["前回の一包化1　服用時点 朝・夕", "前回の一包化2　服用時点 昼"],
        instruction_comparison: {status: "different", items: [instruction]},
        entry_summary: {status: "ready", dispensing: {show_comparison: true, changed_count: 1},
          references: {dispensing_changed: [ref]}}});
      grid.changed();
      h.flush(); await settle();
      second.inputs.amount.focus();
      second.inputs.amount.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      button(form.querySelector(".rx-entry-summary"), "変更 1薬").click();
      assert.ok(document.activeElement === first.inputs.drug_name);
      const text = content(first.querySelector(".rx-entry-basis"));
      button(form, "元の位置へ").click();
      assert.ok(document.activeElement === second.inputs.amount);
      return text;
    };
    const text = await inspect([[1, 2], [2, 1]]);
    assert.match(text, /前回2行目.*加工.*指示の有無.*前回の一包化1.*朝・夕.*今回の処方に記載なし/s);
    assert.doesNotMatch(text, /一包化2|一包化の印|包装・加工の欄を確認|中止/);
    assert.match(content(grid.missing), /前回2行目.*一包化1.*今回の処方に記載なし.*朝・夕/s);
    for (const pairs of [[], [[2, 1], [2, 2]], [[2, 1], [1, 1]]]) {
      assert.doesNotMatch(await inspect(pairs), /前回の一包化|指示の有無/);
    }
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkStandalonePreparation() {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord({prep_groups: [], mixes: [], rp_numbers: [1, 1]});
  record.lines = record.lines.slice(0, 2);
  for (const line of record.lines) line.one_pack = null;
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const previous = {issued_on: "2026-10-01", prescription_id: 5, version: 2};
    const ref = {position: 1, rp_no: 1, bucket: "dispensing_changed", drug_name: record.lines[0].drug_name,
      source: {...previous, position: 2}, basis_kinds: ["one_pack"]};
    const marks = {lines: [], missing: [], groups: [], mixes: []};
    const pack = {kind: "one_pack", status: "different", before: true, after: false,
      previous_positions: [2], current_positions: [1]};
    const items = [pack];
    const data = {previous, marks, comparison_state: "ok", line_pairs: [[2, 1], [1, 2]],
      standalone_preparation_comparison: {items},
      entry_summary: {status: "ready", dispensing: {show_comparison: true, changed_count: 1},
        references: {dispensing_changed: [ref]}}};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, data);
    const [first, second] = form.grid.rows();
    const inspect = async () => {
      form.grid.changed();
      h.flush(); await settle();
      return content(form.querySelector(".rx-outlook"));
    };
    const removed = /一包化の印　前回あり → 今回なし/;
    const outlook = await inspect();
    assert.match(outlook, /変更1薬.*表示対象外 1薬/s);
    assert.match(outlook, removed);
    second.inputs.amount.focus();
    second.inputs.amount.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    button(form.querySelector(".rx-entry-summary"), "変更 1薬").click();
    assert.ok(document.activeElement === first.inputs.drug_name);
    assert.match(first.inputs.drug_name.getAttribute("aria-description"), removed);
    assert.doesNotMatch(content(first.querySelector(".rx-entry-basis")), /包装・加工の欄を確認/);
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === second.inputs.amount);
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    const review = h.reviews.at(-1).controls.map(content).join("");
    assert.match(review, removed);
    assert.match(review, new RegExp("今回1行目.*" + ref.drug_name));
    assert.doesNotMatch(review, /薬剤・調製欄に変更なし/);
    first.line.one_pack = true;
    items.push({...pack, kind: "mixing"});
    Object.assign(pack, {before: false, after: true});
    ref.basis_kinds.push("mixing");
    marks.lines.push({position: 1, previous_position: 2, state: "changed",
      fields: [{key: "days", label: "日数", before: "14", after: "28"}]});
    data.differences = ["合成の日数差"];
    assert.match(await inspect(), /変更1薬.*日数.*一包化の印　前回なし → 今回あり.*混合の印　前回あり → 今回なし/s);
    await form.onsubmit({preventDefault() {}});
    assert.match(h.reviews.at(-1).controls.map(content).join(""), /合成の日数差.*一包化の印.*混合の印/s);
    ref.source.version++;
    assert.doesNotMatch(await inspect(), /前回あり|前回なし/);
    ref.source.version--;
    form.grid.loadInstructions([{kind: "mixing", status: "confirmed", origin: {kind: "manual"},
      targets: [{scope: "line", number: 1}], value: {method: "compound", mix_scope: "single_agent", note: "合成補足"}}]);
    form.grid.drawInstructions();
    data.instruction_comparison = {status: "different", items: [{kind: "mixing", status: "different",
      previous_number: 1, current_number: 1, previous_positions: [2], current_positions: [1],
      changed_axes: ["note"], uncomparable_axes: []}]};
    const mixed = /混合の印　前回あり → 今回なし/;
    assert.match(await inspect(), /指示の補足に変更.*混合の印　前回あり → 今回なし/s);
    button(form.querySelector(".rx-entry-summary"), "変更 1薬").click();
    assert.match(first.inputs.drug_name.getAttribute("aria-description"), mixed);
    assert.match(content(first.querySelector(".rx-entry-basis")), /今回.*追加指示1.*合成補足/s);
    assert.match(content(first.querySelector(".rx-entry-basis")), /混合の印　前回あり → 今回なし.*指示の補足/s);
    button(form, "元の位置へ").click();
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 3);
    assert.match(h.reviews.at(-1).controls.map(content).join(""), mixed);
    items[1].previous_positions = [1];
    assert.match(await inspect(), /混合の印　比較不能/);
    items.pop(); // Only the instruction changed. Its shared basis code cannot establish a mark.
    assert.doesNotMatch(await inspect(), /混合の印/);
    data.instruction_comparison.items[0].changed_axes = ["presence"];
    assert.doesNotMatch(await inspect(), /混合の印/);
    delete data.instruction_comparison;
    ref.bucket = "dispensing_uncomparable";
    items[0] = {kind: "one_pack", status: "uncomparable", previous_positions: [], current_positions: [1]};
    ref.basis_kinds = ["one_pack_uncomparable"];
    ref.source = null;
    data.entry_summary.references = {dispensing_uncomparable: [ref]};
    data.entry_summary.dispensing = {show_comparison: true, uncomparable_count: 1};
    const unknown = await inspect();
    assert.match(unknown, /一包化の印　比較不能/);
    assert.doesNotMatch(unknown, /前回あり|前回なし/);
    assert.equal(h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkEntryMethodValues() {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord({prep_groups: [], mixes: [], rp_numbers: [1, 1]});
  record.lines = record.lines.slice(0, 2);
  for (const line of record.lines) line.one_pack = null;
  const packing = (number, group_label) => ({kind: "packing", status: "confirmed", origin: {kind: "manual"},
    targets: [{scope: "line", number}], timings: ["morning"], value: {method: "separate", group_label}});
  record.instructions = [packing(2, "別の薬の包"), packing(1, "合成朝包")];
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const previous = {issued_on: "2026-10-01", prescription_id: 5, version: 2};
    const ref = {position: 1, rp_no: 1, bucket: "dispensing_changed", drug_name: record.lines[0].drug_name,
      source: {...previous, position: 2}, basis_kinds: ["packing"]};
    const marks = {lines: [], missing: [], groups: [], mixes: []};
    const entry = {kind: "packing", status: "different", current_number: 2, previous_number: 1,
      previous_positions: [2], current_positions: [1], changed_axes: ["method"], uncomparable_axes: []};
    const data = {previous, marks, comparison_state: "ok", line_pairs: [[2, 1], [1, 2]],
      instruction_comparison: {status: "different", items: [entry]},
      entry_summary: {status: "ready", dispensing: {show_comparison: true, changed_count: 1},
        references: {dispensing_changed: [ref]}}};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, data);
    const inspect = async () => {
      form.grid.changed();
      h.flush(); await settle();
      button(form.querySelector(".rx-entry-summary"), "変更 1薬").click();
      const row = form.grid.rows()[0], text = content(row.querySelector(".rx-entry-basis"));
      assert.ok(document.activeElement === row.inputs.drug_name);
      assert.doesNotMatch(text, /別の薬の包/);
      button(form, "元の位置へ").click();
      return text;
    };
    assert.match(await inspect(), /今回.*追加指示2.*包装.*別包.*合成朝包.*朝.*変更あり（方法）/s);
    for (const number of [1, null, 3]) {
      entry.current_number = number;
      assert.doesNotMatch(await inspect(), /合成朝包/);
    }
    delete data.instruction_comparison;
    form.grid.loadInstructions([]);
    form.grid.drawInstructions();
    ref.basis_kinds = ["line_method_change"];
    marks.lines.push({position: 1, previous_position: 2, state: "changed",
      fields: [{key: "pack_exclusion", label: "包外", before: "遮光", after: "（空）"}]});
    const removed = await inspect();
    assert.match(removed, /包外　前回 遮光 → 今回 指定なし/);
    assert.doesNotMatch(removed, /包装・加工の欄を確認/);
    data.line_pairs = [];
    assert.doesNotMatch(await inspect(), /遮光|指定なし/);
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkRxMarks() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    const grid = form.grid, [first, second] = grid.rows();
    const field = {key: "days", label: "日数", before: "14", after: "28"};
    const marks = {lines: [{position: 1, state: "changed", fields: [field]}, {position: 2, state: "uncertain", fields: []}],
      missing: [{position: 3, state: "missing", text: "今回の処方に記載なし 合成錠"}],
      groups: [{number: 1, kind: "one_pack", positions: [1], state: "added", fields: [
        {key: "timings", label: "服用時点", before: "（空）", after: "朝"},
        {key: "note", label: "指示", before: "（空）", after: "（空）"},
        {key: "label", label: "名前", before: "（空）", after: "包A"}]}],
      mixes: [{number: 1, previous_number: 2, positions: [3, 4], state: "uncertain",
        fields: [{key: "ratio_text", label: "比率", before: "1:2", after: "1:1"}]}]};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous: {issued_on: "2026-11-01"}, marks, differences: ["合成差分"]});
    const amount = first.more.comment;
    h.type(form, "2", amount);
    h.flush(); await settle();
    assert.match(content(grid.rps()[0].querySelector(".rx-days")), /変更 日数 14 → 28/);
    assert.match(content(second.querySelector(".rx-c-name")), /対応未確定/);
    assert.equal(content(grid.prepTarget("prep_groups", 1).querySelector(".rx-diff")), "追加");
    assert.match(content(first.parts.prep), /一包化1.*追加.*服用時点 朝.*名前 包A/s);
    assert.doesNotMatch(content(first.parts.prep) + content(grid.legend), /（空）|調剤グループ1/);
    assert.match(content(grid.legend), /混合1.*対応未確定.*比率 1:2 → 1:1/s);
    assert.match(content(grid.missing), /記載なし/);
    h.type(form, "1", amount);
    assert.equal(form.querySelectorAll(".rx-diff").length, 0);
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent);
    h.flush(); await settle();
    assert.equal(form.querySelectorAll(".rx-diff").length, 0);
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /変更なし/);

    // An instruction-only difference stays on its own drug, as well as in the single review panel.
    const box = grid.instructionComparisonBox;
    const earlier = {issued_on: "2026-11-01"};
    const loneChange = {kind: "schedule", status: "different", changed_axes: ["quantity"],
      current_positions: [2], previous_positions: [1], uncomparable_axes: []};
    const missing = {kind: "processing", status: "uncomparable", changed_axes: [], uncomparable_axes: ["confirmation"],
      previous_positions: [3], current_positions: []};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous: earlier,
      marks: {lines: [], missing: [], groups: [], mixes: []}, differences: [],
      instruction_comparison: {status: "different", items: [loneChange, missing]}});
    h.type(form, "合成の変更", amount);
    h.flush(); await settle();
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /変更なし/);
    assert.match(content(box), /服用スケジュール（数量）/);
    assert.match(content(box), /前回1行目 → 今回2行目/);
    assert.doesNotMatch(content(first.querySelector(".rx-c-name")), /数量/);
    assert.match(content(second.querySelector(".rx-c-name")), /変更あり（数量）/);
    assert.match(content(grid.missing), /加工.*要確認.*薬剤師確認/);
    const comparison = form.querySelector(".rx-comparison");
    assert.equal(comparison.parentNode, form.querySelector(".rx-lines").parentNode);
    button(form, "差分・確認").click();
    assert.equal(comparison.parentNode, form.querySelector(".rx-rail"));
    assert.equal(form.querySelectorAll(".rx-comparison").length, 1);
    button(form, "処方内容").click();
    assert.equal(comparison.parentNode, form.querySelector(".rx-lines").parentNode);
    loneChange.uncomparable_axes.push("per_day");
    h.type(form, "併存", amount);
    h.flush(); await settle();
    assert.match(content(box), /数量、要確認 1日の回数/);
    assert.match(content(second.querySelector(".rx-c-name")), /変更あり（数量、要確認 1日の回数）/);
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "", issued);
    h.flush(); await settle();
    assert.ok(box.hidden);
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /11\/01|変更なし/);
    h.type(form, "次の入力", amount);
    assert.ok(box.hidden);
    assert.equal(content(box), "");
    assert.equal(form.querySelectorAll(".rx-diff").length, 0);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkComparedSourcesAndReturn() {
  const h = rxWorkspaceHarness();
  const form = h.run("rxForm")(1, rxPreviousRecord({issued_on: "2026-12-25"}), () => {});
  document.body.append(form);
  try {
    await settle();
    const [first, second, third] = form.grid.rows(), outlook = form.querySelector(".rx-outlook");
    const lines = form.grid.collect().lines;
    const previous = {prescription_id: 5, version: 4, issued_on: "2026-12-01", institution: "合成医院", department: "内科"};
    const marks = {lines: [
      {state: "changed", position: 1, previous_position: 2, fields: [{key: "daily", label: "1日量", before: "2錠", after: "1錠"}]},
      {state: "uncertain", position: 2, fields: []}, {state: "added", position: 3, fields: []}],
      missing: [{position: 1, state: "uncertain", text: "対応未確定　前回1行目 見本錠B 5mg"},
        {position: 5, state: "missing", text: "今回の処方に記載なし　見本錠C"}], groups: [], mixes: []};
    const instruction = {kind: "continuous_infusion", status: "different", previous_positions: [2], current_positions: [1],
      changed_axes: ["concentration"], uncomparable_axes: ["duration"], value: {note: "非表示の注記", amount: "912.37"},
      confirmation: "非表示の確認記録"};
    const layer = (position, origin, amount, days) => ({position, origin_key: "pos:" + origin, origin_position: origin,
      drug_name: lines[[1, 0, 2, 3][origin - 1]].drug_name, amount, unit: "錠", days});
    const paper = {present: true, header: {issued_on: "2026-12-25", version: 2},
      lines: [layer(1, 1, "1", 7), layer(2, 2, "3", 28), layer(3, 3), layer(4, 4)]};
    const registered = {present: true, header: {prescription_id: 7, version: 3},
      lines: [layer(1, 2, "1", 28), layer(2, 1, "1", 28), layer(3, 3), layer(4, 4)],
      trace: {row_ids: [2, 1, 3, 4], excluded: []}};
    const diff = {original_version: 2, revised_version: 3, header_changes: [
      {field: "department", original: "内科", revised: "総合内科"}, {field: "note", original: "非表示の備考"}],
      line_changes: [
        {original_position: 1, revised_position: 2, status: "changed", origin_key: "pos:1",
          fields: [{field: "days", original: 7, revised: 28}]},
        {original_position: 2, revised_position: 1, status: "changed", origin_key: "pos:2",
          fields: [{field: "amount", original: "3", revised: "1"}]}]};
    const compared = {previous, comparison_state: "ok", marks, instruction_comparison: {status: "different", items: [instruction]},
      three_layer: {layers: {paper_origin: paper, registered}, comparisons: {origin_vs_registered: diff}}};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, compared);
    const edit = async text => {h.type(form, text, first.more.comment); h.flush(); await settle();};
    await edit("比較");
    button(form, "差分・確認").click();
    const text = content(outlook);
    assert.match(text, /交付日 .*12\/1.*合成医院 内科 処方ID 5 第4版.*変更1薬.*比較不能2薬.*今回だけ1薬.*前回だけ1薬/s);
    assert.match(text, /紙の原指示と今回の入力.*交付日 .*12\/25.*第2版.*変更2薬.*受付1欄.*診療科 内科 → 総合内科/s);
    assert.match(text, /前回5行目だけ.*見本錠C/s);
    assert.doesNotMatch(text, /中止|実施済み|非表示|912\.37|指示なし|変更なし/);
    const buttons = outlook.querySelectorAll(".rx-compare-jump");
    assert.equal(buttons.length, 4);
    assert.match(content(buttons[0].parentNode), /前回2行目.*2錠 → 1錠.*濃度に変更.*投与時間は比較不能.*紙2行目.*3錠 → 1錠/s);
    assert.match(content(buttons[1].parentNode), /対応不明.*紙1行目.*7日分 → 28日分/s);
    assert.match(content(buttons[2].parentNode), /今回だけ/);
    assert.equal(buttons[3].parentNode.hidden, true);
    const before = [h.reads.length, h.posts.length], snapshot = JSON.stringify(form.grid.collect());
    const filter = outlook.querySelector(".rx-compare-filter");
    assert.match(content(outlook), /表示対象外 1薬/);
    filter.click();
    assert.equal(buttons[3].parentNode.hidden, false);
    buttons[1].click();
    assert.equal(document.activeElement, second.inputs.drug_name);
    assert.equal(form.dataset.stage, "lines");
    button(form, "差分・確認").click();
    filter.click();
    assert.equal(buttons[1].parentNode.hidden, false);
    assert.equal(buttons[1].getAttribute("aria-current"), "true");
    filter.click();
    assert.match(content(outlook), /選択中.*見本錠B 10mg/);
    assert.deepEqual([h.reads.length, h.posts.length], before);
    assert.equal(JSON.stringify(form.grid.collect()), snapshot);
    const level = h.model.meta.write_level;
    h.model.meta.write_level = "read";
    buttons[2].click();
    assert.notEqual(document.activeElement, third.inputs.drug_name);
    h.model.meta.write_level = level;
    // A paper or registered layer without an integer header version cannot be compared.
    for (const [layer, key] of [[paper, "original_version"], [registered, "revised_version"]]) {
      const {header} = layer, version = diff[key];
      const unusable = [undefined, {...header, version: undefined}, {...header, version: String(version)}];
      for (const [index, broken] of unusable.entries()) {
        layer.header = broken;
        diff[key] = broken?.version;
        await edit(key + "の版を使えない" + index);
        assert.match(content(outlook), /紙と比較不能/);
        assert.doesNotMatch(content(outlook), /3錠 →|7日分 →/);
      }
      layer.header = header;
      diff[key] = version;
    }
    diff.revised_version++;
    await edit("版が異なる");
    assert.match(content(outlook), /紙と比較不能/);
    assert.doesNotMatch(content(outlook), /3錠 →|7日分 →/);
    buttons[0].click();
    assert.equal(form.dataset.stage, "review");
    diff.revised_version--;
    registered.trace.row_ids = [1, 1, 3, 4];
    await edit("元行が重複");
    assert.doesNotMatch(content(outlook), /3錠 →|7日分 →/);
    registered.trace.row_ids = [2, null, 3, 4];
    registered.trace.excluded = [1];
    registered.lines[1].origin_key = "registered:2";
    diff.line_changes = [diff.line_changes[1], {status: "removed", original_position: 1, origin_key: "pos:1"},
      {status: "added", revised_position: 2, origin_key: "registered:2"}];
    await edit("同名の別行に差し替え");
    assert.match(content(outlook), /紙1行目だけ.*入力から外した薬.*紙になく今回の入力に追加/s);
    assert.doesNotMatch(content(outlook), /7日分 →|中止/);
    assert.equal(outlook.querySelectorAll(".rx-compare-jump").length, 4);
  } finally {form.remove(); h.restore();}
}

async function checkCorrectionReturn() {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord();
  const form = h.run("rxForm")(1, record, () => assert.fail("only navigating"));
  document.body.append(form);
  try {
    await settle();
    const previous = {prescription_id: 5, version: 4, issued_on: "2026-11-01"};
    let positions = [1, 2, 3];
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {
      previous: {...previous}, comparison_state: "ok", marks: {groups: [], mixes: [], missing: [],
        lines: positions.map(position => ({position, state: "added", fields: []}))},
    });
    const second = form.grid.rows()[1], outlook = form.querySelector(".rx-outlook");
    const jumps = () => outlook.querySelectorAll(".rx-compare-jump");
    const change = text => h.type(form, text, second.more.comment);
    const render = async () => {h.flush(); await settle();};
    const back = () => button(form, "前回との差に戻る").click();
    const selectSecond = () => {
      button(form, "差分・確認").click();
      assert.equal(jumps().filter(b => !b.parentNode.hidden).length, 3);
      const filter = outlook.querySelector(".rx-compare-filter");
      filter.click();
      assert.ok(!jumps()[3].parentNode.hidden);
      filter.click();
      jumps()[1].click();
      assert.ok(document.activeElement === second.inputs.drug_name);
    };
    change("比較"); await render();
    // A text field fires change on blur, even if the preview for its last input has already arrived.
    second.more.comment.dispatchEvent(new StubEvent("change", {bubbles: true}));
    selectSecond();
    for (const [stage, name, value] of [["差分・確認", "note", "処方全体の合成メモ"],
      ["受付・処方元", "received_at", "2026-11-19T11:05"]]) {
      back();
      assert.ok(document.activeElement === jumps()[1]);
      button(form, stage).click();
      const input = form.querySelector(`[name="${name}"]`), before = h.posts.length;
      h.type(form, value, input);
      assert.equal(jumps().length, 0, name + " retires the previous comparison");
      await render();
      input.dispatchEvent(new StubEvent("change", {bubbles: true}));
      await render();
      assert.equal(h.posts.length, before + 1, "blur must not repeat the comparison");
      assert.equal(h.posts.at(-1)[1].values[name], value);
      selectSecond();
    }
    change("訂正");
    back();
    assert.ok(document.activeElement === outlook, "wait on the comparison while its preview is outstanding");
    await render();
    assert.ok(document.activeElement === jumps()[1]);
    jumps()[1].click();
    positions = [1, 3];
    change("解消"); await render();
    back();
    assert.ok(document.activeElement === outlook.querySelector("h3"));
    assert.match(content(form.querySelector(".rx-next")), /差は解消/);
    assert.ok(jumps()[1].parentNode.hidden);
    outlook.querySelector(".rx-compare-filter").click();
    jumps()[1].click();
    change("表示を維持"); await render();
    back();
    assert.ok(document.activeElement === jumps()[1] && !jumps()[1].parentNode.hidden);
    jumps()[1].click();
    previous.version++;
    change("別の版"); await render();
    back();
    assert.ok(document.activeElement === outlook.querySelector("h3"));
    assert.match(content(form.querySelector(".rx-next")), /版が変わり/);
    // Reject stale links even without a fresh input event or a drug name change.
    const key = second.dataset.key;
    for (const changed of [() => {second.more.comment.value = "未比較";},
      () => {second.dataset.key = key + "-new";}, () => {record.version++;}]) {
      changed();
      jumps()[2].click();
      assert.equal(form.dataset.stage, "review");
      assert.match(content(form.querySelector(".rx-next")), /もう一度比較/);
      second.more.comment.value = "別の版";
      second.dataset.key = key;
    }
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkSavedDispensingCorrection() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const trace = {row_ids: [1, 2, 3, 4], excluded: []};
  const record = rxPreviousRecord({paper_origin: {version: 1, basis: "rx_original", trace}});
  const form = h.run("rxForm")(1, record, () => assert.fail("preview only"));
  document.body.append(form);
  try {
    await settle();
    assert.ok(record.lines.every(line => !Object.hasOwn(line, "position")));
    const header = {read_source_id: 9, version: 2, dispensed_on: "2026-11-20"};
    const edge = {prescription_position: 2, source_position: 1};
    const source = {...header, layer: {header}, prescription_id: 7, prescription_version: 3,
      pairs: [4, 1, 3].map(prescription_position => ({prescription_position, unmatched_reason: "missing"})).concat(edge),
      comparisons: [{...edge, fields: {days: {status: "different", prescription: 28, source: 14},
        usage: {status: "unknown", reason: "unverified_usage"}}}]};
    const registered = {present: true, header: {prescription_id: 7}, trace};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {
      paper_origin: sent.values.paper_origin, previous: {issued_on: "2026-11-01"}, comparison_state: "ok",
      marks: {lines: [], missing: [], groups: [], mixes: []},
      three_layer: {layers: {registered}, dispensing_sources: [source]},
    });
    h.review(() => false);
    button(form, "差分・確認").click();
    h.type(form, "メモだけ訂正", form.querySelector('[name="note"]'));
    await form.onsubmit({preventDefault() {}});
    const outlook = form.querySelector(".rx-outlook"), jumps = outlook.querySelectorAll(".rx-compare-jump");
    assert.match(content(outlook), /相違1薬.*比較不能1薬.*未照合3薬.*表示対象外 0薬/s);
    assert.equal(jumps.length, 4);
    for (const [i, jump] of jumps.entries()) {
      assert.equal(jump.parentNode.hidden, false);
      assert.match(content(jump.parentNode), i === 1 ? /資料ID 9 第2版.*調剤1行目/ : /手帳と未照合/);
    }
    const calls = [h.reads.length, h.posts.length];
    jumps[1].click();
    assert.equal(document.activeElement, form.grid.rows()[1].inputs.drug_name);
    button(form, "差分・確認").click();
    assert.deepEqual([h.reads.length, h.posts.length], calls);
    assert.equal(h.reviews.length, 1);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkDebouncedReturnToSameDate() {
  const h = rxWorkspaceHarness();
  const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("preview only"));
  document.body.append(form);
  try {
    await settle();
    const date = form.querySelector('[name="issued_on"]'), outlook = form.querySelector(".rx-outlook"), pending = [];
    h.writes["pharmacy/prescription.preview"] = sent => new Promise(resolve => pending.push(version => resolve(rxChecked(sent, {
      previous: {prescription_id: 5, version, issued_on: "2026-11-01"}, comparison_state: "ok",
      marks: {lines: [{position: 1, state: "added", fields: []}], missing: [], groups: [], mixes: []},
    }))));
    h.type(form, "2026-11-20", date);
    h.flush(); await settle();
    assert.equal(pending.length, 1);
    h.type(form, "2026-11-21", date);
    h.type(form, "2026-11-20", date);
    h.flush(); await settle();
    assert.equal(pending.length, 2, "the intermediate date never reached the server");
    pending[0](4);
    await settle();
    assert.doesNotMatch(content(outlook), /第4版/);
    assert.equal(outlook.querySelector(".rx-compare-jump"), null);
    h.review(() => false);
    const review = form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(pending.length, 2, "the same edit still shares the outstanding preview with review");
    pending[1](5);
    await review;
    assert.match(content(outlook), /第5版/);
    assert.ok(outlook.querySelector(".rx-compare-jump"));
    assert.equal(h.reviews.length, 1);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkPriorEditionAndScope() {
  const h = rxWorkspaceHarness();
  try {
    const copy = rxPreviousRecord({issued_on: "2026-12-15", department: "外科", prescription_kind: "temporary",
      effective_source_id: 10, dispensed_on: "2026-12-17"});
    h.answers["hc/pharmacy/prescriptions"] = {items: [copy], previous: [copy], more: false};
    const form = h.run("rxForm")(1, null, () => {}, {doFrom: copy});
    await settle();
    const outlook = form.querySelector(".rx-outlook"), pending = [];
    const prior = {issued_on: "2026-12-01", prescription_id: 2, version: 4, institution: "合成医院", department: "内科"};
    const base = {previous: prior, comparison_state: "ok", marks: {lines: [], groups: [], mixes: [], missing: []}};
    h.writes["pharmacy/prescription.preview"] = sent => new Promise(resolve => pending.push(fields => resolve(rxChecked(sent, fields))));
    const issue = form.querySelector('[name="issued_on"]');
    h.type(form, "regular", form.querySelector('[name="prescription_kind"]'));
    for (const date of ["2026-12-25", "2026-12-26", "2026-12-25"]) {
      h.type(form, date, issue);
      h.flush();
      await settle();
    }
    assert.equal(pending.length, 3);
    pending[2](base);
    await settle();
    assert.match(content(outlook), /前回との違い.*12\/1.*内科.*第4版.*前回Doの写し元（臨時）.*12\/15.*外科.*第3版.*調剤日.*12\/17/s);
    assert.doesNotMatch(content(outlook), /定期|中止|別紙|実施済み/);
    for (const resolve of pending.slice(0, 2)) resolve({...base, previous: {...prior, version: 9}});
    await settle();
    assert.doesNotMatch(content(outlook), /第9版/);
    // The preview must echo the submitted medication changes, so the editor submits the one under test.
    const changes = [
      {relation: "stop", previous: {prescription_id: 2, version: 3, position: 5}, confirmation: "confirmed", evidence: "非表示"}];
    form.grid.medication.collect = () => ({medication_changes: changes});
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {...base, medication_changes: changes});
    h.type(form, "指示", form.grid.rows()[0].more.comment);
    h.flush(); await settle();
    assert.match(content(outlook), /中止指示の参照先.*処方ID 2 第3版 5行目.*別の版/);
    assert.doesNotMatch(content(outlook), /非表示|実施済み|今回5行目/);
    assert.equal(form.grid.collect().lines.length, 4);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkHistoryCopyDates() {
  const h = rxWorkspaceHarness();
  const source = rxPreviousRecord({issued_on: "2024-12-15", dispensed_on: "2024-12-17", entry_method: "read"});
  const box = h.run("rxDraftFrom")(source, async () => {});
  document.body.append(box);
  try {
    await button(box, "下書きを作る").onclick();
    await settle();
    const form = box.querySelector("form"), issued = form.querySelector('[name="issued_on"]');
    assert.equal(issued.value, "");
    h.type(form, "2026-12-25", issued);
    h.flush(); await settle();
    button(form, "差分・確認").click();
    const text = content(form.querySelector(".rx-outlook"));
    assert.match(text, /写し元の処方.*交付日 2024\/12\/15.*処方ID 7 第3版.*手帳の調剤日 2024\/12\/17/s);
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    const [review] = h.reviews;
    assert.match(review.fields.find(([label]) => label === "履歴で選んだ写し元の処方")[1], /2024\/12\/15.*手帳の調剤日 2024\/12\/17/);
    assert.match(review.controls.map(content).join(""), /交付日 2024\/12\/15.*手帳の調剤日 2024\/12\/17/s);
    const {values} = h.posts.at(-1)[1];
    assert.equal(values.issued_on, "2026-12-25");
    assert.equal(values.dispensed_on, undefined, "the book's date belongs to the source only");
    assert.equal(h.created().length, 0);
  } finally {box.remove(); h.restore();}
}

function checkComparisonWithoutInventedLinks() {
  const h = rxWorkspaceHarness();
  try {
    const compare = h.run("rxPrescriptionComparison");
    const prior = {prescription_id: 2, version: 4, issued_on: "2026-12-01", department: "内科"};
    const copy = {...prior, prescription_kind: "regular", label: "前回Doの写し元"};
    const render = (values, source = copy) => {
      const root = document.createElement("div");
      root.append(...compare({lines: [{drug_name: "合成錠"}, {drug_name: "合成錠"}], ...values},
        {copy: source, kinds: h.run("RX_KINDS"), defaults: "いつもの調剤方法（2026-12-20の版）"}));
      return root;
    };
    const marks = {lines: [1, 2].map(position => ({position, previous_position: 1, state: "changed",
      fields: [{key: "daily", label: "1日量", before: "913錠", after: "2錠"}]})), missing: [], groups: [], mixes: []};
    const section = render({marks, previous: prior, regular_copy: {positions: [1, 2]}});
    assert.match(content(section), /比較不能2薬.*定期内服の写し元（定期）.*処方ID 2 第4版.*患者の初期値.*12-20/s);
    assert.doesNotMatch(content(section), /913錠|変更なし/);
    const other = render({comparison_state: "no_same_source", unchosen: prior}, {...copy, prescription_id: 8,
      department: "外科", prescription_kind: ""});
    assert.match(content(other), /処方元の違う処方とは比べていません.*比較対象外.*内科.*区分未確認.*外科/s);
    assert.doesNotMatch(content(other), /定期|中止|記載なし/);
    const none = render({comparison_state: "first", unchosen: null}, null);
    assert.match(content(none), /比べる前回の処方はありません/);
    assert.doesNotMatch(content(none), /処方ID 2|中止|交付済み|実施済み/);
    assert.equal(none.querySelector(".rx-compare-jump"), null);
  } finally {h.restore();}
}


async function checkUnlistedTour() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const previous = {prescription_id: 5, version: 2, issued_on: "2026-09-01"};
    const candidate = (n, version = 2) => ({source_prescription_id: 5, source_prescription_version: version,
      source_position: n, revision: "rx-" + n, state: "pending",
      source_info: {drug_name: "合成錠F", strength: n + "mg", issued_on: "2026-09-01", institution: "合成医院"},
      evidence: [{adjustment_id: n, version: 3, prescription_id: 6, prescription_version: 4,
        issued_on: "2026-10-01", outcome: "not_dispensed", reason: "手持ちを確認", inquiry_id: 8, inquiry_version: 2}]});
    const first = candidate(1), second = candidate(2);
    const missing = {status: "ok", revision: "edition", candidates: [first, {...first}, second], unresolved: []};
    const prior = [2, 3].map(version => ({source: {...previous, version, position: 1}, drug_name: "合成錠F", state: "not_in_current"}));
    const data = {previous, comparison_state: "ok", marks: {lines: [], missing: [], groups: [], mixes: []},
      entry_summary: {status: "ready", dispensing: {show_comparison: true, same_count: 4},
        previous_only: {total_count: 2, items: prior}, change_navigation: {zero_dispense: {
          status: "ok", revision: "edition", targets: [first, second], count: 2, held_count: 0}}}, zero_dispense: missing};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, data);
    const summary = form.querySelector(".rx-entry-summary");
    const draw = async () => {form.grid.changed(); h.flush(); await settle();};
    await draw();
    assert.match(content(summary), /前回分の確認 1件.*第3版.*今回の記載を確認 2薬/s);
    const input = form.grid.rows()[1].inputs.amount;
    input.focus();
    input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    const posts = h.posts.length, snapshot = JSON.stringify(form.grid.collect());
    const tour = summary.querySelector('[data-reason="unlisted"]');
    tour.click();
    assert.equal(document.activeElement.tagName.toLowerCase(), "h4");
    assert.match(content(document.activeElement), /合成錠F.*1mg/);
    assert.match(content(summary), /1\/2.*手持ちを確認.*照会8・第2版/s);
    button(summary, "次へ").click();
    assert.match(content(document.activeElement), /合成錠F.*2mg/);
    button(summary, "元の位置へ").click();
    assert.ok(document.activeElement === input);
    assert.equal(h.posts.length, posts);
    assert.equal(JSON.stringify(form.grid.collect()), snapshot);
    data.entry_summary.change_navigation.zero_dispense.targets = [second, first];
    await draw();
    assert.equal(summary.querySelector('[data-reason="unlisted"]'), null);
    delete data.entry_summary.change_navigation.zero_dispense;
    missing.status = "failed";
    await draw();
    tour.click();
    assert.equal(summary.querySelector('[data-reason="unlisted"]'), null);
    assert.match(content(summary), /取得失敗/);
    assert.doesNotMatch(content(form.querySelector(".rx-outlook")), /手持ちを確認|変更なし/);
    missing.status = "ok";
    missing.candidates = [];
    missing.unresolved = [{source_prescription_id: 5, source_prescription_version: 2, source_position: 1,
      reason: "scope_unknown"}];
    data.marks.missing = [{position: 1, state: "uncertain", text: "合成錠F（規格不明）"}];
    await draw();
    assert.match(content(summary), /前回分の確認 2件.*第2版.*合成錠F/s);
    assert.match(content(form.querySelector(".rx-outlook")), /比較不能.*合成錠F（規格不明）/s);
    assert.match(content(summary), /照合保留 1件.*対象範囲が不明/s);
    assert.doesNotMatch(content(summary), /非交付|交付なし|0薬/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkOutlookReadReuse() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const {form, node, open} = await require("../rx_support").rxOutlookEditor(h);
    const {rxOutlookReply} = require("../rx_support");
    let revision = "before", reads = 0;
    h.writes["pharmacy/prescription.preview"] = body => {
      if (body.next_regular_outlook) reads++;
      const outlook = rxOutlookReply(body, {zero_dispense_status: "ok"});
      const target = {position: null, drug_name: "合成錠G", timing: null, source_ref: {
        source_prescription_id: 3, source_prescription_version: 2, source_position: 5}};
      outlook.current.push({...target, text: "振替で今回で終了"});
      outlook.details.push({...target, label: "今回で終了", classification: "ends_this_time", reference: "previous_zero_dispense",
        reasons: ["transfer"], period_status: "ends_this_time"});
      return rxChecked(body, {zero_dispense: {status: "ok", candidates: [], unresolved: [], revision},
        next_regular_outlook: outlook});
    };
    h.flush(); await settle();
    await open();
    assert.match(content(node), /照合済み、確認候補なし/);
    assert.match(content(node), /合成錠G.*今回で終了.*振替.*処方ID 3 第2版 5行目/s);
    node.open = false;
    await node.ontoggle();
    await open();
    assert.equal(reads, 1);
    revision = "after";
    form.grid.changed(); h.flush(); await settle();
    assert.doesNotMatch(content(node), /照合済み、確認候補なし/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

module.exports = [whenPharmacy(collected("1885 行のない薬の元版を照合して入力へ戻る", checkUnlistedTour)),
  whenPharmacy(collected("1887 見通しの開閉で再取得せず根拠変更時に失効", checkOutlookReadReuse)),
  whenPharmacy(collected("1876 未取得・年をまたぐ開始日・照合不能な対象", checkEntrySummaryStates)),
  whenPharmacy(collected("1876 単独の調製印の変更を比較・移動先・登録前に表示", checkStandalonePreparation)),
  whenPharmacy(collected("1876 包装の今回値と包外解除の根拠を対象薬に表示", checkEntryMethodValues)),
  whenPharmacy(collected("1876 前回だけの調製と追加指示は対応の確定した薬に表示", checkRemovedPreparationBasis)),
  whenPharmacy(collected("1423 checkRxMarks", checkRxMarks)),
  whenPharmacy(collected("1730 checkComparisonWithoutInventedLinks", checkComparisonWithoutInventedLinks)),
  whenPharmacy(collected("1731 前回差の同じ薬へ戻り、差の解消と別版を区別する", checkCorrectionReturn)),
  whenPharmacy(collected("1730 checkSavedDispensingCorrection", checkSavedDispensingCorrection)),
  whenPharmacy(collected("1730 checkDebouncedReturnToSameDate", checkDebouncedReturnToSameDate)),
  whenPharmacy(collected("1730 checkComparedSourcesAndReturn", checkComparedSourcesAndReturn)),
  whenPharmacy(collected("1730 checkHistoryCopyDates", checkHistoryCopyDates)),
  whenPharmacy(collected("1730 checkPriorEditionAndScope", checkPriorEditionAndScope))];
