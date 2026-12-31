"use strict";
const assert = require("node:assert/strict");
const {document, button, settle} = require("../runtime");
const {rxReviewLinks, rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxChecked, rxBindSecondPeriod} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");
const {checkPrepServerCases, checkPrepSelection, checkPrepGroupsAndLimits, checkLivePrepPlan,
  checkPrepRenumbering} = require("../rx_prep_plan");
const {checkPrepBatchEntry, checkPrepBatchRange, checkPrepBatchBindings, checkPrepBatchCell, checkPrepBatchStale,
  checkPrepEmptyMix, checkPrepPendingPeriod, checkPrepResumedPeriod, checkPrepRestoredPeriod, checkPrepRowPeriod,
  checkPrepOtherPeriod, checkPrepMixPeriod, checkPrepMovePeriod, checkPrepUndoNumbering, checkPrepBusyUndo, checkPrepUnchanged,
  checkPrepBatchConfirmation, checkPrepBatchRegister} = require("../rx_prep_batch");
const {checkInstructionTargets, checkInstructionDiluent, checkInstructionStaleTargets} = require("../rx_instruction_targets");

function workspace(h, record, options = {}) {
  const form = h.run("rxForm")(1, {...record, period_confirmed_at: null}, () => {}, options);
  const grid = form.grid, panel = grid.prepPanel;
  const menu = (index, key) => {
    grid.rows()[index].inputs.drug_name.focus();
    h.press(form, "ContextMenu");
    h.press(form, key);
  };
  const field = name => panel.querySelector('[name="prep_' + name + '"]');
  const members = () => panel.querySelectorAll('[name="prep_member"]');
  const edit = label => grid.legend.querySelectorAll(".rx-prep-edit").find(node => node.textContent.includes(label)).click();
  const click = label => button(panel, label).click();
  const apply = () => click("入力に反映");
  return {form, grid, panel, menu, field, members, edit, click, apply};
}

async function checkPrepList() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const sample = n => {
    const lines = Array.from({length: n}, (_, i) => rxElectronicLine("合成錠" + (i + 1),
      {drug_code: String(690000001 + i), timings: ["morning"], one_pack: true}));
    const prep_groups = lines.map((_, i) => ({group_no: i + 1, kind: "one_pack", label: "合成包" + (i + 1),
      timings: ["morning"], note: "", positions: [i + 1]}));
    return rxPreviousRecord({prescription_id: null, lines, rp_numbers: lines.map(() => 1), prep_groups, mixes: [], instructions: []});
  };
  try {
    const small = workspace(h, sample(3));
    await settle();
    assert.equal(small.grid.legend.querySelector("details"), null);
    small.edit("合成包3");
    assert.equal(small.field("label").value, "合成包3");
    small.click("やめる");

    const mixed = sample(4);
    mixed.prep_groups.pop();
    Object.assign(mixed.lines[3], {one_pack: false, pack_exclusion: "preference"});
    const boundary = workspace(h, mixed);
    await settle();
    assert.match(content(boundary.grid.legend.querySelector("summary")), /一包化 3件・包外 1件/);
    boundary.grid.legend.querySelector("summary").focus();
    h.run("rxProblems")(boundary.form, ["lines.4.pack_exclusion_note"]);
    assert.equal(boundary.grid.legend.querySelector("details"), null);
    assert.ok(boundary.grid.legend.contains(boundary.grid.prepTarget("exclusions", 4)));
    assert.ok(document.activeElement === boundary.grid.prepTarget("exclusions", 4));
    h.run("rxProblems")(boundary.form); // Local preview preflight has no new server result.
    assert.ok(!boundary.grid.legend.querySelector("details"));
    h.run("rxProblems")(boundary.form, []);
    assert.ok(boundary.grid.legend.querySelector("details").open);
    assert.ok(document.activeElement === boundary.grid.prepTarget("exclusions", 4));

    // A date edit clears a comparison without redrawing the rows or buttons.
    const many = workspace(h, sample(20));
    await settle();
    const uncertain = Array.from({length: 17}, (_, i) =>
      ({kind: "one_pack", number: i + 1, positions: [i + 1], state: "uncertain", fields: []}));
    const comparison = groups => ({previous: {issued_on: "2026-11-01"}, marks: {groups, lines: [], missing: [], mixes: []}});
    const draw = h.run("rxDrawMarks");
    draw(many.grid, comparison(uncertain));
    assert.equal(many.grid.legend.querySelector("summary"), null);
    const date = many.form.querySelector('[name="issued_on"]');
    date.focus();
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, comparison([]));
    h.type(many.form, "2026-11-18", date);
    assert.match(content(many.grid.legend.querySelector("summary")), /一包化 20件/);
    h.flush(); await settle();
    delete h.writes["pharmacy/prescription.preview"];
    const compact = many.grid.legend.querySelector("details");
    assert.ok(!compact.open && document.activeElement === date);
    assert.deepEqual(compact.querySelectorAll("button").map(node => node.prepItem.group_no),
      Array.from({length: 20}, (_, i) => i + 1));

    const four = workspace(h, sample(4));
    await settle();
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["prep_groups.4.note"]}});
    four.grid.changed();
    four.grid.legend.querySelector("summary").focus();
    h.flush(); await settle();
    delete h.writes["pharmacy/prescription.preview"];
    assert.equal(four.grid.legend.querySelector("summary"), null);
    assert.ok(document.activeElement === four.grid.prepTarget("prep_groups", 4));
    assert.ok(!four.grid.prepInput);

    const {grid, form, field, click, members} = workspace(h, sample(6));
    await settle();
    const list = () => grid.legend.querySelector(".rx-prep-list");
    const edit = n => grid.prepTarget("prep_groups", n);
    const before = JSON.stringify(grid.collect());
    assert.equal(list().open, false);
    assert.match(content(list().firstElementChild), /一包化 6件\s+一覧を開く/);
    list().open = true;
    grid.changed();
    assert.equal(list().open, true);
    edit(6).focus();
    h.press(form, "Escape");
    assert.equal(list().open, false);
    assert.ok(document.activeElement === list().firstElementChild);
    list().open = true;
    edit(6).click();
    assert.ok(!list().open && !list().contains(edit(6)));
    assert.equal(field("label").value, "合成包6");
    assert.deepEqual(members().map(input => input.checked), [false, false, false, false, false, true]);
    grid.changed();
    assert.ok(!list().contains(edit(6)));
    click("やめる");
    assert.ok(document.activeElement === grid.rows()[5].inputs.drug_name);
    assert.equal(JSON.stringify(grid.collect()), before);

    const marks = {lines: [], missing: [], mixes: [], groups: [
      {kind: "one_pack", number: 2, positions: [2], fields: [], state: "added"},
      {kind: "one_pack", number: 6, positions: [6], fields: [], state: "uncertain"}]};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {previous: {issued_on: "2026-11-01"}, marks});
    grid.changed();
    list().firstElementChild.focus();
    h.flush(); await settle();
    assert.ok(!list().open && document.activeElement === list().firstElementChild);
    assert.match(content(list().firstElementChild), /一包化 5件/);
    assert.ok(list().contains(edit(2)) && !list().contains(edit(6)));
    assert.match(content(edit(6)), /対応未確定/);
    grid.refreshPrepLegend();
    assert.ok(document.activeElement === list().firstElementChild);
    assert.ok(!list().contains(edit(6)));
    assert.match(content(edit(6)), /対応未確定/);
    grid.changed();
    assert.doesNotMatch(content(edit(6)), /対応未確定/);
    assert.ok(list().contains(edit(6)));

    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["prep_groups.5.note"]}});
    await form.onsubmit({preventDefault() {}});
    delete h.writes["pharmacy/prescription.preview"];
    assert.ok(!list().contains(edit(5)));
    assert.ok(!grid.prepInput);
    assert.ok(h.press(form, "F8").defaultPrevented);
    assert.ok(document.activeElement === field("note"));
    click("やめる");
    grid.removeRow(grid.rows()[0]);
    assert.ok(!list().contains(grid.legend.querySelector(".chip-warn")));
    assert.match(content(grid.legend.querySelector(".chip-warn")), /対象の薬を確認/);
    assert.equal(edit(1).prepItem, grid.prep.groups[1]);
    grid.undo();
    assert.equal(JSON.stringify(grid.collect()), before);
    const original = sample(6);
    const draft = await draftWorkspace(h, original);
    draft.edit("合成包4");
    draft.field("kind").value = "separate";
    draft.apply();
    const restored = await draftWorkspace(h, original);
    await restored.restore(draft.snapshot());
    const legend = restored.grid.legend;
    const outside = node => legend.contains(node) && !node.closest(".rx-prep-list");
    assert.match(content(legend.querySelector("summary")), /一包化 5件/);
    assert.ok(outside(restored.grid.prepTarget("prep_groups", 4)));
    assert.ok(outside(button(legend, "通常の変更にする")));
    const once = button(legend, "今回だけ");
    assert.ok(outside(once));
    once.click();
    assert.ok(outside(button(legend, "印を外す")));
    assert.ok(outside(legend.querySelector(".hc-note")));
    assert.equal(JSON.stringify(restored.grid.onetime.request()), '{"onetime":{"group_nos":[4]}}');

    // Recovery can begin while the list is open. Redraw the mark without
    // losing the list, changing the draft, or treating it as a regular edit.
    const snapshot = restored.snapshot();
    legend.querySelector(".rx-prep-list").open = true;
    legend.querySelector(".rx-prep-list").lastElementChild.scrollTop = 86;
    restored.grid.prepTarget("prep_groups", 6).focus();
    draw(restored.grid, comparison([uncertain[5]]));
    assert.ok(outside(document.activeElement) && document.activeElement === restored.grid.prepTarget("prep_groups", 6));
    h.model.meta.module_recovery = {pharmacy: ["onetime"]};
    restored.grid.refreshProblems();
    assert.ok(outside(document.activeElement) && document.activeElement === restored.grid.prepTarget("prep_groups", 6));
    assert.match(content(document.activeElement), /対応未確定/);
    assert.match(content(legend.querySelector("summary")), /一包化 4件/);
    draw(restored.grid, comparison([]));
    assert.ok(legend.querySelector(".rx-prep-list").contains(document.activeElement));
    h.model.meta.module_recovery = {};
    restored.grid.refreshProblems();
    h.model.meta.module_recovery = {pharmacy: ["onetime"]};
    restored.grid.refreshProblems();
    assert.ok(legend.querySelector(".rx-prep-list").open);
    assert.equal(legend.querySelector(".rx-prep-list").lastElementChild.scrollTop, 86);
    assert.ok(document.activeElement === restored.grid.prepTarget("prep_groups", 6));
    assert.match(content(legend.querySelector("summary")), /一包化 5件/);
    assert.match(content(legend.querySelector(".hc-caution")), /復旧中/);
    assert.ok(outside(legend.querySelector(".hc-caution")));
    assert.ok(outside(legend.querySelectorAll(".hc-note").find(node => content(node).includes("未保存の印"))));
    const clear = button(legend, "印を外す");
    assert.ok(outside(clear));
    assert.equal(JSON.stringify(restored.grid.onetime.request()), '{"onetime":{"group_nos":[4]}}');
    clear.click();
    assert.ok(document.activeElement === restored.grid.prepTarget("prep_groups", 4));
    assert.equal(restored.snapshot(), snapshot);
    assert.equal(legend.querySelector("[aria-pressed]"), null);

    const paused = await draftWorkspace(h, original);
    await paused.restore(snapshot);
    const pending = paused.grid.legend, regular = button(pending, "通常の変更にする");
    assert.equal(pending.querySelector(".rx-prep-list").open, false);
    assert.equal(pending.querySelector("[aria-pressed]"), null);
    assert.ok(!regular.closest(".rx-prep-list"));
    assert.ok(!pending.querySelector(".hc-note").closest(".rx-prep-list"));
    assert.ok(h.press(paused.form, "F8").defaultPrevented);
    assert.ok(document.activeElement === regular);
    regular.click();
    assert.ok(document.activeElement === paused.grid.prepTarget("prep_groups", 4));
    assert.equal(paused.snapshot(), snapshot);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkOnetimePackaging() {
  const {content, sandbox} = require("../runtime");
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  const record = rxPreviousRecord({instructions: [], mixes: [], rp_numbers: [1, 1], lines: rxPreviousRecord().lines.slice(0, 2)});
  const get = grid => grid.legend.querySelector("[aria-pressed]");
  const submit = async form => {await form.onsubmit({preventDefault() {}}); await settle();};
  const change = async (source = record, options = {}, kind = "separate") => {
    const w = workspace(h, source, options);
    await settle();
    assert.equal(get(w.grid), null);
    w.edit("包A");
    w.field("kind").value = kind;
    w.apply();
    return w;
  };
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000001867"};
    const {form, grid} = await change({...record, prescription_id: null});
    grid.prepTarget("prep_groups", 1).click();
    assert.ok(grid.prepInput);
    get(grid).focus();
    get(grid).click();
    assert.ok(document.activeElement === grid.prepInput);
    assert.equal(get(grid).getAttribute("aria-pressed"), "false");
    button(grid.prepPanel, "やめる").click();
    const original = JSON.stringify(grid.collect());
    get(grid).click();
    assert.match(content(get(grid).parentNode.nextElementSibling), /見本錠A.*見本錠B.*朝は別包 → 次回はこの変更を引き継ぎません/);
    assert.ok(get(grid).previousElementSibling === grid.prepTarget("prep_groups", 1));
    assert.match(get(grid).getAttribute("aria-label"), /^印を外す.*今回だけ.*次回はこの変更を引き継ぎません/);
    assert.equal(get(grid).getAttribute("aria-pressed"), "true");
    assert.equal(document.activeElement, get(grid));
    get(grid).click();
    assert.equal(get(grid).textContent, "今回だけ");
    assert.ok(document.activeElement === get(grid));
    assert.doesNotMatch(content(grid.legend), /次回は/);
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    assert.equal(JSON.stringify(grid.collect()), original);
    get(grid).click();
    // A summary is read alongside the same one-time selection, never written with it.
    h.flush(); await settle();
    const preview = h.posts.filter(([path]) => path.endsWith(".preview")).at(-1)?.[1];
    assert.equal(preview?.entry_summary, true);
    assert.deepEqual(preview.onetime, {group_nos: [1]});
    assert.equal(JSON.stringify(grid.collect()), original);
    let saved;
    h.writes["pharmacy/prescription.create"] = sent => {
      const {group_no, kind, positions, timings} = sent.values.prep_groups[0];
      const onetime = {prescription_id: 50, version: 1, binding: "a".repeat(64), digest: "b".repeat(64), normal: null,
        targets: [{group_no, kind, positions, timings}]};
      saved = {...sent.values, onetime, prescription_id: 50, version: 1, entry_method: "manual", rp_numbers: [1, 1],
        instructions: [], period_confirmed_at: null, voided_at: null};
      return {ok: true, data: {record: saved}};
    };
    await submit(form);
    const created = h.created()[0]?.[1];
    assert.ok(created);
    assert.deepEqual(created.onetime, {group_nos: [1]});
    assert.equal(created.entry_summary, undefined);
    assert.equal(created.values.onetime, undefined);
    assert.ok(created.request_key && created.expected_digest);
    assert.deepEqual(h.posts.filter(([path]) => path.endsWith(".preview")).at(-1)[1].onetime, created.onetime);
    assert.match(h.reviews.at(-1).fields.find(([name]) => name === "今回だけの包装")[1], /朝は別包/);
    assert.match(content(grid.legend), /保存済みの指定/);
    assert.ok(!grid.onetime.matches({...saved, onetime: null}, created.onetime));
    assert.ok(!grid.onetime.matches({...saved, onetime: {...saved.onetime, targets: []}}, created.onetime));
    assert.match(content(h.run("rxSummary")(saved)), /今回だけ（第1版）.*1・2行目の朝は別包/);
    const clearLabel = "「今回だけ」をすべて解除";
    // A saved mark refers to positions in its original edition, even within the same bag.
    const reordered = workspace(h, saved).grid;
    await settle();
    button(reordered.legend, clearLabel).click();
    assert.equal(reordered.onetime.request().onetime.clear, true);
    reordered.moveRow(reordered.rows()[0], null);
    assert.ok(reordered.joinPrevious(reordered.rps()[1]));
    assert.equal(JSON.stringify(reordered.onetime.request()), JSON.stringify({onetime: {echo: saved.onetime}}));
    assert.equal(button(reordered.legend, clearLabel), null);
    for (const clearFirst of [false, true]) {
      const correction = workspace(h, saved);
      await settle();
      const {grid, form} = correction;
      const clear = button(grid.legend, clearLabel);
      if (clearFirst) clear.click();
      h.type(form, "別の合成錠", grid.rows()[0].inputs.drug_name);
      grid.changed();
      clear.click();
      assert.match(content(grid.legend), /保存済みの印を保持します。変更前の対象を照合できません/);
      assert.doesNotMatch(content(grid.legend), /すべて解除|解除を取り消す/);
      assert.equal(JSON.stringify(grid.onetime.request()), JSON.stringify({onetime: {echo: saved.onetime}}));
    }
    const beforeDraw = workspace(h, saved);
    await settle();
    button(beforeDraw.grid.legend, clearLabel).click();
    beforeDraw.grid.prep.groups[0].kind = "one_pack";
    assert.equal(beforeDraw.grid.onetime.request().onetime.clear, undefined);
    assert.match(beforeDraw.grid.onetime.review(), /保存済みの印を保持/);
    const reopened = workspace(h, saved);
    await settle();
    reopened.grid.openInstruction("processing", reopened.grid.rows()[0], null);
    assert.ok(reopened.grid.instructionInput);
    const clear = button(reopened.grid.legend, clearLabel);
    clear.focus();
    clear.click();
    assert.ok(document.activeElement === reopened.grid.instructionInput);
    assert.equal(reopened.grid.onetime.request().onetime.clear, undefined);
    button(reopened.grid.instructionPanel, "やめる").click();
    assert.match(content(reopened.grid.legend), /見本錠B.*朝は別包/);
    h.type(reopened.form, "合成の訂正", reopened.form.querySelector('[name="note"]'));
    h.writes["pharmacy/prescription.update"] = sent => ({ok: true, data: {record: {
      ...saved, ...sent.values, version: sent.expected_version + 1, onetime: sent.onetime.clear ? null : saved.onetime}}});
    await submit(reopened.form);
    assert.deepEqual(h.updated()[0][1].onetime, {echo: saved.onetime});
    button(reopened.grid.legend, "「今回だけ」をすべて解除").click();
    button(reopened.grid.legend, "解除を取り消す").click();
    button(reopened.grid.legend, "「今回だけ」をすべて解除").click();
    await submit(reopened.form);
    assert.deepEqual(h.updated()[1][1].onetime, {echo: saved.onetime, clear: true});
    assert.deepEqual(h.updated()[1][1].values.prep_groups, created.values.prep_groups);
    assert.doesNotMatch(content(reopened.grid.legend), /今回だけ/);
    const copied = workspace(h, saved, {copiedFrom: {id: 50, version: 1, issued_on: saved.issued_on}});
    await settle();
    assert.match(copied.grid.onetime.copyProblem(), /写し元に「今回だけ」/);
    assert.equal(JSON.stringify(copied.grid.onetime.request()), "{}");
    const compare = copied.grid.prepDifferences;
    const remove = button(copied.grid.legend, "前回だけの包装を外す");
    copied.grid.prepDifferences = null;
    remove.click();
    copied.grid.changed();
    assert.doesNotMatch(content(copied.grid.legend), /前回だけの包装を外す/);
    assert.equal(JSON.stringify(copied.grid.onetime.request()), "{}");
    copied.grid.prepDifferences = compare;
    copied.grid.changed();
    button(copied.grid.legend, "前回だけの包装を外す").click();
    assert.equal(copied.grid.collect().prep_groups.length, 0);
    assert.equal(copied.grid.onetime.request().onetime.source_binding, saved.onetime.binding);
    assert.equal(copied.grid.onetime.copyProblem(), "");
    assert.equal(saved.prep_groups.length, 1);
    const exclude = async (reason, extra = {}) => {
      const w = workspace(h, {...record, ...extra});
      await settle();
      w.menu(1, "x");
      w.field("reason").value = reason;
      w.apply();
      return w.grid;
    };
    for (const reason of ["light", "moisture", "physician", "size", "shape", "prn", "other"]) {
      assert.ok(!get(await exclude(reason)), reason);
    }
    assert.equal(get(await exclude("preference", {entry_method: "read"})), null);
    const outside = await exclude("preference");
    assert.ok(get(outside).previousElementSibling === outside.prepTarget("exclusions", 2));
    assert.match(content(get(outside).previousElementSibling), /薬剤2.*朝.*包外.*本人や家族の希望/);
    const unchanged = JSON.stringify(outside.collect());
    get(outside).click();
    assert.match(content(outside.legend), /見本錠B.*朝は包外 → 次回はこの変更を引き継ぎません/);
    const asked = outside.onetime.request().onetime;
    assert.equal(JSON.stringify(asked), '{"exclusion_positions":[2]}');
    get(outside).click();
    assert.equal(JSON.stringify(outside.collect()), unchanged);
    assert.equal(JSON.stringify(outside.onetime.request()), "{}");
    const exclusion = {position: 2, timings: ["morning"], reason: "preference", source: "line", instruction: null};
    const marked = {...record, ...outside.collect(), onetime: {...saved.onetime, prescription_id: 7, version: 3,
      targets: [], exclusions: [exclusion]}};
    assert.ok(outside.onetime.matches(marked, asked));
    assert.ok(!outside.onetime.matches(marked, {exclusion_positions: [1]}));
    assert.match(content(h.run("rxSummary")(marked)), /今回だけ（第3版）.*2行目の朝は包外/);
    const higher = workspace(h, {...marked, version: 4});
    await settle();
    button(higher.grid.legend, clearLabel).click();
    assert.equal(higher.grid.onetime.request().onetime.clear, true);
    assert.equal(higher.grid.collect().lines[1].pack_exclusion, "preference");
    const source = {...marked, version: 4, onetime: {...marked.onetime, normal: {prescription_id: 3, version: 1,
      digest: "c".repeat(64), positions: [1, 2]}}};
    for (const extra of [{entry_method: "read"}, {paper_origin: {lines: source.lines}},
      {lines: [source.lines[0], {...source.lines[1], pack_exclusion: "moisture"}]}]) {
      const protectedCopy = workspace(h, {...source, ...extra}, {copiedFrom: {id: 7, version: 4, issued_on: source.issued_on}});
      await settle();
      assert.doesNotMatch(content(protectedCopy.grid.legend), /前回だけの包装を外す/);
      assert.equal(JSON.stringify(protectedCopy.grid.onetime.request()), "{}");
    }
    const draft = workspace(h, source, {copiedFrom: {id: 7, version: 4, issued_on: source.issued_on}});
    await settle();
    const copy = draft.grid.onetime, carry = {action: "restore", prep_groups: record.prep_groups,
      clear_exclusion_positions: [2], one_pack: [true, true]};
    copy.start({copy: source, previousDo: true, loaded: true});
    const same = {matches: () => true};
    const originalChanges = draft.grid.medication.collect;
    for (const previous of [{prescription_id: 7, version: 4, position: 1}, {prescription_id: 7, version: 3, position: 2}]) {
      draft.grid.medication.collect = () => ({medication_changes: [{relation: "switch", previous}]});
      copy.proposal(carry, same);
      assert.doesNotMatch(content(draft.grid.legend), /通常の包装案を反映/);
    }
    draft.grid.medication.collect = originalChanges;
    for (const bad of [null, {action: "unset"}, {...carry, clear_exclusion_positions: [1]}, {...carry, clear_exclusion_positions: []},
      {...carry, prep_groups: [{...record.prep_groups[0], label: "別の薬の包を変更"}]}]) {
      copy.proposal(bad, same);
      assert.doesNotMatch(content(draft.grid.legend), /通常の包装案を反映/);
      assert.ok(copy.copyProblem(bad));
    }
    let valid = true;
    copy.proposal(carry, {matches: () => valid});
    const prior = draft.grid.collect();
    assert.equal(prior.lines[1].pack_exclusion, "preference");
    valid = false;
    button(draft.grid.legend, "通常の包装案を反映").click();
    assert.equal(draft.grid.collect().lines[1].pack_exclusion, "preference");
    copy.proposal(carry, same);
    button(draft.grid.legend, "通常の包装案を反映").click();
    const restored = draft.grid.collect();
    assert.equal(restored.lines[1].pack_exclusion, "");
    assert.equal(restored.lines[1].one_pack, true);
    assert.equal(JSON.stringify(restored.prep_groups), JSON.stringify(record.prep_groups));
    assert.deepEqual(restored.lines.map(l => [l.days, l.started_on]), prior.lines.map(l => [l.days, l.started_on]));
    assert.equal(copy.request().onetime.source_binding, source.onetime.binding);
    assert.ok(copy.copyProblem({action: "unset"}));
    assert.ok(copy.copyProblem({...carry, clear_exclusion_positions: undefined}));
    assert.ok(copy.copyProblem({...carry, clear_exclusion_positions: [2]}));
    assert.equal(copy.copyProblem({...carry, clear_exclusion_positions: []}), "");
    assert.equal(marked.lines[1].pack_exclusion, "preference");
    button(draft.grid.legend, "通常の包装案を取り消す").click();
    assert.equal(draft.grid.collect().lines[1].one_pack, null);
    assert.equal(draft.grid.collect().lines[0].one_pack, true);
    for (const reason of ["light", "moisture", null, "other", "release", "readd", "split"]) {
      const w = workspace(h, source, {copiedFrom: {id: 7, version: 4, issued_on: source.issued_on}});
      await settle();
      const {onetime, legend} = w.grid;
      onetime.start({copy: source, previousDo: true, loaded: true});
      onetime.proposal(carry, same);
      button(legend, "通常の包装案を反映").click();
      if (["other", "release", "readd", "split"].includes(reason)) {
        const row = w.grid.rows()[0];
        if (reason === "split") {
          w.grid.prepTarget("prep_groups", 1).openCell(row, {key: row.dataset.key, timing: "morning"});
          w.field("kind").value = "separate";
          w.apply();
        } else if (reason === "readd") {
          for (const checked of [false, true]) {
            w.edit("包A");
            w.members()[1].checked = checked;
            w.apply();
          }
        } else {
          w.menu(0, "x");
          w.field("reason").value = "light";
          w.apply();
          if (reason === "release") {w.menu(0, "x"); w.click("包外を解除");}
        }
        button(legend, "通常の包装案を取り消す").click();
        const {lines, prep_groups} = w.grid.collect();
        assert.equal(onetime.copyProblem(), "");
        assert.equal(lines[0].pack_exclusion, reason === "other" ? "light" : "");
        assert.equal(lines[1].one_pack, reason === "readd" ? true : null);
        assert.equal(JSON.stringify(prep_groups.map(g => g.positions)), reason === "readd" ? "[[1,2]]" : reason === "split" ? "[[1]]" : "[]");
        continue;
      }
      if (reason) {
        w.menu(1, "x");
        w.field("reason").value = reason;
        w.field("note").value = "今回の指示";
      } else {
        w.edit("包A");
        w.field("kind").value = "separate";
        w.field("note").value = "今回の別包";
      }
      w.apply();
      const edited = w.grid.collect();
      if (reason) {
        assert.equal(edited.lines[1].pack_exclusion, reason);
        assert.equal(edited.lines[1].pack_exclusion_note, "今回の指示");
      } else assert.equal(edited.prep_groups[0].note, "今回の別包");
      assert.match(onetime.copyProblem({...carry, clear_exclusion_positions: []}), /取り消し/);
      const cancel = button(legend, "通常の包装案を取り消す");
      const target = w.grid.rows()[1], code = target.inputs.drug_code.value;
      for (const value of ["", "690000009"]) {
        target.inputs.drug_code.value = value;
        cancel.click();
        assert.match(onetime.copyProblem(), /照合できません/);
      }
      target.inputs.drug_code.value = code;
      const key = target.dataset.key;
      target.dataset.key = "replacement";
      cancel.click();
      assert.match(onetime.copyProblem(), /照合できません/);
      target.dataset.key = key;
      cancel.click();
      assert.equal(onetime.copyProblem(), "");
      assert.equal(w.grid.history.bar.querySelector("button"), null);
      assert.equal(JSON.stringify(w.grid.collect()), JSON.stringify(edited));
      assert.equal(onetime.request().onetime.source_binding, source.onetime.binding);
    }
    const split = workspace(h, {...record, lines: record.lines.map(line => ({...line, timings: ["morning", "evening"], per_day: 2})),
      prep_groups: [{...record.prep_groups[0], timings: ["evening", "morning"]}]});
    await settle();
    const row = split.grid.rows()[1];
    split.grid.prepTarget("prep_groups", 1).openCell(row, {key: row.dataset.key, timing: "evening"});
    split.field("kind").value = "separate";
    split.apply();
    assert.equal(split.grid.legend.querySelectorAll("[aria-pressed]").length, 1);
    get(split.grid).click();
    assert.match(content(get(split.grid).parentNode.nextElementSibling), /見本錠B.*夕は別包 → 次回はこの変更を引き継ぎません/);
    assert.match(get(split.grid).getAttribute("aria-label"), /見本錠B.*夕は別包/);
    const selected = split.grid.onetime.request().onetime.group_nos;
    assert.equal(selected.length, 1);
    const bag = split.grid.collect().prep_groups[selected[0] - 1];
    assert.equal(JSON.stringify([bag.kind, bag.timings, bag.positions]), '["separate",["evening"],[2]]');
    const second = await change();
    const stale = get(second.grid);
    h.model.patient = 2;
    stale.click();
    assert.equal(stale.getAttribute("aria-pressed"), "false");
    h.model.patient = 1;
    stale.click();
    assert.equal(get(second.grid).getAttribute("aria-pressed"), "true");
    h.type(second.form, "別の合成錠", second.grid.rows()[0].inputs.drug_name);
    second.grid.changed();
    assert.match(content(second.grid.legend), /対象が変わりました/);
    assert.ok(h.run("rxProblems")(second.form).some(issue => issue.text.includes("対象が変わりました")));
    await submit(second.form);
    assert.equal(h.updated().length, 2);
    button(second.grid.legend, "指定を外す").click();
    assert.equal(JSON.stringify(second.grid.onetime.request()), "{}");
    const packed = await change({...record, lines: record.lines.map(line => ({...line, one_pack: null})),
      prep_groups: [{...record.prep_groups[0], kind: "separate"}]}, {}, "one_pack");
    assert.match(get(packed.grid).getAttribute("aria-label"), /朝は一包化/);
    get(packed.grid).click();
    assert.match(content(packed.grid.legend), /朝は一包化 → 次回はこの変更を引き継ぎません/);
    const protectedLine = await exclude("preference");
    const staleChoice = get(protectedLine);
    const switched = () => ({medication_changes: [{relation: "switch", previous: {position: 2}}]});
    protectedLine.medication.collect = switched;
    staleChoice.click();
    assert.equal(JSON.stringify(protectedLine.onetime.request()), "{}");
    protectedLine.changed();
    assert.ok(!get(protectedLine), "a switch source cannot be exempted");
    const alreadyChosen = await exclude("preference");
    get(alreadyChosen).click();
    alreadyChosen.medication.collect = switched;
    assert.equal(JSON.stringify(alreadyChosen.onetime.request()), '{"onetime":{"group_nos":[]}}');
    alreadyChosen.changed();
    button(alreadyChosen.legend, "指定を外す").click();
    assert.equal(JSON.stringify(alreadyChosen.onetime.request()), "{}");
    assert.equal(alreadyChosen.collect().lines[1].pack_exclusion, "preference");
    const shifted = workspace(h, {...record, rp_numbers: [1, 1, 1],
      lines: [{...record.lines[0], position: 1}, {...record.lines[1], position: 7},
        {...record.lines[1], position: 9, drug_name: "合成錠C", drug_code: "690000003"}],
      prep_groups: [{...record.prep_groups[0], positions: [1, 2, 3]}]},
    {copiedFrom: {id: 7, version: 3, issued_on: record.issued_on}});
    await settle();
    const moved = shifted.grid;
    moved.removeRow(moved.rows()[0]);
    for (const index of [0, 1]) {
      shifted.menu(index, "x");
      shifted.field("reason").value = "preference";
      shifted.apply();
    }
    const originalB = {prescription_id: 7, version: 3, position: 2};
    const show = previous => {
      moved.medication.collect = () => ({medication_changes: [{relation: "switch", previous}]});
      moved.changed();
      return moved.legend.querySelectorAll("[aria-pressed]").map(b => b.getAttribute("aria-label"));
    };
    assert.equal(moved.rows()[0].loadedPosition, 2);
    assert.equal(moved.viewSource().lines[1].position, 7);
    assert.equal(show(originalB).length, 1);
    assert.match(get(moved).getAttribute("aria-label"), /合成錠C/);
    get(moved).click();
    assert.equal(JSON.stringify(moved.onetime.request()), '{"onetime":{"exclusion_positions":[2]}}');
    get(moved).click();
    assert.equal(show({position: 2}).length, 1);
    assert.match(get(moved).getAttribute("aria-label"), /見本錠B/);
    assert.equal(show({...originalB, version: 2}).length, 0, "unresolved edition");
    assert.equal(show({...originalB, position: 7}).length, 0, "a DB position is not an ordinal");
    assert.equal(show({...originalB, position: 1}).length, 2, "deleted row must not block its successor");
    for (const source of [{entry_method: "read"}, {paper_origin: {lines: record.lines}}, {instruction_state: "unreadable"},
      {instructions: [{kind: "packing", origin: {kind: "manual"}, targets: [{scope: "line", number: 1}], status: "confirmed",
        value: {method: "one_pack"}, starts_on: "2026-11-20", ends_on: "2026-11-23"}]},
      {prep_groups: [{...record.prep_groups[0], timings: []}]}]) {
      const w = await change({...record, ...source});
      assert.equal(get(w.grid), null);
    }
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function draftWorkspace(h, record, options) {
  const w = workspace(h, record, options);
  const rows = h.run("rxDraftRows")(w.form, w.grid);
  const field = w.form.querySelector('[name="rx_rows"]');
  await settle();
  return {...w, snapshot() {rows.sync(); return field.value;}, async restore(value) {
    assert.ok(field.draftAccept(value));
    field.value = value;
    field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
    await settle();
  }};
}

function draftChoice(grid, excluded, regular = false) {
  return grid.legend.querySelectorAll("button").find(control => {
    const name = control.getAttribute("aria-label") || "";
    return (regular ? /^(両方を)?通常の変更にする/ : /^今回だけ/).test(name) && name.includes("は包外") === excluded;
  });
}

async function checkOnetimeRecovery(mode) {
  const {content, sandbox} = require("../runtime");
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2)});
  const pause = () => {h.model.meta.module_recovery = {pharmacy: ["onetime"]};};
  const submit = async form => {await form.onsubmit({preventDefault() {}}); await settle();};
  function followError(form, target) {
    const summary = form.querySelector(".form-problems");
    assert.ok(document.activeElement === summary);
    summary.querySelector("button").click();
    assert.ok(document.activeElement === target);
  }
  const toggle = grid => grid.legend.querySelector("[aria-pressed]");
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000001867"};
    if (mode === "copy" || mode === "applied") {
      const source = {...record, prescription_id: 7, entry_method: "copy",
        prep_groups: [{...record.prep_groups[0], positions: [1]}],
        lines: [record.lines[0], {...record.lines[1], one_pack: null, pack_exclusion: "preference"}],
        onetime: {prescription_id: 7, version: 3, binding: "a".repeat(64), targets: [],
          normal: {prescription_id: 5, version: 1, positions: [1, 2]},
          exclusions: [{position: 2, timings: ["morning"], reason: "preference", source: "line", instruction: null}]}};
      const {form, grid} = workspace(h, source, {copiedFrom: {id: 7, version: 3, issued_on: source.issued_on}});
      await settle();
      const carry = {action: "restore", prep_groups: record.prep_groups, one_pack: [true, true], clear_exclusion_positions: [2]};
      grid.onetime.start({copy: source, previousDo: true, loaded: true});
      const offer = () => grid.onetime.proposal(carry, {matches: () => true});
      offer();
      const old = button(grid.legend, "通常の包装案を反映");
      if (mode === "applied") old.click();
      pause();
      old.click();
      offer();
      grid.changed();
      await submit(form);
      assert.equal(h.reviews.length, 0);
      assert.equal(h.created().length, 0);
      assert.doesNotMatch(content(grid.legend), /通常の包装案を反映/);
      const applied = mode === "applied";
      assert.equal(grid.collect().lines[1].pack_exclusion, applied ? "" : "preference");
      assert.ok(grid.onetime.copyProblem({...carry, clear_exclusion_positions: []}));
      const undo = button(grid.legend, applied ? "通常の包装案を取り消す" : "前回だけの包装を外す");
      followError(form, undo);
      undo.click();
      assert.equal(grid.collect().lines[1].pack_exclusion, "");
      assert.equal(grid.collect().lines[1].one_pack, null);
      assert.equal(source.lines[1].pack_exclusion, "preference");
      assert.equal(grid.onetime.copyProblem(), "");
      await submit(form);
      assert.deepEqual(h.created()[0][1].onetime, {source_binding: source.onetime.binding});
      const correction = workspace(h, source);
      await settle();
      assert.deepEqual(JSON.parse(JSON.stringify(correction.grid.onetime.request())), {onetime: {echo: source.onetime}});
      return;
    }
    h.model.meta.module_recovery = {pharmacy: ["read_carryover"]};
    if (mode === "initial") pause();
    const w = await draftWorkspace(h, record);
    w.edit("包A");
    w.field("kind").value = "separate";
    w.apply();
    const old = toggle(w.grid);
    if (mode === "initial" || mode === "new") {
      if (mode === "new") {
        pause();
        old.click();
        w.grid.changed();
      }
      assert.equal(toggle(w.grid), null);
      await submit(w.form);
      assert.equal(h.created()[0][1].onetime, undefined);
      return;
    }
    old.click();
    const snapshot = w.snapshot();
    if (mode === "draft") {
      pause();
      const restored = await draftWorkspace(h, record);
      await restored.restore(snapshot);
      const {grid, form} = restored;
      await submit(form);
      assert.equal(h.reviews.length, 0);
      assert.equal(toggle(grid), null);
      const regular = draftChoice(grid, false, true);
      followError(form, regular);
      regular.click();
      assert.ok(document.activeElement === grid.prepTarget("prep_groups", 1));
      assert.equal(restored.snapshot(), snapshot);
      await submit(form);
      assert.equal(h.created()[0][1].onetime, undefined);
      return;
    }
    const {form, grid} = w;
    if (mode === "review") {
      h.review(options => {
        const choice = options.collect ? options.collect() : true;
        pause();
        return choice;
      });
      await submit(form);
      assert.equal(h.reviews.length, 1);
      assert.equal(h.created().length, 0);
      assert.equal(w.snapshot(), snapshot);
      await submit(form);
      assert.equal(h.reviews.length, 1);
      followError(form, toggle(grid));
      return;
    }
    const op = "pharmacy/prescription." + mode;
    h.writes[op] = () => ({ok: false, data: {error: "invalid_fields", fields: ["onetime.disabled"], request_key_unused: true}});
    await submit(form);
    const count = h.posts.length;
    assert.ok(h.posts.at(-1)[0].endsWith(op));
    assert.match(content(grid.legend), /復旧中/);
    assert.match(toggle(grid).getAttribute("aria-label"), /印を外す.*見本錠A.*見本錠B/);
    const jump = form.querySelector(".rx-read-next").getAttribute("aria-label");
    assert.equal(jump.match(/印を外すと通常の変更になります。/g)?.length, 1);
    followError(form, toggle(grid));
    grid.changed();
    h.flush(); await settle();
    await submit(form);
    assert.equal(h.posts.length, count, "a refused mark must not be previewed or posted again");
    assert.equal(w.snapshot(), snapshot);
    toggle(grid).click();
    assert.equal(toggle(grid), null);
    assert.ok(document.activeElement === grid.prepTarget("prep_groups", 1));
    assert.equal(w.snapshot(), snapshot);
    delete h.writes[op];
    await submit(form);
    assert.equal(h.created().at(-1)[1].onetime, undefined);
    assert.equal(h.created().at(-1)[1].values.prep_groups[0].kind, "separate");
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkRestoredPackaging(excluded) {
  const {sandbox} = require("../runtime");
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2)});
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000001867"};
    const first = await draftWorkspace(h, record);
    if (!excluded) {
      first.edit("包A");
      first.field("kind").value = "separate";
    } else {
      first.menu(1, "x");
      first.field("reason").value = "preference";
    }
    first.apply();
    const original = first.snapshot();
    const expected = excluded ? {exclusion_positions: [2]} : {group_nos: [1]};
    button(first.grid.legend, "今回だけ").click();
    assert.equal(first.snapshot(), original, "the row draft never records the decision");
    assert.deepEqual(JSON.parse(JSON.stringify(first.grid.onetime.request())), {onetime: expected});
    const {form, grid, restore} = await draftWorkspace(h, record);
    await restore(original);

    const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
    const values = grid.collect();
    if (excluded) assert.equal(values.lines[1].pack_exclusion, "preference");
    else assert.equal(values.prep_groups[0].kind, "separate");
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    await submit();
    assert.equal(h.created().length, 0, "restoring packaging must not silently make it a regular change");
    assert.equal(h.reviews.length, 0);
    const once = draftChoice(grid, excluded);
    assert.ok(once);
    assert.match(once.getAttribute("aria-label"), excluded ? /見本錠B.*朝は包外/ : /見本錠A.*見本錠B.*朝は別包/);
    const normal = draftChoice(grid, excluded, true);
    const issues = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    assert.equal(issues().length, 1, "shrinking the original one-pack group is not a separate choice");
    assert.equal(issues()[0].input, once);
    for (const [object, key, other] of [[h.model, "patient", 2], [h.model, "actor", 2],
      [h.model.meta, "write_level", "read_only"], [h.model.staff[0], "qualifications", ["pharmacy.pharmacist"]],
      [grid, "viewSource", () => record]]) {
      const previous = object[key];
      object[key] = other;
      once.click();
      normal.click();
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
      object[key] = previous;
      assert.equal(issues().length, 1);
    }
    once.click();
    assert.equal(document.activeElement, button(grid.legend, "印を外す"));
    assert.equal(issues().length, 0);
    h.review(() => null);
    await submit();
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 0);
    assert.deepEqual(h.posts.findLast(([path]) => path.endsWith(".preview"))[1].onetime, expected);
    const summary = h.reviews[0].fields.find(([name]) => name === "今回だけの包装");
    assert.match(summary[1], excluded ? /見本錠B.*朝は包外/ : /見本錠A.*見本錠B.*朝は別包/);
    button(grid.legend, "印を外す").click();
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    assert.equal(JSON.stringify(grid.collect()), JSON.stringify(values));
    assert.equal(issues().length, 0);
    await restore(original);
    assert.equal(issues().length, 1);
    draftChoice(grid, excluded, true).click();
    assert.equal(issues().length, 0);
    assert.equal(document.activeElement, draftChoice(grid, excluded));
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    draftChoice(grid, excluded).click();
    assert.deepEqual(JSON.parse(JSON.stringify(grid.onetime.request())), {onetime: expected});
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function checkRestoredChoices() {
  const h = rxWorkspaceHarness();
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2)});
  try {
    const first = await draftWorkspace(h, record);
    const unchanged = first.snapshot();
    for (const i of [0, 1]) {
      first.menu(i, "x");
      first.field("reason").value = "preference";
      first.apply();
    }
    const {form, grid, restore, field, apply} = await draftWorkspace(h, record);
    const decisions = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    await restore(unchanged);
    assert.equal(decisions().length, 0);
    assert.equal(grid.legend.querySelector("[aria-pressed]"), null);
    await restore(first.snapshot());
    assert.equal(decisions().length, 2);
    grid.prepTarget("exclusions", 2).click();
    field("note").value = "合成の補足";
    apply();
    button(grid.legend, "通常の変更にする").click();
    button(grid.history.bar, "直前の包装変更を戻す").click();
    assert.equal(decisions().length, 1);
    const other = decisions()[0].input;
    assert.match(other.getAttribute("aria-label"), /見本錠B/);
    other.click();
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"exclusion_positions":[2]}}');
    assert.equal(decisions().length, 0);
    await restore(unchanged);
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    assert.equal(decisions().length, 0);
  } finally {h.restore();}
}

