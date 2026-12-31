"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, settle} = require("./runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxChecked} = require("./rx_support");

// Two same-named drugs can have different codes. Stored positions deliberately
// skip every other number while comparison ordinals are consecutive.
function comparison(sent, sets) {
  const lines = sent.values.lines.map((line, i) => ({...line, position: i * 2 + 2}));
  const base = {prescription_id: 5, version: 2};
  const methods = new Map(), refs = [], reasons = [], indices = new Map(), groups = [];
  const drugKeys = new Set();
  for (const [i, {positions, kind = "separate", proved = true, start}] of sets.entries()) {
    const group_key = "unit-" + i, unit_kind = proved ? "instruction" : "diff", timings = ["morning"];
    const targets = [], items = [];
    for (const n of positions) {
      const {drug_code, code_system, drug_name, position, rp_no} = lines[n - 1];
      const reference_id = "cr-" + (refs.length + 1), stable_key = "line-" + n;
      const drug_key = "drug-" + drug_code, previous_source = {...base, position: n};
      const row = {current_comparison_position: n, current_position: position};
      const bucket = "dispensing_changed";
      methods.set(position, {position, rp_no, drug_name, bucket, timings, source: previous_source});
      drugKeys.add(drug_key);
      const after_ref = {position: n, stored_position: position};
      items.push({drug_key, stable_key, drug: {drug_name, code_system, drug_code}, rp_no, timings,
        before_ref: {...previous_source}, after_ref: {...after_ref}});
      if (!indices.has(n)) indices.set(n, {comparison_position: n, position, reference_ids: []});
      indices.get(n).reference_ids.push(reference_id);
      refs.push({reference_id, stable_key, group_key, unit_kind, ...row, rp_no, drug_key, timings,
        previous_source, before_ref: {...previous_source}, after_ref, match_status: "current_line", dispensing_bucket: bucket});
      targets.push({...row, timing: "morning", reference_ids: [reference_id]});
    }
    groups.push({group_key, unit_kind, proved, change_kind: kind, base_edition: base, items, timings,
      drug_count: positions.length, effective_period: {starts_on: start, first_timing: "morning"}});
    reasons.push({group_key, targets});
  }
  const n = groups.filter(group => group.proved).length;
  return rxChecked(sent, {lines, previous: {...base, issued_on: "2026-10-20"}, entry_summary: {
    status: "ready", dispensing: {show_comparison: true, same_count: lines.length - methods.size,
      total_drugs: lines.length, changed_count: methods.size}, references: {dispensing_changed: [...methods.values()]},
    change_summary: {counts_consistent: true, total_drugs: lines.length, total_change_units: groups.length,
      instruction_count: n, diff_count: groups.length - n, affected_drug_count: drugKeys.size, affected_timing_count: 1},
    change_references: refs, grouped_changes: {groups}, reverse_index: {current_lines: [...indices.values()]},
    change_navigation: {reasons},
  }});
}

async function openChanges(h, length, choices, editing = true, alter) {
  const lines = Array.from({length}, (_, i) => rxElectronicLine("同名錠", {rp_no: 1 + Math.floor(i / 2),
    drug_code: String(690000001 + i), timings: ["morning"], amount: "10"}));
  const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  await settle();
  const grid = form.grid, rows = grid.rows(), field = rows.at(-1).inputs.amount;
  const summary = form.querySelector(".rx-entry-summary");
  h.writes["pharmacy/prescription.preview"] = sent => {
    assert.equal(sent.entry_summary, true);
    const reply = comparison(sent, choices);
    alter?.(reply.data.entry_summary, reply.data, sent);
    return reply;
  };
  button(form, "処方内容").click();
  if (editing) {
    field.focus();
    field.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    field.setSelectionRange(0, 2);
  }
  grid.changed();
  h.flush(); await settle();
  return {form, grid, rows, field, summary};
}