async function checkRestoredPackagingUndo(excluded) {
  const h = rxWorkspaceHarness();
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2)});
  try {
    const first = await draftWorkspace(h, record);
    if (excluded) first.menu(1, "x");
    else first.edit("包A");
    first.field(excluded ? "reason" : "kind").value = excluded ? "preference" : "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    const {form, grid, restore, field, apply} = await draftWorkspace(h, record);
    await restore(first.snapshot());
    const original = JSON.stringify(grid.collect());
    const decisions = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const edit = () => {
      grid.prepTarget(excluded ? "exclusions" : "prep_groups", excluded ? 2 : 1).click();
      field("note").value = "合成の補足";
      apply();
      assert.equal(decisions().length, 1);
    };
    const undo = () => {
      button(grid.history.bar, "直前の包装変更を戻す").click();
      assert.equal(JSON.stringify(grid.collect()), original);
      assert.equal(document.activeElement, grid.rows()[excluded ? 1 : 0].inputs.drug_name);
    };
    edit();
    undo();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length + h.reviews.length, 0);
    assert.equal(decisions().length, 1);
    assert.equal(decisions()[0].input, draftChoice(grid, excluded));
    if (!excluded) {
      // Defaults copy even the groups outside the affected drugs.
      const prior = grid.prep.groups[0];
      const plan = h.run("rxDefaultPlan")(grid, {drugs: [], packs: [], print: []});
      h.run("rxApplyPrep")(grid, plan);
      assert.ok(prior !== grid.prep.groups[0]);
      assert.equal(decisions().length, 1);
    }
    edit();
    draftChoice(grid, excluded).click();
    undo();
    assert.equal(decisions().length, 1, "the edited note's choice cannot settle the restored change");
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    draftChoice(grid, excluded, true).click();
    edit();
    draftChoice(grid, excluded).click();
    undo();
    assert.equal(decisions().length, 0);
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    draftChoice(grid, excluded).click();
    edit();
    button(grid.legend, "指定を外す").click();
    draftChoice(grid, excluded, true).click();
    undo();
    assert.equal(decisions().length, 0);
    assert.deepEqual(JSON.parse(JSON.stringify(grid.onetime.request())),
      {onetime: excluded ? {exclusion_positions: [2]} : {group_nos: [1]}});
    edit();
    h.model.meta.write_level = "read_only";
    button(grid.history.bar, "直前の包装変更を戻す").click();
    assert.notEqual(JSON.stringify(grid.collect()), original);
    assert.equal(decisions().length, 1);
  } finally {h.restore();}
}

async function checkRestoredEligibilityUndo() {
  const h = rxWorkspaceHarness();
  const lines = rxPreviousRecord().lines.slice(0, 2);
  lines.push({...lines[0], drug_name: "見本錠C", drug_code: "690000003", one_pack: null});
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1, 1], lines});
  try {
    const first = await draftWorkspace(h, record);
    first.edit("包A");
    first.field("kind").value = "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    first.menu(2, "x");
    first.field("reason").value = "preference";
    first.apply();
    const value = first.snapshot();
    const w = await draftWorkspace(h, record), {form, grid} = w;
    const pending = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const request = () => JSON.parse(JSON.stringify(grid.onetime.request()));
    const undo = () => button(grid.history.bar, "直前の包装変更を戻す").click();
    const exclude = reason => {
      w.menu(1, "x");
      w.field("reason").value = reason;
      if (reason === "other") w.field("note").value = "合成の理由";
      w.apply();
      assert.equal(grid.collect().lines[1].pack_exclusion, reason);
      assert.equal(draftChoice(grid, false), undefined);
    };
    for (const choice of ["once", "regular", "pending"]) {
      await w.restore(value);
      if (choice !== "pending") draftChoice(grid, false, choice === "regular").click();
      for (const reason of ["light", "moisture", "size", "shape", "physician", "prn", "other"]) {
        exclude(reason);
        if (choice === "once" && reason === "physician") button(grid.legend, "指定を外す").click();
        if (reason === "light") draftChoice(grid, true).click();
        undo();
        assert.equal(document.activeElement, grid.rows()[1].inputs.drug_name);
        assert.equal(grid.collect().lines[1].pack_exclusion, "");
        assert.equal(pending().length, choice === "pending" ? 1 : 0, choice + " / " + reason);
        assert.deepEqual(request(), {onetime: {...(choice === "once" && {group_nos: [1]}), exclusion_positions: [3]}});
      }
    }
    // A mark set after lifting a restriction cannot survive undo of that release.
    exclude("light");
    grid.prepTarget("exclusions", 2).click();
    w.click("包外を解除");
    draftChoice(grid, false).click();
    assert.deepEqual(request(), {onetime: {group_nos: [1], exclusion_positions: [3]}});
    undo();
    assert.equal(grid.collect().lines[1].pack_exclusion, "light");
    assert.deepEqual(request(), {onetime: {exclusion_positions: [3]}});
    for (const changed of ["version", "permission"]) {
      await w.restore(value);
      draftChoice(grid, false).click();
      exclude("light");
      const source = grid.viewSource, level = h.model.meta.write_level;
      if (changed === "version") grid.viewSource = () => ({...record, version: record.version + 1});
      else h.model.meta.write_level = "read_only";
      undo();
      assert.equal(grid.collect().lines[1].pack_exclusion, "light");
      assert.deepEqual(request(), {onetime: {group_nos: []}});
      grid.viewSource = source;
      h.model.meta.write_level = level;
    }
  } finally {h.restore();}
}

async function checkRestoredProduct(excluded) {
  const h = rxWorkspaceHarness();
  const source = rxPreviousRecord({instructions: [], mixes: [], rp_numbers: [1, 1], lines: rxPreviousRecord().lines.slice(0, 2)});
  const open = () => draftWorkspace(h, source, {copiedFrom: {id: 7, version: 3, issued_on: source.issued_on}});
  const pick = async (grid, digit) => {
    const row = grid.rows()[1];
    // Identically named products must still have separate decisions.
    const item = {name: "合成錠C", code_system: "mhlw_medicine", code: "69000000" + digit,
      form_code: "1", unit: "錠", selection_digest: String(digit).repeat(64)};
    h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [item], more: 0};
    await row.reselectDrug();
    row.querySelector(".rx-choices").firstChild.click();
    assert.equal(row.inputs.drug_code.value, item.code);
    row.amountCheck.click();
    assert.equal(row.amountCheck, null);
    await settle();
  };
  try {
    const first = await open();
    await pick(first.grid, 3);
    if (excluded) first.menu(1, "x");
    else first.edit("包A");
    first.field(excluded ? "reason" : "kind").value = excluded ? "preference" : "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    const {form, grid, restore, field, apply} = await open();
    await restore(first.snapshot());
    assert.equal(grid.rows()[1].inputs.drug_code.value, "");
    assert.equal(draftChoice(grid, excluded), undefined, "no choice for the drug without its code");
    assert.equal(grid.legend.querySelectorAll("[aria-pressed]").length, excluded ? 1 : 0);
    if (excluded) assert.match(draftChoice(grid, false).getAttribute("aria-label"), /見本錠A.*一包化/);
    const decisions = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const blocked = async () => {
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().length + h.reviews.length, 0);
      assert.equal(decisions().length, 1);
      assert.equal(decisions()[0].input, draftChoice(grid, excluded));
      assert.match(decisions()[0].input.getAttribute("aria-label"), /合成錠C/);
    };
    h.review(options => {
      const carry = options.controls.map(node => node.querySelector('[name="carry_prep"]')).find(Boolean);
      assert.ok(carry?.required);
      carry.checked = true;
      return options.collect();
    });
    await pick(grid, 3);
    await blocked();
    grid.prepTarget(excluded ? "exclusions" : "prep_groups", excluded ? 2 : 1).click();
    field("note").value = "合成の補足";
    apply();
    button(grid.history.bar, "直前の包装変更を戻す").click();
    await blocked();
    draftChoice(grid, excluded, true).click();
    assert.equal(decisions().length, 0);
    await pick(grid, 4);
    await blocked();
    draftChoice(grid, excluded).click();
    const expected = excluded ? {exclusion_positions: [2]} : {group_nos: [1]};
    assert.deepEqual(JSON.parse(JSON.stringify(grid.onetime.request())), {onetime: expected});
    const viewSource = grid.viewSource;
    grid.viewSource = () => ({...source, version: source.version + 1});
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[]}}');
    grid.viewSource = viewSource;
    const row = grid.rows()[1], digest = row.selectionDigest;
    row.selectionDigest = "e".repeat(64);
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[]}}');
    row.selectionDigest = digest;
    await pick(grid, 3);
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[]}}');
    button(grid.legend, "指定を外す").click();
    await blocked();
    draftChoice(grid, excluded).click();
    h.review(() => null);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.ok(h.reviews[0].controls.some(node => node.querySelector('[name="carry_prep"]')?.required));
    assert.deepEqual(h.posts.findLast(([path]) => path.endsWith(".preview"))[1].onetime, expected);
  } finally {h.restore();}
}

async function checkRestoredCells(copy, remove = false) {
  const h = rxWorkspaceHarness();
  const source = rxPreviousRecord({instructions: [], mixes: [], rp_numbers: [1, 1], lines: rxPreviousRecord().lines.slice(0, 2)});
  if (copy) {
    source.prep_groups[0].positions = [1];
    Object.assign(source.lines[1], {one_pack: null, pack_exclusion: "preference", pack_exclusion_note: ""});
    source.onetime = {prescription_id: 7, version: 3, binding: "c".repeat(64), digest: "d".repeat(64), targets: [],
      exclusions: [{position: 2, timings: ["morning"], reason: "preference", source: "line", instruction: null}]};
  }
  const open = async () => {
    const w = await draftWorkspace(h, source, {copiedFrom: {id: 7, version: 3, issued_on: source.issued_on}});
    // 前回Do starts the copy before loading its rows, unlike a history copy.
    w.grid.onetime.start({copy: source, previousDo: true});
    w.grid.changed();
    return w;
  };
  const release = w => button(w.grid.legend, "前回だけの包装を外す").click();
  try {
    const first = await open();
    if (copy) release(first);
    first.edit("包A");
    first.field("kind").value = "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    if (remove) first.menu(1, "Delete");
    else if (copy) {
      first.menu(1, "x");
      first.field("reason").value = "preference";
      first.apply();
    }
    const w = await open(), {form, grid} = w;
    const value = first.snapshot();
    await w.restore(value);
    const split = () => {
      const row = grid.rows()[1];
      grid.prepTarget("prep_groups", 1).openCell(row, {key: row.dataset.key, timing: "morning"});
      w.field("kind").value = "one_pack";
      w.field("kind").onchange();
      w.apply();
    };
    if (copy) {
      assert.ok(grid.onetime.copyProblem());
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
      h.model.meta.write_level = "read_only";
      release(w);
      assert.ok(grid.onetime.copyProblem());
      h.model.meta.write_level = "clinical_confirm";
      release(w);
      assert.equal(grid.onetime.copyProblem(), "");
      assert.equal(grid.onetime.request().onetime.source_binding, source.onetime.binding);
      if (!remove) assert.equal(grid.collect().lines[1].pack_exclusion, "");
    } else split();
    const issues = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const submit = async () => {await form.onsubmit({preventDefault() {}}); await settle();};
    assert.equal(JSON.stringify(grid.collect().prep_groups[0].positions), "[1]");
    assert.equal(grid.collect().prep_groups[0].kind, "separate");
    await submit();
    assert.equal(h.created().length + h.reviews.length, 0);
    assert.equal(issues().length, 1);
    assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠A.*朝は別包/);
    const expected = {...(copy && {source_binding: source.onetime.binding}), group_nos: [1]};
    issues()[0].input.click();
    assert.deepEqual(JSON.parse(JSON.stringify(grid.onetime.request().onetime)), expected);
    if (copy) {
      // Reopening the draft in the same workspace must still compare with
      // the source, not the plan that preserved our own edits.
      const reopened = w.snapshot();
      await w.restore(reopened);
      assert.equal(issues().length, 1);
      issues()[0].input.click();
    } else {
      button(grid.history.bar, "直前の包装変更を戻す").click();
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
      assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠A.*見本錠B.*朝は別包/);
      button(grid.legend, "通常の変更にする").click();
      split();
      assert.equal(issues().length, 1);
      button(grid.history.bar, "直前の包装変更を戻す").click();
      assert.equal(issues().length, 0);
      split();
      issues()[0].input.click();
    }
    h.review(() => null);
    await submit();
    assert.equal(h.reviews.length, 1);
    assert.deepEqual(h.posts.findLast(([path]) => path.endsWith(".preview"))[1].onetime, expected);
  } finally {h.restore();}
}

async function checkRestoredSchedule(excluded) {
  const h = rxWorkspaceHarness();
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2)});
  if (excluded) {
    record.prep_groups[0].positions = [2];
    record.lines[0].one_pack = null;
  }
  try {
    const first = await draftWorkspace(h, record);
    if (excluded) first.menu(1, "x");
    else first.edit("包A");
    first.field(excluded ? "reason" : "kind").value = excluded ? "preference" : "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    const value = first.snapshot();
    const w = await draftWorkspace(h, record), {form, grid} = w;
    const issues = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const change = time => {
      for (const box of grid.rps()[0].timingBoxes) box.checked = box.name === "timing-" + time;
      if (!excluded) {
        grid.prepTarget("prep_groups", 1).click();
        for (const box of w.panel.querySelectorAll('[name="prep_timing"]')) box.checked = box.value === time;
        w.apply();
      }
      return issues();
    };
    const pending = () => {
      assert.equal(issues().length, 1);
      assert.equal(issues()[0].input, draftChoice(grid, excluded));
      assert.match(issues()[0].input.getAttribute("aria-label"), excluded ? /夕は包外/ : /夕は別包/);
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    };
    await w.restore(value);
    assert.equal(issues().length, 1);
    const stale = draftChoice(grid, excluded, true);
    change("evening");
    stale.click();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length + h.reviews.length, 0);
    pending();
    draftChoice(grid, excluded, true).click();
    assert.equal(issues().length, 0);
    assert.equal(change("").length, 0);
    assert.equal(draftChoice(grid, excluded), undefined);
    change("evening");
    pending();
    draftChoice(grid, excluded).click();
    assert.deepEqual(JSON.parse(JSON.stringify(grid.onetime.request())),
      {onetime: excluded ? {exclusion_positions: [2]} : {group_nos: [1]}});
    change("morning");
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[]}}');
    button(grid.legend, "指定を外す").click();
    assert.equal(issues().length, 1);
    draftChoice(grid, excluded, true).click();
    assert.equal(issues().length, 0);
    if (excluded) {
      const reason = value => {
        grid.prepTarget("exclusions", 2).click();
        w.field("reason").value = value;
        w.apply();
      };
      for (const protection of ["physician", "light", "moisture"]) {
        reason(protection);
        assert.equal(draftChoice(grid, true), undefined);
        assert.equal(issues().length, 0);
        reason("preference");
        assert.equal(issues().length, 1);
        draftChoice(grid, true, true).click();
      }
      grid.prepTarget("exclusions", 2).click();
      w.click("包外を解除");
      assert.equal(issues().length, 0);
      button(grid.history.bar, "直前の包装変更を戻す").click();
      assert.equal(issues().length, 0);
      assert.ok(draftChoice(grid, true));
    }
    change("");
    const incomplete = w.snapshot();
    await w.restore(incomplete);
    change("evening");
    pending();
    draftChoice(grid, excluded, true).click();
    assert.equal(issues().length, 0);
    const viewSource = grid.viewSource;
    grid.viewSource = () => ({...record, version: record.version + 1});
    draftChoice(grid, excluded).click();
    assert.ok(h.run("rxProblems")(form).some(issue => issue.text.includes("開き直し")));
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    grid.viewSource = viewSource;
    pending();
  } finally {h.restore();}
}

async function checkAddedPackaging() {
  const h = rxWorkspaceHarness();
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2).map(line => ({...line, timings: ["morning", "evening"], per_day: 2,
      usage: "１日２回朝夕食後　服用", direction: {...line.direction, code: "1012040400000000"},
      dosage: {...line.dosage, amount: "2"}, daily_quantity: 2, dose: "2錠"}))});
  try {
    const first = await draftWorkspace(h, record);
    first.edit("包A");
    first.field("kind").value = "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    const w = await draftWorkspace(h, record), {form, grid} = w;
    await w.restore(first.snapshot());
    const issues = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const times = time => {
      for (const box of w.panel.querySelectorAll('[name="prep_timing"]')) box.checked = box.value === time;
      w.apply();
    };
    const add = time => {
      w.menu(0, "g");
      w.field("kind").value = "separate";
      times(time);
    };
    const undo = () => button(grid.history.bar, "直前の包装変更を戻す").click();
    issues()[0].input.click();
    add("evening");
    assert.equal(issues().length, 0);
    assert.equal(draftChoice(grid, false, true), undefined);
    assert.match(draftChoice(grid, false).getAttribute("aria-label"), /見本錠A.*夕は別包/);
    h.review(() => null);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    const preview = h.posts.findLast(([path]) => path.endsWith(".preview"))[1];
    assert.deepEqual(preview.onetime, {group_nos: [1]});
    assert.deepEqual(preview.values.prep_groups.map(g => [g.positions, g.timings]), [[[1, 2], ["morning"]], [[1], ["evening"]]]);
    draftChoice(grid, false).click();
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[1,2]}}');
    undo();
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[1]}}');
    button(grid.legend, "印を外す").click();

    // Move the restored bag, reuse its old time for a new bag, then split the moved bag.
    grid.prepTarget("prep_groups", 1).click();
    times("evening");
    add("morning");
    const pending = () => {
      assert.equal(issues().length, 1);
      assert.match(issues()[0].input.getAttribute("aria-label"), /夕は別包/);
    };
    pending();
    const row = grid.rows()[1];
    grid.prepTarget("prep_groups", 1).openCell(row, {key: row.dataset.key, timing: "evening"});
    w.field("kind").value = "one_pack";
    w.apply();
    pending();
    assert.doesNotMatch(issues()[0].input.getAttribute("aria-label"), /見本錠B/);
    undo();
    pending();
    assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠B/);
    const plan = h.run("rxDefaultPlan")(grid, {drugs: [], packs: [], print: []});
    h.run("rxApplyPrep")(grid, plan);
    pending();
  } finally {h.restore();}
}

async function checkRestoredTimes() {
  const h = rxWorkspaceHarness();
  const source = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2).map(line => ({...line, timings: ["morning", "evening"], per_day: 2}))});
  source.prep_groups[0].timings = ["evening", "morning"];
  try {
    const first = await draftWorkspace(h, source);
    first.edit("包A");
    first.field("kind").value = "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    const w = await draftWorkspace(h, source), {form, grid} = w;
    await w.restore(first.snapshot());
    const row = grid.rows()[1];
    grid.prepTarget("prep_groups", 1).openCell(row, {key: row.dataset.key, timing: "morning"});
    w.field("kind").value = "one_pack";
    w.apply();
    const issues = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    assert.equal(issues().length, 2);
    assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠A.*見本錠B.*夕は別包/);
    issues()[0].input.click();
    assert.equal(issues().length, 1);
    assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠A.*朝は別包/);
    button(grid.legend, "通常の変更にする").click();
    assert.equal(issues().length, 0);
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[1]}}');
    button(grid.history.bar, "直前の包装変更を戻す").click();
    assert.equal(issues().length, 1);
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    // Rebuilding the same bag by hand differs from undoing a split.
    draftChoice(grid, false, true).click();
    grid.prepTarget("prep_groups", 1).openCell(row, {key: row.dataset.key, timing: "morning"});
    w.field("kind").value = "one_pack";
    w.apply();
    assert.equal(issues().length, 2);
    for (const number of [3, 2]) {
      grid.prepTarget("prep_groups", number).click();
      w.click("まとめを外す");
    }
    grid.prepTarget("prep_groups", 1).click();
    w.field("timing").checked = true;
    w.apply();
    assert.equal(issues().length, 1);
    assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠A.*見本錠B.*朝.*夕.*別包/);
  } finally {h.restore();}
}

async function checkRestoredMembers(reason) {
  const h = rxWorkspaceHarness();
  const source = rxPreviousRecord({instructions: [], mixes: [], rp_numbers: [1, 1], lines: rxPreviousRecord().lines.slice(0, 2)});
  const open = () => draftWorkspace(h, source, {copiedFrom: {id: 7, version: 3, issued_on: source.issued_on}});
  try {
    const first = await open();
    first.edit("包A");
    if (reason) first.members()[1].checked = false;
    else first.field("kind").value = "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    if (reason) {
      first.menu(1, "x");
      first.field("reason").value = reason;
      first.apply();
    }
    assert.equal(JSON.stringify(first.grid.onetime.request()), '{"onetime":{"group_nos":[1]}}');
    const w = await open(), {form, grid} = w;
    const snapshot = first.snapshot();
    await w.restore(snapshot);
    if (!reason) w.menu(0, "Delete");
    await settle();
    assert.equal(JSON.stringify(grid.collect().prep_groups[0].positions), "[1]");
    const issues = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length + h.reviews.length, 0);
    assert.equal(issues().length, 1);
    const group = draftChoice(grid, false);
    assert.match(group.getAttribute("aria-label"), reason ? /見本錠A.*朝は一包化/ : /見本錠B.*朝は別包/);
    if (reason === "preference") {
      const joint = draftChoice(grid, true);
      assert.equal(issues()[0].input, joint);
      assert.match(joint.getAttribute("aria-label"), /今回だけ（包外のみ）.*見本錠B.*一包化は通常の変更.*見本錠A/);
      const row = grid.rows()[0], code = row.inputs.drug_code.value;
      row.inputs.drug_code.value = "690000009";
      joint.click();
      row.inputs.drug_code.value = code;
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
      assert.equal(issues().length, 1);
      button(grid.legend, "両方を通常の変更にする").click();
      assert.equal(issues().length, 0);
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
      await w.restore(snapshot);
      draftChoice(grid, false).click();
      assert.equal(issues().length, 1);
      assert.equal(issues()[0].input, draftChoice(grid, true));
      assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[1]}}');
      draftChoice(grid, true).click();
    } else {
      assert.equal(draftChoice(grid, true), undefined);
      assert.equal(issues()[0].input, group);
      group.click();
    }
    const expected = {group_nos: [1], ...(reason === "preference" && {exclusion_positions: [2]})};
    assert.equal(issues().length, 0);
    assert.deepEqual(JSON.parse(JSON.stringify(grid.onetime.request())), {onetime: expected});
    h.review(() => null);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.deepEqual(h.posts.findLast(([path]) => path.endsWith(".preview"))[1].onetime, expected);
    if (!reason) {
      grid.undo();
      assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[]}}');
      button(grid.legend, "指定を外す").click();
      assert.equal(issues().length, 1);
      draftChoice(grid, false, true).click();
      w.menu(1, "Delete");
      assert.equal(issues().length, 1);
      assert.match(issues()[0].input.getAttribute("aria-label"), /見本錠A.*朝は別包/);
      w.menu(0, "Delete");
      assert.equal(issues().length, 0);
      assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    }
  } finally {h.restore();}
}

async function checkRestoredPackagingOrder() {
  const {sandbox} = require("../runtime");
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  const record = rxPreviousRecord({prescription_id: null, instructions: [], mixes: [], rp_numbers: [1, 1],
    lines: rxPreviousRecord().lines.slice(0, 2)});
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000001753"};
    const first = await draftWorkspace(h, record);
    first.edit("包A");
    first.field("kind").value = "separate";
    first.apply();
    button(first.grid.legend, "今回だけ").click();
    const w = await draftWorkspace(h, record), {grid, form} = w;
    await w.restore(first.snapshot());
    const errors = () => h.run("rxProblems")(form).filter(issue => issue.text.includes("通常の変更"));
    const reorder = async () => {
      const [a, b] = grid.rows();
      w.menu(0, "m");
      h.press(form, "n");
      await settle();
      assert.equal(grid.rps().length, 2);
      w.menu(1, "j");
      await settle();
      assert.equal(grid.rps().length, 1);
      assert.ok(grid.rows()[0] === b && grid.rows()[1] === a);
      assert.equal(grid.collect().prep_groups[0].kind, "separate");
    };
    assert.equal(errors().length, 1);
    await reorder();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 0, "reordering must not accept an unresolved change");
    assert.equal(h.reviews.length, 0);
    assert.equal(errors().length, 1);
    assert.match(errors()[0].input.getAttribute("aria-label"), /見本錠B.*見本錠A.*朝は別包/);
    const normal = button(grid.legend, "通常の変更にする");
    h.model.meta.write_level = "read_only";
    normal.click();
    h.model.meta.write_level = "clinical_confirm";
    assert.equal(errors().length, 1);
    normal.click();
    await reorder();
    assert.equal(errors().length, 0);
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    button(grid.legend, "今回だけ").click();
    await reorder();
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[1]}}');
    assert.match(grid.onetime.review(), /見本錠B.*見本錠A.*朝は別包/);
    button(grid.legend, "印を外す").click();
    assert.equal(JSON.stringify(grid.onetime.request()), "{}");
    assert.equal(errors().length, 0);
    button(grid.legend, "今回だけ").click();
    grid.removeRow(grid.rows()[0]);
    assert.ok(button(grid.legend, "指定を外す"));
    assert.ok(h.run("rxProblems")(form).some(issue => issue.text.includes("対象が変わりました")));
    assert.equal(JSON.stringify(grid.onetime.request()), '{"onetime":{"group_nos":[]}}');
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function checkPrepEntry() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord({prep_groups: [], mixes: []});
    for (const line of record.lines) Object.assign(line, {mixing: null, mix_no: null, one_pack: null});
    const {form, grid, panel, menu, field, members, edit, apply, click} = workspace(h, record);
    await settle();
    for (const [name, command] of [["prep_groups", "調剤をまとめる"], ["mixes", "混合にする"]]) {
      const error = h.run("rxProblems")(form, [name + ".1.positions"]).find(p => p.input === grid.rows()[0].op);
      assert.ok(error && !error.open && error.prefix.includes(command));
      assert.match(error.prefix + error.text, /対象の薬/);
    }
    menu(0, "g");
    assert.equal(document.activeElement, field("kind"));
    h.press(form, "Escape");
    assert.ok(!panel.hidden, "only an explicit cancellation closes a preparation");
    grid.openPrep("mix", grid.rows()[1]);
    assert.ok(document.activeElement === field("kind"));
    click("やめる");
    assert.ok(panel.hidden);
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    menu(1, " ");
    menu(0, "G");
    assert.ok(members()[0].checked && members()[1].checked);
    h.type(form, "合成包", field("label"));
    const times = panel.querySelectorAll('[name="prep_timing"]');
    times[0].checked = times[2].checked = true;
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 0);
    assert.match(form.querySelector(".form-problems").querySelector("button").textContent, /入力に反映/);
    apply();
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    edit("合成包");
    h.type(form, "合成指示", field("note"));
    apply();
    menu(1, "x");
    field("reason").value = "other";
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /補足/);
    h.type(form, "合成理由", field("note"));
    apply();
    assert.equal(grid.collect().lines[1].one_pack, null);
    menu(2, "c");
    members()[1].checked = false;
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /2つ以上/);
    members()[0].checked = true;
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /同じ剤/);
    members()[0].checked = false;
    members()[3].checked = true;
    h.type(form, "1:2", field("ratio"));
    apply();
    edit("混合1");
    h.type(form, "2:3", field("ratio"));
    apply();
    const issues = h.run("rxProblems")(form, ["prep_groups.1.label", "mixes.1.ratio_text"]);
    assert.ok(issues.some(issue => issue.input.textContent.includes("合成包") && issue.text.includes("20字")));
    assert.ok(issues.some(issue => issue.input.textContent.includes("混合1") && issue.text.includes("40字")));
    await form.onsubmit({preventDefault() {}});
    await settle();
    const sent = h.updated()[0][1].values;
    assert.deepEqual(sent.prep_groups, [{group_no: 1, kind: "one_pack", label: "合成包", timings: ["evening", "morning"],
      note: "合成指示", positions: [1]}]);
    assert.deepEqual(sent.mixes, [{mix_no: 1, rp_no: 2, ratio_text: "2:3", note: ""}]);
    assert.equal(sent.lines[0].one_pack, true);
    assert.equal(sent.lines[1].pack_exclusion_note, "合成理由");
    assert.equal(sent.lines[1].pack_exclusion, "other");
    assert.ok(sent.lines.slice(2).every(line => line.mixing && line.mix_no === 1));
    assert.equal(JSON.stringify(grid.collect().prep_groups), JSON.stringify(sent.prep_groups));
    edit("包外");
    click("包外を解除");
    assert.equal(grid.collect().lines[1].pack_exclusion_note, "");
    edit("混合1");
    click("混合を解除");
    assert.ok(grid.collect().lines.every(line => line.mix_no === null && line.mixing === null));
    edit("合成包");
    click("まとめを外す");
    assert.equal(grid.collect().lines[0].one_pack, null);
  } finally {h.restore();}
}

async function checkPrepUndoAndSupplement() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  try {
    for (const [index, label, remove] of [[0, "包A", "まとめを外す"], [2, "混合", "混合を解除"]]) {
      const {grid, edit, click} = workspace(h, rxPreviousRecord());
      await settle();
      grid.removeRow(grid.rows()[index]);
      grid.undo();
      assert.equal(grid.rows().length, 4);
      grid.removeRow(grid.rows()[index]);
      edit(label);
      click(remove);
      grid.undo();
      assert.equal(grid.rows().length, 3, "a removed row cannot restore obsolete instructions");
      assert.ok(grid.collect().lines.every(line => index ? !line.mixing && !line.mix_no : !line.one_pack));
    }
    const numbered = workspace(h, rxPreviousRecord({prep_groups: [
      {group_no: 1, kind: "one_pack", positions: [1], timings: [], label: "", note: ""},
      {group_no: 2, kind: "one_pack", positions: [2], timings: [], label: "", note: ""},
    ]})).grid;
    await settle();
    numbered.removeRow(numbered.rows()[0]);
    assert.equal(numbered.collect().prep_groups[0].group_no, 1);
    // The issue link uses the save position. The user still edits the second original group.
    assert.equal(numbered.prepTarget("prep_groups", 1).textContent, "一包化2");
    assert.match(content(numbered.rows()[0].parts.prep), /一包化2/);
    numbered.undo();
    assert.equal(numbered.prepTarget("prep_groups", 2).textContent, "一包化2");
    const single = rxElectronicLine("合成錠", {supplements: [{kind: "2", text: "一包化"}]});
    const {grid, panel, menu, field, apply} = workspace(h, rxPreviousRecord({lines: [single], rp_numbers: [1], prep_groups: [], mixes: []}));
    await settle();
    menu(0, "X");
    field("reason").value = "light";
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /用法の補足/);
    assert.equal(grid.collect().lines[0].pack_exclusion, "");
    grid.removeRow(grid.rows()[0]);
    apply();
    assert.match(panel.querySelector(".hc-caution").textContent, /並びが変わりました/);
  } finally {h.restore();}
}

async function checkMethodLabels() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  try {
    const lines = ["合成A", "合成B"].map(name =>
      rxElectronicLine(name, {one_pack: true, per_day: 2, timings: ["morning", "evening"]}));
    const group = {group_no: 1, kind: "one_pack", positions: [1, 2], timings: ["morning"], label: "合成包"};
    const {grid} = workspace(h, rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [group], mixes: []}));
    await settle();
    const [rp] = grid.rps(), [first, second] = grid.rows();
    assert.match(content(rp.head), /一包化1.*合成包.*朝/);
    for (const row of [first, second]) assert.doesNotMatch(content(row.parts.prep), /一包化/);
    assert.equal(rp.head.querySelector(".chip-warn"), null);
    const rule = (kind, number, timing, value) => ({kind, status: "confirmed", targets: [{scope: "line", number}],
      timings: [timing], origin: {kind: "manual"}, value});
    const scoped = rule("processing", 1, "morning", {method: "crush", confirmation: {status: "unconfirmed"}});
    scoped.targets = [{scope: "group", number: 1}];
    grid.loadInstructions([scoped], {mode: "edit"});
    for (const row of [first, second]) {
      const mark = content(row.parts.prep.querySelector(".chip-warn"));
      assert.match(mark, /一包化1.*合成包.*朝.*粉砕・薬剤師未確認/);
      assert.equal(content(row.parts.prep).match(/一包化/g).length, 1);
    }
    const items = [rule("processing", 1, "morning", {method: "crush", confirmation: {status: "unconfirmed"}}),
      rule("packing", 2, "evening", {method: "excluded", exclusion_reason: "light"})];
    grid.loadInstructions(items, {mode: "edit"});
    assert.doesNotMatch(content(rp.head), /例外|全薬|一包化/);
    assert.match(content(first.parts.prep.querySelector(".chip-warn")), /朝.*粉砕・薬剤師未確認/);
    assert.doesNotMatch(content(first.parts.prep), /包外/);
    assert.match(content(second.parts.prep), /一包化1.*朝.*夕.*包外（遮光）/s);
    assert.doesNotMatch(content(second.parts.prep), /粉砕/);
    assert.equal(second.parts.prep.querySelector(".chip-warn"), null);
    assert.equal(content(grid.instructionTarget(1)), "追加指示1　朝　粉砕・薬剤師未確認　1薬　1行目");
    assert.equal(content(grid.instructionTarget(2)), "追加指示2　夕　包外（遮光）　1薬　2行目");
    assert.deepEqual(JSON.parse(JSON.stringify(grid.collectInstructions())), items);
    h.type(grid.table, "10", rp.inputs.days);
    assert.match(content(grid.instructionTarget(1)), /用法・期間を再確認/);
    h.type(grid.table, "", first.inputs.drug_name);
    assert.match(content(grid.instructionTarget(1)), /対象を再確認/);
    assert.doesNotMatch(content(second.parts.prep), /粉砕|一包化/);
    assert.match(content(grid.legend.querySelector(".chip-warn")), /合成包.*朝.*対象・服用時点を確認/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkMixDoseAndCourse() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord();
    record.mixes[0].ratio_text = "等量（原文）";
    const {form, grid, edit, field, apply} = workspace(h, record);
    await settle();
    const row = grid.rows()[2], rp = grid.rpOf(row);
    const kept = () => assert.equal(grid.collect().mixes[0].ratio_text, "等量（原文）");
    const pending = () => {
      assert.ok(grid.mixPlan().changes.has(1));
      assert.equal(grid.collect().mixes.length, 0);
      assert.ok(grid.collect().lines.slice(2).every(line => line.mix_no === null && line.mixing === null));
      assert.equal(grid.prep.mixes[0].ratio_text, "等量（原文）");
    };
    h.type(form, "合成の補足", row.more.comment);
    h.type(form, "9", grid.rows()[0].inputs.amount);
    kept();
    h.type(form, "1", grid.rows()[0].inputs.amount);
    for (const [input, value] of [[row.inputs.amount, "75"], [row.inputs.unit, "mg"], [row.inputs.potency, "2"],
      [row.more.single, "0.5"], [row.portions[0], "1"], [row.more.standard_unit, "mg"], [row.more.conversion, "2"],
      [rp.inputs.days, "7"], [rp.inputs.started_on, "2026-12-01"]]) {
      const prior = input.value;
      h.type(form, value, input);
      pending();
      h.type(form, prior, input);
      kept();
    }
    const timing = rp.timingBoxes[0];
    timing.checked = !timing.checked;
    pending();
    timing.checked = !timing.checked;
    kept();
    h.type(form, "75", row.inputs.amount);
    h.type(form, "75", grid.rows()[3].inputs.amount);
    pending();
    await form.onsubmit({preventDefault() {}});
    await settle();
    const review = h.reviews.at(-1);
    assert.ok(review, h.run("rxProblems")(form).map(issue => issue.text).join(" "));
    assert.match(JSON.stringify(review.fields), /分量か単位.*等量（原文）/);
    assert.ok(review.controls.some(node => node.querySelector('[name="release_mixes"]')?.required));
    assert.equal(h.updated().length, 0);
    edit("元の混合1");
    assert.equal(field("ratio").value, "等量（原文）");
    apply();
    kept();
    h.type(form, "50", row.inputs.amount);
    pending();
    h.type(form, "75", row.inputs.amount);
    kept();
    const usage = rp.inputs.usage.value;
    h.type(form, "変更後の合成用法", rp.inputs.usage);
    pending();
    h.type(form, usage, rp.inputs.usage);
    pending(); // Retyping the label does not restore the original direction code.
  } finally {h.restore();}
}

async function checkPrepRemovalTargets() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  try {
    for (const scope of ["group", "mix"]) {
      const mix = scope === "mix";
      const lines = [1, 1, 2, 2].map((rp_no, i) => rxElectronicLine("合成薬" + (i + 1), {
        rp_no, drug_code: "69000000" + (i + 1), ...(mix ? {form: "3", unit: "g", mixing: true, mix_no: rp_no} : {one_pack: true}),
      }));
      const prep_groups = mix ? [] : [1, 2].map(n => ({group_no: n, kind: "one_pack", label: "合成包" + n,
        positions: [2 * n - 1, 2 * n], timings: ["morning"]}));
      const mixes = mix ? [1, 2].map(n => ({mix_no: n, rp_no: n, ratio_text: n + ":1"})) : [];
      const instructions = [[1], [2], [2, 1]].map(numbers => ({kind: mix ? "mixing" : "packing", status: "unknown",
        targets: numbers.map(number => ({scope, number})), origin: {kind: "manual"}}));
      const {form, grid, click, edit} = workspace(h, rxPreviousRecord({lines, rp_numbers: [1, 1, 2, 2], prep_groups, mixes, instructions}));
      document.body.append(form);
      try {
        await settle();
        const display = () => h.run("rxDoseProjection")(grid.displayRx()).instructions;
        assert.deepEqual([...display()[2].positions].sort(), [1, 2, 3, 4]);
        edit(mix ? "混合1" : "合成包1");
        click(mix ? "混合を解除" : "まとめを外す");
        const [removed, kept, partial] = display();
        for (const entry of [removed, partial]) {
          assert.equal(entry.stale, "target");
          assert.equal(entry.positions.size, 0);
          assert.equal(entry.item.targets.length, 0);
        }
        assert.equal(kept.stale, "");
        assert.deepEqual([...kept.positions], [3, 4]);
        assert.equal(kept.item.targets[0].number, 1);
        const refs = [];
        assert.deepEqual(JSON.parse(JSON.stringify(grid.collectInstructions(refs))),
          [{...instructions[1], targets: [{scope, number: 1}]}]);
        assert.deepEqual(refs, [grid.instructions[1]]);
        const problems = [];
        grid.instructionProblems((_, text, prefix) => problems.push(prefix.trim()));
        assert.deepEqual(problems, ["追加指示1", "追加指示3"]);
        assert.ok(grid.instructionSummaryForRp(grid.rps()[1]).some(note => note.needs && note.label.includes("対象を再確認")));
        assert.ok(!grid.instructionSummaryForRp(grid.rps()[0]).length);
        grid.instructionTarget(1).click();
        assert.match(content(grid.instructionPanel), /組を作り直しても指示は戻りません/);
        button(grid.instructionPanel, "やめる").click();
        await form.onsubmit({preventDefault() {}});
        assert.equal(h.updated().length, 0);
        assert.equal(h.reviews.length, 0);
        if (!mix) {
          // Defaults may rebuild an identical group. Two identical candidates
          // cannot be distinguished, even if one has the old number.
          const original = grid.prep.groups;
          const defaults = groups => h.run("rxApplyPrep")(grid, {type: "defaults", groups, marks: new Map()});
          defaults(original.map(group => ({...group})));
          assert.equal(display()[1].stale, "");
          assert.equal(display()[0].stale, "target");
          const previous = grid.prep.groups;
          defaults([{...original[0]}, {...original[0]}]);
          assert.equal(display()[1].stale, "target");
          assert.equal(grid.collectInstructions().length, 0);
          defaults(previous);
          assert.equal(display()[1].stale, "");
        }
        h.run("rxApplyPrep")(grid, {type: scope, rows: grid.rows().slice(0, 2),
          values: mix ? {ratio_text: "1:1"} : {kind: "one_pack", label: "合成包1", timings: ["morning"]}});
        assert.equal(display()[0].stale, "target", "recreating a removed preparation must not restore its instructions");
        assert.equal(display()[2].stale, "target");
        h.type(form, "合成差し替え", grid.rows()[2].inputs.drug_name);
        assert.equal(display()[1].stale, "target");
      } finally {form.remove();}
    }
  } finally {h.restore();}
}

async function checkMixDisplayNumbers() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  const mixes = ["1:2", "3:4"].map((ratio_text, i) => ({mix_no: i + 1, rp_no: i + 1, ratio_text, note: ""}));
  const lines = [1, 1, 2, 2].map((mix_no, i) => rxElectronicLine("合成軟膏" + (i + 1), {
    form: "3", unit: "g", drug_code: "69000000" + (i + 1), rp_no: mix_no, mixing: true, mix_no,
  }));
  const {form, grid, panel, members, field, click, apply} = workspace(h, rxPreviousRecord({
    lines, rp_numbers: [1, 1, 2, 2], prep_groups: [], mixes,
    instructions: [{kind: "mixing", status: "unknown", origin: {kind: "manual"}, targets: [{scope: "mix", number: 2}]}],
  }));
  document.body.append(form);
  try {
    await settle();
    const [first, second] = grid.prep.mixes;
    const before = JSON.stringify(grid.collect());
    grid.removeRow(grid.rows()[0]);
    const current = grid.prepTarget("mixes", 1);
    assert.equal(current.prepItem, second);
    assert.equal(current.textContent, "混合1　3:4");
    assert.equal(grid.prepTarget("mixes", 2), undefined);
    assert.match(content(grid.undoBar), /元の混合1/);
    assert.deepEqual(Array.from(grid.rows(), row => content(row.parts.prep).trim()), ["元の混合1 要確認", "混合1", "混合1"]);
    const pending = grid.legend.querySelectorAll(".rx-prep-edit").find(node => node.prepItem === first);
    assert.match(pending.textContent, /^元の混合1　解除の確認/);
    pending.click();
    assert.equal(panel.querySelector("legend").textContent, "元の混合1を編集");
    assert.deepEqual(members().map(input => input.checked), [true, false, false]);
    assert.equal(field("ratio").value, "1:2");
    click("やめる");
    grid.undo();
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.equal(grid.prepTarget("mixes", 2).textContent, "混合2　3:4");
    grid.removeRow(grid.rows()[0]);
    grid.instructionTarget(1).click();
    const targets = grid.instructionPanel.querySelectorAll('[name="ix_target"]');
    assert.deepEqual(targets.map(input => [input.parentNode.querySelector("strong").textContent.split("　")[0], input.checked, input.disabled]),
      [["元の混合1", false, true], ["混合1", true, false]]);
    assert.match(content(targets[1].parentNode), /3:4.*2薬[\s\S]*合成軟膏3[\s\S]*合成軟膏4/);
    assert.match(content(grid.instructionPanel), /表示 2\/2組.*選択 1組/);
    assert.ok(button(grid.instructionPanel, "選択可能な1組を選ぶ").disabled);
    button(grid.instructionPanel, "やめる").click();
    assert.equal(grid.collectInstructions()[0].targets[0].number, 1);
    const draft = JSON.stringify(grid.collect());
    h.review(options => {
      const links = rxReviewLinks(options).filter(b => b.textContent.startsWith("混合1　"));
      assert.equal(links.length, 1);
      links[0].click();
      return null;
    });
    await form.onsubmit({preventDefault() {}});
    assert.equal(document.activeElement, field("ratio"));
    assert.equal(panel.querySelector("legend").textContent, "混合1を編集");
    assert.deepEqual(members().map(input => input.checked), [false, true, true]);
    assert.equal(field("ratio").value, "3:4");
    assert.equal(JSON.stringify(grid.collect()), draft);
    h.type(form, "3:5", field("ratio"));
    apply();
    assert.equal(first.ratio_text, "1:2");
    assert.equal(second.ratio_text, "3:5");
    assert.deepEqual(Array.from(grid.collect().lines, line => line.mix_no), [null, 1, 1]);
    assert.equal(grid.mixPlan().changes.get(1).mix, first);
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["mixes.1.ratio_text", "lines.1.dosage.amount"]}});
    await form.onsubmit({preventDefault() {}});
    const [ratio, amount] = form.querySelector(".form-problems").querySelectorAll("button");
    h.model.actor = 2;
    ratio.click();
    assert.ok(panel.hidden, "an earlier operator's error cannot open a correction");
    h.model.actor = 1;
    amount.click();
    assert.equal(document.activeElement, grid.rows()[0].inputs.amount);
    ratio.click();
    assert.equal(document.activeElement, field("ratio"));
    assert.equal(field("ratio").value, "3:5");
    assert.deepEqual(members().map(input => input.checked), [false, true, true]);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

function sampleInjection(route, rp_no, code) {
  return rxElectronicLine("合成注射薬" + code.slice(-1), {
    rp_no, form: "5", drug_code: code, amount: "8", unit: "管", route,
    administration: "合成指示", entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1},
  });
}