async function checkTour(length) {
  const h = rxWorkspaceHarness();
  try {
    const positions = Array.from({length}, (_, i) => i + 1);
    const {form, rows, grid, field, summary} = await openChanges(h, length, [{positions}]);
    const count = h.posts.length, before = JSON.stringify(grid.collect());
    const link = button(summary, "朝の別包　1指示・" + length + "薬");
    assert.ok(link, content(summary));
    link.click();
    for (let i = 0; i < length; i++) {
      const dest = rows[i].inputs.drug_name;
      assert.ok(document.activeElement === dest, "薬" + (i + 1));
      const tour = rows[i].querySelector(".rx-change-tour");
      assert.ok(tour && content(tour).includes((i + 1) + "/" + length));
      assert.ok(button(tour, "元の位置へ"));
      assert.equal(form.querySelectorAll(".rx-input-back").length, 1);
      button(tour, "次へ").click();
    }
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    button(form.querySelector(".rx-change-tour"), "前へ").click();
    assert.ok(document.activeElement === rows.at(-1).inputs.drug_name);
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === field);
    assert.deepEqual([field.selectionStart, field.selectionEnd], [0, 2]);
    assert.equal(form.querySelector(".rx-change-tour"), null);
    assert.equal(form.querySelectorAll(".rx-input-back").length, 1);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.equal(h.posts.length, count);
    button(summary, "変更 " + length + "薬").click();
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    assert.match(content(rows[0].querySelector(".rx-entry-basis")), /前回.*1行目/);
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === field);
  } finally {h.restore();}
}

async function checkSeparate() {
  const h = rxWorkspaceHarness();
  try {
    const choices = Array.from({length: 12}, (_, i) => ({positions: [i + 1]}));
    const {form, rows, summary} = await openChanges(h, 12, choices);
    const menu = summary.querySelector(".rx-entry-reasons");
    assert.match(content(menu), /12指示.*対象 12薬・1時点/);
    const links = menu.querySelectorAll("button");
    assert.equal(links.length, 12);
    assert.equal(new Set(links.map(link => link.textContent)).size, 12);
    assert.ok(links[6].textContent.includes(rows[6].drugLabel));
    menu.open = true;
    links[6].click();
    assert.ok(document.activeElement === rows[6].inputs.drug_name);
    assert.equal(menu.open, false);
    const tour = rows[6].querySelector(".rx-change-tour");
    assert.ok(tour.querySelectorAll("button").filter(node => !node.hidden).length === 1);
    button(form, "元の位置へ").click();
    assert.ok(!form.querySelector(".rx-change-tour"));
  } finally {h.restore();}
}

async function checkBackToReason() {
  const h = rxWorkspaceHarness();
  try {
    const {form, summary, rows} = await openChanges(h, 2, [{positions: [1]}, {positions: [2]}], false);
    const menu = summary.querySelector(".rx-entry-reasons");
    const [first, second] = menu.querySelectorAll("button");
    const input = rows[0].inputs.drug_name, focus = input.focus.bind(input);
    // Chrome dispatches focusin synchronously even for a temporary visit.
    input.focus = () => {focus(); input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));};
    menu.open = true;
    first.click();
    assert.ok(document.activeElement === input);
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === first);
    second.click();
    assert.ok(document.activeElement === rows[1].inputs.drug_name);
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === second);
  } finally {h.restore();}
}