async function checkComplexInstructionsUIAndDownstream() {
  // X03-X15 frontend UI: progressive disclosure, leading-zero rate, pharmacist confirmation,
  // 前回Do mandatory reconfirmation, instruction_comparison diff, and downstream views.
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    // 1. Simple oral prescription keeps complex panel collapsed (X14).
    const simple = rxPreviousRecord({lines: [rxElectronicLine("合成単純錠")], rp_numbers: [1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, {...simple, period_confirmed_at: null}, () => {});
    document.body.append(form);
    await settle();
    const grid = form.grid;
    assert.equal(grid.instructionPanel.dataset.complexOpen, "false", "simple oral rx hides complex details by default");

    // 2. X11 continuous_infusion: preserves leading zero "0.05", rejects ".05".
    grid.load([simple.lines[0], sampleInjection("continuous_sc", 2, "610000001")]);
    grid.openInstruction("continuous_infusion", grid.rows()[1], null);
    const ed = grid.instructionPanel.querySelector(".rx-instruction-editor");
    assert.ok(!ed.hidden);
    const field = name => ed.querySelector('[name="' + name + '"]');
    const choose = (name, value) => {
      field(name).value = value;
      field(name).onchange?.();
    };
    assert.equal(field("ix_status").value, "");
    button(ed, "指示を反映").click();
    assert.match(content(ed), /指示の状態を選んで/);
    assert.equal(grid.instructions.length, 0);
    choose("ix_status", "confirmed");
    choose("ix_cont_route", "continuous_sc");
    choose("ix_rate_numerator_unit", "mL");
    choose("ix_rate_time_unit", "hour");
    ed.querySelector('[name="ix_rate_amount"]').value = ".05";
    button(ed, "指示を反映").click();
    assert.match(content(ed), /先頭の0を省略せず/);
    ed.querySelector('[name="ix_rate_amount"]').value = "0.05";
    button(ed, "指示を反映").click();
    assert.ok(ed.hidden);
    const collected1 = grid.collectInstructions();
    assert.equal(collected1.length, 1);
    assert.equal(collected1[0].kind, "continuous_infusion");
    assert.equal(collected1[0].value.rate.amount, "0.05", "leading zero preserved verbatim");

    // 3. X05 processing + pharmacist confirmation + bulk target selection.
    grid.openInstruction("processing", grid.rows()[0], null);
    choose("ix_status", "confirmed");
    choose("ix_proc_method", "crush");
    ed.querySelector('[name="ix_confirm_status"]').value = "confirmed";
    button(ed, "指示を反映").click();
    assert.match(content(ed), /根拠の版/);
    ed.querySelector('[name="ix_evidence_version"]').value = "第5版";
    ed.querySelector('[name="ix_evidence_date"]').value = "2026-12-20";
    button(ed, "指示を反映").click();
    const collected2 = grid.collectInstructions();
    assert.equal(collected2.length, 2);
    assert.equal(collected2[1].value.confirmation.status, "confirmed");
    assert.equal(collected2[1].value.confirmation.confirmed_by, 1);

    // 4. X13 instruction_comparison renders changes clearly.
    grid.renderInstructionComparison({
      status: "different",
      items: [{kind: "continuous_infusion", status: "different", changed_axes: ["rate"]}],
    });
    assert.ok(!grid.instructionComparisonBox.hidden);
    assert.match(content(grid.instructionComparisonBox), /持続注射（流量）/);

    // A partial response must neither publish the previous comparison nor reach the confirmation.
    for (const truncate of [data => {delete data.instructions;}, data => data.instructions.pop()]) {
      h.writes["pharmacy/prescription.preview"] = sent => {
        const reply = rxChecked(sent);
        truncate(reply.data);
        return reply;
      };
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, 0);
      assert.equal(h.updated().length, 0);
      assert.match(content(form), /確認結果が入力と一致しません/);
      assert.ok(grid.instructionComparisonBox.hidden);
      assert.equal(grid.collectInstructions().length, 2);
    }
    delete h.writes["pharmacy/prescription.preview"];

    // 5. Submitting sends values.instructions cleanly.
    await form.onsubmit({preventDefault() {}});
    await settle();
    const updated = h.updated().at(-1)[1].values;
    assert.equal(updated.instructions.length, 2);
    assert.equal(updated.instructions[0].value.rate.amount, "0.05");
    form.remove();

    // 6. 前回Do copies instructions but forces reconfirmation on processing & continuous_infusion.
    const prevWithIx = rxPreviousRecord({
      lines: [rxElectronicLine("合成持続薬")], rp_numbers: [1], prep_groups: [], mixes: [],
      instructions: [
        {kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 1}],
          value: {method: "crush", confirmation: {status: "confirmed", evidence_version: "v1", evidence_date: "2026-12-01", confirmed_by: 1}}},
      ],
    });
    const src = {patient_id: 1, prescription_id: prevWithIx.prescription_id, version: prevWithIx.version,
      issued_on: prevWithIx.issued_on, institution: prevWithIx.institution, department: prevWithIx.department, effective_source_id: 91};
    h.answers["hc/pharmacy/prescriptions"] = {items: [prevWithIx], previous: [src], more: false};
    const copied = h.run("rxForm")(1, null, () => {}, {doFrom: src});
    document.body.append(copied);
    await settle();
    assert.equal(copied.grid.instructions[0].value.confirmation.status, "unconfirmed", "前回Do never silently carries pharmacist confirmation");
    assert.ok(h.run("rxProblems")(copied).some(p => /前回Doから引き継いだ指示/.test(p.text)));
    copied.grid.openInstruction("processing", null, copied.grid.instructions[0]);
    const copyEditor = copied.grid.instructionPanel.querySelector(".rx-instruction-editor");
    const status = copyEditor.querySelector('[name="ix_status"]');
    status.value = "confirmed";
    status.onchange();
    button(copyEditor, "指示を反映").click();
    h.type(copied, "2026-12-20", copied.querySelector('[name="issued_on"]'));
    await copied.onsubmit({preventDefault() {}});
    await settle();
    const saved = h.created().at(-1)[1].values.instructions;
    assert.deepEqual(saved[0].origin, {kind: "prescription", id: 7, version: 3});
    assert.deepEqual(saved[0].value.confirmation, {status: "unconfirmed"});
    h.type(copied, "合成のメモ訂正", copied.querySelector('[name="note"]'));
    await copied.onsubmit({preventDefault() {}});
    await settle();
    const corrected = h.updated().at(-1)[1];
    assert.equal(corrected.id, 50);
    assert.equal(corrected.values.note, "合成のメモ訂正");
    assert.deepEqual(corrected.values.instructions, saved, "editing the new record preserves the actual source and cleared checks");
    copied.remove();

    // 7. X15 downstream views: rxSummary (history) renders instructions & instruction_changes / blocked_reasons.
    const summaryNode = h.run("rxSummary")({
      ...prevWithIx,
      instruction_changes: {
        has_changes: true, has_unconfirmed: true,
        drug_timeline: {has_changes: true, items: [{kind: "processing", label: "加工", status: "different", unconfirmed: true, summary: "加工：薬剤師未確認（要確認）"}]},
      },
      blocked_reasons: [{kind: "processing", label: "加工", reason: "processing_unconfirmed"}],
    });
    assert.match(content(summaryNode), /追加指示/);
    assert.match(content(summaryNode), /加工：薬剤師未確認（要確認）/);
    assert.match(content(summaryNode), /確認待ち/);

    // 8. X15 downstream views: dispensing board, visit run, and report outputs render instruction_changes & blocked_reasons.
    const sampleChanges = {
      has_changes: true,
      has_unconfirmed: true,
      dispensing_board: {
        changed: true, requires_recheck: true, blocked_steps: ["packaging", "audit", "set"],
        blocking_reasons: [{kind: "narcotic_pca", label: "麻薬PCA", reason: "narcotic_pca_unconfirmed"}],
        items: [{kind: "narcotic_pca", label: "麻薬PCA", status: "different", unconfirmed: true, summary: "麻薬PCA：薬剤師未確認（要確認）"}],
      },
      visit_sheet: {
        requires_attention: true, auto_generated_administration: false,
        items: [{kind: "continuous_infusion", label: "持続注射", check_required: true, summary: "持続注射：変更あり（rate）"}],
      },
      report: {
        has_unconfirmed: true, preserves_past_records: true,
        items: [{kind: "processing", label: "加工", unconfirmed: true, summary: "加工：薬剤師未確認（要確認）"}],
      },
    };
    const boardRow = {
      order_id: 91, patient_id: 1, patient_name: "合成 花子", prescription_id: 7, issued_on: "2026-12-20",
      kind: "regular", priority: "normal", step: "packaging", status: "open", version: 1, current_digest: "d".repeat(64),
      events: [], instruction_changes: sampleChanges,
    };
    h.answers["hc/pharmacy/dispensing.board"] = {items: [boardRow], more: false};
    h.answers["hc/pharmacy/dispensing.order"] = {record: boardRow, prescription: prevWithIx, instruction_changes: sampleChanges};
    const {sandbox} = require("../runtime");
    const boardRoot = document.createElement("div");
    document.body.append(boardRoot);
    const savedBoard = {hcMain: sandbox.hcMain, hcScreen: sandbox.hcScreen, heading: h.run("shell").heading};
    try {
      h.run("shell").heading = () => {};
      sandbox.hcScreen = () => () => true;
      sandbox.hcMain = node => boardRoot.replaceChildren(node);
      h.run("showDispensingBoard")({});
      await settle();
      assert.match(content(boardRoot), /追加指示の確認待ち/);
      boardRoot.querySelector(".dispensing-entry").click();
      await settle();
      assert.match(content(boardRoot), /薬剤師確認が完了するまで/);
      assert.match(content(boardRoot), /麻薬PCA：薬剤師未確認（要確認）/);
    } finally {
      sandbox.hcMain = savedBoard.hcMain;
      sandbox.hcScreen = savedBoard.hcScreen;
      h.run("shell").heading = savedBoard.heading;
      boardRoot.remove();
    }

    h.answers["hc/pharmacy/visit-run"] = {
      supported: true,
      visit: {visit_id: 12, patient_id: 1, patient_version: 7, kind: "pharmacy.visit", version: 1, status: "planned", created_at: 1, staff_id: 1},
      episode: {version: 1, phase: "onsite"}, receipt: {state: "unknown", waiting: 0},
      accompany: {state: "unknown"}, planned_calls: [], missing: [], followup: [],
      instruction_changes: sampleChanges,
    };
    const visitRun = await h.run("pharmacyVisitRun")(
      {visit_id: 12, patient_id: 1, patient_version: 7, kind: "pharmacy.visit", version: 1, staff_id: 1, visit_date: "2026-12-20", start_time: "10:00", created_at: 1},
      () => true, () => {});
    const onsite = visitRun.stage("onsite", () => {});
    assert.match(content(onsite), /持続注射：変更あり（rate）/);

    h.answers["hc/pharmacy/report-status"] = {
      from: "2026-12-01", to: "2026-12-31", missing_visit_count: 0,
      items: [{
        patient_id: 1, patient_name: "合成 花子", visit_id: 12, visit_date: "2026-12-20",
        document_id: 30, confirmed_version: 1, output_version: 0, status: "confirmed",
        recipient: "合成医院", message: "未出力", instruction_changes: sampleChanges,
      }],
    };
    const reportRoot = h.run("pharmacyReportOutputs")("2026-12");
    document.body.append(reportRoot);
    await settle();
    assert.match(content(reportRoot), /過去版の記録は保持されます/);
    assert.match(content(reportRoot), /加工：薬剤師未確認（要確認）/);
    reportRoot.remove();
  } finally {h.restore();}
}

async function checkInstructionFields() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  const record = rxPreviousRecord();
  record.lines.push(sampleInjection("intravenous", 3, "610000001"), sampleInjection("intravenous", 3, "610000002"),
    sampleInjection("continuous_iv", 4, "610000003"), sampleInjection("continuous_sc", 5, "610000004"));
  record.rp_numbers.push(3, 3, 4, 5);
  const {form, grid} = workspace(h, record);
  document.body.append(form);
  try {
    await settle();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const set = (name, value) => {
      const control = field(name);
      assert.ok(control, name);
      if (control.tagName === "select") assert.ok(control.children.some(c => c.value === value), name + " " + value);
      control.value = value;
      control.onchange?.();
    };
    const apply = expected => {
      button(editor, "指示を反映").click();
      if (expected) {
        assert.ok(!editor.hidden);
        assert.match(content(editor), expected);
      } else assert.ok(editor.hidden, content(editor).slice(-150));
    };
    const open = (kind, n) => {
      grid.loadInstructions([]);
      grid.openInstruction(kind, grid.rows()[n - 1]);
      assert.equal(field("status").value, "");
      set("status", "confirmed");
    };
    const collect = () => JSON.parse(JSON.stringify(grid.collectInstructions()));
    const q = (amount, unit = "錠", meaning = "day", basis = "product") => ({amount, unit, meaning, basis});
    const origin = {kind: "dispensing", id: 9, version: 4};
    const instruction = (kind, numbers, value) => ({kind, targets: numbers.map(number => ({scope: "line", number})),
      origin, status: "confirmed", value, timings: ["evening", "morning"]});
    const edit = item => {
      grid.loadInstructions([item], {mode: "edit"});
      grid.openInstruction(item.kind, null, grid.instructions[0]);
    };
    open("injection", 5);
    apply(/投与経路を指定/);
    assert.equal(field("inj_dose_amount").value, "");
    set("inj_route", "intravenous");
    set("inj_technique", "single");
    set("inj_supply_count", "3");
    apply(/交付単位を指定/);
    set("inj_supply_unit", "アンプル");
    set("inj_dose_amount", "0.25");
    set("inj_dose_unit", "mL");
    set("inj_dose_basis", "product");
    set("inj_dose_meaning", "single");
    apply();
    const injection = collect()[0].value;
    assert.deepEqual(injection, {route: "intravenous", technique: "single", dispensed_units: {count: 3, unit: "アンプル"},
      dose: q("0.25", "mL", "single")});

    open("injection_mix", 5);
    set("scope", "rp");
    const rps = editor.querySelectorAll('[name="ix_target"]');
    assert.ok(rps.every(input => !input.checked), "a single drug does not select its entire RP");
    rps[2].checked = true;
    rps[2].dispatchEvent({type: "change", bubbles: true});
    set("imix_prep_mode", "admixture");
    set("imix_bags", "2");
    assert.equal(field("line_5_withdraw_volume_amount").value, "");
    set("line_5_role", "active");
    apply(/採取量か成分量/);
    for (const [number, amount] of [[5, "0.25"], [6, "3.75"]]) {
      set("line_" + number + "_role", number === 5 ? "active" : "additive");
      set("line_" + number + "_withdraw_volume_amount", amount);
      set("line_" + number + "_withdraw_volume_meaning", "preparation");
    }
    apply();
    const admixture = collect()[0].value;
    assert.deepEqual(admixture.components, [
      {line_no: 5, role: "active", withdraw_volume: q("0.25", "mL", "preparation")},
      {line_no: 6, role: "additive", withdraw_volume: q("3.75", "mL", "preparation")},
    ]);
    open("topical_mix", 3);
    assert.equal(field("line_3_ratio").value, "");
    apply(/配合量/);
    set("kind", "powder_liquid_mix");
    assert.equal(field("status").value, "");
    set("status", "confirmed");
    assert.equal(field("line_3_product_quantity_amount").value, "");
    set("pl_dosage_form", "powder");
    apply(/製剤量か原薬量/);
    set("kind", "schedule");
    set("status", "confirmed");
    set("pattern", "specific_dates");
    set("step_1_date", "2026-12-05");
    button(editor, "指定日を追加").click();
    set("step_2_date", "2026-12-05");
    apply(/重複/);
    set("step_2_date", "2026-12-02");
    apply();
    assert.deepEqual(collect()[0].value, {pattern: "specific_dates", dates: ["2026-12-02", "2026-12-05"]});

    const steps = [{quantity: q("1/2"), timings: ["evening", "morning"]}, {quantity: q("2")}];
    const pca = {route: "continuous_sc", narcotic_status: "narcotic", pca_status: "enabled",
      delivery_form: {container: "bag", recipient: "nurse_proxy", patient_request_confirmed: false, prescriber_order_confirmed: true},
      bolus: {amount: "0.2", unit: "mL", basis: "product"}, lockout_minutes: 15,
      hourly_limit: {window_hours: 2, max_boluses: 6}, confirmation: {status: "unconfirmed"}};
    const processing = instruction("processing", [1], {method: "crush", route: "oral", product_digest: "synthetic",
      quantity: q("1/2"), confirmation: {status: "confirmed", confirmed_by: 12, evidence_date: "2026-11-01", evidence_version: "第1版"}});
    const topical = instruction("topical_mix", [3, 4], {components: [{line_no: 3, ratio: "2", ratio_basis: "mass"},
      {line_no: 4, ratio: "5", ratio_basis: "mass"}], site: {location: "合成部位", laterality: "left"}});
    const powder = instruction("powder_liquid_mix", [1, 2], {dosage_form: "dry_syrup",
      components: [{line_no: 1, product_quantity: q("3.2", "g"), reconstitution: "before", separate_pack: true},
        {line_no: 2, ingredient_quantity: q("0.05", "mg", "single", "ingredient")}], packets: {count: 4, uneven: false}});
    for (const item of [
      instruction("schedule", [1], {pattern: "alternating", steps}),
      instruction("schedule", [1], {pattern: "titration", direction: "increase", steps: steps.map(s => ({...s, days: 2}))}),
      instruction("packing", [2], {method: "separate", reason: "timing", note: "合成の補足"}),
      instruction("mixing", [1, 2], {method: "compound", mix_scope: "explicit_split", components: [
        {line_no: 1, ratio: "1", order: 2}, {line_no: 2, ratio: "3", order: 1}]}),
      processing, topical, powder, instruction("injection", [5], injection), instruction("injection_mix", [5, 6], admixture),
      instruction("continuous_infusion", [7], {route: "continuous_iv", applied_at: "2026-12-01T12:00:00+09:00",
        rate: {amount: "0.25", numerator_unit: "mg", time_unit: "minute", per_kg: true, weight_kg: "50"},
        concentration: {numerator_unit: "mg", numerator_amount: "1", denominator_unit: "mL", denominator_amount: "2"}}),
      instruction("narcotic_pca", [8], pca),
    ]) {
      edit(item);
      apply();
      assert.deepEqual(collect(), [item], item.kind + " keeps source, time, quantity and checks");
    }
    const readCurrent = () => {
      const instructions = collect();
      const shown = grid.instructionReviewFields()[0][1];
      const history = h.run("rxReadView")({...record, ...grid.collect(), instructions});
      assert.equal(history.querySelector(".rx-ix-summary-list").children[0].textContent, shown);
      assert.deepEqual(collect(), instructions, "reading the instructions preserves the saved values");
      assert.doesNotMatch(shown, /undefined|true|false|confirmed_by|synthetic/);
      return shown;
    };
    const review = item => {
      grid.loadInstructions([item], {mode: "edit"});
      return readCurrent();
    };
    const pack = {...instruction("packing", [2], {method: "excluded", exclusion_reason: "moisture", exclusion_note: "合成の補足"}),
      starts_on: "2026-12-01", ends_on: "2026-12-07"};
    const excluded = review(pack);
    assert.match(excluded, /2行目 見本錠B 10mg.*包外.*夕・朝\n適用開始 2026-12-01　適用終了 2026-12-07\n包外の理由 吸湿\n包外の補足 合成の補足/);
    assert.doesNotMatch(review({...pack, status: "unknown"}), /吸湿|合成の補足/);
    assert.match(review(instruction("packing", [1], {method: "separate", reason: "crushed_separate"})), /別包の理由 粉砕後に別包/);
    assert.match(review({...pack, targets: [{scope: "group", number: 1}], value: {method: "one_pack", group_label: "包A"}}),
      /調製グループ1・1行目 見本錠A 5mg・2行目 見本錠B 10mg.*一包化　包A/);
    for (const [laterality, side] of [["left", "左"], ["right", "右"], ["bilateral", "両側"], ["unspecified", "左右指定なし"]]) {
      const use = review({...topical, targets: [{scope: "mix", number: 1}], value: {...topical.value,
        site: {location: "前腕", laterality, frequency: "1日2回", condition: "合成条件"},
        base: {name: "合成基剤", mode: "q_s_to_total", quantity: q("30", "g", "preparation")},
        containers: {kind: "jar", count: 2, per_container: q("15", "g", "container"), dispensing_changed: false}}});
      assert.ok(use.includes("部位 前腕（" + side + "）"));
      assert.match(use, /^混合1　外用混合.*\n基剤 合成基剤 指定の全量にする 1調製 製剤量 30g\n回数 1日2回　塗布条件 合成条件/);
      assert.match(use, /容器数 2　軟膏容器　容器ごとの量 1容器 製剤量 15g　調剤時の容器変更なし\n3行目 見本軟膏L 0.1% 比率（質量） 2\n4行目 見本クリームM 比率（質量） 5/);
    }
    const shot = review(instruction("injection", [5], {...injection, administrator: "nurse", site: "合成部位",
      device: "ampoule", concentration: {amount: "0.50", unit: "mg/mL"}, interval: {pattern: "every_n_hours", every: 8, condition: "合成条件"}}));
    assert.match(shot, /交付3アンプル　投与量 製剤量 1回0\.25mL/);
    assert.match(shot, /器具 アンプル　投与者 看護師　注射部位 合成部位　濃度 0\.50mg\/mL　間隔 8時間ごと　投与条件 合成条件/);
    assert.doesNotMatch(shot, /交付総量|1日3回/);
    const applied_at = "2026-12-01T12:00:05+09:00";
    const concentration = {numerator_amount: "1.25", numerator_unit: "mg", denominator_amount: "5", denominator_unit: "mL"};
    const rate = {amount: "0.025", numerator_unit: "mg", time_unit: "minute"};
    const flow = review(instruction("continuous_infusion", [7], {route: "continuous_iv", applied_at, change_kind: "rate_change",
      concentration, rate: {...rate, per_kg: true, weight_kg: "50.5"},
      total_volume: q("20", "mL", "preparation"), total_drug: q("5", "mg", "preparation", "ingredient"), duration: {amount: "30", unit: "minute"}}));
    assert.match(flow, /流量 0\.025mg\/kg\/分.*\n適用日時 2026-12-01 12:00:05\+09:00　流量変更\n体重 50\.5kg　濃度 1\.25mg\/5mL/);
    assert.match(flow, /総液量 1調製 製剤量 20mL　総薬量 1調製 原薬量 5mg　予定時間 30分/);
    assert.doesNotMatch(flow, /比較できません/);
    const noWeight = instruction("continuous_infusion", [7], {route: "continuous_iv", applied_at,
      rate: {...rate, per_kg: true}, duration: {amount: "24", unit: "hour"}});
    edit(noWeight);
    assert.equal(field("rate_weight_kg").value, "");
    apply();
    const missingWeight = readCurrent();
    assert.match(content(grid.rpOf(grid.rows()[6]).head), /持続注射・体重未記載のため流量比較不可/);
    assert.equal(grid.instructionUnconfirmedForRp(grid.rpOf(grid.rows()[6])), 0);
    assert.match(missingWeight, /流量 0\.025mg\/kg\/分.*\n指示に体重の記載がないため、流量を比較できません。/);
    assert.match(missingWeight, /予定時間 24時間\n根拠 調剤記録（第4版）/);
    assert.deepEqual(collect(), [noWeight], "X11 preserves the original rate, time units and source without inferring a weight");
    for (const fixedRate of [rate, {...rate, per_kg: false}]) {
      const fixed = review(instruction("continuous_infusion", [8], {route: "continuous_sc", rate: fixedRate}));
      assert.match(fixed, /流量 0\.025mg\/分/);
      assert.doesNotMatch(fixed, /比較できません|体重の記載/);
    }
    for (const pca_status of ["enabled", "disabled", "unknown"]) {
      for (const basal_rate of [undefined, rate, {...rate, per_kg: false}, {...rate, per_kg: true}, {...rate, per_kg: true, weight_kg: "50.5"}]) {
        const item = instruction("narcotic_pca", [8], {pca_status, basal_rate, confirmation: {status: "unconfirmed"}});
        const before = JSON.stringify(item);
        const shown = review(item);
        const missing = basal_rate?.per_kg && !basal_rate.weight_kg;
        assert.equal(shown.split("指示に体重の記載がないため、流量を比較できません。").length, missing ? 2 : 1);
        assert.equal(h.run("rxInstructionSummary")(item).includes("体重未記載・流量比較不可"), Boolean(missing));
        if (basal_rate?.per_kg) assert.match(shown, /基礎 0\.025mg\/kg\/分/);
        if (basal_rate?.weight_kg) assert.match(shown, /体重 50\.5kg/);
        assert.match(shown, /薬剤師未確認/);
        assert.equal(JSON.stringify(item), before);
      }
    }
    const pump = review(instruction("narcotic_pca", [8], {...pca, applied_at, concentration, device_kind: "合成ポンプ",
      basal_rate: {amount: "0.25", numerator_unit: "mL", time_unit: "hour"},
      hourly_limit: {...pca.hourly_limit, max_amount: q("1.2", "mL", "total")}}));
    assert.match(pump, /基礎 0\.25mL\/時間　麻薬区分 麻薬　PCAあり　薬剤師未確認.*\n適用日時 2026-12-01 12:00:05\+09:00\n機器 合成ポンプ　濃度 1\.25mg\/5mL/);
    assert.match(pump, /追加1回量 製剤量 0\.2mL　ロックアウト時間 15分\n追加投与の上限（2時間）　6回　上限量 全量 製剤量 1\.2mL/);
    assert.match(pump, /交付容器 バッグ　交付先 看護師代理受領\n本人依頼の確認なし　医師指示の確認あり/);
    assert.doesNotMatch(pump, /流量固定|改ざん防止|0\.25mg\/mL/);
    for (const [pca_status, label] of [["unknown", "PCA不明"], ["disabled", "PCAなし"]]) {
      const other = review(instruction("narcotic_pca", [8], {route: pca.route, narcotic_status: "unknown", pca_status,
        delivery_form: {container: "tamper_evident_pump", recipient: "patient_or_family", tamper_evident_checked: true, flow_lock_checked: false}}));
      assert.ok(other.includes("麻薬区分 不明　" + label));
      assert.match(other, /改ざん防止の確認あり　流量固定の確認なし/);
      assert.doesNotMatch(other, /本人依頼|医師指示|ロックアウト|追加投与|適用日時/);
    }
    assert.match(review(processing), /薬剤師確認済み.*\n加工量 1日 製剤量 1\/2錠\n根拠の版 第1版　確認日 2026-11-01\n根拠 調剤記録（第4版）/);
    const volume = review(instruction("injection_mix", [5, 6], {...admixture, total_volume: q("10", "mL", "container"),
      diluent: {name: "合成液", volume: q("6", "mL", "preparation"), mode: "added"}}));
    assert.match(volume, /調製2個.*仕上がり 1容器 製剤量 10mL　夕・朝\n希釈液 合成液 指定量を加える 1調製 製剤量 6mL/);
    assert.match(volume, /5行目 合成注射薬1 主薬 採取量 1調製 製剤量 0\.25mL\n6行目 合成注射薬2 添加剤 採取量 1調製 製剤量 3\.75mL/);
    assert.doesNotMatch(volume, /総量|全量/);
    for (const [part, message, name] of [["diluent", /調製方法と希釈液の加え方/, "extra_mode"],
      ["targets", /対象範囲と、選んだ薬や剤/, "scope"], ["conflict", /同じ薬の指示.*適用期間、服用時点/, "scope"]]) {
      const error = h.run("rxProblems")(form, ["instructions.1." + part]).find(p => p.prefix.startsWith("追加指示1"));
      assert.match(error.text, message);
      error.open();
      assert.equal(document.activeElement, field(name));
      button(editor, "やめる").click();
    }
    const diluted = review({...instruction("injection_mix", [], {prep_mode: "dilute_to_volume", bags: 1,
      components: [{line_no: 5, role: "active", ingredient_amount: q("1/2", "mg", "single", "ingredient"), dispensed_units_used: 2}],
      diluent: {name: "合成液", line_no: 6, volume: q("4", "mL", "single"), mode: "q_s_to_total"}}), targets: [{scope: "rp", number: 3}]});
    assert.match(diluted, /^剤3　混注　指定の全量に希釈.*\n希釈液 合成液 （6行目） 指定の全量にする 1回 製剤量 4mL/);
    assert.match(diluted, /5行目 合成注射薬1 主薬 成分量 1回 原薬量 1\/2mg 使用本数 2本\n6行目 合成注射薬2（希釈液）/);
    assert.match(review(instruction("mixing", [1, 2], {method: "compound", mix_scope: "explicit_split",
      components: [{line_no: 1, order: 2, ratio: "3", ratio_basis: "volume"}, {line_no: 2, order: 1, ratio: "2", ratio_basis: "volume"}],
      finish_quantity: q("20", "mL", "total")})), /仕上がり 全量 製剤量 20mL\n1行目 見本錠A 5mg 配合順 2 比率（体積） 3\n2行目 見本錠B 10mg 配合順 1 比率（体積） 2/);
    assert.match(review(instruction("schedule", [1], {pattern: "titration", steps: [{...steps[0], days: 2, per_day: 2}, steps[1]]})),
      /第1段階 2日間 夕・朝 1日2回 1日 製剤量 1\/2錠/);
    for (const key of ["starts_on", "ends_on"]) {
      const dated = {...topical, starts_on: "2026-12-01", ends_on: "2026-12-28"};
      edit(dated);
      field(key).value = "";
      field(key).validity = {badInput: true};
      apply(/最後まで入力/);
      assert.equal(document.activeElement, field(key));
      assert.deepEqual(collect(), [dated]);
    }
    const reversed = instruction("topical_mix", [4, 3], topical.value);
    edit(reversed);
    apply();
    assert.deepEqual(collect(), [reversed]);
    edit(instruction("narcotic_pca", [8], {...pca, applied_at, device_kind: "合成ポンプ", basal_rate: rate, concentration}));
    set("confirm_status", "confirmed");
    set("evidence_version", "合成版");
    set("evidence_date", "2026-11-19");
    assert.equal(field("confirm_status").value, "unconfirmed");
    assert.equal(field("delivery_prescriber_order_confirmed").value, "");
    apply(/ボーラス量/);
    set("pca_bolus_amount", "0.2");
    set("pca_bolus_unit", "mL");
    set("pca_bolus_basis", "product");
    set("pca_lockout_minutes", "15");
    set("limit_window_hours", "2");
    set("limit_max_boluses", "6");
    set("confirm_status", "confirmed");
    apply(/本人依頼と医師指示/);
    set("delivery_patient_request_confirmed", "true");
    apply(/本人依頼と医師指示/);
    set("delivery_prescriber_order_confirmed", "true");
    apply();
    assert.equal(collect()[0].value.confirmation.confirmed_by, 1);
    grid.loadInstructions(collect(), {mode: "copy", source: {id: 7, version: 3}});
    grid.openInstruction("narcotic_pca", null, grid.instructions[0]);
    assert.equal(field("status").value, "");
    set("status", "confirmed");
    assert.equal(field("confirm_status").value, "unconfirmed");
    assert.equal(field("delivery_patient_request_confirmed").value, "");
    assert.equal(field("delivery_prescriber_order_confirmed").value, "");
    edit(processing);
    set("proc_method", "divide");
    apply(/確認状態を選び直し/);
    set("confirm_status", "unconfirmed");
    apply();
    assert.equal(collect()[0].value.confirmation.confirmed_by, undefined);
    assert.deepEqual(collect()[0].origin, {kind: "corrected"});
    edit(topical);
    set("starts_on", "2026-12-05");
    set("kind", "packing");
    set("status", "unknown");
    apply();
    assert.deepEqual(collect()[0], {kind: "packing", status: "unknown", origin: {kind: "corrected"}, targets: topical.targets});
    edit(instruction("topical_mix", [3, 4], {...topical.value, future_field: "合成"}));
    apply(/元の指示をすべて表示できません/);
    assert.equal(collect()[0].value.future_field, "合成");
    edit(powder);
    apply();
    const first = grid.rows()[0];
    grid.rows()[1].after(first);
    assert.deepEqual(collect()[0].value.components.map(c => c.line_no), [2, 1]);
    assert.match(readCurrent(), /1行目 見本錠B 10mg 1回 原薬量 0\.05mg\n2行目 見本錠A 5mg 1日 製剤量 3\.2g 溶解前 別包あり/);
    first.inputs.amount.value = "9";
    assert.ok(h.run("rxProblems")(form).some(issue => /対象の薬や分量が変わった/.test(issue.text)));
  } finally {form.remove(); h.restore();}
}

async function checkPcaReconfirmation() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  const lines = [1, 2].map(i => sampleInjection("continuous_sc", 1, "61000000" + i));
  const record = rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], mixes: []});
  const {form, grid} = workspace(h, record);
  document.body.append(form);
  try {
    await settle();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const set = (name, value) => {field(name).value = value; field(name).onchange?.();};
    const edit = index => grid.openInstruction(grid.instructions[index].kind, null, grid.instructions[index]);
    const apply = (expected, focus = "confirm_status") => {
      button(editor, "指示を反映").click();
      if (!expected) return assert.ok(editor.hidden, content(editor).slice(-150));
      assert.ok(!editor.hidden);
      assert.match(content(editor), expected);
      assert.equal(document.activeElement, field(focus));
    };
    const collect = () => JSON.parse(JSON.stringify(grid.collectInstructions()));
    const item = (kind, value, number = 1) => ({kind, origin: {kind: "dispensing", id: 9, version: 4}, status: "confirmed",
      targets: [{scope: "line", number}], value});
    const rate = {amount: "0.25", numerator_unit: "mL", time_unit: "hour"};
    const proof = {status: "confirmed", evidence_version: "合成第2版", evidence_date: "2026-12-19", confirmed_by: 1};
    const pca = {...item("narcotic_pca", {route: "continuous_sc", narcotic_status: "narcotic", pca_status: "disabled",
      applied_at: "2026-12-20T09:00", device_kind: "合成ポンプ",
      basal_rate: rate, concentration: {numerator_amount: "1.25", numerator_unit: "mg", denominator_amount: "5", denominator_unit: "mL"},
      delivery_form: {container: "bag", recipient: "pharmacy_to_nurse", prescriber_order_confirmed: true}, confirmation: proof}),
      starts_on: "2026-12-20", ends_on: "2026-12-22", timings: ["morning"]};
    const flow = item("continuous_infusion", {route: "continuous_sc", rate});
    const load = (...items) => grid.loadInstructions(items, {mode: "edit"});
    // A separate infusion cannot fill gaps in the original pharmacist's PCA record.
    const settings = {applied_at: "適用日時", device_kind: "器具の種類", basal_rate: "基礎流量", concentration: "濃度"};
    const infusion = item("continuous_infusion", {...flow.value, applied_at: pca.value.applied_at, concentration: pca.value.concentration});
    const checkReconfirmation = (old, ...reasons) => {
      load(old, infusion);
      const rp = grid.rps()[0];
      const chip = grid.instructionPanel.querySelector(".rx-ix-chip");
      const review = grid.instructionReviewFields()[0][1];
      const history = content(h.run("rxSummary")({...record, instructions: [old, infusion]}));
      for (const text of [content(chip), review, history]) {
        assert.match(text, /調剤には薬剤師の再確認が必要/);
        assert.doesNotMatch(text, /薬剤師確認済み/);
      }
      assert.ok(chip.className.split(" ").includes("chip-warn"));
      assert.equal(grid.instructionUnconfirmedForRp(rp), 1);
      assert.equal(grid.instructionSummaryForRp(rp)[0].label, "麻薬PCA要確認");
      assert.equal(grid.instructionSummaryForRp(rp)[0].needs, true);
      for (const text of [review, history]) {
        for (const reason of reasons) assert.ok(text.includes(reason), reason);
        assert.match(text, /根拠の版 合成第2版　確認日 2026-12-19/);
      }
      assert.deepEqual(collect(), [old, infusion]);
      return content(chip);
    };
    for (const extra of [{}, {pca_status: "enabled", bolus: {amount: "0.2", unit: "mL", basis: "product"}, lockout_minutes: 15}]) {
      const complete = {...pca, value: {...pca.value, ...extra}};
      load(complete);
      const rp = grid.rps()[0];
      assert.equal(grid.instructionUnconfirmedForRp(rp), 0);
      assert.match(content(grid.instructionPanel.querySelector(".rx-ix-chip")), /薬剤師確認済み/);
      for (const [key, label] of Object.entries(settings)) {
        const old = {...complete, value: {...complete.value}};
        delete old.value[key];
        checkReconfirmation(old, label + "の記載がありません。");
      }
    }
    const perKg = {...rate, per_kg: true};
    const weightReason = "指示に体重の記載がないため、流量を比較できません。";
    const limitReason = "追加1回量が上限量を超えています。";
    const withLimit = amount => ({pca_status: "enabled", bolus: {amount: "0.5", unit: "mL", basis: "product"},
      lockout_minutes: 15, hourly_limit: {window_hours: 1, max_amount: {amount, unit: "mL", basis: "product", meaning: "total"}}});
    const saved = fields => ({...pca, value: {...pca.value, ...fields}});
    assert.match(checkReconfirmation(saved({basal_rate: perKg}), weightReason), /体重未記載・流量比較不可/);
    for (const limit of ["0.25", "1/3"]) {
      assert.match(checkReconfirmation(saved(withLimit(limit)), limitReason), /追加1回量が上限量を超えています/);
    }
    const combined = saved({...withLimit("0.25"), basal_rate: perKg});
    delete combined.value.device_kind;
    checkReconfirmation(combined, "器具の種類の記載がありません。", weightReason, limitReason);
    for (const limit of ["0.5", "1/2", "2/3"]) {
      const valid = saved({...withLimit(limit), basal_rate: {...perKg, weight_kg: "50.5"}});
      load(valid);
      assert.equal(grid.instructionUnconfirmedForRp(grid.rps()[0]), 0);
      assert.match(content(grid.instructionPanel.querySelector(".rx-ix-chip")), /薬剤師確認済み/);
      assert.match(grid.instructionReviewFields()[0][1], /薬剤師確認済み/);
      assert.deepEqual(collect(), [valid]);
    }
    const stale = expected => {
      const label = content(grid.instructionPanel.querySelector(".rx-ix-chip"));
      const review = grid.instructionReviewFields()[0][1];
      const problems = h.run("rxProblems")(form).filter(issue => issue.prefix.startsWith("追加指示1"));
      assert.equal(problems.length, expected ? 1 : 0);
      if (expected) {
        assert.match(label, /関連する注射指示を再確認/);
        assert.match(problems[0].text, /「未確認」で一度保存/);
        assert.doesNotMatch(label + review, /薬剤師確認済み/);
        assert.deepEqual(collect()[0].value.confirmation, {status: "unconfirmed"});
      } else {
        assert.match(review, /薬剤師確認済み/);
        assert.deepEqual(collect()[0].value.confirmation, proof);
      }
    };
    for (const [name, amount] of [["conc_numerator_amount", "1.5"], ["basal_amount", "0.35"]]) {
      load(pca);
      edit(0);
      set(name, amount);
      apply(/確認状態を選び直し/);
      set("confirm_status", "confirmed");
      if (name === "conc_numerator_amount") {
        apply(/医師指示/, "delivery_prescriber_order_confirmed");
        set("delivery_prescriber_order_confirmed", "true");
      }
      apply(/「未確認」で一度保存/);
      assert.deepEqual(collect(), [pca]);
      set("confirm_status", "unconfirmed");
      apply();
      assert.equal(collect()[0].value.confirmation.confirmed_by, undefined);
      edit(0);
      set("confirm_status", "confirmed");
      apply(/「未確認」で一度保存/);
      button(editor, "やめる").click();
      const unconfirmed = collect(), updates = h.updated().length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.updated().length, updates + 1);
      assert.deepEqual(h.updated().at(-1)[1].values.instructions, unconfirmed);
      edit(0); // A saved unconfirmed edition can now use the same evidence.
      set("confirm_status", "confirmed");
      apply();
      stale(false);
    }
    const reenterPca = () => {
      for (const key of ["pca_applied_at", "pca_device_kind", "basal_amount", "conc_numerator_amount", "pca_pca_status",
        "delivery_recipient", "delivery_prescriber_order_confirmed", "evidence_version", "evidence_date"]) {
        assert.equal(field(key).value, "", key);
      }
      for (const [key, input] of Object.entries({
        pca_applied_at: "2026-12-20T18:00", pca_device_kind: "合成交換ポンプ", pca_pca_status: "disabled",
        basal_amount: "0.35", basal_numerator_unit: "mL", basal_time_unit: "hour",
        conc_numerator_amount: "1.25", conc_numerator_unit: "mg", conc_denominator_amount: "5",
        delivery_recipient: "pharmacy_to_nurse", delivery_container: "bag", delivery_prescriber_order_confirmed: "true",
        evidence_date: proof.evidence_date,
      })) set(key, input);
    };
    load(pca, flow);
    edit(1);
    set("rate_amount", "0.35");
    apply();
    stale(true);
    const updates = h.updated().length;
    await form.onsubmit({preventDefault() {}});
    const problem = form.querySelector(".form-problems").querySelector("button");
    assert.match(problem.textContent, /追加指示1.*PCA/);
    problem.click();
    assert.ok(!editor.hidden);
    assert.equal(document.activeElement, field("confirm_status"));
    assert.equal(field("confirm_status").value, "");
    assert.match(content(editor), /「未確認」で一度保存/);
    assert.equal(collect()[1].value.rate.amount, "0.35");
    assert.equal(h.updated().length, updates);
    reenterPca();
    set("evidence_version", proof.evidence_version);
    set("confirm_status", "confirmed");
    apply(/「未確認」で一度保存/);
    button(editor, "やめる").click();
    edit(1);
    set("rate_amount", "0.25");
    apply();
    assert.equal(collect()[1].origin.kind, "corrected");
    stale(false); // Restoring the instruction leaves only the origin changed.
    edit(1);
    set("cont_note", "合成の補足");
    apply();
    stale(true);
    edit(0);
    assert.equal(document.activeElement, field("confirm_status"));
    reenterPca();
    set("confirm_status", "confirmed");
    set("evidence_version", "合成第3版");
    apply();
    assert.equal(collect()[0].value.device_kind, "合成交換ポンプ");
    assert.equal(collect()[0].value.basal_rate.amount, "0.35");
    assert.equal(collect()[0].value.confirmation.evidence_version, "合成第3版");
    assert.match(grid.instructionReviewFields()[0][1], /薬剤師確認済み/);

    const mixture = item("injection_mix", {prep_mode: "single_fill", bags: 1,
      components: [{line_no: 1, role: "active", withdraw_volume: {amount: "1", unit: "mL", basis: "product", meaning: "preparation"}}]});
    for (const [other, overlap] of [
      [mixture, true], [item("injection", {route: "continuous_sc", technique: "continuous"}), true],
      [{...flow, starts_on: "2026-12-22"}, true], [{...flow, ends_on: "2026-12-19"}, false],
      [{...flow, starts_on: "2026-12-23"}, false], [{...flow, timings: ["evening"]}, false],
      [item("continuous_infusion", flow.value, 2), false],
    ]) {
      load(pca, other);
      edit(1);
      button(editor, "この指示を外す").click();
      stale(overlap);
    }
    load(pca);
    grid.openInstruction("injection", grid.rows()[0]);
    set("status", "unknown");
    apply();
    stale(true);
    load(pca, collect()[1]);
    edit(1);
    set("status", "omitted");
    apply();
    stale(true);
    load(pca, mixture);
    const [first, second] = grid.rows();
    second.after(first);
    assert.equal(collect()[1].value.components[0].line_no, 2);
    edit(1);
    apply();
    stale(false);
  } finally {form.remove(); h.restore();}
}

async function checkPreparationTargetChanges() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness({pharmacist: true});
  const item = {kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "group", number: 1}],
    value: {method: "crush", confirmation: {status: "confirmed", confirmed_by: 12, evidence_date: "2026-12-01", evidence_version: "合成版"}}};
  const {form, grid, edit, members, apply} = workspace(h, rxPreviousRecord({
    lines: [rxElectronicLine("合成錠A"), rxElectronicLine("合成錠B", {drug_code: "690000002"})], rp_numbers: [1, 1],
    prep_groups: [{group_no: 1, kind: "crush", label: "合成加工", timings: ["morning"], positions: [1], note: ""}],
    mixes: [], instructions: [item],
  }));
  document.body.append(form);
  try {
    await settle();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const problem = () => h.run("rxProblems")(form).some(issue => /対象の薬や分量が変わった/.test(issue.text));
    assert.equal(problem(), false);
    for (const field of ["kind", "status"]) {
      const saved = grid.instructions[0];
      const original = saved[field];
      saved[field] = "future";
      const warning = /指示の種類か状態を確認できません。元の指示を残したまま/;
      assert.ok(h.run("rxProblems")(form).some(issue => warning.test(issue.text)));
      grid.openInstruction(saved.kind, null, saved);
      assert.match(content(editor), warning);
      button(editor, "指示を反映").click();
      assert.equal(editor.hidden, false);
      assert.match(content(editor), warning);
      button(editor, "やめる").click();
      assert.equal(grid.instructions[0], saved);
      assert.equal(saved[field], "future");
      saved[field] = original;
    }
    grid.openInstruction(item.kind, null, grid.instructions[0]);
    edit("合成加工");
    members()[0].checked = false;
    members()[1].checked = true;
    apply();
    button(editor, "指示を反映").click();
    assert.equal(editor.hidden, false);
    assert.match(content(editor), /対象の薬・分量・服用時点/);
    button(editor, "やめる").click();
    assert.ok(problem());
    assert.equal(grid.collectInstructions()[0].value.confirmation.confirmed_by, undefined);
    assert.doesNotMatch(grid.instructionReviewFields()[0][1], /確認済み/);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 0);
    grid.loadInstructions([item], {mode: "edit"});
    grid.openInstruction(item.kind, null, grid.instructions[0]);
    button(editor, "指示を反映").click();
    assert.ok(editor.hidden);
    grid.prep.groups[0].timings = ["evening"];
    assert.ok(problem(), "a change in group timing after applying also prevents submission");
    grid.loadInstructions([item], {mode: "edit"});
    grid.rps()[0].querySelector('[name="timing-evening"]').checked = true;
    assert.ok(problem(), "a change in the prescribed timing invalidates the same approval");
  } finally {form.remove(); h.restore();}
}

async function checkCalculatedEndDuringPrep() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const lines = [1, 2, 3].map(i => rxElectronicLine("合成薬" + i, {
      rp_no: i === 3 ? 2 : 1, drug_code: String(690000000 + i)}));
    const source = rxPreviousRecord({lines, rp_numbers: [1, 1, 2], mixes: [], prep_groups: [], instructions: []});
    const open = async (key, duringMenu, kind = "") => {
      const extra = rxElectronicLine("合成薬4", {rp_no: 2, drug_code: "690000004"});
      const controls = workspace(h, kind ? {...source, lines: [...lines, extra], rp_numbers: [1, 1, 2, 2]} : source);
      const {form, grid} = controls;
      await settle();
      const [row, peer] = grid.rows(), second = grid.rps()[1];
      const recalculate = kind && await rxBindSecondPeriod(h, form, kind);
      if (key === "c") grid.toggleSelection(peer);
      if (kind) recalculate();
      else h.type(form, "2026-12-23", second.inputs.started_on);
      row.inputs.drug_name.focus();
      h.press(form, "ContextMenu");
      assert.equal(second.inputs.ended_on.value, "");
      if (duringMenu) await second.periodRead;
      h.press(form, key);
      if (key === "g") controls.field("label").value = "合成の組";
      if (key === "x") controls.field("reason").value = "moisture";
      if (key === "i") {
        const status = grid.instructionPanel.querySelector('[name="ix_status"]');
        status.value = "unknown"; status.onchange();
      }
      if (!duringMenu) await second.periodRead;
      assert.equal(second.inputs.ended_on.value, "2026-12-29");
      return controls;
    };
    const {grid: selected} = await open(" ", true);
    assert.equal(selected.rows()[0].getAttribute("aria-selected"), "true");
    const [origin, , other] = selected.rows();
    selected.toggleSelection(other);
    h.type(selected.table.closest("form"), "2026-12-24", selected.rps()[1].inputs.started_on);
    const group = selected.prepOperation("group", origin), exclude = selected.prepOperation("exclude", origin);
    await selected.rps()[1].periodRead;
    assert.ok(!group.current() && exclude.current(), "the selected second Rp belongs to G but not X");
    for (const kind of ["", "mix", "instruction"]) {
      if (kind) assert.equal((await open(" ", true, kind)).grid.rows()[0].getAttribute("aria-selected"), "true", kind);
      for (const key of ["g", "c", "i", "x"]) for (const duringMenu of [true, false]) {
        const {grid, apply} = await open(key, duringMenu, kind);
        const [row, peer] = grid.rows();
        if (key === "i") button(grid.instructionPanel, "指示を反映").click();
        else apply();
        assert.ok(!grid.prepInput && !grid.instructionInput, kind + key);
        assert.equal(grid.prep.mixes.length, Number(kind === "mix") + Number(key === "c"));
        assert.equal(grid.instructions.length, Number(kind === "instruction") + Number(key === "i"));
        if (key === "g") assert.deepEqual([...grid.prep.groups[0].keys], [row.dataset.key]);
        if (key === "c") assert.deepEqual(Array.from(grid.prep.mixes.at(-1).members, m => m.key), [row.dataset.key, peer.dataset.key]);
        if (key === "i") assert.deepEqual([...grid.instructions.at(-1)._keys], [row.dataset.key]);
        if (key === "x") assert.equal(row.line.pack_exclusion, "moisture");
        assert.equal(grid.rps()[1].inputs.ended_on.value, "2026-12-29");
        if (kind === "mix") assert.equal(grid.collect().mixes[0].ratio_text, "1:2");
        if (kind === "instruction") assert.equal(grid.displayRx().instructions[0].value.weekdays[0], "mon");
      }
    }
    for (const change of ["include", "manual", "without-event", "permission"]) {
      const {grid, form, members, apply, panel} = await open("g", false);
      if (change === "include") members()[2].checked = true;
      if (change === "manual") h.type(form, "2026-12-29", grid.rps()[1].inputs.ended_on);
      if (change === "without-event") grid.rps()[1].inputs.ended_on.value = "2026-12-28";
      if (change === "permission") h.model.meta.write_level = "read_only";
      apply();
      assert.equal(grid.prep.groups.length, 0, change);
      assert.match(panel.querySelector(".hc-caution").textContent, /変わりました/);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkOperationTargets() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const lines = Array.from({length: 5}, (_, i) => rxElectronicLine("合成薬" + (i + 1), {
      rp_no: i < 3 ? 1 : 2, timings: ["morning"], drug_code: String(690000001 + i)}));
    const {form, grid, menu, members, panel, click, apply} = workspace(h, rxPreviousRecord({
      lines, rp_numbers: [1, 1, 1, 2, 2], mixes: [], prep_groups: [], instructions: []}));
    await settle();
    const [a, b, origin, d, e] = grid.rows();
    const numbers = rows => Array.from(rows, row => grid.rows().indexOf(row) + 1);
    for (const row of [a, b, d]) grid.toggleSelection(row);
    d.dataset.pageAway = "1";
    e.inputs.amount.focus();
    const selection = grid.readSelection();
    assert.deepEqual(numbers(selection.page), [1, 2]);
    assert.deepEqual(numbers(selection.selected), [1, 2, 4]);
    assert.deepEqual(numbers(selection.hidden), [4]);
    for (const [key, type, expected] of [["G", "group", [1, 2, 3, 4]], ["C", "mix", [1, 2, 3, 4]],
      ["I", "instruction", [3]], ["X", "exclude", [3]]]) {
      const action = grid.prepOperation(type, origin);
      assert.ok(action.origin === origin && action.canOpen);
      assert.deepEqual(numbers(action.candidates), expected);
      if (type === "mix") {
        assert.ok(!action.allowed && action.requiresReview);
        assert.match(action.reason, /同じ剤/);
      }
      menu(2, key);
      const field = grid.instructionInput || grid.prepInput;
      assert.deepEqual(numbers(field.rxTargets()), expected);
      if (type === "instruction") {
        for (const kind of ["group", "mix", "instruction", "exclude"]) {
          const pending = grid.prepOperation(kind, a);
          assert.ok(!pending.canOpen && !pending.allowed);
          assert.match(pending.reason, /未反映の追加指示/);
        }
        a.op.click();
        const disabled = form.querySelectorAll(".rx-menu-item").filter(node => ["G", "C", "I", "X"].includes(node.querySelector("kbd")?.textContent));
        assert.equal(disabled.length, 4);
        for (const button of disabled) {assert.ok(button.disabled); button.click();}
        h.press(form, "Escape");
        button(grid.instructionPanel, "やめる").click();
        continue;
      }
      if (type === "mix") {
        apply();
        assert.match(panel.querySelector(".hc-caution").textContent, /同じ剤/);
        assert.equal(grid.prep.mixes.length, 0);
      }
      click("やめる");
    }
    const intent = {type: "group", method: "separate", timings: ["morning"]};
    const assess = (previous, scope = "page", range = grid.readSelection()) => grid.packagingOperation(range, scope, intent, previous);
    const initial = assess();
    assert.ok(initial.allowed);
    assert.deepEqual(Array.from(initial.targets), [a.dataset.key, b.dataset.key]);
    assert.ok(assess(initial).allowed);
    const single = grid.packagingOperation(grid.readSelection(), "origin", intent, null, origin);
    assert.deepEqual(Array.from(single.targets), [origin.dataset.key]);
    const wrongTime = grid.packagingOperation(grid.readSelection(), "page", {...intent, timings: ["evening"]});
    assert.ok(!wrongTime.allowed && !wrongTime.targets.length && wrongTime.plan.excluded.every(row => row.code === "timing"));
    const all = assess(null, "selected");
    assert.ok(!all.allowed && all.requiresReview && all.plan.counts.hidden === 1);
    assert.deepEqual(numbers(all.candidates), [1, 2, 4]);
    const rejected = old => {
      const next = assess(old);
      assert.ok(!next.allowed && !next.targets.length && next.requiresReview);
    };
    delete d.dataset.pageAway; b.dataset.pageAway = "";
    assert.deepEqual(numbers(grid.readSelection().page), [1, 4]);
    rejected(initial);
    delete b.dataset.pageAway; d.dataset.pageAway = "1";
    const sameCount = assess();
    grid.toggleSelection(b); grid.toggleSelection(origin);
    rejected(sameCount);
    grid.toggleSelection(origin); grid.toggleSelection(b);
    rejected(sameCount);
    const access = assess();
    h.model.meta.write_level = "read_only";
    rejected(access);
    assert.ok(!grid.prepOperation("group", origin).canOpen);
    h.model.meta.write_level = "clinical_confirm";
    const source = grid.viewSource(), edition = assess();
    source.version++;
    rejected(edition);
    source.version--;
    const before = assess();
    grid.split(b);
    rejected(before);
    button(form, "行の操作を戻す").click();
    rejected(before);
    const replace = assess();
    grid.removeRow(a);
    const replacement = grid.insertRow(grid.rps()[0], null, b, lines[0]);
    grid.toggleSelection(replacement);
    assert.equal(grid.readSelection().page.length, 2);
    rejected(replace);
    const old = grid.readSelection();
    origin.op.click();
    const prior = form.querySelectorAll(".rx-menu-item").find(node => node.querySelector("kbd")?.textContent === "G");
    grid.toggleSelection(b); grid.toggleSelection(origin);
    prior.click();
    assert.ok(panel.hidden && !old.current());
    menu(2, "g");
    assert.ok(members().some(input => input.checked));
    grid.toggleSelection(origin); grid.toggleSelection(b);
    apply();
    assert.equal(grid.prep.groups.length, 0);
    click("やめる");
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkFirstDoseScope1719() {
  const h = rxWorkspaceHarness();
  const lines = [1, 2, 3].map(n => rxElectronicLine("合成錠" + n, {rp_no: n, drug_code: "69000000" + n,
    usage: "朝夕食後", per_day: 2, timings: ["morning", "evening"]}));
  const {form, grid} = workspace(h, rxPreviousRecord({lines: lines.slice(0, 2), rp_numbers: [1, 2], prep_groups: [], mixes: []}));
  const first = (targets, time = "evening") => ({kind: "schedule", status: "confirmed", origin: {kind: "manual"},
    targets, timings: [time], value: {pattern: "daily", start_basis: "first_dose"}});
  const show = (changed, items = [], fields = [{key: "dose"}]) => {
    grid.setComparison({previous: {prescription_id: 300, version: 1}, comparison_state: "ok",
      line_pairs: grid.rows().map((row, i) => [i + 1, i + 1]),
      marks: {lines: changed.map(position => ({position, state: "changed", fields}))},
      instruction_comparison: {items}});
    return Array.from(grid.rps(), rp => rp.head.querySelector(".rx-rp-head-methods")?.textContent || "");
  };
  try {
    await settle();
    grid.loadInstructions([first([{scope: "prescription"}])]);
    assert.deepEqual(show([1]), ["処方全体・初回は夕", "処方全体・初回は夕"]);
    assert.deepEqual(show([1, 2]), ["処方全体・夕から変更", "処方全体・夕から変更"]);
    const unknown = {kind: "schedule", status: "uncomparable", current_positions: [2], uncomparable_axes: ["timings"]};
    assert.deepEqual(show([1, 2], [unknown]), ["処方全体・初回は夕", "処方全体・初回は夕"]);

    // The third drug is outside these instructions. Its changes cannot help or veto either target.
    grid.load(lines, [{group_no: 1, kind: "one_pack", timings: ["evening"], positions: [1, 2]}], [], [1, 2, 3]);
    for (const scope of ["line", "rp", "group"]) {
      const targets = (scope === "group" ? [1] : [1, 2]).map(number => ({scope, number}));
      grid.loadInstructions([first(targets)]);
      const partial = show([1, 3]), complete = show([1, 2]);
      for (const i of [0, 1]) {
        assert.match(partial[i], /初回は夕/);
        assert.doesNotMatch(partial[i], /夕から変更/);
        assert.match(complete[i], /夕から変更/);
      }
      assert.doesNotMatch(partial[2] + complete[2], /初回は夕|夕から変更/);
    }
    const row = number => [{scope: "line", number}];
    grid.loadInstructions([first(row(1), "morning"), first(row(2))]);
    const separate = show([1]);
    assert.match(separate[0], /朝から変更/);
    assert.match(separate[1], /初回は夕/);
    grid.loadInstructions([first(row(1), "morning"), first([...row(1), ...row(2)])]);
    const quantity = positions => ({kind: "schedule", status: "different", current_positions: positions,
      previous_positions: positions, changed_axes: ["quantity"]});
    const portions = [{key: "daily", before: "3錠", after: "4錠"}, {key: "portions", before: "1錠・2錠", after: "1錠・3錠"}];
    for (const changed of [[], [1]]) {
      const overlap = show(changed, [quantity([1, 2])], portions);
      assert.match(overlap[0], /初回は朝.*夕から変更/);
      assert.match(overlap[1], /夕から変更/);
      assert.doesNotMatch(overlap[2], /初回は|から変更/);
    }
    // The comparison exposes positions, not which of two timings on the same drug changed.
    grid.loadInstructions([first(row(1), "morning"), first(row(1))]);
    const items = [quantity([1]), {kind: "schedule", status: "same", current_positions: [1], previous_positions: [1]}];
    for (const methods of [show([], items), show([1], items, portions), show([1], [...items].reverse()), show([1])]) {
      assert.match(methods[0], /初回は朝.*初回は夕/);
      assert.doesNotMatch(methods[0], /から変更/);
    }
    // A refreshed heading must not reinterpret the last comparison against replacement instructions.
    grid.loadInstructions([first(row(1))]);
    grid.refreshHeads([]);
    assert.match(grid.rps()[0].head.querySelector(".rx-rp-head-methods").textContent, /初回は夕/);
    assert.match(show([1], [], portions)[0], /夕から変更/);
  } finally {form.remove(); h.restore();}
}

async function checkPartialSchedules1719() {
  const {content, StubEvent} = require("../runtime");
  const h = rxWorkspaceHarness();
  const entry = {name: "１日１回夕食後　服用", code: "1011040000000000", per_day: 1};
  const lines = [2, 5, 8].map(position => rxElectronicLine("同名合成錠", {
    position, entry, timings: ["evening"], started_on: "2027-01-04", ended_on: "2027-01-10",
  }));
  const schedule = (numbers, basis = "first_dose", extra = {}) => ({
    kind: "schedule", status: "confirmed", origin: {kind: "manual"}, timings: ["evening"],
    targets: numbers.map(number => ({scope: "line", number})), value: {pattern: "daily", start_basis: basis}, ...extra,
  });
  const perDrug = first => [1, 2, 3].map(n => schedule([n], n === first ? "first_dose" : "after_current_finish"));
  const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], prep_groups: [], mixes: [], instructions: perDrug(2)});
  const {form, grid} = workspace(h, record);
  document.body.append(form);
  const head = () => content(grid.rps()[0].head);
  const rows = () => Array.from(grid.rows(), row => content(row.parts.prep).trim());
  const label = n => content(grid.instructionTarget(n));
  const pairs = [[7, 1], [11, 2], [19, 3]];
  const compare = (changed, items = [], extra = {}) => grid.setComparison({
    previous: {prescription_id: 300, version: 1}, comparison_state: "ok", line_pairs: pairs,
    marks: {lines: changed.map(position => ({position, state: "changed", fields: [{key: "dose"}]}))},
    instruction_comparison: {items}, ...extra,
  });
  const after = "手元の薬が終了後　夕", first = "初回は夕", change = "夕から変更";
  try {
    await settle();
    // All three instructions have the same timing and order. Only the start basis moves.
    for (const target of [2, 3, 1]) {
      const instructions = perDrug(target);
      if (target !== 2) grid.loadInstructions(instructions);
      const expected = text => [1, 2, 3].map(n => n === target ? text : after);
      assert.deepEqual(rows(), expected(first));
      assert.match(head(), /1\/4〜1\/10.*要入力0件.*服用スケジュール（薬品行に表示）/s);
      assert.doesNotMatch(head(), /初回は|から変更|手元の薬/);
      for (const n of [1, 2, 3]) {
        assert.ok(label(n).includes(n === target ? "初回服用" : "手元の薬が終了後"));
        assert.ok(label(n).endsWith(n + "行目"));
      }
      compare([2, 3]);
      assert.match(head(), /前回差2薬/);
      assert.doesNotMatch(head(), /初回は|から変更/);
      assert.deepEqual(rows(), expected(target === 1 ? first : change));
      grid.drawInstructions();
      assert.deepEqual(rows(), expected(target === 1 ? first : change));
      assert.deepEqual(JSON.parse(JSON.stringify(grid.collectInstructions())), instructions);
    }

    // Replacing instructions cannot reinterpret the old comparison, even with the same heading text.
    grid.loadInstructions(perDrug(2));
    grid.refreshHeads([]);
    assert.deepEqual(rows(), [after, first, after]);
    const diff = {kind: "schedule", status: "different", current_positions: [2], previous_positions: [11]};
    for (const [axis, expected] of [["period", first], ["start_basis", change], ["timings", change]]) {
      compare([], [{...diff, changed_axes: [axis]}]);
      assert.match(head(), /指示差1件/);
      assert.deepEqual(rows(), [after, expected, after]);
    }
    compare([2, 3], [{...diff, status: "uncomparable", uncomparable_axes: ["timings"]}]);
    assert.deepEqual(rows(), [after, first, after]);
    compare([2], [], {line_pairs: [...pairs, [19, 2]]});
    assert.deepEqual(rows(), [after, first, after]);
    compare([2], [], {three_layer: dispensingDays(lines, [7, 5, 7], [2, 5, 8])});
    assert.match(rows()[1], /夕から変更.*今回交付5日分/s);
    assert.deepEqual([rows()[0], rows()[2]], [after, after]);
    grid.setComparison(null);
    assert.deepEqual(rows(), [after, first, after]);

    const limited = schedule([2], "first_dose", {starts_on: "2027-01-06", ends_on: "2027-01-07"});
    // Two different periods on one row cannot be identified by the drug's position alone.
    grid.loadInstructions([limited, {...limited, starts_on: "2027-01-08", ends_on: "2027-01-09"}]);
    compare([2], [{...diff, changed_axes: ["quantity"]}]);
    assert.match(rows()[1], /初回は夕.*01-06.*01-07.*初回は夕.*01-08.*01-09/s);
    assert.doesNotMatch(rows()[1], /から変更/);
    grid.loadInstructions([schedule([1], "specified_date", {starts_on: "2027-01-05"}), limited, schedule([3], "unknown")]);
    for (const text of [rows()[0], label(1)]) assert.match(text, /指定日.*適用開始 2027-01-05/);
    for (const text of [rows()[1], label(2)]) assert.match(text, /適用開始 2027-01-06.*適用終了 2027-01-07/);
    assert.match(rows()[2], /開始の根拠 不明/);
    assert.doesNotMatch(head(), /適用開始|適用終了|初回は/);
    compare([2]);
    const [rp] = grid.rps();
    const start = rp.inputs.started_on;
    start.value = "2027-01-05";
    start.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.match(head(), /用法・期間を再確認/);
    assert.deepEqual(rows(), ["", "", ""]);
    assert.doesNotMatch(label(2), /初回服用|適用開始/);
    grid.loadInstructions([limited], {mode: "copy"});
    assert.match(head(), /再確認/);
    assert.deepEqual(rows(), ["", "", ""]);

    // One group spans two RPs, with only one of the two drugs selected in the first RP.
    grid.load(lines, [{group_no: 1, kind: "one_pack", positions: [2, 3], timings: ["evening"]}], [], [1, 1, 2]);
    grid.loadInstructions([schedule([], "first_dose", {targets: [{scope: "group", number: 1}]})]);
    for (const [changed, expected] of [[[1, 2], first], [[2, 3], change]]) {
      compare(changed);
      assert.doesNotMatch(head() + rows()[0] + rows()[2], /初回は|から変更/);
      assert.ok(rows()[1].includes(expected));
      assert.ok(content(grid.rps()[1].head).includes(expected));
    }
    grid.load(lines, [], [], [1, 1, 1]);
    grid.loadInstructions([schedule([1, 2, 3])]);
    compare([2, 3]);
    assert.match(head(), /初回は夕/);
    compare([1, 2, 3]);
    assert.match(head(), /夕から変更/);
    assert.deepEqual(rows(), ["", "", ""]);
    // Adding an identical sibling makes the all-line instruction partial. Removing it restores the heading.
    const current = grid.rps()[0], target = grid.rows()[1];
    const added = grid.insertRow(current, null, target, lines[1]);
    assert.doesNotMatch(head(), /初回は|から変更/);
    assert.deepEqual(rows(), [first, "", first, first]);
    grid.removeRow(added);
    assert.match(head(), /初回は夕/);
    assert.deepEqual(rows(), ["", "", ""]);
    grid.loadInstructions([schedule([2])]);
    const blank = grid.insertRow(current, null, target);
    assert.deepEqual(rows(), ["", "", first, ""]);
    assert.match(label(1), /3行目/);
    assert.equal(grid.collectInstructions()[0].targets[0].number, 2);
    compare([2]);
    assert.deepEqual(rows(), ["", "", change, ""]);
    grid.removeRow(blank);
    grid.removeRow(target);
    assert.deepEqual(rows(), ["", ""]);
    assert.match(label(1), /対象を再確認/);
    grid.undo();
    assert.deepEqual(rows(), ["", first, ""]);
    compare([2, 3]);
    grid.instructionTarget(1).click();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const checks = editor.querySelectorAll('[name="ix_target"]');
    checks[1].checked = false;
    checks[2].checked = true;
    button(editor, "指示を反映").click();
    assert.ok(editor.hidden);
    assert.deepEqual(rows(), ["", "", first]);
    assert.match(label(1), /初回服用.*3行目/);
    compare([2, 3]);
    assert.deepEqual(rows(), ["", "", change]);
    grid.instructionTarget(1).click();
    editor.querySelector('[name="ix_start_basis"]').value = "after_current_finish";
    button(editor, "指示を反映").click();
    assert.deepEqual(rows(), ["", "", after]);
    assert.match(label(1), /手元の薬が終了後.*3行目/);
    grid.instructionTarget(1).click();
    button(editor, "この指示を外す").click();
    assert.doesNotMatch(head(), /服用スケジュール|初回は|から変更/);
    assert.deepEqual(rows(), ["", "", ""]);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkLegacyPaperPreview1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const am = rxElectronicLine("合成錠 5mg", {days: 21, rp_no: 2, timings: ["morning"]});
  const pm = rxElectronicLine("合成錠 5mg", {days: 14, timings: ["evening"],
    entry: {name: "１日１回夕食後　服用", code: "1011040000000000", per_day: 1}});
  const paper = {lines: [{...am, days: 28, rp_no: 1, origin_position: 1}]};
  const {form, grid} = workspace(h, rxPreviousRecord({lines: [pm, am], rp_numbers: [1, 2],
    prep_groups: [], mixes: [], instructions: [], paper_origin: paper}));
  try {
    await settle();
    // Without trace, the registered layer may infer origin_position from the reused Rp number.
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {paper_origin: sent.values.paper_origin,
      three_layer: {layers: {paper_origin: {present: true, header: {version: 1}, ...paper}, registered: {present: true,
        lines: sent.values.lines.map((line, i) => ({...line, origin_position: i ? null : 1}))}}}});
    const [evening, morning] = grid.rps();
    const check = () => {
      assert.doesNotMatch(content(evening.head), /原処方|原本|28日分/);
      assert.match(content(morning.head), /処方21日分（原本28日分）/);
    };
    check();
    h.type(form, "18", evening.inputs.days);
    check();
    h.flush(); await settle();
    assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.preview")).length, 1);
    assert.match(content(evening.head), /入力中18日分/);
    check();
    const original = grid.rows()[1];
    const duplicate = grid.insertRow(morning, original, null, am);
    const noPaper = () => assert.doesNotMatch(content(morning.head) + content(original.parts.prep) +
      content(duplicate.parts.prep), /原処方|原本|28日分/);
    noPaper();
    h.flush(); await settle();
    assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.preview")).length, 2);
    assert.match(content(form.querySelector(".rx-comparison")), /比べる前回の処方はありません/);
    noPaper();
    h.type(form, "", duplicate.inputs.amount);
    h.flush(); await settle();
    assert.match(content(morning.head), /要入力1件/);
    noPaper();
    grid.removeRow(duplicate);
    check();
    // A replacement row with the same medicine cannot inherit the original morning line.
    grid.insertRow(morning, original, null, am);
    grid.removeRow(original);
    h.flush(); await settle();
    assert.equal(h.posts.filter(([path]) => path.endsWith("prescription.preview")).length, 3);
    assert.doesNotMatch(content(evening.head) + content(morning.head), /原処方|原本|28日分/);
  } finally {form.remove(); h.restore();}
}