async function checkPacketReferences(pharmacist) {
  const h = rxWorkspaceHarness({pharmacist});
  try {
    const choices = [{positions: [1, 2]}, {positions: [1], kind: "one_pack", start: "2026-11-23"}];
    const {form, rows, grid, summary, field} = await openChanges(h, 2, choices, true, (result, data, sent) => {
      assert.equal(sent.packet_references, pharmacist ? true : undefined);
      data.line_pairs = [[1, 1], [2, 2]];
      const first = result.grouped_changes.groups[0];
      for (const ref of [...first.items, ...result.change_references.slice(0, 2)]) ref.before_timings = ["evening"];
      const record = {reference_ids: ["cr-1", "cr-2"], observation_id: 8, observation_version: 3,
        timing: "evening", starts_on: "2026-11-21", ends_on: "2026-11-28"};
      // Also inject a projection for the clerk. Permission must still be checked at display time.
      result.packet_references = [
        record, {...record, observation_id: 9, timing: "morning"},
        {...record, observation_id: 10, reference_ids: ["cr-2"]},
        {...record, observation_id: 11, observation_version: null},
        {...record, observation_id: 12}, {...record, observation_id: 12, observation_version: 4},
        {...record, observation_id: 13, timing: "morning", reference_ids: ["cr-3"], ends_on: "2026-11-22"},
      ];
    });
    const menu = summary.querySelector(".rx-entry-reasons"), before = JSON.stringify(grid.collect());
    const [first, other] = menu.querySelectorAll("button"), count = h.posts.length;
    menu.open = true;
    first.click();
    for (const [index, row] of rows.entries()) {
      const field = row.inputs.drug_name;
      assert.ok(document.activeElement === field);
      const description = field.getAttribute("aria-description");
      const detail = row.querySelector(".rx-entry-basis");
      const inline = content(detail).replaceAll("\n", "");
      const views = [...form.querySelectorAll(".rx-entry-basis")];
      assert.equal(views.length, 2);
      for (const view of views) {
        const dates = [...view.querySelectorAll(".rx-entry-packet")].flatMap(packet => [...packet.querySelectorAll("time")]);
        const days = pharmacist ? Array(1 + index).fill(["2026-11-21", "2026-11-28"]).flat() : [];
        assert.deepEqual(dates.map(t => t.getAttribute("datetime")), days);
        assert.deepEqual(dates.map(t => content(t)), days);
      }
      for (const text of [description, inline]) {
        if (pharmacist) {
          assert.match(text, /旧包のセット.*夕.*2026-11-21〜2026-11-28.*現物記録8・第3版/);
          assert.equal(text.match(/現物記録8・/g).length, 1);
          assert.equal(text.includes("現物記録10・"), index === 1);
          assert.doesNotMatch(text, /現物記録(?:9|11|12|13)・/);
        } else assert.doesNotMatch(text, /旧包|現物記録/);
      }
      if (!index) button(form.querySelector(".rx-change-tour"), "次へ").click();
    }
    button(form, "元の位置へ").click();
    assert.ok(document.activeElement === field);
    assert.ok(rows.every(row => !row.inputs.drug_name.getAttribute("aria-description")?.includes("現物記録")));
    menu.open = true;
    other.click();
    const text = rows[0].inputs.drug_name.getAttribute("aria-description");
    assert.match(text, /2026-11-23朝から/);
    const basis = rows[0].querySelector(".rx-entry-basis");
    assert.match(content(basis).replaceAll("\n", ""), /変更の期間　2026-11-23朝から/);
    const firstDay = basis.querySelector(".rx-entry-effective").querySelector("time");
    assert.equal(firstDay.getAttribute("datetime"), "2026-11-23");
    assert.equal(content(firstDay), "2026-11-23朝から");
    assert.doesNotMatch(text, /現物記録/);
    assert.equal(text.includes("旧包のセット　未確認"), pharmacist);
    assert.equal(h.posts.length, count);
    assert.equal(JSON.stringify(grid.collect()), before);
  } finally {h.restore();}
}