// History returns registered lines in display order. Only the reviewed pairs carry the stored keys.
function dispensingDays(lines, days, positions = lines.map((_, i) => i + 1)) {
  return {layers: {
    registered: {present: true, lines: lines.map((line, i) => ({...line, position: i + 1}))},
    dispensed: {present: true, lines: days.map((value, i) => ({...lines[i], position: i + 1, days: value}))},
  }, comparisons: {registered_vs_dispensed: {rows: positions.map((position, i) => i < days.length ?
    {prescription_position: position, source_position: i + 1, status: "different", changed_fields: ["days"]} :
    {prescription_position: position, status: "not_in_dispensed", unmatched_reason: "missing"})}}};
}

async function checkReviewedDays1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const drug = rxElectronicLine("合成錠7", {days: 21});
  const record = rxPreviousRecord({lines: [drug], rp_numbers: [1], prep_groups: [], mixes: []});
  const {form, grid} = workspace(h, record);
  const pair = {prescription_position: 3, source_position: 1};
  const label = () => content(grid.rps()[0].head);
  const show = (path, change = () => {}) => {
    const view = dispensingDays(record.lines, [14], [3]);
    const line = view.layers.dispensed.lines[0], row = view.comparisons.registered_vs_dispensed.rows[0];
    Object.assign(line, {drug_name: "合成錠７", quantity: 14, quantity_unit: "日分", unknown_reasons: []});
    const fields = {brand: {status: "same", prescription: drug.drug_name, source: line.drug_name},
      days: {status: "different", prescription: 21, source: 14}};
    const review = {pairs: [pair], comparisons: [{...pair, fields}]};
    if (path === "history") view.dispensing_sources = [review];
    change({line, row, fields, review, view});
    const data = {three_layer: view, ...(path === "combined" ? {dispensing_link: review} : {})};
    if (path === "combined") grid.setComparison(data);
    else grid.saved({...record, ...data});
    return label();
  };
  const substitute = ({line, row, fields}) => {
    Object.assign(line, {drug_name: "合成別銘柄", drug_code: "690000002"});
    Object.assign(fields.brand, {status: "different", source: line.drug_name});
    row.changed_fields = ["brand", "days"];
  };
  try {
    await settle();
    for (const path of ["history", "combined", "summary"]) {
      assert.match(show(path), /今回交付14日分/);
      assert.match(show(path, substitute), /今回交付14日分/);
      assert.doesNotMatch(show(path, data => {
        substitute(data);
        data.row.changed_fields = ["brand"];
        data.fields.days = {status: "unknown", prescription: 21, source: null};
      }), /今回交付/);
      assert.doesNotMatch(show(path, ({line}) => {line.days = null;}), /今回交付/);
      assert.doesNotMatch(show(path, ({line}) => {line.quantity = 10;}), /今回交付/);
      assert.doesNotMatch(show(path, ({line}) => {delete line.quantity_unit;}), /今回交付/);
      assert.doesNotMatch(show(path, ({line}) => {line.quantity_unit = "回分";}), /今回交付/);
      assert.doesNotMatch(show(path, ({line}) => {line.unknown_reasons = ["quantity"];}), /今回交付/);
      assert.doesNotMatch(show(path, ({line}) => {line.drug_code = "690000002";}), /今回交付/);
      assert.doesNotMatch(show(path, ({view, line}) => view.layers.dispensed.lines.push({...line})), /今回交付/);
      if (path === "summary") {
        assert.doesNotMatch(show(path, ({row}) => {row.changed_fields = ["usage"];}), /今回交付/);
        continue;
      }
      assert.match(show(path, ({fields, line}) => {fields.brand.source = line.drug_name = "合成錠７「見本」";}), /今回交付14日分/);
      // Even a plausible raw count and a summary difference cannot override the field verdict.
      for (const change of [
        ({fields}) => {fields.days.status = "unknown";}, ({fields}) => {fields.days.status = "same";},
        ({fields}) => {delete fields.days;}, ({fields}) => {delete fields.brand;},
        ({fields}) => {fields.days.source = 10;}, ({fields}) => {fields.days.prescription = 28;},
        ({fields}) => {fields.brand.status = "unknown";}, ({fields}) => {fields.strength = {status: "different"};},
        ({review}) => {review.comparisons[0].source_position = 2;}, ({review}) => {review.pairs = [];},
        ({review}) => review.comparisons.push({...pair, prescription_position: 4}),
        ({review}) => review.pairs.push({...pair, source_position: 2}),
      ]) assert.doesNotMatch(show(path, change), /今回交付|交付差/, String(change));
    }
    assert.doesNotMatch(show("history", ({view, review}) => view.dispensing_sources.push(review)), /今回交付/);
    // Without a trace, normalize both sides of the uniqueness check, including a newly entered row.
    const original = {...drug, drug_name: "合成錠７", days: 28};
    grid.saved({...record, paper_origin: {lines: [original]}});
    assert.match(label(), /原本28日分/);
    grid.insertRow(grid.rps()[0], grid.rows()[0], null, original);
    assert.doesNotMatch(label() + content(grid.rows()[0].parts.prep), /原本/);
    grid.saved({...record, paper_origin: {lines: [original, {...drug, days: 7}]}});
    assert.doesNotMatch(label(), /原本/);
  } finally {form.remove(); h.restore();}
}

async function checkHistoryEditSwitch1719() {
  const {content} = require("../runtime");
  for (const loaded of [false, true]) for (const scenario of ["first", "last", "oldFailure", "newFailure", "patient", "retry", "back"]) {
    const h = rxWorkspaceHarness(), pending = [];
    const records = [7, 8].map(id => rxPreviousRecord({prescription_id: id, has_linked_dispensing: true,
      lines: [rxElectronicLine("合成錠" + id, {days: 21})], rp_numbers: [1], prep_groups: [], mixes: []}));
    h.answers["hc/settings"] = {settings: {}};
    h.answers["hc/pharmacy/prescriptions"] = ({id}) => id ?
      new Promise((resolve, reject) => pending.push({id, resolve, reject})) : {items: records, previous: [], more: false};
    const history = h.run("rxHistory")(1, () => true);
    document.body.append(history);
    const answer = async (request, failed = false) => {
      const rx = records.find(r => r.prescription_id === request.id);
      if (failed) request.reject(new Error("synthetic"));
      else request.resolve({items: [{...rx, three_layer: dispensingDays(rx.lines, [rx.prescription_id === 7 ? 14 : 12])}]});
      await settle();
    };
    try {
      await history.registerReady;
      const [a, b] = history.querySelectorAll(".rx-record");
      for (const row of [a, b]) {row.open = true; row.ontoggle();}
      if (loaded) {await answer(pending.shift()); await answer(pending.shift());}
      for (const row of [a, b]) await button(row, "直す").onclick();
      assert.deepEqual(pending.map(p => p.id), [7, 8]);
      const [older, newer] = pending;
      assert.equal(button(a, "直す").getAttribute("aria-pressed"), "false");
      assert.equal(a.querySelector(".read-problem"), null);
      if (scenario === "back") {
        await button(a, "直す").onclick();
        assert.deepEqual(pending.map(p => p.id), [7, 8, 7]);
        await answer(older);
        await answer(newer, true);
        assert.equal(history.querySelector(".rx-workspace"), null);
        assert.equal(history.querySelector(".read-problem"), null);
        await answer(pending[2]);
        assert.match(content(a.querySelector(".rx-person")), /処方ID 7/);
        assert.equal(h.posts.length, 0);
        continue;
      }
      const before = content(a.querySelector(".rx-panel"));
      if (scenario === "patient") h.model.patient++;
      if (scenario === "first") {
        await answer(older);
        assert.equal(history.querySelector(".rx-workspace"), null);
      }
      await answer(newer, scenario === "newFailure" || scenario === "retry");
      if (scenario !== "first") await answer(older, scenario === "oldFailure");
      assert.equal(content(a.querySelector(".rx-panel")), before);
      assert.equal(a.querySelector(".rx-workspace"), null);
      if (scenario === "retry") {
        button(b, "もう一度読み込む").click();
        assert.equal(pending.at(-1).id, 8);
        await answer(pending.at(-1));
      }
      if (scenario === "newFailure" || scenario === "patient") {
        assert.equal(history.querySelector(".rx-workspace"), null);
        if (scenario === "newFailure") assert.match(content(b), /読み込めませんでした/);
      } else {
        assert.equal(history.querySelectorAll(".rx-workspace").length, 1);
        assert.match(content(b.querySelector(".rx-person")), /処方ID 8/);
        assert.match(content(b.querySelector(".rx-rp-head")), /今回交付12日分/);
      }
      assert.equal(h.posts.length, 0);
    } finally {history.remove(); h.restore();}
  }
}

async function checkHistoryDispensingDays1719() {
  const {content} = require("../runtime");
  const path = "hc/pharmacy/prescriptions";
  const opened = ["linked", "paper", "pending", "newer", "recheck", "unlinked", "failed", "late", "retryActor"];
  for (const scenario of [...opened, "left", "folded", "another", "patient", "actor", "scope", "assignment",
    "version", "header", "other", "lines", "voided", "unreadable"]) {
    const h = rxWorkspaceHarness();
    const revision = h.model.assignmentRevision;
    const drug = rxElectronicLine("合成錠Ａ", {days: 21});
    const rx = rxPreviousRecord({lines: [drug], rp_numbers: [1], prep_groups: [], mixes: [], has_linked_dispensing: true});
    if (scenario === "paper") rx.paper_origin = {lines: [{...drug, days: 28}], trace: {row_ids: [1], excluded: []}};
    const detail = (days = 14) => {
      const three_layer = dispensingDays(rx.lines, [days]);
      three_layer.layers.registered.header = {patient_id: 1, prescription_id: 7, version: 3};
      return structuredClone({...rx, three_layer});
    };
    const pending = [];
    h.answers["hc/settings"] = {settings: {}};
    h.answers[path] = params => params.id ? new Promise((resolve, reject) => pending.push({resolve, reject, params})) :
      {items: [rx], previous: [], more: false};
    const history = h.run("rxHistory")(1, () => true);
    document.body.append(history);
    try {
      await history.registerReady;
      const row = history.querySelector(".rx-record");
      row.open = true;
      row.ontoggle();
      const select = label => button(row, label).onclick();
      const respond = async record => {pending.at(-1).resolve({items: [record]}); await settle();};
      if (scenario !== "pending") {
        await respond(detail());
        assert.match(content(row.querySelector('[data-layer="dispensed"]')), /14日分/);
      }
      await select("直す");
      await select("直す");
      assert.equal(pending.length, scenario === "pending" ? 1 : 2, scenario);
      assert.deepEqual({...pending.at(-1).params}, {patient: 1, id: 7, actor: 1});
      const days = ["newer", "late", "retryActor"].includes(scenario) ? 12 : 14;
      const record = detail(days);
      const previous = pending.at(-1);
      if (scenario === "late") {
        await select("内容");
        await select("直す");
        assert.equal(pending.length, 3);
      }
      if (scenario === "left") await select("取り消す");
      if (scenario === "folded") {row.open = false; row.ontoggle(); row.open = true; row.ontoggle();}
      if (scenario === "another") history.rxStart.switchTo("manual");
      if (scenario === "patient") h.model.patient++;
      if (scenario === "actor") {
        for (const actor of [2, 1]) {h.model.actor = actor; row.refreshActorRead();}
      }
      if (scenario === "scope") h.model.scope = "mine";
      if (scenario === "assignment") h.model.assignmentRevision = (revision || 0) + 1;
      if (scenario === "version") record.version++;
      if (scenario === "header") record.three_layer.layers.registered.header.version++;
      if (scenario === "other") record.patient_id++;
      if (scenario === "lines") record.lines[0].days++;
      if (scenario === "voided") record.voided_at = 1234;
      if (scenario === "unreadable") record.unreadable_targets = ["instructions"];
      if (scenario === "recheck") record.three_layer.recheck_dispensing = true;
      if (scenario === "unlinked") {delete record.three_layer; delete record.has_linked_dispensing;}
      if (scenario === "failed" || scenario === "retryActor") {
        if (scenario === "failed") previous.reject(new Error("synthetic"));
        else {h.model.actor = 2; row.refreshActorRead();}
        await settle();
        assert.equal(row.querySelector(".rx-workspace"), null);
        button(row, "もう一度読み込む").click();
        assert.equal(pending.length, 3);
        assert.equal(pending.at(-1).params.actor, h.model.actor);
      }
      await respond(record);
      if (scenario === "late" || scenario === "retryActor") {
        previous.resolve({items: [detail()]});
        await settle();
        assert.equal(row.querySelectorAll(".rx-workspace").length, 1);
      }
      assert.equal(h.posts.length, 0, scenario);
      assert.equal(rx.three_layer, undefined);
      const form = row.querySelector(".rx-workspace");
      if (!opened.includes(scenario)) {
        assert.equal(form, null, scenario);
        assert.doesNotMatch(content(row), /今回交付/, scenario);
        if (scenario === "another") assert.equal(history.querySelectorAll(".rx-workspace").length, 1);
        continue;
      }
      assert.ok(form && history.rxStart.hasEntry(), scenario);
      const [rp] = form.grid.rps();
      if (["recheck", "unlinked"].includes(scenario)) assert.doesNotMatch(content(rp.head), /今回交付/);
      else {
        const paper = scenario === "paper" ? "（原本28日分）" : "";
        assert.ok(content(rp.head).includes(`処方21日分${paper}／今回交付${days}日分`), scenario);
      }
      if (scenario === "linked") {
        h.model.actor = 2;
        form.refreshActorRead();
        assert.doesNotMatch(content(rp.head), /今回交付/);
        assert.equal(rp.inputs.days.value, "21");
      }
      h.type(form, "18", rp.inputs.days);
      h.type(form, "21", rp.inputs.days);
      assert.doesNotMatch(content(rp.head), /今回交付/);
      assert.equal(h.posts.length, 0);
    } finally {h.model.assignmentRevision = revision; history.remove(); h.restore();}
  }
}

async function checkOtherCorrections1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  h.model.resident = false;
  const rx = rxPreviousRecord({lines: [rxElectronicLine("合成錠Ａ", {days: 21})], rp_numbers: [1], prep_groups: [], mixes: []});
  const detail = {...rx, has_linked_dispensing: true, three_layer: dispensingDays(rx.lines, [14])};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    h.answers["hc/pharmacy/prescriptions"] = ({actor}) => ({items: [actor === 1 ? detail : rx], more: false});
    const use = h.run("residualUseEntry")({patient_id: 1, unit: "錠"}, {prescription_id: 7, used_quantity: 1}, () => {});
    host.append(use);
    button(use, "処方と服用期間を確認").click();
    await settle();
    const entry = use.querySelector(".rx-record");
    entry.ontoggle();
    await button(entry, "直す").onclick();
    await settle();
    assert.match(content(entry.querySelector(".rx-rp-head")), /処方21日分／今回交付14日分/);
    assert.equal(h.posts.length, 0);

    // A correction outside the register can also accept a newer version after a conflict.
    const form = h.run("rxForm")(1, {...rx, version: 2}, () => {});
    host.replaceChildren(form);
    await settle();
    h.writes["pharmacy/prescription.update"] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    const submit = () => form.onsubmit({preventDefault() {}});
    await Promise.all([submit(), submit()]);
    await settle();
    assert.equal(h.updated().length, 1);
    assert.equal(h.updated()[0][1].expected_version, 2);
    assert.match(content(host.querySelector(".rx-person")), /処方ID 7・第3版/);
    assert.match(content(host.querySelector(".rx-rp-head")), /処方21日分／今回交付14日分/);
  } finally {host.remove(); h.restore();}
}

async function checkStoredDispensingPositions1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const lines = [rxElectronicLine("合成錠", {days: 21, timings: ["morning"]}),
    rxElectronicLine("合成錠", {days: 21, rp_no: 2, timings: ["evening"],
      entry: {name: "１日１回夕食後　服用", code: "1011040000000000", per_day: 1}})];
  const layer = dispensingDays(lines, [14, 7], [2, 3]);
  layer.comparisons.registered_vs_dispensed.rows.reverse();
  const record = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: [], instructions: [], three_layer: layer});
  const {form, grid} = workspace(h, record);
  try {
    await settle();
    const [morning, evening] = grid.rps();
    assert.match(content(morning.head), /朝食後.*今回交付14日分/);
    assert.match(content(evening.head), /夕食後.*今回交付7日分/);
    layer.layers.dispensed.lines.reverse();
    grid.saved(record);
    assert.match(content(grid.rps()[0].head), /朝食後.*今回交付14日分/);
    assert.match(content(grid.rps()[1].head), /夕食後.*今回交付7日分/);
    // Explicit unmatched rows still count. A partial list cannot identify either occurrence.
    const partial = dispensingDays(lines, [14], [2, 3]);
    grid.saved({...record, three_layer: partial});
    assert.match(content(grid.rps()[0].head), /今回交付14日分/);
    assert.doesNotMatch(content(grid.rps()[1].head), /今回交付/);
    partial.comparisons.registered_vs_dispensed.rows.pop();
    grid.saved({...record, three_layer: partial});
    for (const rp of grid.rps()) assert.doesNotMatch(content(rp.head), /今回交付/);
  } finally {form.remove(); h.restore();}
}

async function checkFirstComparison1719() {
  const {content} = require("../runtime");
  const lines = [rxElectronicLine("合成錠Ａ", {days: 21}),
    rxElectronicLine("合成錠Ｂ", {rp_no: 2, drug_code: "690000002"}),
    rxElectronicLine("合成錠Ｃ", {rp_no: 2, drug_code: "690000003"})];
  const record = rxPreviousRecord({lines, rp_numbers: [1, 2, 2], prep_groups: [], mixes: [], instructions: [],
    paper_origin: {lines: [{...lines[0], days: 28}, ...lines.slice(1)], trace: {row_ids: [1, 2, 3], excluded: []}},
    three_layer: dispensingDays(lines, [14, 5])});
  const preview = "pharmacy/prescription.preview";
  for (const submit of [false, true]) for (const dose of ["", "2"]) {
    const h = rxWorkspaceHarness();
    const {form, grid} = workspace(h, record);
    try {
      await settle();
      const [first, second] = grid.rps();
      const shown = () => content(first.head) + content(second.head) + content(grid.rows()[1].parts.prep);
      assert.match(shown(), /処方21日分（原本28日分）／今回交付14日分.*交付差1薬.*今回交付5日分/s);
      h.writes[preview] = () => ({ok: false, status: 503, data: {}});
      h.type(form, dose, grid.rows()[2].inputs.amount);
      if (submit) await form.onsubmit({preventDefault() {}});
      else h.flush();
      await settle();
      assert.equal(h.posts.length, dose ? 1 : 0);
      if (!dose) assert.match(content(second.head), /要入力1件/);
      assert.match(shown(), /処方21日分（原本28日分）/);
      assert.doesNotMatch(shown(), /今回交付|交付差/);
      if (submit || !dose) continue;
      button(form, "もう一度計算する").click(); await settle();
      assert.equal(h.posts.length, 2);
      assert.doesNotMatch(shown(), /今回交付|交付差/);
      h.writes[preview] = sent => rxChecked(sent, {paper_origin: sent.values.paper_origin,
        three_layer: dispensingDays(sent.values.lines, [12])});
      button(form, "もう一度計算する").click(); await settle();
      assert.match(shown(), /処方21日分（原本28日分）／今回交付12日分/);
      assert.doesNotMatch(shown(), /交付差|今回交付5日分/);
    } finally {form.remove(); h.restore();}
  }
}

async function checkManualDispensingPreview1719() {
  const {content} = require("../runtime");
  for (const kind_source of ["manual", ""]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    h.model.resident = false;
    const lines = [rxElectronicLine("合成手入力錠", {days: 14, kind_source})];
    const record = rxPreviousRecord({lines, rp_numbers: [1], prep_groups: [], mixes: [], has_linked_dispensing: true,
      three_layer: dispensingDays(lines, [10])});
    const {form, grid} = workspace(h, record);
    try {
      h.review(() => null);
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body,
        body.actor === h.model.actor ? {three_layer: record.three_layer} : {});
      await settle();
      assert.match(content(grid.rps()[0].head), /処方14日分／今回交付10日分/);
      h.type(form, "合成の訂正メモ", form.querySelector('[name="note"]'));
      await form.onsubmit({preventDefault() {}});
      await settle();
      const [, preview] = h.posts.find(([path]) => path.endsWith("prescription.preview"));
      assert.equal(preview.actor, h.model.actor);
      assert.equal(preview.values.note, "合成の訂正メモ");
      assert.equal(preview.values.lines[0].kind_source, kind_source);
      assert.equal(h.reviews.length, 1);
      assert.match(content(grid.rps()[0].head), /処方14日分／今回交付10日分/);
      assert.equal(h.updated().length, 0);
    } finally {form.remove(); h.restore();}
  }
}

async function checkDispensingFreshness1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const lines = [rxElectronicLine("合成錠Ａ", {days: 21}),
    rxElectronicLine("合成錠Ｂ", {rp_no: 2, drug_code: "690000002"})];
  const record = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: [], instructions: [],
    three_layer: dispensingDays(lines, [14])});
  const {form, grid} = workspace(h, record);
  try {
    await settle();
    const preview = "pharmacy/prescription.preview";
    const shown = () => content(grid.rps()[0].head) + content(grid.rows()[0].parts.prep);
    // Initial validation also runs on records whose legacy usage needs attention.
    const legacyLines = [lines[0],
      {rp_no: 2, drug_name: "合成旧記録Ｂ", amount: "1", unit: "錠", direction: null, usage: "朝食後", days: 21}];
    const legacy = workspace(h, {...record, lines: legacyLines, three_layer: dispensingDays(legacyLines, [14, 14])});
    h.flush(); await settle();
    assert.match(content(legacy.grid.rps()[1].head), /朝食後.*要入力[1-9]/s);
    assert.match(content(legacy.grid.rps()[0].head), /今回交付14日分/);
    const old = legacy.grid.rps()[1];
    assert.equal(old.inputs.usage.value, "");
    assert.match(content(old.head), /朝食後.*処方21日分／今回交付14日分/);
    h.type(legacy.form, "朝食後", old.inputs.usage);
    h.type(legacy.form, "", old.inputs.usage);
    assert.doesNotMatch(content(old.head), /朝食後|今回交付/);
    legacy.form.remove();
    const unreadable = [lines[0], {...legacyLines[1], unreadable_direction: true}];
    const broken = workspace(h, {...record, lines: unreadable, three_layer: dispensingDays(unreadable, [14, 14])});
    h.flush(); await settle();
    assert.match(content(broken.grid.rps()[1].head), /用法読取不能/);
    assert.doesNotMatch(content(broken.grid.rps()[1].head), /朝食後|今回交付/);
    broken.form.remove();
    const days = grid.rps()[0].inputs.days;
    h.writes[preview] = () => ({ok: false, status: 503, data: {}});
    assert.match(shown(), /今回交付14日分/);
    h.type(form, "20", days);
    h.type(form, "21", days);
    assert.equal(h.posts.length, 0);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.flush(); await settle();
    assert.match(content(form.querySelector(".rx-comparison")), /計算できません/);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.writes[preview] = sent => rxChecked(sent, {three_layer: dispensingDays(sent.values.lines, [12])});
    button(form, "もう一度計算する").click(); await settle();
    assert.match(shown(), /今回交付12日分/);
    // A new comparison supersedes the saved result even for a row that was never edited.
    grid.saved(record);
    const other = grid.rows()[1].inputs.amount;
    h.type(form, "2", other);
    h.flush(); await settle();
    assert.match(shown(), /今回交付12日分/);
    h.type(form, "", other);
    h.flush(); await settle();
    assert.match(content(grid.rps()[1].head), /要入力1件/);
    assert.doesNotMatch(shown(), /今回交付|交付差/);

    // A superseded retry can neither restore the old days nor clear a newer successful check.
    for (const failLate of [false, true]) {
      let finish;
      h.writes[preview] = sent => new Promise(resolve => {
        finish = () => resolve(failLate ? {ok: false, status: 503, data: {}} :
          rxChecked(sent, {three_layer: dispensingDays(sent.values.lines, [14])}));
      });
      h.type(form, "3", other);
      h.flush(); await settle();
      h.writes[preview] = sent => rxChecked(sent, {three_layer: dispensingDays(sent.values.lines, [10])});
      h.type(form, failLate ? "4" : "", other);
      h.flush(); await settle();
      finish(); await settle();
      if (failLate) assert.match(shown(), /今回交付10日分/);
      else assert.doesNotMatch(shown(), /今回交付|交付差/);
    }
  } finally {form.remove(); h.restore();}
}

async function checkDispensingRecheck1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const drug = rxElectronicLine("合成錠Ａ", {days: 21});
  const layer = (lines, days, recheck = false) => ({...dispensingDays(lines, [days]),
    ...(recheck ? {recheck_dispensing: true, comparisons: {registered_vs_dispensed: null}} : {})});
  const record = rxPreviousRecord({lines: [drug], rp_numbers: [1], prep_groups: [], mixes: [], instructions: [],
    paper_origin: {lines: [{...drug, days: 28}], trace: {row_ids: [1], excluded: []}}, three_layer: layer([drug], 14)});
  const {form, grid} = workspace(h, record);
  try {
    await settle();
    const [rp] = grid.rps(), [row] = grid.rows();
    const shown = () => content(rp.head) + content(row.parts.prep);
    const preview = "pharmacy/prescription.preview";
    let calls = 0;
    h.writes[preview] = sent => {
      calls++;
      return rxChecked(sent, {paper_origin: sent.values.paper_origin, three_layer: layer(sent.values.lines, 14, true)});
    };
    assert.match(shown(), /処方21日分（原本28日分）／今回交付14日分/);
    h.type(form, "18", rp.inputs.days);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.flush(); await settle();
    assert.equal(calls, 1);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.type(form, "", row.inputs.amount);
    h.flush(); await settle();
    assert.equal(calls, 1, "an incomplete dose prevents another comparison");
    assert.match(shown(), /原処方28日分／入力中18日分.*要入力1件/s);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.type(form, "21", rp.inputs.days);
    h.type(form, "1", row.inputs.amount);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.writes[preview] = () => ({ok: false, status: 503, data: {}});
    h.flush(); await settle();
    assert.match(content(form.querySelector(".rx-comparison")), /計算できません/);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    h.writes[preview] = sent => rxChecked(sent, {paper_origin: sent.values.paper_origin, three_layer: layer(sent.values.lines, 12)});
    button(form, "もう一度計算する").click(); await settle();
    assert.match(shown(), /今回交付12日分/);
    h.type(form, "2", row.inputs.amount);
    assert.doesNotMatch(shown(), /今回交付|交付差/);
    grid.saved({...record, version: 4, three_layer: layer([drug], 10)});
    assert.match(content(grid.rps()[0].head), /今回交付10日分/);
    const obsolete = layer([drug], 16);
    obsolete.layers.registered.header = {prescription_id: record.prescription_id, version: record.version};
    grid.setComparison({three_layer: obsolete});
    assert.doesNotMatch(content(grid.rps()[0].head), /今回交付|交付差/);
    grid.setComparison({three_layer: {...obsolete, recheck_dispensing: true}});
    grid.setComparison(null);
    assert.match(content(grid.rps()[0].head), /今回交付10日分/);
    h.type(form, "", grid.rows()[0].inputs.amount);
    assert.doesNotMatch(content(grid.rps()[0].head), /今回交付|交付差/);
    h.type(form, "1", grid.rows()[0].inputs.amount);
    grid.setComparison({three_layer: {layers: {dispensed: {present: false}}}});
    grid.setComparison(null);
    assert.doesNotMatch(content(grid.rps()[0].head), /今回交付|交付差/);
  } finally {form.remove(); h.restore();}
}

async function checkReceiptDays1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const drug = rxElectronicLine("合成錠Ａ", {days: 21});
  const paper = {origin_position: 1, drug_name: "", drug_code: drug.drug_code, code_system: drug.code_system,
    code_type: "receipt", days: 28};
  const trace = {row_ids: [1], excluded: []};
  const record = rxPreviousRecord({lines: [drug], rp_numbers: [1], prep_groups: [], mixes: [], instructions: [],
    paper_origin: {lines: [paper], trace}});
  const {form, grid} = workspace(h, record);
  try {
    await settle();
    const [rp] = grid.rps();
    assert.match(content(rp.head), /処方21日分（原本28日分）/);
    h.type(form, "18", rp.inputs.days);
    assert.match(content(rp.head), /原処方28日分／入力中18日分/);
    const preview = (original, adopted = trace, registered = {}) => {
      grid.setComparison({three_layer: {layers: {
        paper_origin: {present: true, lines: [original]},
        registered: {present: true, trace: adopted, lines: [{...drug, days: 18, code_type: "receipt", ...registered}]},
      }}});
      return content(rp.head);
    };
    assert.match(preview(paper), /原処方28日分／入力中18日分/);
    for (const invalid of [{drug_code: ""}, {drug_code: "690000002"}, {code_type: "yj"}, {code_type: ""},
      {code_system: ""}, {code_system: "yj"}, {origin_position: 2}, {drug_name: "合成別薬"}, {drug_name: " "}]) {
      assert.doesNotMatch(preview({...paper, ...invalid}), /原本|原処方/);
    }
    assert.doesNotMatch(preview(paper, null), /原本|原処方/);
    assert.doesNotMatch(preview(paper, {row_ids: [null], excluded: [1]}), /原本|原処方/);
    for (const invalid of [{code_type: "yj"}, {origin_position: 2}, {drug_code: ""}, {code_system: ""}]) {
      assert.doesNotMatch(preview(paper, trace, invalid), /原本|原処方/);
    }
    grid.setComparison(null);
    h.type(form, "21", rp.inputs.days);
    assert.match(content(rp.head), /処方21日分（原本28日分）/);
  } finally {form.remove(); h.restore();}
}

async function checkInstructionCounts1719() {
  const {content} = require("../runtime");
  const h = rxWorkspaceHarness();
  const lines = [rxElectronicLine("合成錠Ａ"), rxElectronicLine("合成錠Ｂ", {drug_code: "690000002"})];
  const {form, grid} = workspace(h, rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], mixes: [], instructions: [
    {kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 1}],
      timings: [], value: {method: "crush", confirmation: {status: "unconfirmed"}}},
  ]}));
  try {
    await settle();
    const unknown = {kind: "processing", status: "uncomparable", changed_axes: [], uncomparable_axes: ["confirmation"],
      current_positions: [1], previous_positions: [1]};
    const changed = {kind: "packing", status: "different", changed_axes: ["note"], uncomparable_axes: [],
      current_positions: [1, 2], previous_positions: [1, 2]};
    const check = async (items, diffs, uncertain) => {
      h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {
        previous: {issued_on: "2026-11-01"}, comparison_state: "ok", marks: {lines: [], groups: [], mixes: [], missing: []},
        instruction_comparison: {status: diffs ? "different" : "uncomparable", items}});
      h.type(form, "合成の補足" + h.posts.length, grid.rows()[1].more.comment);
      h.flush(); await settle();
      const head = content(grid.rps()[0].head);
      assert.match(head, /要入力0件/);
      assert.ok(head.includes("指示比較不能" + uncertain + "件"), head);
      if (diffs) assert.ok(head.includes("指示差" + diffs + "件"), head);
      else assert.doesNotMatch(head, /指示差|前回差/);
      const [summary] = grid.dispensingSummary().rps;
      assert.equal(summary.instructionDiffCount, diffs);
      assert.equal(summary.uncomparableInstructionCount, uncertain);
    };
    await check([unknown], 0, 1);
    assert.match(content(grid.instructionComparisonBox), /照合できず・要確認.*薬剤師確認/s);
    await check([unknown, changed], 1, 1);
    assert.match(content(grid.instructionComparisonBox), /照合できず・要確認.*変更あり/s);
    await check([unknown, {...changed, uncomparable_axes: ["timings"]}], 1, 2);
    h.type(form, "", grid.rows()[1].inputs.amount);
    assert.doesNotMatch(content(grid.rps()[0].head), /指示差|指示比較不能/);
  } finally {form.remove(); h.restore();}
}