async function checkPacketStop(access) {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const choices = [{positions: [1], start: "2026-11-23"}, {positions: [2]}];
    const {form, rows, grid, summary} = await openChanges(h, 2, choices, true, (result, data) => {
      data.line_pairs = [[1, 1], [2, 2]];
      const group = result.grouped_changes.groups[0], ref = result.change_references[0];
      for (const item of [group.items[0], ref]) {
        item.before_timings = access ? ["morning"] : ["morning", "evening"];
      }
      result.packet_references = [{reference_ids: [ref.reference_id], observation_id: 81,
        observation_version: 1, timing: access ? "morning" : "evening",
        starts_on: "2026-11-21", ends_on: "2026-11-28"}];
    });
    const menu = summary.querySelector(".rx-entry-reasons"), before = JSON.stringify(grid.collect());
    menu.open = true;
    menu.querySelector("button").click();
    const input = rows[0].inputs.drug_name, description = () => input.getAttribute("aria-description") || "";
    assert.ok(document.activeElement === input);
    if (access) {
      assert.match(description(), /現物記録81/);
      h.model.staff[0].qualifications = ["core.clerk"];
      form.refreshStaff();
      assert.doesNotMatch(description(), /旧包|現物記録/);
      assert.doesNotMatch(content(form), /現物記録81/);
      menu.open = true;
      menu.querySelector("button").click();
      assert.doesNotMatch(description(), /旧包|現物記録/);
    } else {
      assert.doesNotMatch(description(), /現物記録81/);
      assert.match(description(), /旧包のセット　未確認/);
    }
    assert.equal(JSON.stringify(grid.collect()), before);
  } finally {h.restore();}
}

async function checkOverlap() {
  const h = rxWorkspaceHarness();
  try {
    const choices = [{positions: [1, 2, 3], proved: false}, {positions: [1], kind: "one_pack", start: "2026-11-23"}];
    const {form, summary, grid, rows} = await openChanges(h, 20, choices);
    assert.match(content(summary), /方法は前回どおり 17薬\s+変更 3薬/);
    const menu = summary.querySelector(".rx-entry-reasons");
    assert.match(content(menu), /1指示・差分 1件.*対象 3薬・1時点/);
    assert.match(content(menu), /2026-11-23朝から/);
    const [diff] = menu.querySelectorAll("button");
    menu.open = true;
    diff.click();
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    const next = button(form.querySelector(".rx-change-tour"), "次へ");
    h.model.patient = 2;
    next.click();
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    h.model.patient = 1;
    grid.moveRow(rows[0], null);
    next.click();
    assert.ok(document.activeElement !== rows[1].inputs.drug_name);
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkHiddenReturn() {
  const h = rxWorkspaceHarness();
  try {
    const {form, summary, grid} = await openChanges(h, 4, [{positions: [1, 2]}], false);
    const link = button(summary, "朝の別包　1指示・2薬");
    const body = JSON.stringify(grid.collect()), posts = h.posts.length;
    for (const tab of ["調剤別", "服用・投与", "差分・確認", "受付・処方元"]) {
      link.click();
      assert.ok(form.querySelector(".rx-change-tour").contains(form.querySelector(".rx-input-back")));
      button(form, tab).click();
      const back = button(form.querySelector(".rx-next"), "元の位置へ");
      assert.ok(back && !back.hidden, tab + "でも処方に戻れる");
      assert.equal(form.querySelectorAll(".rx-input-back").length, 1);
      back.click();
      assert.equal(form.dataset.stage, "lines");
      assert.equal(form.querySelector(".rx-lines").dataset.rxView, "order");
      assert.ok(document.activeElement === link, "開いた理由を再度選べる");
    }
    assert.equal(JSON.stringify(grid.collect()), body);
    assert.equal(h.posts.length, posts);
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkPartial() {
  const h = rxWorkspaceHarness();
  try {
    const {form, summary, rows} = await openChanges(h, 3, [{positions: [1, 2, 3], proved: false}], true, s => {
      s.change_references[1].match_status = "conflicting";
      s.change_navigation.reasons[0].targets.splice(1, 1);
    });
    const link = Array.from(summary.querySelectorAll("button")).find(b => b.textContent.includes("差分"));
    assert.match(content(link), /差分 1件・3薬.*1薬の移動先は未確認/);
    link.click();
    const tour = form.querySelector(".rx-change-tour");
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    assert.match(content(tour), /1\/2.*1薬の移動先は未確認/);
    button(tour, "次へ").click();
    assert.ok(document.activeElement === rows[2].inputs.drug_name);
    assert.match(content(tour), /2\/2/);
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

function checkEntryMarks() {
  const h = rxWorkspaceHarness();
  try {
    const sent = {values: {lines: ["1", "2"].map(drug_code => rxElectronicLine("同名", {drug_code, timings: ["morning", "evening"]}))}};
    const sample = () => {
      const data = comparison(sent, [{positions: [1, 2], kind: "one_pack"}]).data;
      const group = data.entry_summary.grouped_changes.groups[0];
      group.comparison_item = {collection: "groups", number: 1};
      for (const ref of [...group.items, ...data.entry_summary.change_references]) ref.before_timings = ["morning", "evening"];
      data.prep_groups = [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: ["morning"]}];
      data.marks = {groups: [{number: 1, state: "changed", kind: "one_pack", positions: [1, 2],
        fields: [{key: "timings", before: "朝・夕", after: "朝"}]}]};
      return data;
    };
    const unit = data => h.run("rxEntryChanges")(data, [{}, {}], h.run("rxEntryPositions")(data.lines)).units[0];
    const method = (kind, collection, detail) => {
      const data = comparison(sent, [{positions: [1], kind, proved: false}]).data;
      data.line_pairs = [[1, 1], [2, 2]];
      data.entry_summary.references.dispensing_changed[0].basis_kinds = [kind];
      data.entry_summary.grouped_changes.groups[0].comparison_item = {collection, number: 1};
      data[collection] = {items: [{kind, status: "different", current_positions: [1], previous_positions: [1], ...detail}]};
      return data;
    };
    const instruction = () => {
      const data = method("packing", "instruction_comparison", {current_number: 2, previous_number: 1,
        timings: ["morning"], before_timings: ["evening"]});
      data.instructions = [2, 1].map(number => ({
        kind: "packing", targets: [{scope: "line", number}], timings: ["morning"],
      }));
      const summary = data.entry_summary;
      for (const ref of [...summary.grouped_changes.groups[0].items, ...summary.change_references]) {
        ref.before_timings = ["evening"];
      }
      return data;
    };
    assert.equal(unit(instruction()).items.length, 1);
    // A removed instruction has no current ordinal. Its former morning
    // instruction is reachable through one unique pair in this comparison.
    const removed = instruction();
    const prior = removed.instruction_comparison.items[0];
    Object.assign(prior, {current_number: null, current_positions: [], before_timings: ["morning"]});
    delete prior.timings;
    const refs = removed.entry_summary;
    for (const item of [...refs.grouped_changes.groups[0].items, ...refs.change_references]) item.before_timings = ["morning"];
    assert.equal(unit(removed).items.length, 1);
    removed.line_pairs = [];
    assert.equal(unit(removed).items.length, 0);
    for (const change of [
      detail => detail.current_number = 1,
      detail => detail.current_number = null,
      detail => detail.timings = ["evening"],
      detail => detail.before_timings = ["morning"],
      detail => detail.current_positions.push(2),
      detail => detail.uncomparable_axes = ["targets"],
    ]) {
      const data = instruction();
      change(data.instruction_comparison.items[0]);
      assert.equal(unit(data).items.length, 0, String(change));
    }
    const mark = () => {
      const data = method("one_pack", "standalone_preparation_comparison", {before: false, after: true});
      data.lines[0].one_pack = true;
      const summary = data.entry_summary;
      for (const ref of [...summary.grouped_changes.groups, ...summary.grouped_changes.groups[0].items, ...summary.change_references]) {
        ref.timings = [];
      }
      summary.change_navigation.reasons[0].targets[0].timing = null;
      return data;
    };
    assert.equal(unit(mark()).items.length, 1);
    for (const change of [
      d => d.line_pairs = [],
      d => d.lines[0].one_pack = null,
      d => d.standalone_preparation_comparison.items[0].before = true,
      d => d.standalone_preparation_comparison.items[0].previous_positions = [2],
      d => d.entry_summary.references.dispensing_changed[0].basis_kinds = ["mixing"],
    ]) {
      const data = mark();
      change(data);
      assert.equal(unit(data).items.length, 0, String(change));
    }
    assert.equal(unit(sample()).items.length, 2);
    for (const change of [
      d => d.marks.groups[0].fields[0].after = "夕",
      d => d.marks.groups[0].fields[0].before = "昼",
      d => d.prep_groups[0].timings = ["evening"],
      d => d.prep_groups[0].positions = [2],
      d => d.entry_summary.change_references[0].before_timings = ["evening"],
    ]) {
      const data = sample();
      change(data);
      assert.equal(unit(data).items.length, 0, String(change));
    }
    const missing = () => {
      const data = sample();
      data.prep_groups = [];
      data.line_pairs = [[1, 1], [2, 2]];
      data.marks.lines = [{position: 1, previous_position: 1}, {position: 2, previous_position: 2}];
      data.marks.groups[0] = {kind: "one_pack", number: null, previous_number: 1, state: "missing",
        positions: [], previous_positions: [1, 2], fields: [{key: "timings", before: "朝", after: "（空）"}]};
      const summary = data.entry_summary;
      for (const ref of [...summary.grouped_changes.groups[0].items, ...summary.change_references]) {
        ref.before_timings = ["morning"];
      }
      return data;
    };
    assert.equal(unit(missing()).items.length, 2);
    for (const change of [
      d => d.marks.groups[0].fields[0].before = "夕",
      d => d.marks.groups[0].fields[0].after = "朝",
      d => d.marks.groups[0].fields = [],
      d => d.line_pairs = [[2, 2]],
      d => d.line_pairs = [[2, 1], [1, 2]],
      d => d.line_pairs.push([1, 2]),
      d => d.marks.lines[1].previous_position = 1,
      d => d.marks.groups[0].previous_positions = [1],
    ]) {
      const data = missing();
      change(data);
      assert.equal(unit(data).items.length, 0, String(change));
    }
    // A previous row cannot at the same time belong to a current drug and
    // appear among the previous-only rows. Position alone is not its identity.
    const source = {prescription_id: 5, version: 2, position: 1};
    for (const change of [
      d => d.marks.missing = [{position: 1, state: "missing"}],
      d => d.omitted_candidates = [{position: 1}],
      d => d.entry_summary.previous_only = {items: [{state: "not_in_current", source}]},
      d => d.entry_summary.previous_only = {items: [{state: "uncertain_match", source}]},
      d => d.entry_summary.references.previous_only_uncertain = [{source}],
      d => d.entry_summary.references.previous_only_omitted = [{source}],
      d => d.marks.lines[0] = {position: 1, state: "added"},
      d => d.marks.lines[0] = {position: 1, state: "uncertain"},
    ]) {
      const data = missing();
      change(data);
      assert.equal(unit(data).items.length, 0, String(change));
    }
    const other = missing();
    other.marks.missing = [{position: 3, state: "missing"}];
    other.omitted_candidates = [{...source, prescription_id: 7}];
    other.entry_summary.previous_only = {items: [{source: {...source, version: 1}}]};
    assert.equal(unit(other).items.length, 2);

    const mixed = () => {
      const data = comparison(sent, [{positions: [1, 2], kind: "mix"}]).data;
      data.entry_summary.grouped_changes.groups[0].comparison_item = {collection: "mixes", number: 1};
      for (const line of data.lines) line.mix_no = 3;
      data.mixes = [{mix_no: 3, rp_no: data.lines[0].rp_no, ratio_text: "2:1", note: "合成の指示"}];
      data.marks = {mixes: [{kind: "mix", state: "changed", number: 3, previous_number: 1,
        positions: [1, 2], previous_positions: [2, 1],
        fields: [{key: "ratio_text", before: "1:1", after: "2:1"}]}]};
      return data;
    };
    assert.equal(unit(mixed()).items.length, 2);
    for (const change of [
      d => d.marks.mixes[0].number = 2,
      d => d.marks.mixes[0].positions.reverse(),
      d => d.marks.mixes[0].fields[0].after = "1:2",
      d => d.marks.mixes[0].fields.push({key: "note", after: "（空）"}),
      d => d.mixes.push({...d.mixes[0]}),
      d => d.mixes[0].rp_no = 7,
      d => d.lines[0].mix_no = 2,
    ]) {
      const data = mixed();
      change(data);
      assert.equal(unit(data).items.length, 0, String(change));
    }

    const label = h.run("rxEntryReasonTitle");
    const mix = {change_kind: "mix", timings: [], comparison_item: {collection: "mixes", number: 1}};
    assert.equal(label(mix, {state: "added", number: 1}), "混合を追加");
    assert.equal(label(mix, {state: "changed", number: 1, fields: [
      {key: "ratio_text", label: "比率", before: "1:1", after: "1:2"}]}), "混合1（比率）");
  } finally {h.restore();}
}

function checkInvalidReferences() {
  const h = rxWorkspaceHarness();
  try {
    const sent = {values: {lines: ["1", "2"].map(drug_code => rxElectronicLine("同名", {drug_code, timings: ["morning"]}))}};
    const example = () => comparison(sent, [{positions: [1, 2]}]).data;
    const read = data => h.run("rxEntryChanges")(data, [{}, {}], h.run("rxEntryPositions")(data.lines));
    assert.equal(read(example()).units[0].items.length, 2);
    for (const invalidate of [
      (s, d) => d.lines[1].position = 2,
      (s, d) => d.lines[0].drug_code = "2",
      (s, d) => d.previous.version++,
      s => s.grouped_changes.groups[0].timings = ["evening"],
      s => s.grouped_changes.groups[0].items[0].timings = ["evening"],
      s => s.change_references[0].timings = ["morning", "evening"],
      s => s.change_references[0].current_position++,
      s => s.grouped_changes.groups[0].items[0].after_ref.position++,
      s => s.change_references[0].after_ref.stored_position++,
      s => s.grouped_changes.groups[0].items[0].before_ref.version++,
      s => {
        for (const ref of [s.change_references[0], s.grouped_changes.groups[0].items[0]]) ref.after_ref.position++;
      },
      s => {
        for (const ref of [s.change_references[0], s.grouped_changes.groups[0].items[0]]) ref.after_ref.line_id = 99;
      },
      s => s.change_references[0].previous_source.version++,
      s => s.change_references[1].match_status = "conflicting",
      s => s.change_references.push(s.change_references[1]),
      s => s.reverse_index.current_lines[0].reference_ids = [],
      s => s.change_navigation.reasons[0].targets[0].timing = "evening",
      s => s.change_navigation.reasons[0].targets.reverse()[0].current_comparison_position = 1,
      s => s.change_navigation.reasons[0].targets.push(s.change_navigation.reasons[0].targets[0]),
    ]) {
      const data = example();
      invalidate(data.entry_summary, data);
      assert.equal(read(data).units[0].items.length, 0, String(invalidate));
    }
    const stale = example();
    stale.entry_summary.change_summary.affected_drug_count = 1;
    assert.match(read(stale).notice, /照合できません/);
    assert.equal(read(comparison(sent, []).data), undefined);
  } finally {h.restore();}
}

module.exports = [
  ["同じ応答の旧包を変更理由・薬・前回時点ごとに照合", () => checkPacketReferences(true)],
  ["変更前の朝夕のうち夕だけの記録を朝の移動先には出さない", () => checkPacketStop(false)],
  ["同じ職員でも資格を失ったら旧包の記録と読み上げを消す", () => checkPacketStop(true)],
  ["事務の変更内訳には現物記録を含めない", () => checkPacketReferences(false)],
  ["比較明細の時点・対象と混合の理由", checkEntryMarks],
  ["1指示12薬と保存位置の欠番", () => checkTour(12)],
  ["60薬の巡回と入力位置の復元", () => checkTour(60)],
  ["同名12薬の独立した12指示", checkSeparate],
  ["二つの理由を開いた後もそれぞれの理由に戻る", checkBackToReason],
  ["同じ薬の差分と指示・患者切替", checkOverlap],
  ["照合できない行・版・参照は移動しない", checkInvalidReferences],
  ["一部の薬だけ照合できた理由で対象を区別", checkPartial],
  ["表示の切替後も元の理由へ戻る", checkHiddenReturn],
];