async function checkRpHeadAndComparison1719() {
  const {content, StubEvent} = require("../runtime");
  const h = rxWorkspaceHarness();
  try {
    // 1. Ordinary 1-drug prescription: quiet head, period shown, no warning chip, normal one_pack not counted as missing.
    const singleLine = rxElectronicLine("合成整腸錠 10mg", {
      rp_no: 1, days: 14, started_on: "2027-01-08", ended_on: "2027-01-21",
      timings: ["morning"], usage: "朝食後",
    });
    const single = workspace(h, rxPreviousRecord({
      lines: [singleLine], rp_numbers: [1],
      prep_groups: [{group_no: 1, kind: "one_pack", label: "", timings: ["morning"], positions: [1]}], mixes: [],
    }));
    await settle();
    const rp0 = single.grid.rps()[0];
    assert.match(content(rp0.head), /剤1・1薬.*朝食後.*14日分.*1\/8〜1\/21.*要入力0件/s);
    assert.equal(rp0.head.querySelector(".chip-warn"), null);
    single.form.remove();

    // 2. 12-drug RP: 10 one_pack, 2 pack_exclusion, 3 crush, same-name diff-spec, origin attribution & deduplication.
    const specs = ["5mg", "10mg", "20mg", "25mg", "50mg", "100mg", "1mg", "2mg", "4mg", "8mg", "15mg", "30mg"];
    const lines = specs.map((spec, i) => rxElectronicLine((i < 2 ? "合成降圧錠 " : `合成薬${i + 1} `) + spec, {
      rp_no: 1, drug_code: `2149001F${1010 + i}`, code_system: "yj", days: 14,
      started_on: "2027-01-08", ended_on: "2027-01-21", timings: ["morning", "evening"], usage: "朝夕食後",
      pack_exclusion: i >= 10 ? (i === 10 ? "moisture" : "light") : "",
      supplements: i === 0 ? [{kind: "2", text: "一包化"}] : [],
    }));
    const w = workspace(h, rxPreviousRecord({
      lines, rp_numbers: lines.map(() => 1),
      prep_groups: [
        {group_no: 1, kind: "one_pack", label: "朝夕包", timings: ["morning", "evening"], positions: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]},
        {group_no: 2, kind: "crush", label: "", timings: ["evening", "morning"], positions: [1, 2, 3]},
      ],
      mixes: [],
      instructions: [
        {kind: "processing", status: "confirmed", timings: ["morning", "evening"], origin: {kind: "manual"},
          targets: [{scope: "line", number: 1}], value: {method: "crush", confirmation: {status: "unconfirmed"}}},
        {kind: "packing", status: "confirmed", timings: ["evening"], origin: {kind: "manual"},
          targets: [{scope: "line", number: 4}], value: {method: "separate", group_label: "別包"}},
        {kind: "packing", status: "confirmed", timings: [], origin: {kind: "manual"},
          targets: [{scope: "line", number: 11}], value: {method: "excluded", exclusion_reason: "moisture"}},
        {kind: "schedule", status: "unconfirmed", timings: [], origin: {kind: "paper"},
          targets: [{scope: "prescription"}], value: {}},
      ],
    }));
    await settle();
    const {form, grid} = w;
    const rp = grid.rps()[0];
    const headText = content(rp.head);
    assert.match(headText, /剤1・12薬/);
    assert.match(headText, /14日分.*1\/8〜1\/21/);
    assert.match(headText, /剤補足:一包化/);
    assert.match(headText, /処方全体・/);
    // Same-fact crush group + line crush instruction deduplicated to 1 crush chip on row 1.
    assert.equal(content(grid.rows()[0].parts.prep).match(/粉砕/g).length, 1);
    assert.match(content(grid.rows()[0].parts.prep), /薬剤師未確認/);
    // Same-fact full-timing pack_exclusion + line excluded instruction deduplicated to 1 chip on row 11.
    assert.equal(content(grid.rows()[10].parts.prep).match(/包外（吸湿）/g).length, 1);

    const beforeMissing = content(rp.head).match(/要入力(\d+)件/)[1];
    assert.equal(beforeMissing, "1");
    // 3. Comparison: production state "ok", days-only diff, unconfirmed/confirmed previous period, missing group/marks.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1, issued_on: "2026-12-25", institution: "合成クリニック", department: "内科"},
      previous_period_confirmed: false,
      comparison_state: "ok",
      marks: {
        lines: [
          {position: 2, state: "changed", fields: [{key: "days", label: "日数", before: "7", after: "14"}]},
          {position: 5, state: "uncertain", fields: []},
        ],
        groups: [], mixes: [], missing: [],
      },
      instruction_comparison: {
        items: [{kind: "processing", status: "different", current_positions: [1], uncomparable_axes: ["timings"]}],
      },
    });
    const summary = grid.dispensingSummary();
    const byKey = new Map(summary.drugs.map(d => [d.key, d]));
    const row1 = byKey.get(grid.rows()[0].dataset.key);
    const row2 = byKey.get(grid.rows()[1].dataset.key);
    const row5 = byKey.get(grid.rows()[4].dataset.key);
    assert.equal(row1.methodComparison, "uncomparable");
    assert.equal(row2.methodComparison, "same");
    assert.equal(row2.daysOnlyDiff, true);
    assert.equal(row2.periodOrigin, "manual");
    assert.equal(row2.canCarryStartDate, false);
    assert.equal(row5.methodComparison, "uncomparable");
    const cmpHead = content(rp.head);
    assert.equal(cmpHead.match(/要入力(\d+)件/)[1], beforeMissing);
    // Row 1 has both a different instruction and an uncomparable axis, so both counts appear without hiding each other.
    assert.match(cmpHead, /要入力1件.*前回比較不能2薬.*前回差2薬.*指示差1件.*剤補足:一包化/s);
    // Removed group with empty positions or omitted marks never falls back to "same" / daysOnlyDiff.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1, issued_on: "2026-12-25", institution: "合成クリニック", department: "内科"},
      previous_period_confirmed: true, comparison_state: "ok",
      marks: {lines: [{position: 2, state: "changed", fields: [{key: "days", label: "日数", before: "7", after: "14"}]}],
        groups: [{state: "missing", previous_number: 1, positions: [], previous_positions: [2], fields: []}], mixes: [], missing: []},
    });
    assert.equal(grid.dispensingSummary().drugs[1].methodComparison, "uncomparable");
    assert.equal(grid.dispensingSummary().drugs[1].daysOnlyDiff, false);
    assert.equal(grid.dispensingSummary().drugs[1].canCarryStartDate, true);
    rp.startFromCarried = true;
    assert.equal(grid.dispensingSummary().drugs[1].periodOrigin, "carried");
    rp.inputs.started_on.value = "2027-01-09";
    rp.inputs.started_on.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.equal(grid.dispensingSummary().drugs[1].periodOrigin, "manual");
    h.run("rxDrawMarks")(grid, {previous: {prescription_id: 300, version: 1}, previous_period_confirmed: false, comparison_state: "ok"});
    assert.equal(grid.dispensingSummary().drugs[1].methodComparison, "uncomparable");
    // Clearing comparison removes diff chips and resets methodComparison to none; clearing electronic usage hides old text.
    h.run("rxDrawMarks")(grid, null);
    assert.doesNotMatch(content(rp.head), /前回比較不能|前回差|指示差/);
    assert.equal(grid.dispensingSummary().drugs[1].methodComparison, "none");
    rp.inputs.usage.value = "";
    rp.refreshHead();
    assert.doesNotMatch(content(rp.head), /朝夕食後/);
    rp.inputs.usage.value = "朝夕食後";
    rp.refreshHead();

    // 4. Production-shaped mixed prescription notes, grid.load clearing, line_pairs multiplicity/bounds, coexistence, unreadable/legacy precedence.
    const mixLines = [
      rxElectronicLine("合成A", {rp_no: 1, days: 21, usage: "朝食後", timings: ["morning"]}),
      rxElectronicLine("合成B", {rp_no: 2, days: 28, usage: "朝夕食後", timings: ["morning", "evening"]}),
      rxElectronicLine("合成C", {rp_no: 3, days: 5, usage: "朝食後", timings: ["morning"]}),
      rxElectronicLine("合成D", {rp_no: 4, days: 28, usage: "朝食後", timings: ["morning"]}),
    ];
    // grid.load itself clears prior prescription-wide instructions and required markers without needing a separate clear.
    grid.load(mixLines, [], [], [1, 2, 3, 4]);
    assert.equal(grid.instructions.length, 0);
    assert.equal(grid.rps()[3].head.querySelector(".chip-warn")?.textContent ?? null, null);
    grid.loadInstructions([
      {kind: "schedule", status: "confirmed", timings: ["evening"], origin: {kind: "manual"},
        targets: [{scope: "line", number: 2}], value: {pattern: "daily", start_basis: "first_dose"}},
      {kind: "schedule", status: "confirmed", timings: ["evening"], origin: {kind: "manual"},
        targets: [{scope: "line", number: 3}], value: {pattern: "daily", start_basis: "first_dose"}},
    ]);
    grid.refreshHeads(h.run("rxProblems")(form));
    assert.equal(grid.dispensingSummary().drugs[0].methodComparison, "none");
    assert.equal(grid.rps()[3].head.querySelector(".chip-warn")?.textContent ?? null, null);
    // A confirmed first dose states when to start, even without a previous prescription.
    assert.match(content(grid.rps()[1].head), /初回は夕/);
    assert.doesNotMatch(content(grid.rps()[1].head), /夕から変更/);
    const previous = {prescription_id: 300, version: 1};
    const compareSchedule = (fields, item, pairs = [[2, 2]]) => {
      h.run("rxDrawMarks")(grid, {previous, comparison_state: "ok", line_pairs: pairs,
        marks: {lines: fields.length ? [{position: 2, previous_position: 2, state: "changed", fields}] : [],
          groups: [], mixes: [], missing: []},
        instruction_comparison: {items: item ? [{kind: "schedule", previous_positions: [2], current_positions: [2], ...item}] : []}});
      return content(grid.rps()[1].head);
    };
    const renamed = {key: "drug_name", label: "薬品名", before: "合成旧B", after: "合成B"};
    const timing = {key: "timings", label: "服用時点", before: "朝", after: "朝・夕"};
    const unknownTime = {status: "uncomparable", uncomparable_axes: ["timings"]};
    const uncertain = compareSchedule([renamed], unknownTime);
    assert.match(uncertain, /前回差1薬.*指示比較不能1件.*初回は夕/s);
    assert.doesNotMatch(uncertain, /前回比較不能/);
    assert.equal(grid.dispensingSummary().drugs[1].methodComparison, "same");
    const onlyFirst = compareSchedule([], {status: "uncomparable", uncomparable_axes: ["presence"], previous_positions: []});
    assert.match(onlyFirst, /指示比較不能1件.*初回は夕/s);
    assert.doesNotMatch(onlyFirst, /前回比較不能|前回差|指示差/);
    // An unmatched earlier schedule must not mark the preparation of every unpaired drug as unknown.
    for (const kind of ["schedule", "packing"]) {
      compareSchedule([], {...unknownTime, kind, current_positions: []}, []);
      assert.equal(grid.dispensingSummary().drugs[0].methodComparison, kind === "packing" ? "uncomparable" : "same");
    }
    for (const head of [compareSchedule([renamed]), uncertain,
      compareSchedule([], {status: "different", changed_axes: ["note"], uncomparable_axes: ["timings"]}),
      compareSchedule([], {status: "different", previous_positions: [1], changed_axes: ["timings"]}),
      compareSchedule([timing], unknownTime),
      compareSchedule([timing], null, [[1, 2]])]) {
      assert.match(head, /初回は夕/);
      assert.doesNotMatch(head, /夕から変更/);
    }
    assert.match(compareSchedule([timing]), /28日分.*夕から変更/s);
    assert.equal(grid.dispensingSummary().drugs[1].daysOnlyDiff, false);
    assert.match(compareSchedule([], {status: "different", changed_axes: ["timings"]}), /夕から変更/);
    // Preview uses the "registered" layer even before the edited days are saved.
    // Rp 2 dose change + first_dose evening -> 夕から変更, Rp 3 days-only change -> 初回は夕,
    // unchanged Rp 1 one-pack removal via line_pairs, and Rp 2 dose change + dispensed_only coexistence without tainting Rp 3/4.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1, issued_on: "2026-12-25", institution: "合成クリニック", department: "内科"},
      previous_period_confirmed: true, comparison_state: "ok",
      line_pairs: [[1, 1], [2, 2], [3, 3], [4, 4]],
      three_layer: {layers: {
        paper_origin: {present: true, lines: [
          {drug_name: "除外薬", days: 14},
          {drug_name: "合成A", days: 28}, {drug_name: "合成B", days: 28}, {drug_name: "合成C", days: 5}, {drug_name: "合成D", days: 28},
        ]},
        registered: {present: true, trace: {row_ids: [2, 3, 4, 5], excluded: [1]}},
        dispensed: {present: false, lines: []},
      }},
      marks: {
        lines: [
          {position: 2, previous_position: 2, state: "changed", fields: [{key: "dose", label: "1回量", before: "1錠", after: "2錠"}]},
          {position: 3, previous_position: 3, state: "changed", fields: [{key: "days", label: "日数", before: "7", after: "5"}]},
        ],
        groups: [{state: "missing", previous_number: 1, positions: [], previous_positions: [1], fields: []}],
        mixes: [], missing: [],
      },
      instruction_comparison: {
        items: [
          {kind: "packing", status: "uncomparable", reason: "dispensed_only", current_positions: [2], uncomparable_axes: ["presence"]},
          {kind: "schedule", status: "different", current_positions: [3], changed_axes: ["note"]},
        ],
      },
    });
    assert.match(content(grid.rps()[0].head), /原処方28日分／入力中21日分/);
    assert.doesNotMatch(content(grid.rps()[0].head), /処方21日分|今回交付/);
    assert.match(content(grid.rps()[0].head), /前回差1薬/);
    assert.doesNotMatch(content(grid.rps()[0].head), /前回比較不能/);
    assert.match(content(grid.rps()[1].head), /夕から変更/);
    assert.match(content(grid.rps()[1].head), /前回比較不能1薬.*前回差1薬.*指示比較不能1件/s);
    assert.doesNotMatch(content(grid.rps()[1].head), /指示差/);
    assert.match(content(grid.rps()[2].head), /指示差1件/);
    assert.match(content(grid.rps()[2].head), /初回は夕/);
    assert.doesNotMatch(content(grid.rps()[2].head), /夕から変更/);
    assert.doesNotMatch(content(grid.rps()[3].head), /前回比較不能|前回差/);
    assert.equal(grid.rps()[3].head.querySelector(".chip-warn")?.textContent ?? null, null);
    assert.equal(grid.dispensingSummary().drugs[3].methodComparison, "same");
    // Three-layer coexistence (paper 28d, entered 21d, actual dispensed 14d incl. generic brand substitution with different drug_code) shows real dispensed days.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1}, previous_period_confirmed: true, comparison_state: "ok",
      line_pairs: [[1, 1], [2, 2], [3, 3], [4, 4]],
      three_layer: {
        layers: {
          paper_origin: {present: true, lines: [
            {drug_name: "合成A", days: 28}, {drug_name: "合成B", days: 28}, {drug_name: "合成C", days: 5}, {drug_name: "合成D", days: 28},
          ]},
          registered: {present: true, trace: {row_ids: [1, 2, 3, 4], excluded: []}, lines: [
            {drug_name: "合成A", drug_code: "690000001", days: 21}, {drug_name: "合成B", days: 28}, {drug_name: "合成C", days: 5}, {drug_name: "合成D", days: 28},
          ]},
          dispensed: {present: true, lines: [
            {drug_name: "合成A後発", drug_code: "690000099", days: 14}, {drug_name: "別成分B", days: 10}, {drug_name: "合成C", days: 7}, {drug_name: "合成C別", days: 3},
          ]},
        },
        comparisons: {registered_vs_dispensed: {rows: [
          {prescription_position: 1, source_position: 1, status: "different", changed_fields: ["brand", "days"]},
          {prescription_position: 2, source_position: 2, status: "different", changed_fields: ["ingredient", "days"]},
          {prescription_position: 3, source_position: 3, status: "different", changed_fields: ["days"]},
          {prescription_position: 3, source_position: 4, status: "unknown", changed_fields: []},
          {prescription_position: 4, status: "not_in_dispensed", unmatched_reason: "missing"},
        ]}},
      },
      marks: {lines: [], groups: [], mixes: [], missing: []},
    });
    assert.match(content(grid.rps()[0].head), /原処方28日分／入力中21日分／今回交付14日分/);
    assert.doesNotMatch(content(grid.rps()[0].head), /処方21日分|今回交付21日分/);
    assert.doesNotMatch(content(grid.rows()[0].parts.prep), /今回交付14日分/);
    assert.doesNotMatch(content(grid.rps()[1].head), /今回交付/);
    assert.doesNotMatch(content(grid.rps()[2].head), /今回交付/);
    // Many-to-1 / 1-to-many / conflicting marks vs line_pairs / out-of-range pairs / unpaired methodChanged + unresolved prior stay uncomparable.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1, issued_on: "2026-12-25", institution: "合成クリニック", department: "内科"},
      previous_period_confirmed: true, comparison_state: "ok",
      line_pairs: [[1, 1], [2, 1], [3, 99], {previous_position: null, position: 4}, [4, 4]],
      marks: {
        lines: [{position: 2, state: "changed", fields: [{key: "pack_exclusion", label: "包外", before: "", after: "吸湿"}]}],
        groups: [{state: "missing", previous_number: 1, positions: [], previous_positions: [1], fields: []}],
        mixes: [], missing: [],
      },
    });
    assert.equal(grid.dispensingSummary().drugs[0].methodComparison, "uncomparable");
    assert.equal(grid.dispensingSummary().drugs[1].methodComparison, "uncomparable");
    assert.equal(grid.dispensingSummary().drugs[1].anyChanged, true);
    assert.equal(grid.dispensingSummary().drugs[3].methodComparison, "same");
    // Conflicting marks.lines previous_position vs line_pairs on same curr is treated as ambiguous, not unique.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1}, previous_period_confirmed: true, comparison_state: "ok",
      line_pairs: [[1, 1], [4, 4]],
      marks: {
        lines: [{position: 1, previous_position: 2, state: "changed", fields: [{key: "days", label: "日数", before: "7", after: "21"}]}],
        groups: [{state: "missing", previous_number: 1, positions: [], previous_positions: [1], fields: []}],
        mixes: [], missing: [],
      },
    });
    assert.equal(grid.dispensingSummary().drugs[0].methodComparison, "uncomparable");
    assert.equal(grid.dispensingSummary().drugs[3].methodComparison, "same");
    // Blank paper drug_name or changed_fields:["drug"] in registered_vs_dispensed must not borrow another drug's days.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1}, previous_period_confirmed: true, comparison_state: "ok",
      line_pairs: [[1, 1], [2, 2], [3, 3], [4, 4]],
      three_layer: {
        layers: {
          paper_origin: {present: true, lines: [{drug_name: "", days: 99}, {drug_name: "合成B", days: 28}, {drug_name: "合成C", days: 5}, {drug_name: "合成D", days: 28}]},
          dispensed: {present: true, lines: [{drug_name: "別薬X", days: 14}, {drug_name: "合成B", days: 28}, {drug_name: "合成C", days: 5}, {drug_name: "合成D", days: 28}]},
        },
        comparisons: {registered_vs_dispensed: {rows: [{index: 1, status: "different", changed_fields: ["drug", "days"], dispensed: {days: 14}}]}},
      },
      marks: {lines: [], groups: [], mixes: [], missing: []},
    });
    assert.doesNotMatch(content(grid.rps()[0].head), /99日分|今回交付14日分/);
    // Copied prescription must not carry prior paper_origin days, while grid.saved() preserves saved paper_origin days.
    const paperRec = rxPreviousRecord({
      lines: [rxElectronicLine("合成A", {rp_no: 1, days: 21, usage: "朝食後", timings: ["morning"]})],
      rp_numbers: [1], prep_groups: [], mixes: [], instructions: [],
      paper_origin: {lines: [{drug_name: "合成A", days: 28}], trace: {row_ids: [1], excluded: []}},
    });
    const wCopy = workspace(h, paperRec, {copiedFrom: {id: 7, version: 3, issued_on: "2026-11-19"}});
    await settle();
    assert.doesNotMatch(content(wCopy.grid.rps()[0].head), /28日分|今回交付/);
    wCopy.form.remove();
    const wEdit = workspace(h, paperRec);
    await settle();
    assert.match(content(wEdit.grid.rps()[0].head), /処方21日分（原本28日分）/);
    assert.doesNotMatch(content(wEdit.grid.rps()[0].head), /今回交付/);
    wEdit.grid.saved(paperRec);
    assert.match(content(wEdit.grid.rps()[0].head), /処方21日分（原本28日分）/);
    assert.doesNotMatch(content(wEdit.grid.rps()[0].head), /今回交付/);
    const editedRp = wEdit.grid.rps()[0];
    const withResult = {layers: {
      registered: {present: true, lines: paperRec.lines}, dispensed: {present: true, lines: [{drug_name: "合成A", days: 20}]},
    }, comparisons: {registered_vs_dispensed: {rows: [
      {prescription_position: 1, source_position: 1, status: "different", changed_fields: ["days"]},
    ]}}};
    wEdit.grid.setComparison({three_layer: withResult});
    assert.match(content(editedRp.head), /処方21日分（原本28日分）／今回交付20日分/);
    wEdit.grid.setComparison({three_layer: {...withResult, recheck_dispensing: true}});
    assert.doesNotMatch(content(editedRp.head), /今回交付/);
    wEdit.grid.setComparison({three_layer: {...withResult, comparisons: {registered_vs_dispensed: {rows: [
      {index: 1, status: "different", changed_fields: ["days"], prescribed: paperRec.lines[0], dispensed: {drug_name: "合成A", days: 20}},
    ]}}}});
    assert.doesNotMatch(content(editedRp.head), /今回交付/);
    h.type(wEdit.form, "18", editedRp.inputs.days);
    assert.match(content(editedRp.head), /原処方28日分／入力中18日分/);
    assert.doesNotMatch(content(editedRp.head), /処方18日分|今回交付/);
    h.type(wEdit.form, "21", editedRp.inputs.days);
    assert.match(content(editedRp.head), /処方21日分（原本28日分）/);
    wEdit.grid.loadInstructions([
      {kind: "schedule", status: "unconfirmed", timings: [], origin: {kind: "paper"}, targets: [{scope: "prescription"}], value: {}},
    ]);
    wEdit.grid.reset();
    assert.equal(wEdit.grid.instructions.length, 0);
    wEdit.form.remove();
    // Same product twice on older paper. Its position or name alone cannot identify the course.
    const morning = rxElectronicLine("合成錠 5mg", {days: 14, timings: ["morning"]});
    const evening = rxElectronicLine("合成錠 5mg", {days: 7, timings: ["evening"], rp_no: 2,
      entry: {name: "１日１回夕食後　服用", code: "1011040000000000", per_day: 1}});
    const paperLines = [morning, evening];
    const reversedLines = [{...evening, rp_no: 1}, {...morning, rp_no: 2}];
    const wRepeated = workspace(h, rxPreviousRecord({lines: reversedLines, rp_numbers: [1, 2],
      prep_groups: [], mixes: [], instructions: [], paper_origin: {lines: paperLines}}));
    await settle();
    const [pm, am] = wRepeated.grid.rps();
    assert.match(content(pm.head), /夕食後.*7日分/);
    assert.match(content(am.head), /朝食後.*14日分/);
    assert.doesNotMatch(content(pm.head) + content(am.head), /原本|原処方|今回交付/);
    h.type(wRepeated.form, "5", pm.inputs.days);
    assert.match(content(pm.head), /原処方7日分／入力中5日分/);
    assert.doesNotMatch(content(pm.head), /14日分/);
    assert.doesNotMatch(content(am.head), /7日分|原本|入力中/);
    const comparePaper = (lines, registered = {}) => {
      wRepeated.grid.setComparison({three_layer: {layers: {
        paper_origin: {present: true, lines}, registered: {present: true, ...registered},
      }}});
      return content(pm.head) + content(am.head);
    };
    assert.doesNotMatch(comparePaper(paperLines.map(line => ({...line, usage: ""}))), /原本|原処方/);
    assert.doesNotMatch(comparePaper(paperLines.map(line => ({drug_name: line.drug_name, days: line.days}))), /原本|原処方/);
    assert.doesNotMatch(comparePaper(paperLines, {lines: paperLines}), /原本|原処方/);
    for (const row_ids of [[1, 1], [1], [null, null]]) {
      assert.doesNotMatch(comparePaper(paperLines, {trace: {row_ids, excluded: []}}), /原本|原処方/);
    }
    assert.doesNotMatch(comparePaper(paperLines.map(line => ({...line, drug_code: "690000002"})),
      {trace: {row_ids: [2, 1], excluded: []}}), /原本|原処方/);
    assert.match(comparePaper(paperLines, {lines: reversedLines.map((line, i) => ({...line, origin_position: 2 - i}))}),
      /原処方7日分／入力中5日分/);
    wRepeated.form.remove();
    const draft = workspace(h, {...paperRec, prescription_id: null, version: null,
      lines: [{...paperRec.lines[0], days: 28}]});
    await settle();
    const [draftRp] = draft.grid.rps();
    h.type(draft.form, "21", draftRp.inputs.days);
    assert.match(content(draftRp.head), /原処方28日分／入力中21日分/);
    assert.doesNotMatch(content(draftRp.head), /処方21日分|今回交付/);
    draft.grid.setComparison({lines: paperRec.lines, three_layer: withResult});
    assert.match(content(draftRp.head), /原処方28日分／入力中21日分／今回交付20日分/);
    draft.grid.saved(paperRec);
    assert.match(content(draft.grid.rps()[0].head), /処方21日分（原本28日分）/);
    assert.doesNotMatch(content(draft.grid.rps()[0].head), /入力中|今回交付/);
    draft.form.remove();
    // Order independence across reversed drugs, single-drug dispensed diff vs uniform dispensed diff, and mid-entry blank row.
    for (const reversed of [false, true]) {
      const dA = rxElectronicLine("合成A", {rp_no: 1, days: 28, usage: "朝食後", timings: ["morning"]});
      const dB = rxElectronicLine("合成B", {rp_no: 1, drug_code: "690000002", days: 28, usage: "朝食後", timings: ["morning"]});
      const pair = reversed ? [dB, dA] : [dA, dB];
      const aPos = reversed ? 2 : 1, bPos = reversed ? 1 : 2;
      const regPair = reversed ? [{drug_name: "合成B", days: 28}, {drug_name: "合成A", days: 28}] : [{drug_name: "合成A", days: 28}, {drug_name: "合成B", days: 28}];
      const orderRecord = rxPreviousRecord({
        lines: pair, rp_numbers: [1, 1], prep_groups: [], mixes: [], instructions: [],
        three_layer: {
          layers: {registered: {present: true, lines: regPair}, dispensed: {present: true, lines: regPair.map(l => ({...l, days: 14}))}},
          comparisons: {registered_vs_dispensed: {rows: [
            {prescription_position: 1, source_position: 1, status: "different", changed_fields: ["days"]},
            {prescription_position: 2, source_position: 2, status: "different", changed_fields: ["days"]},
          ]}},
        },
      });
      const wOrder = workspace(h, orderRecord);
      await settle();
      assert.match(content(wOrder.grid.rps()[0].head), /処方28日分／今回交付14日分/);
      assert.doesNotMatch(content(wOrder.grid.rows()[0].parts.prep), /今回交付/);
      assert.doesNotMatch(content(wOrder.grid.rows()[1].parts.prep), /今回交付/);
      // The paper order is fixed. An edited drug's original days must not become the whole RP's days.
      wOrder.grid.setComparison({three_layer: {layers: {
        paper_origin: {present: true, lines: [{...dA, days: 21}, {...dB, days: 14}]},
        registered: {present: true, lines: pair},
      }}});
      assert.match(content(wOrder.grid.rps()[0].head), /処方28日分・原本差2薬/);
      assert.doesNotMatch(content(wOrder.grid.rps()[0].head), /21日分|14日分|今回交付/);
      assert.match(content(wOrder.grid.rows()[aPos - 1].parts.prep), /原本21日分/);
      assert.match(content(wOrder.grid.rows()[bPos - 1].parts.prep), /原本14日分/);
      h.run("rxDrawMarks")(wOrder.grid, {
        previous: {prescription_id: 301, version: 1}, previous_period_confirmed: true, comparison_state: "ok",
        three_layer: {
          layers: {registered: {present: true, lines: regPair}, dispensed: {present: true, lines: reversed
            ? [{drug_name: "合成B", days: 28}, {drug_name: "合成A", days: 21}]
            : [{drug_name: "合成A", days: 21}, {drug_name: "合成B", days: 28}]}},
          comparisons: {registered_vs_dispensed: {rows: [
            {prescription_position: aPos, source_position: aPos, status: "different", changed_fields: ["days"]},
            {prescription_position: bPos, source_position: bPos, status: "same", changed_fields: []},
          ]}},
        },
        marks: {lines: [], groups: [], mixes: [], missing: []},
      });
      assert.match(content(wOrder.grid.rps()[0].head), /処方28日分・交付差1薬/);
      assert.doesNotMatch(content(wOrder.grid.rps()[0].head), /今回交付21日分/);
      assert.match(content(wOrder.grid.rows()[aPos - 1].parts.prep), /今回交付21日分/);
      assert.doesNotMatch(content(wOrder.grid.rows()[bPos - 1].parts.prep), /今回交付/);
      wOrder.grid.setComparison(null);
      assert.doesNotMatch(content(wOrder.grid.rps()[0].head), /今回交付|交付差/);
      for (const row of wOrder.grid.rows()) assert.doesNotMatch(content(row.parts.prep), /今回交付/);
      // Start from a fresh save. An unrelated insertion preserves untouched lines until the next comparison.
      wOrder.grid.saved(orderRecord);
      const rp2Row = wOrder.grid.promote()?.querySelector(".rx-drug");
      h.type(wOrder.form, "合成別剤薬V", rp2Row.inputs.drug_name);
      assert.match(content(wOrder.grid.rps()[0].head), /処方28日分／今回交付14日分/);
      assert.doesNotMatch(content(wOrder.grid.rps()[1].head), /交付差|今回交付/);
      assert.doesNotMatch(content(rp2Row.parts.prep), /今回交付/);
      const [orig0, orig1] = wOrder.grid.rows();
      h.type(wOrder.form, "合成別薬Z", orig0.inputs.drug_name);
      assert.match(content(wOrder.grid.rps()[0].head), /処方28日分・交付差1薬/);
      assert.doesNotMatch(content(orig0.parts.prep), /今回交付/);
      assert.match(content(orig1.parts.prep), /今回交付14日分/);
      const addedRow = wOrder.grid.insertRow(wOrder.grid.rps()[0], null, orig0);
      h.type(wOrder.form, "合成追加薬W", addedRow.inputs.drug_name);
      assert.match(content(wOrder.grid.rps()[0].head), /処方28日分・交付差1薬/);
      assert.match(content(orig1.parts.prep), /今回交付14日分/);
      assert.doesNotMatch(content(addedRow.parts.prep), /今回交付/);
      wOrder.grid.removeRow(orig0);
      assert.match(content(orig1.parts.prep), /今回交付14日分/);
      wOrder.form.remove();
      // One named drug + one blank row mid-entry: paper-only and dispensed-present keep diff on the named row in either order.
      const wHalf = workspace(h, paperRec);
      await settle();
      const [drug] = wHalf.grid.rows(), [body] = wHalf.grid.rps();
      const blank = reversed ? wHalf.grid.insertRow(body, null, drug) : wHalf.grid.insertRow(body, drug);
      assert.equal(wHalf.grid.rows()[aPos - 1], drug);
      assert.equal(wHalf.grid.rows()[bPos - 1], blank);
      assert.match(content(wHalf.grid.rps()[0].head), /処方21日分・原本差1薬/);
      assert.doesNotMatch(content(wHalf.grid.rps()[0].head), /今回交付/);
      assert.match(content(wHalf.grid.rows()[aPos - 1].parts.prep), /原本28日分/);
      assert.doesNotMatch(content(wHalf.grid.rows()[bPos - 1].parts.prep), /原本/);
      h.run("rxDrawMarks")(wHalf.grid, {
        previous: {prescription_id: 302, version: 1}, previous_period_confirmed: true, comparison_state: "ok",
        three_layer: {
          layers: {
            registered: {present: true, lines: [{drug_name: "合成A", days: 21}]},
            dispensed: {present: true, lines: [{drug_name: "合成A", days: 14}]},
          },
          comparisons: {registered_vs_dispensed: {rows: [{prescription_position: 1, source_position: 1, status: "different", changed_fields: ["days"]}]}},
        },
        marks: {lines: [], groups: [], mixes: [], missing: []},
      });
      assert.match(content(wHalf.grid.rps()[0].head), /処方21日分・原本差1薬・交付差1薬/);
      assert.match(content(wHalf.grid.rows()[aPos - 1].parts.prep), /今回交付14日分/);
      assert.doesNotMatch(content(wHalf.grid.rows()[bPos - 1].parts.prep), /今回交付|原本/);
      h.type(wHalf.form, "合成A", wHalf.grid.rows()[bPos - 1].inputs.drug_name);
      assert.match(content(wHalf.grid.rows()[aPos - 1].parts.prep), /原本28日分/);
      assert.doesNotMatch(content(wHalf.grid.rows()[bPos - 1].parts.prep), /今回交付|原本/);
      wHalf.form.remove();
    }
    // Removed drug in marks.missing or ambiguous prior group does not taint unambiguously paired Rp 4.
    h.run("rxDrawMarks")(grid, {
      previous: {prescription_id: 300, version: 1, issued_on: "2026-12-25", institution: "合成クリニック", department: "内科"},
      previous_period_confirmed: true, comparison_state: "ok",
      line_pairs: [[3, 3], [4, 4]],
      marks: {
        lines: [{position: 1, state: "uncertain", fields: []}],
        groups: [
          {state: "missing", previous_number: 1, positions: [], previous_positions: [9], fields: []},
          {state: "missing", previous_number: 2, positions: [], previous_positions: [1], fields: []},
        ],
        mixes: [], missing: [{position: 9, state: "missing", text: "前回欠落薬"}],
      },
    });
    assert.equal(grid.dispensingSummary().drugs[0].methodComparison, "uncomparable");
    assert.equal(grid.dispensingSummary().drugs[3].methodComparison, "same");
    assert.doesNotMatch(content(grid.rps()[3].head), /前回比較不能/);
    // Temporary prescription_kind connects to header select and record.
    const kindSelect = form.querySelector('[name="prescription_kind"]');
    kindSelect.value = "temporary";
    kindSelect.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.match(content(grid.rps()[2].head), /今回のみの臨時/);
    kindSelect.value = "regular";
    kindSelect.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.doesNotMatch(content(grid.rps()[2].head), /今回のみの臨時/);
    h.run("rxDrawMarks")(grid, {previous: {prescription_id: 300, version: 1}, comparison_state: "pending_read",
      marks: {lines: [], groups: [], mixes: [], missing: [{position: 9, state: "missing", text: "前回欠落薬"}]},
      omitted_candidates: [{prescription_id: 299, position: 1}]});
    const pend = grid.dispensingSummary();
    assert.equal(pend.drugs.length, 4);
    assert.equal(pend.rps.reduce((s, r) => s + r.drugCount, 0), 4);
    assert.equal(pend.omittedCandidateCount, 2);
    assert.ok(pend.drugs.every(d => d.methodComparison === "uncomparable"));
    h.run("rxDrawMarks")(grid, {previous, comparison_state: "ok",
      marks: {lines: [], groups: [], mixes: [], missing: [
        {position: 9, state: "missing", text: "今回の処方に記載なし"},
        {position: 10, state: "uncertain", text: "対応未確定"},
      ]}, omitted_candidates: [{prescription_id: 300, position: 9}]});
    const omitted = grid.dispensingSummary();
    assert.equal(omitted.omittedCandidateCount, 1);
    assert.equal(omitted.uncertainCandidateCount, 1);
    assert.equal(omitted.drugs.length, 4);
    assert.equal(omitted.rps.reduce((s, r) => s + r.drugCount, 0), 4);
    grid.setComparison({previous, marks: {missing: [{position: 1, state: "uncertain"}]},
      omitted_candidates: [{prescription_id: 300, position: 1}, {prescription_id: 299, position: 1}]});
    assert.equal(grid.dispensingSummary().omittedCandidateCount, 1);
    assert.equal(grid.dispensingSummary().uncertainCandidateCount, 1);
    // Unreadable direction takes precedence over a sibling's legacy usage, and clearing live usage never restores legacy text.
    const wUnreadable = workspace(h, rxPreviousRecord({
      prescription_kind: "temporary",
      lines: [
        {drug_name: "合成U1", amount: "1", unit: "錠", direction: null, unreadable_direction: true, days: 7},
        {drug_name: "合成U2", amount: "1", unit: "錠", direction: null, usage: "朝食後", days: 7},
      ],
      rp_numbers: [1, 1], prep_groups: [], mixes: [], instructions: [],
    }));
    await settle();
    assert.match(content(wUnreadable.grid.rps()[0].head), /用法読取不能/);
    assert.doesNotMatch(content(wUnreadable.grid.rps()[0].head), /朝食後/);
    assert.match(content(wUnreadable.grid.rps()[0].head), /今回のみの臨時/);
    wUnreadable.form.remove();
    const wLegacy = workspace(h, rxPreviousRecord({
      lines: [{drug_name: "合成L1", amount: "1", unit: "錠", direction: null, usage: "朝食後", days: 7}],
      rp_numbers: [1], prep_groups: [], mixes: [], instructions: [],
    }));
    await settle();
    const legacyRp = wLegacy.grid.rps()[0];
    assert.match(content(legacyRp.head), /朝食後/);
    h.type(wLegacy.form, "夕食後", legacyRp.inputs.usage);
    h.type(wLegacy.form, "", legacyRp.inputs.usage);
    assert.doesNotMatch(content(legacyRp.head), /朝食後|夕食後/);
    wLegacy.form.remove();
    for (const second of ["夕食後", "朝食後", ""]) {
      const oldLines = ["朝食後", second].map((usage, i) => ({rp_no: i + 1, drug_name: "合成旧剤" + (i + 1),
        amount: "1", unit: "錠", direction: null, usage, days: 21}));
      const current = workspace(h, rxPreviousRecord({lines: oldLines, rp_numbers: [1, 2],
        prep_groups: [], mixes: [], instructions: []}));
      const {grid: groups, form: entry} = current;
      try {
        await settle();
        const [a, b] = groups.rps(), moved = groups.rows()[1];
        assert.ok(groups.joinPrevious(b));
        assert.equal(content(a.head).includes("朝食後"), second === "朝食後");
        assert.equal(a.inputs.usage.value, "");
        const editName = () => {
          const field = moved.inputs.drug_name, saved = field.value;
          h.type(entry, "", field);
          assert.ok(groups.needsName(moved));
          assert.equal(content(a.head).includes("朝食後"), second === "朝食後");
          h.type(entry, saved, field);
        };
        editName();
        groups.split(moved);
        assert.match(content(a.head), /朝食後/);
        const extra = groups.insertRow(a);
        assert.match(content(a.head), /朝食後/);
        h.type(entry, "2", extra.inputs.amount);
        assert.doesNotMatch(content(a.head), /朝食後/);
        groups.removeRow(extra, {undo: false});
        assert.match(content(a.head), /朝食後/);
        if (second) assert.ok(content(groups.rps()[1].head).includes(second));
        groups.moveRow(moved, a);
        assert.equal(content(a.head).includes("朝食後"), second === "朝食後");
        editName();
        h.type(entry, "昼食後", a.inputs.usage);
        h.type(entry, "", a.inputs.usage);
        groups.split(moved);
        for (const rp of groups.rps()) assert.doesNotMatch(content(rp.head), /朝食後|昼食後|夕食後/);
        groups.moveRow(moved, a);
        assert.doesNotMatch(content(a.head), /朝食後|昼食後|夕食後/);
      } finally {entry.remove();}
    }
    // Reload back to lines with clean instructions and check 59->60->61 limit and period/error updates without recreating inputs.
    grid.load(lines, [], [], lines.map(() => 1));
    grid.loadInstructions([]);
    grid.refreshHeads(h.run("rxProblems")(form));
    const rpNow = grid.rps()[0], firstInput = grid.rows()[0].inputs.drug_name;
    rpNow.inputs.started_on.value = "2027-02-01"; rpNow.inputs.ended_on.value = "2027-02-14";
    rpNow.inputs.ended_on.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.match(content(rpNow.head), /2\/1〜2\/14/);
    assert.equal(grid.rows()[0].inputs.drug_name, firstInput);
    h.type(form, "", grid.rows()[0].inputs.amount); grid.refreshHeads(h.run("rxProblems")(form));
    assert.match(content(rpNow.head), /要入力1件/);
    h.type(form, "1", grid.rows()[0].inputs.amount); grid.refreshHeads(h.run("rxProblems")(form));
    assert.match(content(rpNow.head), /要入力0件/);
    while (grid.lineCount < 60) grid.appendDrug(rpNow);
    assert.equal(grid.lineCount, 60); assert.match(content(rpNow.head), /剤1・60薬/); assert.equal(rpNow.addDrug.disabled, true);
    form.remove();
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1724 checkPrepBatchEntry", checkPrepBatchEntry)),
  whenPharmacy(collected("1724 checkPrepBatchRange", checkPrepBatchRange)),
  whenPharmacy(collected("1724 checkPrepBatchBindings", checkPrepBatchBindings)),
  whenPharmacy(collected("1724 一括加工後の時点別の包装変更だけを戻す", checkPrepBatchCell)),
  whenPharmacy(collected("1724 中断後の終了日を一度だけ再計算し、失敗時は一括と時点別の変更を止める", checkPrepResumedPeriod)),
  whenPharmacy(collected("1724 checkPrepBatchStale", checkPrepBatchStale)),
  whenPharmacy(collected("1724 checkPrepEmptyMix", checkPrepEmptyMix)),
  whenPharmacy(collected("1724 checkPrepPendingPeriod", checkPrepPendingPeriod)),
  whenPharmacy(collected("1724 checkPrepRestoredPeriod", checkPrepRestoredPeriod)),
  whenPharmacy(collected("1724 checkPrepMovePeriod", checkPrepMovePeriod)),
  whenPharmacy(collected("1724 checkPrepUndoNumbering", checkPrepUndoNumbering)),
  whenPharmacy(collected("1724 checkPrepRowPeriod", checkPrepRowPeriod)),
  whenPharmacy(collected("1724 checkPrepOtherPeriod", checkPrepOtherPeriod)),
  whenPharmacy(collected("1724 checkPrepMixPeriod", checkPrepMixPeriod)),
  whenPharmacy(collected("1724 checkPrepBusyUndo", checkPrepBusyUndo)),
  whenPharmacy(collected("1724 checkPrepUnchanged", checkPrepUnchanged)),
  whenPharmacy(collected("1724 checkPrepBatchConfirmation", checkPrepBatchConfirmation)),
  whenPharmacy(collected("1724 checkPrepBatchRegister", checkPrepBatchRegister)),
  ...require("../rx_prn_interval"),
  whenPharmacy(collected("1786 checkOperationTargets", checkOperationTargets)),
  whenPharmacy(collected("1786 checkCalculatedEndDuringPrep", checkCalculatedEndDuringPrep)),
  whenPharmacy(collected("1739 checkInstructionTargets", checkInstructionTargets)),
  whenPharmacy(collected("1739 checkInstructionDiluent", checkInstructionDiluent)),
  whenPharmacy(collected("1739 checkInstructionStaleTargets", checkInstructionStaleTargets)),
  whenPharmacy(collected("1723 checkPrepServerCases", checkPrepServerCases)),
  whenPharmacy(collected("1723 checkPrepSelection", checkPrepSelection)),
  whenPharmacy(collected("1723 checkPrepGroupsAndLimits", checkPrepGroupsAndLimits)),
  whenPharmacy(collected("1723 checkLivePrepPlan", checkLivePrepPlan)),
  whenPharmacy(collected("1723 checkPrepRenumbering", checkPrepRenumbering)),
  whenPharmacy(collected("1718 checkPrepRemovalTargets", checkPrepRemovalTargets)),
  whenPharmacy(collected("1719 checkMethodLabels", checkMethodLabels)),
  whenPharmacy(collected("1719 checkFirstDoseScope1719", checkFirstDoseScope1719)),
  whenPharmacy(collected("1719 checkPartialSchedules1719", checkPartialSchedules1719)),
  whenPharmacy(collected("1719 checkLegacyPaperPreview1719", checkLegacyPaperPreview1719)),
  whenPharmacy(collected("1719 checkStoredDispensingPositions1719", checkStoredDispensingPositions1719)),
  whenPharmacy(collected("1719 日数の判定と一意に照合した行から交付差を示す", checkReviewedDays1719)),
  whenPharmacy(collected("1719 複数の処方の詳細を読み込む間は最後に選んだ訂正だけを開く", checkHistoryEditSwitch1719)),
  whenPharmacy(collected("1719 処方履歴から直すときに該当する版の交付日数だけを使う", checkHistoryDispensingDays1719)),
  whenPharmacy(collected("1719 残薬の活用記録と競合後の最新処方でも操作者に対応する交付日数を開く", checkOtherCorrections1719)),
  whenPharmacy(collected("1719 手入力処方のメモ訂正で操作者と剤形の出所を保つ", checkManualDispensingPreview1719)),
  whenPharmacy(collected("1719 checkDispensingFreshness1719", checkDispensingFreshness1719)),
  whenPharmacy(collected("1719 初回の比較ができなければ全剤の交付日数を消す", checkFirstComparison1719)),
  whenPharmacy(collected("1719 追加指示の変更と比較不能を別々に数える", checkInstructionCounts1719)),
  whenPharmacy(collected("1719 checkDispensingRecheck1719", checkDispensingRecheck1719)),
  whenPharmacy(collected("1719 checkReceiptDays1719", checkReceiptDays1719)),
  whenPharmacy(collected("1719 checkRpHeadAndComparison1719", checkRpHeadAndComparison1719)),
  whenPharmacy(collected("x12 checkPcaReconfirmation", checkPcaReconfirmation)),
  whenPharmacy(collected("x03_x15 checkPreparationTargetChanges", checkPreparationTargetChanges)),
  whenPharmacy(collected("x03_x15 checkInstructionFields", checkInstructionFields)),
  whenPharmacy(collected("1734 調剤の一覧と訂正先", checkPrepList)),
  whenPharmacy(collected("1867 checkOnetimePackaging", checkOnetimePackaging)),
  ...["initial", "new", "draft", "copy", "applied", "review", "preview", "create"].map(mode =>
    whenPharmacy(collected("1867 復旧中の包装 " + mode, () => checkOnetimeRecovery(mode)))),
  whenPharmacy(collected("1867 復元した別包の再指定と取消", () => checkRestoredPackaging(false))),
  whenPharmacy(collected("1867 復元した本人希望の包外の再指定と取消", () => checkRestoredPackaging(true))),
  whenPharmacy(collected("1867 下書きの変更ごとに包装の引継ぎを選ぶ", checkRestoredChoices)),
  whenPharmacy(collected("1867 復元した別包の補足を戻す", () => checkRestoredPackagingUndo(false))),
  whenPharmacy(collected("1867 復元した包外の補足を戻す", () => checkRestoredPackagingUndo(true))),
  whenPharmacy(collected("1867 包外の変更を戻すと指定可否が変わった組の選択も戻る", checkRestoredEligibilityUndo)),
  whenPharmacy(collected("1867 復元後に薬を選び直して別包の引継ぎを決める", () => checkRestoredProduct(false))),
  whenPharmacy(collected("1867 復元後に薬を選び直して包外の引継ぎを決める", () => checkRestoredProduct(true))),
  whenPharmacy(collected("1867 服用・投与で分けた後も残る別包を選び直す", () => checkRestoredCells(false))),
  whenPharmacy(collected("1867 写し元の印を外した後も別包を選び直す", () => checkRestoredCells(true))),
  whenPharmacy(collected("1867 印のある行を外して復元しても別包を選び直す", () => checkRestoredCells(true, true))),
  whenPharmacy(collected("1867 復元後の時点変更と希望包外の選び直し", () => checkRestoredSchedule(true))),
  whenPharmacy(collected("1867 復元後の時点変更と別包の選び直し", () => checkRestoredSchedule(false))),
  whenPharmacy(collected("1867 復元した別包と後から追加した別包を区別する", checkAddedPackaging)),
  whenPharmacy(collected("1867 服用・投与で分けた朝と夕の別包を独立して選ぶ", checkRestoredTimes)),
  whenPharmacy(collected("1867 復元後に行を外して残った別包を選び直す", () => checkRestoredMembers())),
  ...["physician", "light", "moisture", "preference"].map(reason =>
    whenPharmacy(collected("1867 包外と一包化を別々に復元する " + reason, () => checkRestoredMembers(reason)))),
  whenPharmacy(collected("1867 復元後に行を並べ替えても包装の選択状態を保つ", checkRestoredPackagingOrder)),
  whenPharmacy(collected("1426 checkPrepEntry", checkPrepEntry)),
  whenPharmacy(collected("1426 checkPrepUndoAndSupplement", checkPrepUndoAndSupplement)),
  whenPharmacy(collected("x06 checkMixDoseAndCourse", checkMixDoseAndCourse)),
  whenPharmacy(collected("checkMixDisplayNumbers", checkMixDisplayNumbers)),
  whenPharmacy(collected("x03_x15 checkComplexInstructionsUIAndDownstream", checkComplexInstructionsUIAndDownstream)),
];

module.exports.push(whenPharmacy(collected("1874 continuation cleared", () => require("../rx_carryover").checkCarryover("cleared"))));
