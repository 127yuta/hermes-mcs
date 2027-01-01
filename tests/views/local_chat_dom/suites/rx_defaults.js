"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, find, findAll, listeners, sandbox, settle} = require("../runtime");
const {rxChecked, rxElectronicLine, rxOutlookEditor, rxOutlookReply, rxWorkspaceHarness, rxPreviousRecord,
  RX_TEST_AM} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxDefaults() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord();
    const values = {packs: [{label: "指定", timings: ["morning"]}], holder: "BOX", print: ["氏名"], drugs: [
      {kind: "exclude", code_system: "mhlw_medicine", drug_code: "690000001", reason: "size", drug_name: "合成薬"},
      {kind: "exclude", code_system: "mhlw_material", drug_code: "690000002", reason: "size", drug_name: "合成材料"}]};
    const answer = {items: [{revision: 1, effective_on: "2020-01-01", values}]};
    const route = "hc/pharmacy/prep-defaults";
    for (const unreadable of [0, 1]) {
      const section = h.run("rxDefaultsSection")(1, () => true, async path => path === route ? answer :
        {items: [{kind: "prescription", date: "2020-01-03", text: "粉砕", reason: "合成理由"}], unreadable});
      await section.registerReady;
      const history = find(section, node => node.tagName === "details");
      history.open = true;
      await history.ontoggle();
      assert.match(content(history), /粉砕.*合成理由/);
      assert.equal(content(history).includes("読み取れない処方"), unreadable > 0);
      assert.match(content(history), /取得範囲を確認できません/, "keep the row even when more is missing");
    }
    h.answers["hc/pharmacy/prep-changes"] = {items: [
      {kind: "prescription", date: "2020-01-03", text: "粉砕", reason: "合成理由"}], unreadable: 1};
    const management = document.createElement("textarea");
    management.value = "記入済み";
    management.maxLength = 5;
    const evidence = h.run("planPrepChanges")(1, management);
    evidence.open = true;
    await evidence.ontoggle();
    assert.match(content(evidence), /読み取れない処方が1件/);
    assert.equal(management.value, "記入済み");
    const copy = button(evidence, "管理方法に追記");
    copy.click();
    assert.equal(management.value, "記入済み");
    management.maxLength = 200;
    copy.click();
    copy.click();
    assert.equal(management.value, "記入済み\n2020-01-03 処方 粉砕（理由 合成理由）");
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const open = async result => {
      h.answers[route] = result;
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      await settle();
      return form;
    };
    const day = (form, value = "2026-12-18") => h.type(form, value, form.querySelector('[name="issued_on"]'));
    const enter = form => button(form, "いつもの調剤方法を入れる").onclick();
    const form = await open(answer);
    day(form);
    const before = JSON.stringify(form.grid.collect());
    assert.equal(form.grid.collect().prep_groups[0].label, "包A");
    assert.equal(form.grid.collect().lines[0].pack_exclusion, "");
    assert.match(content(form), /いつもの調剤方法との差.*見本錠A/s);
    assert.equal(h.reviews.length, 0);
    h.review(() => false);
    await enter(form);
    assert.equal(JSON.stringify(form.grid.collect()), before);
    assert.ok(h.reviews.at(-1).fields.some(([k, v]) => k.includes("見本錠A") && /包A.*→.*包外/.test(v)));
    h.review(() => true);
    await enter(form);
    const draft = form.grid.collect();
    assert.equal(draft.lines[0].pack_exclusion, "size");
    assert.equal(JSON.stringify(draft.prep_groups[0].positions), "[2]");
    assert.match(draft.prep_groups[0].note, /BOX.*氏名/);
    assert.match(content(form), /見当たらない薬.*合成材料/);
    assert.equal(draft.mixes.length, 1);
    day(form, "2019-12-31");
    assert.match(content(form), /処方日が変わりました/);
    button(form, "前回の調剤方法に戻す").click();
    assert.equal(JSON.stringify(form.grid.collect()), before);
    assert.equal(form.grid.collect().prep_groups[0].label, "包A");
    assert.equal(form.grid.collect().lines[0].pack_exclusion, "");
    const same = rxPreviousRecord({instructions: [{kind: "packing", status: "confirmed", origin: {kind: "manual"},
      targets: [{scope: "group", number: 1}], value: {method: "one_pack"}}]});
    h.answers["hc/pharmacy/prescriptions"] = {items: [same], previous: [same], more: false};
    const copied = await open({items: [{...answer.items[0], values: {...values, drugs: []}}]});
    const [instruction] = copied.grid.displayRx().instructions;
    assert.equal(instruction.stale, "");
    assert.equal(instruction._needsReconfirm, true);
    assert.equal(copied.grid.collectInstructions()[0].targets[0].number, 1);
    day(copied);
    await enter(copied);
    assert.equal(copied.grid.displayRx().instructions[0].stale, "");
    button(copied, "前回の調剤方法に戻す").click();
    assert.equal(copied.grid.displayRx().instructions[0].stale, "");
    h.answers[route] = answer;
    await enter(copied);
    assert.match(content(copied), /追加指示の対象を保てない/);
    assert.equal(copied.grid.collect().prep_groups[0].label, "包A");
    // After a manual edit the offer must not overwrite it. Even a direct group rebuild
    // and its undo never redirect the stale instruction to the remaining row.
    const grid = copied.grid;
    grid.removeRow(grid.rows()[0]);
    assert.equal(grid.displayRx().instructions[0].stale, "target");
    grid.openInstruction("packing");
    const editor = grid.instructionPanel;
    const scope = editor.querySelector('[name="ix_scope"]');
    scope.value = "group";
    scope.onchange();
    const target = editor.querySelector('[name="ix_target"]');
    assert.equal(target.checked, false, "a rebuilt group needs an explicit selection");
    target.checked = true;
    target.dispatchEvent({type: "change", bubbles: true});
    editor.querySelector('[name="ix_status"]').value = "unknown";
    button(editor, "指示を反映").click();
    const checkTargets = () => {
      const [original, newRule] = h.run("rxDoseProjection")(grid.displayRx()).instructions;
      assert.equal(original.stale, "target");
      assert.equal(newRule.stale, "");
      assert.deepEqual([...newRule.positions], [1]);
    };
    checkTargets();
    await enter(copied);
    assert.match(content(copied), /今回の調剤方法を変更した/);
    checkTargets();
    const priorPlan = h.run("rxCurrentPrep")(grid);
    h.run("rxApplyPrep")(grid, h.run("rxDefaultPlan")(grid, {...values, drugs: []}));
    checkTargets();
    h.run("rxApplyPrep")(grid, priorPlan);
    checkTargets();
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    assert.match(content(await open({items: []})), /未登録/);
    assert.match(content(await open(() => {throw new Error();})), /読めません/);
    let finish;
    const pending = await open(() => new Promise(resolve => {finish = resolve;}));
    h.type(pending, "2026-12-10", pending.querySelector('[name="issued_on"]'));
    pending.listeners.pointerdown({pointerId: 1, button: 0});
    finish(answer);
    await settle();
    assert.match(content(pending), /いつもの調剤方法を読み込んでいます/);
    listeners.pointercancel.at(-1)({type: "pointercancel", pointerId: 1});
    await settle();
    assert.match(content(pending), /いつもの調剤方法との差/);
    assert.equal(pending.grid.collect().prep_groups[0].label, "包A");
    const select = previous => {
      h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
    };
    const raw = {packs: [], drugs: [], print: [], holder: "", note: "", crush_all: false};
    const empty = {items: [{revision: 2, effective_on: "2026-12-15", values: raw}]};
    // The old group label is empty and its timing is 朝. In the default 朝 is a label, with no timing restriction.
    const cross = rxPreviousRecord({rp_numbers: [1, 2, 3, 3], prep_groups: [
      {group_no: 1, kind: "one_pack", label: "", timings: ["morning"], positions: [1]},
      {group_no: 2, kind: "one_pack", label: "別の組", timings: ["morning"], positions: [2]}]});
    Object.assign(cross.lines[0], {timings: ["morning", "evening"], per_day: 2});
    cross.lines.forEach((line, i) => {line.rp_no = cross.rp_numbers[i];});
    cross.mixes[0].rp_no = 3;
    select(cross);
    const renamed = await open({items: [{...answer.items[0], values: {...raw, packs: [{label: "朝", timings: []}],
      drugs: [{...values.drugs[0], drug_code: "690000002"}]}}]});
    day(renamed);
    await enter(renamed);
    assert.ok(h.reviews.at(-1).fields.some(([k, v]) => k.includes("見本錠A") && /一包化.*朝.*→.*名前「朝」.*全時点/.test(v)));
    renamed.grid.openInstruction("packing");
    button(renamed, "前回の調剤方法に戻す").click();
    assert.match(content(renamed), /編集を閉じてから戻して/);
    button(renamed.grid.instructionPanel, "やめる").click();
    button(renamed, "前回の調剤方法に戻す").click();
    assert.deepEqual(Array.from(renamed.grid.collect().prep_groups[0].timings), ["morning"]);

    for (const kind of ["continuous_infusion", "narcotic_pca"]) {
      const injection = rxPreviousRecord({lines: [source.lines[0]], rp_numbers: [1], prep_groups: [], mixes: [],
        instructions: [{kind, status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number: 1}],
          value: {route: "continuous_sc", applied_at: "2026-12-01T12:00:05+09:00"}}]});
      select(injection);
      const recalled = await open(empty);
      assert.match(content(recalled), /前回の指示（参考）.*適用日時 2026-12-01 12:00:05\+09:00/s);
      assert.equal(recalled.grid.instructions[0].status, "unknown");
      assert.equal(recalled.grid.instructions[0].value, undefined);
      assert.equal(recalled.grid.collectInstructions()[0].value, undefined);
      assert.equal(injection.instructions[0].value.applied_at, "2026-12-01T12:00:05+09:00");
      assert.equal(recalled.grid.instructions[0]._needsReconfirm, true);
    }
    const limited = rxPreviousRecord({note: "今回のみ別包。照会で7日減。臨時3日。",
      instructions: [{kind: "packing", status: "confirmed", origin: {kind: "manual"},
        starts_on: "2026-11-20", ends_on: "2026-11-22", targets: [{scope: "line", number: 1}],
        value: {method: "separate"}}]});
    limited.lines[0].one_pack = null;
    limited.lines[0].pack_exclusion = "size";
    limited.prep_groups[0].positions = [2];
    select(limited);
    const preserved = await open(empty);
    day(preserved);
    const sameDraft = preserved.grid.collect();
    assert.equal(sameDraft.prep_groups[0].label, "包A");
    assert.equal(sameDraft.lines[0].pack_exclusion, "size");
    assert.equal(sameDraft.lines[1].one_pack, true);
    assert.equal(sameDraft.mixes.length, 1);
    assert.equal(preserved.querySelector('[name="note"]').value, "");
    assert.match(content(preserved), /前回のメモ.*今回のみ別包。照会で7日減。臨時3日。/);
    assert.match(content(preserved), /適用終了 2026-11-22/);
    const [old] = preserved.grid.collectInstructions();
    assert.equal(old.status, "unknown");
    assert.ok(!old.value && !old.starts_on && !old.ends_on);
    assert.equal(preserved.grid.instructions[0]._needsReconfirm, true);
    assert.ok(h.run("rxProblems")(preserved).some(p => p.text.includes("前回Doから引き継いだ指示")));
    await enter(preserved);
    assert.equal(JSON.stringify(preserved.grid.collect()), JSON.stringify(sameDraft));
    assert.equal(limited.instructions[0].value.method, "separate");

    for (const instructions of [[], [{kind: "packing", status: "confirmed", origin: {kind: "manual"},
      targets: [{scope: "line", number: 1}], value: {method: "separate"}}]]) {
      const prior = rxPreviousRecord({prep_groups: [], instructions});
      if (instructions.length) for (const row of prior.lines) row.one_pack = null;
      select(prior);
      for (const result of [empty, () => {throw new Error();}, answer]) {
        const kept = await open(result);
        day(kept);
        assert.equal(kept.grid.collect().lines[0].one_pack, instructions.length ? null : true);
        assert.equal(kept.grid.collectInstructions().length, instructions.length);
        assert.equal(kept.grid.collect().prep_groups.length, 0);
      }
    }
    select(source);
    const grouped = rxPreviousRecord({prep_groups: [
      {group_no: 1, kind: "separate", label: "別包", timings: ["morning"], positions: [1]},
      {group_no: 2, kind: "one_pack", label: "夕の包", timings: ["evening"], positions: [2]},
      {group_no: 3, kind: "crush", label: "", timings: [], positions: [1]}]});
    grouped.lines[0].one_pack = null;
    grouped.lines[1].timings = ["evening"];
    grouped.rp_numbers = [1, 2, 3, 3];
    grouped.lines.forEach((line, i) => {line.rp_no = grouped.rp_numbers[i];});
    grouped.mixes[0].rp_no = 3;
    select(grouped);
    const isolated = await open({items: [{...answer.items[0], values: {...raw, drugs: [values.drugs[0]]}}]});
    day(isolated);
    const unchanged = JSON.stringify(isolated.grid.collect());
    assert.match(content(isolated.querySelector(".rx-default-bar")), /見本錠A.*別包/s);
    assert.doesNotMatch(content(isolated.querySelector(".rx-default-bar")), /見本錠B/);
    await enter(isolated);
    const adjusted = isolated.grid.collect();
    assert.equal(adjusted.prep_groups[0].label, "夕の包");
    assert.equal(adjusted.prep_groups[1].kind, "crush");
    assert.equal(adjusted.mixes.length, 1);
    button(isolated, "前回の調剤方法に戻す").click();
    assert.equal(JSON.stringify(isolated.grid.collect()), unchanged);
    select(source);
    const history = await open({items: [...empty.items, ...answer.items]});
    day(history, "2026-12-14");
    assert.match(content(history), /いつもの調剤方法との差/);
    day(history, "2026-12-15");
    assert.match(content(history), /いつもの調剤方法に指定はありません/);
    day(history, "2019-12-31");
    assert.match(content(history), /未取得/);
    assert.equal(history.grid.collect().prep_groups[0].label, "包A");
    const equal = await open({items: [{...answer.items[0], values: {...raw,
      packs: [{label: "包A", timings: ["morning"]}]}}]});
    day(equal);
    assert.match(content(equal), /調剤方法に変更はありません/);

    // A Do preview can refill the dates after the defaults have been applied.
    // Restoring the previous packing must leave those dates alone.
    const dated = await open(answer);
    day(dated);
    await enter(dated);
    h.type(dated, "2026-12-19", dated.grid.rps()[0].inputs.started_on);
    await settle();
    button(dated, "前回の調剤方法に戻す").click();
    const restored = dated.grid.collect();
    assert.equal(restored.prep_groups[0].label, "包A");
    assert.equal(restored.lines[0].pack_exclusion, "");
    assert.equal(restored.lines[0].started_on, "2026-12-19");

    let reply;
    const late = () => new Promise(resolve => {reply = resolve;});
    const reverse = await open(late);
    day(reverse);
    h.answers[route] = answer;
    await enter(reverse);
    reply(empty);
    await settle();
    assert.equal(reverse.grid.collect().prep_groups[0].label, "指定");
    button(reverse, "前回の調剤方法に戻す").click();
    const changed = await open(late);
    day(changed);
    h.run("rxApplyPrep")(changed.grid, {type: "group", item: changed.grid.prep.groups[0], remove: true});
    h.run("rxApplyPrep")(changed.grid, {type: "exclude", row: changed.grid.rows()[0], reason: "light"});
    reply(answer);
    await settle();
    h.answers[route] = answer;
    await enter(changed);
    assert.equal(changed.grid.collect().lines[0].pack_exclusion, "light");
    assert.equal(changed.grid.collect().prep_groups.length, 0);
    const staff = await open(answer);
    day(staff);
    h.answers[route] = late;
    const applying = enter(staff);
    for (const actor of [2, 1]) {h.model.actor = actor; staff.refreshActorRead();}
    reply(answer);
    await applying;
    assert.equal(staff.grid.collect().prep_groups[0].label, "包A");
    assert.ok(!content(staff).includes("前回の調剤方法に戻す"));
    assert.equal(h.posts.length, 0);
    const manual = h.run("rxForm")(1, source, () => {}, {copiedFrom: {id: 7, version: 3, patient: h.patient}});
    day(manual);
    h.answers[route] = answer;
    await button(manual, "いつもの調剤方法を入れる").onclick();
    assert.equal(manual.grid.collect().lines[0].pack_exclusion, "size");
    const unknown = h.run("rxDefaultPlan")({
      rows: () => manual.grid.rows(), collect: () => ({lines: manual.grid.collect().lines.map(line =>
        ({...line, timings: [], direction: {...line.direction, code: ""}}))}),
      rpOf: () => ({directions: {selected: () => null}}),
    }, values);
    assert.ok(unknown.warnings.some(text => text.includes("区切りを決められない薬")));
    assert.ok(unknown.warnings.some(text => text.includes("写せませんでした")));
    assert.equal(h.created().length, 0);
    assert.equal(h.run("rxForm")(1, source, () => {}).querySelector(".rx-default-bar"), null);
  } finally {h.restore();}
}
const prepRoute = "hc/pharmacy/prep-defaults", historyRoute = "hc/pharmacy/prescriptions";
const copyTitle = "直近の処方から写して作る";
const prepPage = (label, version = 3) => {
  const rx = rxPreviousRecord({version, prep_groups: [{kind: "one_pack", label, timings: ["morning"], positions: [1, 2]}]});
  return {items: [rxPreviousRecord({prescription_id: 9, voided_at: 1797000000, void_kind: "other"}), rx],
    previous: [{patient_id: rx.patient_id, prescription_id: rx.prescription_id, version}], more: false, history_revision: String(version)};
};

async function checkDefaultUndo() {
  const h = rxWorkspaceHarness();
  try {
    const version = {revision: 2, effective_on: "2026-12-01"};
    const values = {packs: [{label: "朝の薬", timings: ["morning"]}], print: [], drugs: [
      {kind: "exclude", code_system: "mhlw_medicine", drug_code: "690000001", reason: "preference", note: "本人希望", drug_name: "合成薬A"},
      {kind: "crush", code_system: "mhlw_medicine", drug_code: "690000002", reason: "個別", drug_name: "合成薬B"},
    ]};
    h.answers[prepRoute] = {items: [{...version, values}]};
    for (const mode of ["keep", "undo", "auto", "retype", "clear", "timing", "source"]) {
      const source = rxPreviousRecord();
      h.answers[historyRoute] = {items: [source], previous: [source], more: false};
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      await settle();
      const grid = form.grid, rp = grid.rps()[0], start = rp.inputs.started_on;
      h.type(form, "2026-12-18", form.querySelector('[name="issued_on"]'));
      const manual = mode === "keep" || mode === "undo";
      if (manual) h.type(form, "2026-12-19", start);
      await settle();
      const snapshot = () => structuredClone(grid.collect());
      const proof = () => structuredClone(grid.defaultPrep.request()?.prep_default);
      const prior = snapshot();
      await button(form, "いつもの調剤方法を入れる").onclick();
      const adopted = snapshot(), expected = {...version, group_nos: [1, 2], exclusion_positions: [1]};
      assert.deepEqual(proof(), expected);
      grid.prepTarget("prep_groups", 1).click();
      grid.prepPanel.querySelector('[name="prep_label"]').value = "変更後";
      button(grid.prepPanel, "入力に反映").click();
      assert.deepEqual(proof(), {...expected, group_nos: [2]});
      const undo = button(grid.history.bar, "直前の包装変更を戻す");
      if (!manual) {
        const selecting = h.run("rxPrepRevision")(grid, true);
        assert.equal(selecting(), true);
        rp.applyRegularStart({on: "2026-12-18", through: "2027-01-14"}, "2026-12-17");
        assert.equal(selecting(), false, "a pending batch selection must still check the dates");
        if (mode === "retype" || mode === "clear") h.type(form, mode === "clear" ? "" : start.value, start);
        if (mode === "timing") rp.timingBoxes[0].checked = !rp.timingBoxes[0].checked;
        if (mode === "source") source.version++;
        if (mode !== "auto") {
          const edited = snapshot();
          undo.click();
          assert.deepEqual(snapshot(), edited, mode);
          assert.deepEqual(proof(), {...expected, group_nos: [2]});
          continue;
        }
      }
      // Undo fills omitted label and timing fields on the crush group.
      if (mode !== "keep") {
        undo.click();
        assert.deepEqual(snapshot(), adopted);
        assert.deepEqual(proof(), expected);
      }
      button(form, mode === "keep" ? "反映分を外す" : "前回の調剤方法に戻す").click();
      const result = snapshot();
      assert.equal(proof(), undefined);
      assert.equal(result.lines[0].pack_exclusion, "");
      if (mode !== "keep") assert.deepEqual(result, prior);
      else {
        assert.equal(result.lines[0].started_on, "2026-12-19");
        assert.deepEqual(result.prep_groups, [{...adopted.prep_groups[0], label: "変更後"}]);
      }
    }
  } finally {h.restore();}
}

async function checkDefaultDispensing(copy, recover = false) {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  const version = {revision: 2, effective_on: "2026-12-01"};
  const proof = {...version, group_nos: [], exclusion_positions: [1]};
  const source = {patient_id: 1, read_source_id: 81, version: 4, state: "pending", read_source_kind: "techo",
    dispensed_on: "2026-12-18", source_institution: "合成医院", lines: [{position: 1, drug_name: "見本錠A 5mg"}]};
  const pairs = [{source_position: 1, prescription_position: 1}];
  const link = {read_source_id: 81, expected_version: 4};
  try {
    sandbox.crypto = {randomUUID: () => "11111111-1111-4111-8111-000000000001"};
    const line = {...rxPreviousRecord().lines[0], one_pack: null};
    const prior = rxPreviousRecord({lines: [line], rp_numbers: [1], prep_groups: [], mixes: []});
    h.answers[historyRoute] = {items: [prior], previous: [prior], more: false};
    h.answers[prepRoute] = {items: [{...version, values: {packs: [], print: [], drugs: [
      {kind: "exclude", code_system: line.code_system, drug_code: line.drug_code, drug_name: line.drug_name,
        reason: "preference", note: "本人希望"}]}}]};
    h.answers["hc/pharmacy/dispensing-sources"] = {items: [source], revision: "4", more: false};
    const form = h.run("rxForm")(1, copy ? null : {...prior, prescription_id: null, period_confirmed_at: null,
      period_confirmed_by: null, issued_on: "2026-12-18", received_at: "2026-12-18T09:00",
      lines: [{...line, started_on: null, ended_on: null}]}, () => {});
    await settle();
    if (copy) {
      await form.querySelector(".rx-do").onclick();
      await settle();
      h.type(form, "2026-12-18", form.querySelector('[name="issued_on"]'));
    }
    await button(form, "いつもの調剤方法を入れる").onclick();
    const select = form.querySelector(".rx-dispensing-choice");
    select.value = "load";
    await select.onchange();
    select.value = "held-81";
    await select.onchange();
    const submit = () => form.onsubmit({preventDefault() {}});
    const previews = [], digest = "c".repeat(64);
    const invalid = recover ? [] : [{digest}, {digest, prep_default: {...proof, revision: 3}},
      {digest, prep_default: {...proof, exclusion_positions: []}}, {digest: null, prep_default: proof},
      {digest: "bad", prep_default: proof}];
    let proposal = {}, checked, stale = recover;
    h.writes["pharmacy/prescription.preview"] = body => {
      previews.push(body);
      const chosen = body.dispensing_link.pairs;
      if (chosen && stale) return {ok: false, status: 400, data: {error: "invalid_fields", fields: ["prep_default"]}};
      return rxChecked(body, {dispensing_link: {source, proposals: [], pairs: chosen || [], unmatched: [], comparisons: []},
        three_layer: {layers: {dispensed: {present: true, lines: source.lines}}},
        ...(chosen ? checked : {digest: null, ...proposal})});
    };
    const reviews = h.reviews.length;
    for (proposal of recover ? [] : [{digest}, {prep_default: proof}, {dispensing_link: null},
      {dispensing_link: {source, proposals: [], pairs, unmatched: [], comparisons: []}}]) {
      await submit();
      assert.equal(h.reviews.length, reviews);
      assert.equal(h.created().length, 0);
    }
    proposal = {};
    previews.length = 0;
    const undo = copy ? "前回の調剤方法に戻す" : "反映分を戻す";
    let failure;
    h.review(async opts => {
      const root = document.createElement("div"), accept = document.createElement("button");
      root.append(...opts.decision.evidence, opts.decision.field, accept);
      document.body.append(root);
      try {
        opts.decision.bind(accept);
        await settle();
        const box = root.querySelector('[name="pair-1-1"]');
        assert.ok(accept.disabled && !opts.collect());
        for (checked of invalid) {
          box.checked = true;
          box.onchange();
          await settle();
          assert.ok(accept.disabled && !opts.collect());
          box.checked = false;
          box.onchange();
        }
        checked = recover ? {digest} : {digest, prep_default: proof};
        box.checked = true;
        box.onchange();
        await settle();
        if (stale) {
          assert.ok(accept.disabled && !opts.collect());
          failure = content(opts.decision.field);
          return null;
        }
        assert.equal(accept.disabled, false);
        return opts.collect();
      } finally {root.remove();}
    });
    h.writes["pharmacy/prescription.create"] = ({values}) => ({ok: true, data: {
      record: {...values, prescription_id: 61, version: 1, rp_numbers: [1], entry_method: copy ? "copy" : "manual"},
      dispensing_source: {...source, version: 5, state: "linked", prescription_id: 61, prescription_version: 1}}});
    const note = () => content(form.draftSavedNote).replace(/\n/g, "");
    assert.equal(note(), RX_DRAFT_SAVED + "　一時保存の対象外　いつもの調剤方法など2項目。開き直すと入れ直しが必要。");
    await submit();
    if (recover) {
      assert.equal(h.created().length, 0);
      assert.deepEqual(previews.at(-1).prep_default, proof);
      assert.deepEqual(previews.at(-1).dispensing_link, {...link, pairs});
      assert.ok(failure.includes(undo) && failure.includes("戻る"));
      assert.ok(content(form.querySelector(".rx-next")).includes(undo));
      const target = button(form, undo);
      assert.equal(document.activeElement, target);
      assert.equal(form.grid.collect().lines[0].pack_exclusion, "preference");
      target.click();
      assert.equal(select.value, "held-81");
      assert.equal(form.grid.collect().lines[0].pack_exclusion, "");
      assert.doesNotMatch(content(form.querySelector(".rx-next")), /照合できません/);
      previews.length = 0;
      stale = false;
      await submit();
    }
    assert.equal(previews.length, 1 + invalid.length + 1);
    assert.deepEqual(previews[0].dispensing_link, link);
    for (const body of previews.slice(1)) assert.deepEqual(body.dispensing_link, {...link, pairs});
    assert.equal(h.created().length, 1);
    const sent = h.created()[0][1];
    for (const body of [...previews, sent]) assert.deepEqual(body.prep_default, recover ? undefined : proof);
    assert.deepEqual(sent.dispensing_link, {...link, pairs});
    assert.equal(sent.expected_digest, digest);
    assert.equal(sent.expected_period_digest, "9".repeat(64));
    assert.equal(sent.values.lines[0].pack_exclusion, recover ? "" : "preference");
    assert.equal(sent.values.copied_from, copy ? prior.prescription_id : undefined);
    assert.equal(note(), "下書きを一時保存済み", "the registered edition keeps both");
  } finally {
    if (crypto === undefined) delete sandbox.crypto;
    else sandbox.crypto = crypto;
    h.restore();
  }
}

async function checkAppliedDefaults() {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  const preview = "pharmacy/prescription.preview", create = "pharmacy/prescription.create";
  const version = {revision: 2, effective_on: "2026-12-01"};
  const item = {...version, values: {packs: [{label: "朝の薬", timings: ["morning"]}], print: [], drugs: [
    {kind: "exclude", code_system: "mhlw_medicine", drug_code: "690000001", reason: "size", drug_name: "合成薬"},
    {kind: "crush", code_system: "mhlw_medicine", drug_code: "690000002", reason: "合成指示", drug_name: "合成薬B"},
  ]}};
  const expected = {...version, group_nos: [1, 2], exclusion_positions: [1]};
  const open = async () => {
    const lines = rxPreviousRecord().lines.slice(0, 2).map(line => ({...line, one_pack: null, started_on: null, ended_on: null}));
    const record = rxPreviousRecord({prescription_id: null, period_confirmed_at: null, period_confirmed_by: null,
      lines, issued_on: "2026-12-18", received_at: "2026-12-18T09:00", rp_numbers: [1, 1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    return form;
  };
  const apply = form => button(form, "いつもの調剤方法を入れる").onclick();
  const submit = form => form.onsubmit({preventDefault() {}});
  const lastPreview = () => h.posts.filter(([path]) => path.endsWith(preview)).at(-1)[1];
  const echo = body => rxChecked(body, {prep_default: body.prep_default});
  const invalid = () => ({ok: false, status: 400, data: {error: "invalid_fields", fields: ["prep_default"]}});
  try {
    sandbox.crypto = {randomUUID: () => "11111111-1111-4111-8111-000000000001"};
    h.answers[prepRoute] = {items: [item]};
    const form = await open(), {grid} = form;
    const rows = h.run("rxDraftRows")(form, grid), field = form.querySelector('[name="rx_rows"]');
    const blank = field.value;
    await apply(form);
    rows.sync();
    assert.equal(field.value, blank, "the draft cannot restore unchecked defaults as manual entries");
    assert.match(content(form.querySelector(".rx-default-bar")), /第2版.*組1・2.*包外 薬1/);
    h.answers[prepRoute] = {items: [{...item, revision: 3}]};
    h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
    for (const answer of [body => rxChecked(body), body => rxChecked(body, {prep_default: {...expected, revision: 3}}),
      body => rxChecked(body, {prep_default: {...expected, group_nos: [1]}}),
      body => rxChecked(body, {prep_default: expected, digest: null}), invalid]) {
      h.writes[preview] = answer;
      await submit(form);
      assert.deepEqual(lastPreview().prep_default, expected);
      assert.equal(h.created().length, 0);
      assert.match(content(form.querySelector(".rx-next")), /いつもの調剤方法を照合できません/);
    }
    h.writes[preview] = echo;
    h.writes[create] = invalid;
    await submit(form);
    assert.deepEqual(h.created()[0][1].prep_default, expected);
    assert.equal(h.created()[0][1].expected_digest, "b".repeat(64));
    assert.equal(Object.hasOwn(h.created()[0][1].values, "prep_default"), false);
    assert.match(content(form.querySelector(".rx-next")), /いつもの調剤方法を照合できません/);
    grid.prepTarget("prep_groups", 1).click();
    grid.prepPanel.querySelector('[name="prep_label"]').value = "個別の指示";
    button(grid.prepPanel, "入力に反映").click();
    rows.sync();
    assert.match(field.value, /個別の指示/);
    assert.doesNotMatch(field.value, /合成指示|size/);
    h.flush(); await settle();
    assert.deepEqual(lastPreview().prep_default, {...expected, group_nos: [2]});
    button(grid.history.bar, "直前の包装変更を戻す").click();
    h.flush(); await settle();
    assert.deepEqual(lastPreview().prep_default, expected);
    const first = grid.rows()[0];
    grid.moveRow(first, null);
    h.flush(); await settle();
    assert.equal(lastPreview().values.lines[1].drug_code, "690000001");
    assert.deepEqual(lastPreview().prep_default, {...expected, exclusion_positions: [2]});
    const edit = plan => h.run("rxApplyPrep")(grid, plan);
    edit({type: "exclude", row: first, remove: true});
    edit({type: "exclude", row: first, reason: "size"});
    edit({type: "group", item: grid.prep.groups[0], remove: true});
    h.flush(); await settle();
    assert.deepEqual(lastPreview().prep_default, {...version, group_nos: [1], exclusion_positions: []});
    button(form, "反映分を外す").click();
    assert.equal(grid.collect().lines[1].pack_exclusion, "size");
    assert.equal(grid.collect().prep_groups.length, 0);
    await submit(form);
    assert.equal(Object.hasOwn(lastPreview(), "prep_default"), false);
    assert.equal(Object.hasOwn(h.created().at(-1)[1], "prep_default"), false);
    h.answers[prepRoute] = {items: [item]};
    const retry = await open();
    await apply(retry);
    h.writes[create] = () => ({unknown: true});
    await submit(retry);
    const sent = h.created().at(-1)[1];
    assert.ok(sent.request_key);
    assert.deepEqual(sent.prep_default, expected);
    const count = h.created().length;
    await submit(retry);
    assert.equal(h.created().length, count);
    delete h.writes[create];
    await retry.querySelector(".rx-resend").onclick();
    assert.equal(h.created().length, count + 1);
    assert.deepEqual(h.created().at(-1)[1], sent);
    h.type(retry, "訂正したメモ", retry.querySelector('[name="note"]'));
    await submit(retry);
    assert.equal(Object.hasOwn(lastPreview(), "prep_default"), false);
    assert.equal(Object.hasOwn(h.updated().at(-1)[1], "prep_default"), false);
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function checkDefaultDraft(mode) {
  const h = rxWorkspaceHarness(), crypto = sandbox.crypto;
  const copy = !["blank", "withdraw", "spare"].includes(mode);
  const version = {revision: 2, effective_on: "2026-12-01"};
  const lines = rxPreviousRecord().lines.slice(0, 2);
  const previous = mode === "mix" ? rxPreviousRecord() : rxPreviousRecord({lines, rp_numbers: [1, 1], mixes: []});
  const manual = {...previous, prescription_id: null, issued_on: "2026-12-18", received_at: "2026-12-18T09:00",
    period_confirmed_at: null, period_confirmed_by: null, prep_groups: [],
    lines: lines.map(line => ({...line, one_pack: null, started_on: null, ended_on: null}))};
  const open = async () => {
    const form = h.run("rxForm")(1, copy ? null : manual, () => {});
    await settle();
    if (copy) {
      await form.querySelector(".rx-do").onclick();
      await settle();
      h.type(form, "2026-12-18", form.querySelector('[name="issued_on"]'));
    }
    const rows = h.run("rxDraftRows")(form, form.grid);
    return {form, grid: form.grid, rows, field: form.querySelector('[name="rx_rows"]')};
  };
  const apply = form => button(form, "いつもの調剤方法を入れる").onclick();
  try {
    sandbox.crypto = {randomUUID: () => "11111111-1111-4111-8111-000000000001"};
    h.answers[historyRoute] = {items: [previous], previous: [previous], more: false};
    h.answers[prepRoute] = {items: [{...version, values: {packs: [{label: "朝の薬", timings: ["morning"]}], print: [],
      drugs: mode === "withdraw" ? [{kind: "crush", code_system: lines[1].code_system, drug_code: lines[1].drug_code,
        drug_name: lines[1].drug_name, reason: "合成指示"}] : []}}]};
    const {form, grid, rows, field} = await open();
    const added = mode === "spare" && grid.insertRow(grid.rps()[0], null, null, manual.lines[0]);
    await apply(form);
    assert.equal(grid.collect().prep_groups[0].label, "朝の薬");
    if (added) {
      for (const input of [...Object.values(added.inputs), ...Object.values(added.more)]) h.type(form, "", input);
      assert.equal(grid.defaultPrep.request(), undefined);
      const before = h.posts.length;
      h.flush(); await settle();
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.created().length, 0, "clearing the last field must not submit a partial default as manual");
      assert.ok(!h.posts.slice(before).some(([path]) => path.endsWith(".preview")));
      assert.ok(grid.needsName(added));
      button(form, "反映分を外す").click();
      assert.equal(grid.needsName(added), false);
      return;
    }
    if (!copy) {
      h.type(form, "", grid.rows()[0].inputs.drug_name);
      if (mode === "withdraw") {
        assert.deepEqual(structuredClone(grid.defaultPrep.request().prep_default.group_nos), [2]);
        button(form, "反映分を外す").click();
        assert.equal(grid.prep.groups.length, 0);
        assert.ok(grid.rows().every(row => !row.line.one_pack));
        return;
      }
      assert.equal(grid.defaultPrep.request(), undefined);
      assert.equal(button(form, "反映分を外す").hidden, false);
    } else if (mode === "edit") {
      grid.prepTarget("prep_groups", 1).click();
      grid.prepPanel.querySelector('[name="prep_label"]').value = "手直し";
      button(grid.prepPanel, "入力に反映").click();
    }
    const rp = grid.rps()[0];
    if (mode === "empty") rp.addDrug.click();
    if (mode === "extra") grid.insertRow(rp, null, grid.rows()[0], {...manual.lines[0], drug_name: "別の薬", drug_code: "690000003"});
    if (mode === "days") h.type(form, "21", rp.inputs.days);
    if (mode === "start") h.type(form, "2026-12-19", rp.inputs.started_on);
    if (mode === "usage") {
      h.type(form, "朝食後に服用", rp.inputs.usage);
      button(form, "前回の調剤方法に戻す").click();
      assert.equal(grid.collect().prep_groups[0].label, "朝の薬");
      rp.directions.close();
    }
    if (mode === "move") grid.moveRow(grid.rows()[0], null);
    if (mode === "product") h.type(form, "別の製品", grid.rows()[0].inputs.drug_name);
    if (mode === "code") h.type(form, "690000003", grid.rows()[0].inputs.drug_code);
    if (mode === "interval") h.type(form, "2", rp.inputs.interval_days);
    if (mode === "timing") {
      for (const box of rp.timingBoxes) box.checked = box.name === "timing-evening";
      grid.edited();
    }
    if (mode === "deleted") grid.removeRow(grid.rows()[0]);
    await settle();
    rows.sync();
    const saved = field.value;
    if (["product", "code", "interval", "timing", "deleted"].includes(mode)) {
      assert.doesNotMatch(saved, /包A/);
      assert.ok(!grid.defaultPrep.withdrawal().groups.some(group => group.label === "包A"));
      return;
    }
    const restored = await open();
    assert.ok(restored.field.draftAccept(saved));
    restored.field.value = saved;
    restored.field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
    await settle();
    const draft = restored.grid;
    assert.equal(draft.defaultPrep.request(), undefined);
    if (copy) {
      assert.equal(draft.collect().prep_groups[0]?.label, mode === "edit" ? "手直し" : "包A");
      assert.deepEqual(structuredClone(draft.collect().mixes), structuredClone(grid.collect().mixes));
      if (mode !== "edit") {
        button(form, "前回の調剤方法に戻す").click();
        for (const input of [grid, draft]) {
          const {lines, prep_groups} = input.collect();
          assert.deepEqual([...prep_groups[0].positions], mode === "extra" ? [2, 3] : [1, 2]);
          assert.equal(prep_groups[0].label, "包A");
          assert.ok(prep_groups[0].positions.every(position => lines[position - 1].one_pack));
          if (mode === "empty") assert.equal(input.rows().length, 3);
          if (mode === "extra") assert.equal(lines[0].one_pack, null);
          if (mode === "days") assert.equal(lines[0].days, 21);
          if (mode === "start") assert.equal(lines[0].started_on, "2026-12-19");
          if (mode === "usage") assert.equal(lines[0].usage, "朝食後に服用");
          if (mode === "move") assert.equal(lines[0].drug_code, "690000002");
        }
      }
      await apply(restored.form);
      if (mode === "edit") {
        assert.equal(draft.collect().prep_groups[0].label, "手直し");
        assert.match(content(restored.form), /今回の調剤方法を変更したため/);
      } else {
        assert.equal(draft.collect().prep_groups[0].label, "朝の薬");
        assert.deepEqual(structuredClone(draft.defaultPrep.request().prep_default), {...version, group_nos: [1], exclusion_positions: []});
      }
      return;
    }
    const row = draft.rows()[0];
    assert.equal(row.inputs.drug_name.value, "");
    h.type(restored.form, lines[0].drug_name, row.inputs.drug_name);
    button(row, "候補にない薬").click();
    for (const key of ["code_system", "drug_code"]) h.type(restored.form, lines[0][key], row.inputs[key]);
    row.amountCheck.click();
    await restored.form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
    for (const body of [h.posts.findLast(([path]) => path.endsWith(".preview"))[1], h.created()[0][1]]) {
      assert.equal(body.prep_default, undefined);
      assert.equal(body.values.prep_groups.length, 0);
      assert.equal(body.values.lines.length, 2);
      assert.ok(body.values.lines.every(line => !line.one_pack));
    }
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

async function openDefaultCopy(h) {
  const form = h.run("rxForm")(1, null, () => {});
  await settle();
  await form.querySelector(".rx-do").onclick();
  await settle();
  h.type(form, "2026-12-18", form.querySelector('[name="issued_on"]'));
  return {form, grid: form.grid, rows: h.run("rxDraftRows")(form, form.grid), field: form.querySelector('[name="rx_rows"]')};
}

async function checkIndependentGroups(mode) {
  const h = rxWorkspaceHarness();
  const source = rxPreviousRecord({mixes: [], rp_numbers: [1, 1, 2]});
  const partial = mode === "removePart", removing = mode === "remove" || partial, before = mode === "before";
  if (partial) source.rp_numbers.push(2);
  else source.lines.length = 3;
  for (const line of source.lines.slice(2)) Object.assign(line, {mix_no: null, mixing: null});
  const timed = ["rename", "clear", "slot"].includes(mode);
  const packs = [{label: "朝の薬", timings: ["morning"]}];
  if (timed) {
    for (const line of source.lines.slice(0, 2)) {
      Object.assign(line, {per_day: 2, timings: ["morning", "evening"], usage: "１日２回朝夕食後　服用"});
      line.direction.code = "1012040400000000";
    }
    source.prep_groups.push({...source.prep_groups[0], group_no: 2, label: "包B", timings: ["evening"]});
    packs.push({label: "夕の薬", timings: ["evening"]});
  }
  source.prep_groups.push({group_no: source.prep_groups.length + 1, kind: "separate", label: "外用", timings: [],
    positions: partial ? [3, 4] : [3]});
  const apply = form => button(form, "いつもの調剤方法を入れる").onclick();
  try {
    h.answers[historyRoute] = {items: [source], previous: [source], more: false};
    h.answers[prepRoute] = {items: [{revision: 2, effective_on: "2026-12-01", values: {packs, drugs: [], print: []}}]};
    const {form, grid, rows, field} = await openDefaultCopy(h);
    if (before) grid.removeRow(grid.rows()[0]);
    await apply(form);
    assert.equal(grid.collect().prep_groups[0].label, "朝の薬");
    if (removing) grid.removeRow(grid.rows()[2]);
    else if (mode === "clear") h.run("rxApplyPrep")(grid, {type: "group", item: grid.prep.groups[1], remove: true});
    else if (mode === "slot") {
      const rp = grid.rps()[0];
      h.type(form, "朝食後に服用", rp.inputs.usage);
      rp.directions.close();
      h.type(form, "1", rp.inputs.per_day);
      for (const box of rp.timingBoxes) box.checked = box.name === "timing-morning";
      grid.edited();
    }
    else if (!before) {
      grid.prepTarget("prep_groups", 2).click();
      grid.prepPanel.querySelector('[name="prep_label"]').value = "手直し";
      button(grid.prepPanel, "入力に反映").click();
    }
    await settle();
    assert.deepEqual([...grid.defaultPrep.request().prep_default.group_nos], mode === "slot" ? [1, 2] : [1]);
    rows.sync();
    const restored = await openDefaultCopy(h);
    assert.ok(restored.field.draftAccept(field.value));
    restored.field.value = field.value;
    restored.field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
    await settle();
    form.querySelector(".rx-default-bar").querySelector("button").click();
    for (const target of [form, restored.form]) {
      const {lines, prep_groups} = target.grid.collect();
      assert.equal(target.grid.defaultPrep.request(), undefined);
      assert.equal(lines.length, mode === "remove" || before ? 2 : 3);
      assert.ok(lines.slice(0, before ? 1 : 2).every(line => line.one_pack));
      if (before) assert.equal(lines[0].drug_code, "690000002");
      const expected = ["包A"];
      if (mode === "rename" || mode === "outside") expected.push("手直し");
      if (timed || partial || before) expected.push("外用");
      if (partial) {
        assert.equal(lines[2].drug_code, "690000004");
        assert.deepEqual([...prep_groups[1].positions], [3]);
      }
      assert.deepEqual(Array.from(prep_groups, group => group.label), expected);
      assert.deepEqual([...prep_groups[0].positions], before ? [1] : [1, 2]);
      assert.deepEqual([...prep_groups[0].timings], ["morning"]);
      await apply(target);
      if (removing || before) assert.equal(target.grid.collect().prep_groups[0].label, "朝の薬");
      else assert.deepEqual(Array.from(target.grid.collect().prep_groups, group => group.label), expected);
    }
  } finally {h.restore();}
}

async function checkDefaultCapacity(count, remove = false) {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord({mixes: [], instructions: []});
    const extras = source.lines.slice(2).map(line => ({...line, mixing: null, mix_no: null}));
    const packs = [{label: "朝の薬", timings: ["morning"]}];
    if (remove) {
      packs.push({label: "夕の薬", timings: ["evening"]});
      for (const [index, line] of extras.entries()) Object.assign(line, source.lines[0], {
        drug_name: "夕の錠剤" + index, drug_code: String(690000041 + index), one_pack: null, rp_no: 2,
        timings: ["evening"], usage: "１日１回夕食後　服用", direction: {...source.lines[0].direction, code: "1011040000000000"}});
    }
    source.lines = Array.from({length: count}, (_, i) => ({...source.lines[0], drug_name: "見本錠" + i,
      drug_code: String(690000011 + i)}));
    source.prep_groups = source.lines.map((_, i) => ({...source.prep_groups[0],
      group_no: i + 1, label: "包" + (i + 1), positions: [i + 1]}));
    source.rp_numbers = [...source.lines.map(() => 1), 2, 2];
    source.lines.push(...extras);
    h.answers[historyRoute] = {items: [source], previous: [source], more: false};
    h.answers[prepRoute] = {items: [{revision: 2, effective_on: "2026-12-01",
      values: {packs, drugs: [], print: []}}]};
    const {form, grid, rows, field} = await openDefaultCopy(h);
    await button(form, "いつもの調剤方法を入れる").onclick();
    assert.equal(grid.collect().prep_groups.length, remove ? 2 : 1);
    const panel = grid.prepPanel;
    const add = row => {
      grid.openPrep("group", row);
      panel.querySelector('[name="prep_kind"]').value = "separate";
      panel.querySelector('[name="prep_label"]').value = "手直し";
      button(panel, "入力に反映").click();
    };
    const expected = source.prep_groups.map(group => group.label);
    if (count === 19) {
      add(grid.rows().at(-2));
      assert.ok(panel.hidden);
      expected.push("手直し");
    }
    const last = grid.rows().at(-1);
    if (remove) {
      grid.removeRow(last);
      assert.ok(grid.rows().includes(last));
      assert.match(content(form), /20組.*1組/);
    } else {
      add(last);
      assert.ok(!panel.hidden);
      assert.match(content(panel), /20組.*1組/);
      assert.equal(panel.querySelector('[name="prep_label"]').value, "手直し");
      button(panel, "やめる").click();
      const proposal = grid.packagingOperation(grid.readSelection(), "origin",
        {type: "group", method: "separate", timings: null}, null, last);
      assert.ok(!proposal.allowed && !proposal.plan.ready);
      assert.match(proposal.reason, /20組.*1組/);
    }
    assert.deepEqual([...grid.defaultPrep.request().prep_default.group_nos], remove ? [1, 2] : [1]);
    rows.sync();
    const restored = await openDefaultCopy(h);
    assert.ok(restored.field.draftAccept(field.value));
    restored.field.value = field.value;
    restored.field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
    await settle();
    form.querySelector(".rx-default-bar").querySelector("button").click();
    for (const target of [grid, restored.grid]) {
      const {lines, prep_groups} = target.collect();
      assert.deepEqual(Array.from(prep_groups, group => group.label), expected);
      assert.deepEqual(Array.from(prep_groups, group => [...group.positions]), expected.map((_, i) => [i + 1]));
      assert.ok(lines.slice(0, count).every(line => line.one_pack));
      assert.equal(target.defaultPrep.request(), undefined);
    }
  } finally {h.restore();}
}

async function checkDefaultMembership() {
  const h = rxWorkspaceHarness();
  try {
    const version = {revision: 3, effective_on: "2026-12-01"};
    const item = {...version, values: {packs: [{label: "朝の薬", timings: ["morning"]}], print: [], drugs: [
      {kind: "crush", code_system: "mhlw_medicine", drug_code: "690000002", reason: "別の処理", drug_name: "合成薬B"}]}};
    const source = rxPreviousRecord();
    const open = async () => {
      const form = h.run("rxForm")(1, source, () => {}, {copiedFrom: {id: 7, version: 3, patient: h.patient}});
      await settle();
      h.type(form, "2026-12-18", form.querySelector('[name="issued_on"]'));
      return form;
    };
    const apply = form => button(form, "いつもの調剤方法を入れる").onclick();
    const check = async (form, groups) => {
      const sent = h.posts.length;
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {prep_default: body.prep_default});
      h.flush(); await settle();
      const request = h.posts.slice(sent).filter(([path]) => path.endsWith(".preview")).at(-1)?.[1];
      assert.ok(request, content(form.querySelector(".rx-next")) + content(form.querySelector(".form-problems")));
      assert.equal(request.expected_source_version, 3);
      assert.equal(request.values.copied_from, 7);
      assert.deepEqual(request.prep_default, {...version, group_nos: groups, exclusion_positions: []});
      assert.equal(form.grid.collect().prep_groups.length, 2);
    };
    h.answers[prepRoute] = {items: [item]};
    const form = await open(), {grid} = form;
    await apply(form);
    await check(form, [1, 2]);
    h.answers[historyRoute] = {items: [source], previous: [source], more: false};
    const previous = button(form, "反映分を戻す");
    for (const actor of [2, 1]) {h.model.actor = actor; form.refreshActorRead();}
    previous.click();
    form.entryVisibility(true);
    form.entryVisibility(false);
    await settle();
    h.type(form, "保持するメモ", form.querySelector('[name="note"]'));
    await check(form, [1, 2]);
    grid.removeRow(grid.rows()[0]);
    await check(form, [2]);
    grid.undo();
    await check(form, [1, 2]);
    const unchanged = await open();
    h.answers[prepRoute] = {items: [{...item, values: {...item.values, packs: [{label: "包A", timings: ["morning"]}]}}]};
    await apply(unchanged);
    await check(unchanged, [2]);
    const legacy = await open();
    h.answers[prepRoute] = {items: [{...item, revision: undefined}]};
    await apply(legacy);
    assert.match(content(legacy), /調剤方法の版を確認できません/);
    const held = await open();
    h.answers[prepRoute] = {items: [item]};
    h.review(() => {source.version++; return true;});
    await apply(held);
    assert.equal(held.grid.collect().prep_groups[0].label, "包A");
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function withPrepRegister(test) {
  const h = rxWorkspaceHarness();
  const saved = {drawPatientData: sandbox.drawPatientData, registerSection: sandbox.registerSection};
  const root = document.createElement("div");
  document.body.append(root);
  try {
    const reload = {};
    sandbox.registerSection = (title, fill, add) => saved.registerSection(title, (box, again, ...args) => {
      reload[title] = again;
      return fill(box, again, ...args);
    }, add);
    sandbox.drawPatientData = (data, {patientId, current}) => {
      const register = h.run("registerView")(patientId, data, current);
      root.replaceChildren(register);
      return find(register, node => node.dataset?.registerSection === "prescriptions");
    };
    const open = async () => {
      const section = await h.run("drawPatient")(1, "edit", () => true);
      await settle();
      return section;
    };
    const state = {page: prepPage("合成の初回"), support: ["pack", "calendar"], params: {patient: "1", offset: "0", previous: "1"}};
    h.answers["hc/patient"] = params => ({mcs: {project_id: null}, team: [], candidates: [], history: [], absences: [],
      patient: {...h.patient, conditions: [], keypersons: [], ...(params.profile === "1" ? {profile: {support: state.support}} : {})},
      register: state.page ? {"pharmacy/prescriptions": {params: state.params, data: state.page}} : {}});
    h.answers[prepRoute] = {items: []};
    await test({h, open, state, reload, reads: path => h.reads.filter(([route]) => route === path).map(([, params]) => params)});
  } finally {
    root.remove();
    Object.assign(sandbox, saved);
    h.restore();
  }
}

const changesRoute = "hc/pharmacy/prep-changes";
const prepHistory = section => find(section, node => node.tagName === "details" && node.firstChild?.textContent === "調剤方法の変更履歴");
const toggleHistory = (history, open) => {history.open = open; return history.ontoggle();};
const changesPage = (count, more = false, unreadable = 0) => ({more, unreadable,
  items: Array.from({length: count}, (_, i) => ({kind: "default", date: "2026-11-19", revision: count - i,
    text: "合成変更" + (count - i), reason: "合成理由"}))});

async function checkPrepHistoryCoverage() {
  await withPrepRegister(async ({h, open, reads}) => {
    h.model.readOnly = true;
    const section = await open(), history = prepHistory(section);
    assert.deepEqual(reads(changesRoute), []);
    const show = async data => {
      const before = reads(changesRoute).length;
      if (history.open) await toggleHistory(history, false);
      h.answers[changesRoute] = data;
      await toggleHistory(history, true);
      assert.equal(reads(changesRoute).length, before + 1);
      assert.deepEqual(reads(changesRoute).at(-1), {patient_id: 1});
      return content(history);
    };
    const empty = changesPage(0);
    assert.match(await show(empty), /全期間で変更の記録はありません/);
    const unreadable = await show(changesPage(0, false, 1));
    assert.match(unreadable, /読み取れない処方が1件/);
    assert.doesNotMatch(unreadable, /変更の記録はありません/);
    const exact = await show(changesPage(20));
    assert.match(exact, /全期間.*新しい順に20件まで/);
    assert.doesNotMatch(exact, /ほかにも/);
    const extra = await show(changesPage(20, true, 1));
    assert.match(extra, /読み取れない処方が1件/);
    assert.match(extra, /全期間の新しい20件.*ほかにも記録があります/);
    assert.equal((extra.match(/合成変更/g) || []).length, 20);
    assert.match(extra, /2026-11-19　いつもの調剤方法　合成変更20　合成理由[\s\S]*合成変更1　合成理由/);
    for (const page of [{items: [], more: false}, {items: [], unreadable: 0}, {...empty, more: true}, {...empty, unreadable: -1}]) {
      const text = await show(page);
      assert.match(text, /取得範囲を確認できません/);
      assert.doesNotMatch(text, /変更の記録はありません|ほかにも/);
    }
    for (const page of [undefined, null, {}, {items: {}}, {items: [null]}]) {
      const text = await show(page);
      assert.match(text, /変更の履歴を読めませんでした/);
      assert.doesNotMatch(text, /変更の記録はありません/);
      assert.ok(button(history, "もう一度読み込む"));
    }
    const before = reads(changesRoute).length;
    h.answers[changesRoute] = changesPage(1);
    await button(history, "もう一度読み込む").onclick();
    assert.equal(reads(changesRoute).length, before + 1);
    assert.match(content(history), /合成変更1/);
    assert.equal(history.querySelector(".read-problem"), null);
    assert.equal(button(section, "新しく作る"), null);
    assert.equal(button(section, copyTitle), null);
    assert.deepEqual(h.posts, []);
  });
}

// Each toggle is delivered explicitly. The fake DOM does not dispatch it on assignment to open.
async function checkPrepHistoryResponses() {
  const h = rxWorkspaceHarness(), root = document.createElement("div");
  document.body.append(root);
  const delayed = [];
  h.answers[prepRoute] = {items: []};
  h.answers[changesRoute] = () => new Promise((resolve, reject) => delayed.push({resolve, reject}));
  const mount = async (current = () => true) => {
    const section = h.run("rxDefaultsSection")(1, current, h.run("registerReader")({}), {...h.patient, profile: {support: []}});
    root.append(section);
    await section.registerReady;
    return prepHistory(section);
  };
  const start = (history, retry = false) => {
    const done = retry ? button(history, "もう一度読み込む").onclick() : toggleHistory(history, true);
    assert.equal(delayed.length, 1, "one read on open or retry, none on close");
    const {resolve, reject} = delayed.shift();
    return async page => {
      if (page) resolve(page); else reject(new Error("合成の読取失敗"));
      await done;
    };
  };
  const rows = history => findAll(history, node => node.tagName === "p" && node.textContent.includes("合成変更"));
  const old = changesPage(1), latest = changesPage(20, true);
  try {
    const history = await mount(), other = await mount();
    for (const newer of [latest, null]) for (const older of [old, null]) {
      const first = start(history);
      await toggleHistory(history, false);
      await start(history)(newer);
      const result = () => newer ? rows(history)[0] : history.querySelector(".read-problem");
      const shown = result();
      assert.ok(shown);
      if (newer) assert.match(shown.textContent, /合成変更20/);
      else assert.ok(button(shown, "もう一度読み込む"));
      await first(older);
      assert.equal(rows(history).length, newer ? 20 : 0);
      assert.equal(Boolean(button(history, "もう一度読み込む")), !newer);
      assert.ok(result() === shown, "even identical errors must keep the current retry control");
      await toggleHistory(history, false);
    }
    const reads = () => h.reads.filter(([path]) => path === changesRoute).length;
    assert.equal(reads(), 4 * 2, "only the two openings in each race read the history");
    const before = reads();
    await start(history)(null);
    const retry = start(history, true), independent = start(other);
    await toggleHistory(history, false);
    await start(history)(latest);
    await independent(old);
    await retry(null);
    assert.equal(rows(history).length, 20);
    assert.equal(history.querySelector(".read-problem"), null);
    assert.equal(rows(other).length, 1);
    assert.equal(reads() - before, 4, "open, retry, reopen and one independent read");

    // Check both sides of a toggle event and a new scope that still contains the same patient.
    let current = true;
    const invalidate = {
      closed: d => toggleHistory(d, false),
      closing: d => {d.open = false;},
      reopening: async d => {await toggleHistory(d, false); d.open = true;},
      screen: () => {current = false;},
      removed: d => d.remove(),
      actor: () => {h.model.actor = 2;},
      patient: () => {h.model.patient = 2;},
      scope: () => Object.assign(h.model, {scope: "assigned", scopeResolved: {patients: [1], projects: []}}),
      readOnly: () => {h.model.readOnly = true;},
    };
    for (const [change, move] of Object.entries(invalidate)) {
      current = true;
      const d = await mount(() => current), finish = start(d);
      await move(d);
      await finish(old);
      assert.equal(rows(d).length, 0, change);
      assert.equal(d.querySelector(".read-problem"), null, change);
      Object.assign(h.model, {actor: 1, patient: 1, scope: "all", scopeResolved: null, readOnly: false});
    }
    assert.deepEqual(delayed, []);
    assert.deepEqual(h.posts, []);
  } finally {root.remove(); h.restore();}
}

async function checkPrepRegisterReferences() {
  await withPrepRegister(async ({open, reads, state}) => {
    const first = await open();
    assert.match(content(first), /プロフィールの服薬支援（参考）　一包化・カレンダー/);
    assert.deepEqual(reads("hc/patient"), [{patient: 1, register: "1", register_entry: "all", profile: "1", actor: 1}]);
    assert.deepEqual(reads(historyRoute), []);
    assert.deepEqual(reads(prepRoute), [{patient_id: 1}]);
    button(first, copyTitle).click();
    assert.equal(first.querySelector('[name="pack_label"]').value, "合成の初回");
    state.page = prepPage("合成の再表示", 4);
    state.support = ["box", "crush"];
    const next = await open();
    assert.match(content(next), /BOX・粉砕/);
    button(next, copyTitle).click();
    assert.equal(next.querySelector('[name="pack_label"]').value, "合成の再表示");
    assert.equal(reads("hc/patient").length, 2);
    assert.equal(reads(historyRoute).length, 0);
  });
}

async function checkPrepRegisterMissingPage() {
  await withPrepRegister(async ({h, open, state, reads}) => {
    state.params.patient = "2";
    h.answers[historyRoute] = prepPage("合成の別取得");
    const section = await open();
    assert.deepEqual(reads(historyRoute), [{patient: 1, offset: 0, previous: "1"}]);
    button(section, copyTitle).click();
    assert.equal(section.querySelector('[name="pack_label"]').value, "合成の別取得");
    state.page = null;
    h.answers[historyRoute] = {items: [rxPreviousRecord({patient_id: 2})], previous: []};
    const wrong = await open();
    assert.equal(button(wrong, copyTitle), null);
    assert.match(content(wrong), /処方の記録を読み込めませんでした/);
    assert.equal(reads(historyRoute).length, 2);
  });
}

async function checkPrepRegisterHistoryUpdates() {
  await withPrepRegister(async ({h, open, reload, reads}) => {
    const section = await open();
    const pending = [];
    h.answers[historyRoute] = () => new Promise(resolve => pending.push(resolve));
    const older = reload["処方"](), newer = reload["処方"]();
    assert.equal(button(section, copyTitle), null, "the previous page is no longer a source during refresh");
    pending[1](prepPage("合成の訂正後", 5));
    await newer;
    pending[0](prepPage("合成の旧版", 4));
    await older;
    button(section, copyTitle).click();
    const label = section.querySelector('[name="pack_label"]');
    assert.equal(label.value, "合成の訂正後");
    h.type(label.closest("form"), "合成の書きかけ", label);
    h.answers[historyRoute] = {items: [], previous: [], more: false};
    await reload["処方"]();
    assert.equal(section.querySelector('[name="pack_label"]').value, "合成の書きかけ");
    assert.ok(button(section, "直近の処方の表示を更新する"));
    await button(section, "直近の処方の表示を更新する").onclick();
    assert.equal(button(section, copyTitle), null);
    assert.equal(reads(historyRoute).length, 3);
  });
}

async function checkPrepRegisterMissingTarget() {
  await withPrepRegister(async ({h, open, state, reload, reads}) => {
    const page = prepPage("合成の対象不明");
    const source = page.items[1];
    source.unreadable_targets = ["instructions.1.targets"];
    page.items.push(rxPreviousRecord({prescription_id: 6}));
    page.previous = [];
    const blocked = section => {
      assert.equal(button(section, copyTitle), null);
      assert.match(content(section), /直近の処方からは写せません。指示の対象の薬を特定できません。原本を確認してください/);
      assert.ok(button(section, "新しく作る"));
    };
    h.answers[historyRoute] = page;
    for (const refresh of [true, false]) {
      const section = await open();
      const copy = button(section, copyTitle);
      copy.click();
      const label = section.querySelector('[name="pack_label"]');
      h.type(label.closest("form"), "合成の書きかけ", label);
      copy.click();
      await reload["処方"]();
      copy.click();
      assert.equal(section.querySelector('[name="pack_label"]').value, "合成の書きかけ");
      if (refresh) await button(section, "直近の処方の表示を更新する").onclick();
      else {
        await button(label.closest(".hc-adder"), "取り消す").onclick();
        copy.click();
      }
      blocked(section);
    }
    assert.equal(reads(historyRoute).length, 2, "never fall through to an older, readable prescription");
    state.page.previous[0].unreadable_targets = true;
    blocked(await open());
    delete state.page.previous[0].unreadable_targets;
    state.page.items.pop();
    state.page.more = true;
    h.answers[historyRoute] = {items: [source], more: false, history_revision: state.page.history_revision};
    blocked(await open());
    assert.deepEqual(reads(historyRoute).at(-1), {patient: 1, id: 7, revision: "1"});
    assert.deepEqual(h.posts, []);
  });
}

async function checkPrepRegisterOmittedSource() {
  await withPrepRegister(async ({h, state, open, reads}) => {
    const {items, previous, history_revision} = state.page;
    const prior = items[1];
    const omitted = rxPreviousRecord({prescription_id: 8, institution: "合成別院", unreadable_targets: ["instructions.1.targets"]});
    const voided = Array.from({length: 20}, (_, i) => ({...items[0], prescription_id: 40 - i}));
    h.answers[historyRoute] = {items: [prior], more: false, history_revision};
    for (const page of [{items: voided, previous, more: true}, {items: voided, previous: [], more: true},
      {items: [omitted, prior], previous, more: false}]) {
      state.page = {...page, history_revision, previous_omitted: "latest"};
      const section = await open();
      assert.equal(reads(historyRoute).length, 0, "never look up an older hospital in place of the omitted latest prescription");
      assert.ok(!button(section, copyTitle) && button(section, "新しく作る"));
      assert.match(content(section), /直近の処方からは写せません。指示の対象の薬を特定できません。原本を確認してください/);
      assert.doesNotMatch(content(section), /直近の処方を確認できません/);
    }
    // A different source was omitted. The latest prescription is still available, even off page one.
    for (const first of [[prior, omitted], voided]) {
      state.page = {items: first, previous, more: first === voided, history_revision, previous_omitted: "other"};
      const section = await open();
      button(section, copyTitle).click();
      assert.equal(section.querySelector('[name="pack_label"]').value, "合成の初回");
    }
    assert.deepEqual(reads(historyRoute), [{patient: 1, id: 7, revision: "1"}]);
    assert.deepEqual(h.posts, []);
  });
}

async function checkPrepRegisterOlderSource() {
  await withPrepRegister(async ({h, state, open, reads}) => {
    const latest = state.page.items.pop();
    state.page.more = true;
    h.answers[historyRoute] = {items: [latest], more: false, history_revision: state.page.history_revision};
    const page = await open();
    assert.deepEqual(reads(historyRoute), [{patient: 1, id: 7, revision: "1"}], "only this lookup verifies the first page's revision");
    button(page, copyTitle).click();
    assert.equal(page.querySelector('[name="pack_label"]').value, "合成の初回");
    for (const changed of [{version: 4}, {patient_id: 2}, {prescription_id: 8}, {voided_at: 1797000000}]) {
      h.answers[historyRoute] = {items: [{...latest, ...changed}], more: false, history_revision: state.page.history_revision};
      const wrong = await open();
      assert.equal(button(wrong, copyTitle), null);
      assert.match(content(wrong), /直近の処方を確認できません/);
    }
    const before = reads(historyRoute).length;
    h.answers[prepRoute] = {items: [{revision: 1, effective_on: "2026-11-19", values: {packs: [], drugs: [], print: [], holder: "BOX"}}]};
    const registered = await open();
    assert.equal(reads(historyRoute).length, before, "an existing default never needs an older source");
    assert.equal(button(registered, copyTitle), null);
    assert.doesNotMatch(content(registered), /プロフィールの服薬支援/);
  });
}

async function checkPrepRegisterOlderSourceRevision() {
  await withPrepRegister(async ({h, state, open, reads}) => {
    const latest = state.page.items.pop();
    state.page.more = true;
    for (const revision of [undefined, "4"]) {
      let failed = false;
      h.answers[historyRoute] = ({id}) => {
        if (id) return {items: [latest], more: false, history_revision: revision};
        if (!failed) {
          failed = true;
          throw new Error("合成の一時失敗");
        }
        return prepPage("新しい処方", 4);
      };
      const section = await open();
      assert.equal(button(section, copyTitle), null);
      const warning = find(section, node => node.matches(".read-problem") && /先頭から表示を更新し/.test(content(node)));
      assert.ok(warning, "the visible prescription alone cannot establish whether a newer one arrived");
      await button(warning, "もう一度読み込む").onclick();
      await settle();
      assert.equal(button(section, copyTitle), null);
      const retry = find(section, node => node.matches(".read-problem") && /先頭から表示を更新し/.test(content(node)));
      assert.ok(retry, "a failed first-page refresh must keep a local retry");
      await button(retry, "もう一度読み込む").onclick();
      await settle();
      assert.deepEqual(reads(historyRoute).at(-1), {patient: 1, offset: 0, previous: "1"});
      button(section, copyTitle).click();
      assert.equal(section.querySelector('[name="pack_label"]').value, "新しい処方");
    }
  });
}

async function checkPrepRegisterPaginationDuringRefresh() {
  await withPrepRegister(async ({h, state, open, reload}) => {
    state.page.more = true;
    const section = await open();
    let finish;
    h.answers[historyRoute] = ({offset}) => offset ? {items: [], history_revision: "4", more: false}
      : new Promise(resolve => {finish = resolve;});
    const reading = reload["処方"]();
    await button(section, "以前の処方を表示").onclick();
    assert.match(content(section), /表示中に履歴が変わりました/);
    finish(prepPage("合成の最新", 4));
    await reading;
    assert.ok(button(section, copyTitle), "an old page must not cancel the new first page");
    button(section, copyTitle).click();
    assert.equal(section.querySelector('[name="pack_label"]').value, "合成の最新");
  });
}

async function checkPrepRegisterScope() {
  await withPrepRegister(async ({h, open, reads}) => {
    h.model.readOnly = true;
    const readOnly = await open();
    assert.match(content(readOnly), /プロフィールの服薬支援/);
    assert.equal(button(readOnly, copyTitle), null);
    assert.equal(button(readOnly, "新しく作る"), null);
    h.model.readOnly = false;
    let finish;
    h.answers[prepRoute] = () => new Promise(resolve => {finish = resolve;});
    const pending = await open();
    h.model.actor = 2;
    finish({items: []});
    await settle();
    assert.equal(button(pending, copyTitle), null);
    assert.doesNotMatch(content(pending), /プロフィールの服薬支援/);
    h.model.meta.modules = [];
    await open();
    assert.deepEqual(reads("hc/patient").at(-1), {patient: 1, register: "1", actor: 2});
  });
}

async function checkPrepRegisterProfileFallback() {
  await withPrepRegister(async ({h, open, reads}) => {
    const primary = h.answers["hc/patient"];
    let fallback = {patient: {...h.patient, profile: {support: ["suspension"]}}};
    h.answers["hc/patient"] = params => params.register ? primary({patient: 1}) : fallback;
    const section = await open();
    assert.deepEqual(reads("hc/patient")[1], {patient: 1, profile: "1"});
    assert.match(content(section), /服薬支援（参考）　簡易懸濁/);
    fallback = {patient: {patient_id: 2, profile: {support: ["suspension"]}}};
    const wrong = await open();
    assert.doesNotMatch(content(wrong), /服薬支援（参考）/);
    assert.match(content(wrong), /服薬支援を読み込めません/);
    fallback = {patient: {patient_id: 1}, clinical_restricted: true};
    const denied = await open();
    assert.equal(button(denied, copyTitle), null);
    assert.equal(button(denied, "新しく作る"), null);
  });
}

// The register stays mounted when the operator changes with no draft, or when the first operator is selected.
async function changePrepActor(h, section, actor) {
  h.model.actor = actor;
  for (const control of findAll(section, node => node.classList.contains("actor-restricted") || node.matches(".actor-restricted"))) {
    control.refreshActor();
  }
  await settle();
}

async function checkPrepRegisterChangesActor() {
  await withPrepRegister(async ({h, open, state, reads}) => {
    h.model.staff.push({staff_id: 2, name: "合成 二郎", active: true, qualifications: ["core.clerk"]});
    h.writes["pharmacy/prep-default.save"] = body => {
      const record = {patient_id: 1, revision: body.expected_revision + 1, effective_on: body.effective_on, values: body.values};
      h.answers[prepRoute] = {items: [record]};
      return {ok: true, data: {record}};
    };
    const save = async (section, expectedActor, reason) => {
      const form = button(section, "いつもの調剤方法を保存").closest("form");
      h.type(form, reason, form.querySelector('[name="reason"]'));
      const before = h.posts.length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.posts.length, before + 1, reason);
      assert.equal(h.posts.at(-1)[1].actor, expectedActor);
    };
    const section = await open();
    await changePrepActor(h, section, 2);
    button(section, copyTitle).click();
    assert.ok(section.querySelector('[name="pack_label"]'), "the new operator can copy the shown prescription");
    await save(section, 2, "合成の写し");
    await changePrepActor(h, section, 1);
    button(section, "変更する").click();
    await save(section, 1, "合成の変更");
    h.model.actor = null;
    h.answers[prepRoute] = {items: []};
    const latest = state.page.items.pop();
    state.page.more = true;
    let finish;
    h.answers[historyRoute] = () => new Promise(resolve => {finish = resolve;});
    const unselected = await open();
    button(unselected, "新しく作る").click();
    const note = unselected.querySelector(".rx-prep-editor").querySelector('[name="note"]');
    h.type(note.closest("form"), "選択前の合成入力", note);
    const history = prepHistory(unselected);
    let oldChanges;
    h.answers[changesRoute] = () => new Promise(resolve => {oldChanges = resolve;});
    const reading = toggleHistory(history, true);
    h.answers[changesRoute] = changesPage(20);
    h.answers[historyRoute] = {items: [latest], more: false, history_revision: "4"};
    await changePrepActor(h, unselected, 2);
    oldChanges(changesPage(1));
    await reading;
    assert.equal(reads(changesRoute).length, 2);
    assert.match(content(history), /合成変更20/);
    finish({items: [latest], more: false, history_revision: state.page.history_revision});
    await settle();
    assert.equal(button(unselected, copyTitle), null, "the old lookup cannot replace the new operator's result");
    assert.match(content(unselected), /先頭から表示を更新し/);
    assert.ok(unselected.contains(note));
    await save(unselected, 2, "合成の新規");
    assert.equal(h.posts.at(-1)[1].values.note, "選択前の合成入力");
  });
}

async function checkPrepRegisterPendingActorChange() {
  await withPrepRegister(async ({h, open}) => {
    let finish;
    h.answers[prepRoute] = () => new Promise(resolve => {finish = resolve;});
    const pending = await open();
    h.answers[prepRoute] = {items: []};
    await changePrepActor(h, pending, 2);
    finish({items: [{revision: 1, effective_on: "2026-11-19", values: {packs: [], drugs: [], print: [], note: "合成の旧応答"}}]});
    await settle();
    assert.doesNotMatch(content(pending), /合成の旧応答/);
    assert.ok(button(pending, copyTitle));
    button(pending, "新しく作る").click();
    const form = button(pending, "いつもの調剤方法を保存").closest("form");
    h.review(() => {h.model.actor = 1; return true;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.equal(h.posts.length, 0, "a review does not carry over to a different operator");
    h.model.actor = 2;
    h.model.scope = "assigned";
    h.model.scopeResolved = {patients: [1], projects: []};
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1, "a different scope cannot use the previous form even for the same patient");
    assert.equal(h.posts.length, 0);
  });
}

async function checkNextRegularRetirement() {
  const h = rxWorkspaceHarness();
  try {
    const {form, node, toggle, open, grid} = await rxOutlookEditor(h);
    let finish;
    h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve => {
      finish = () => resolve(rxChecked(body, {next_regular_outlook: rxOutlookReply(body)}));
    });
    const before = open();
    const first = finish;
    toggle();
    const after = open();
    first();
    await before;
    assert.doesNotMatch(content(node), /一包化が候補/);
    finish();
    await after;
    assert.match(content(node), /一包化が候補/);
    h.answers["hc/pharmacy/prep-defaults"] = {items: []};
    await form.querySelector(".rx-default-bar").apply();
    assert.ok(!node.open);
    const updated = open();
    finish();
    await updated;
    assert.match(content(node), /一包化が候補/);
    form.refreshDispensing();
    assert.ok(!node.open);
    const stale = open();
    h.type(form, "2", grid.rows()[0].inputs.amount);
    finish();
    await stale;
    assert.doesNotMatch(content(node), /一包化が候補/);
    assert.equal(grid.rows()[0].inputs.amount.value, "2");
    // Restore the valid dose before requesting the next read. The single dose is still 1.
    h.type(form, "1", grid.rows()[0].inputs.amount);
    const note = form.querySelector('[name="note"]');
    h.type(form, "未保存の合成メモ", note);
    const pendingCount = h.posts.length;
    const interrupted = open();
    assert.equal(h.posts.length, pendingCount + 1);
    form.entryVisibility(true);
    finish();
    await interrupted;
    assert.doesNotMatch(content(node), /見本錠/);
    form.entryVisibility(false);
    await settle();
    const returnedCount = h.posts.length;
    const other = open();
    assert.equal(h.posts.length, returnedCount + 1);
    h.model.patient = 2;
    finish();
    await other;
    assert.doesNotMatch(content(node), /見本錠/);
    assert.equal(note.value, "未保存の合成メモ");
    assert.equal(h.posts.filter(([path]) => !path.endsWith(".preview")).length, 0);
  } finally {h.restore();}
}

// 用法欄に時点がないQRの行で、職員が全時点の包装を消したときの扱い。サーバーは正式な用法から時点を1つに決めて
// 候補を返すことがある。その許可済みの候補を合成し、時点の保護は plan_read_carryover と同じ条件で判定する。
async function checkClearedUntimedPacking(mode, route = "paper_qr") {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const previous = rxPreviousRecord(), timing = mode === "narrow-other" ? "evening" : "morning";
    const lines = [1, 2].map(n => rxElectronicLine("合成錠" + n, {drug_code: String(690000000 + n),
      selection_digest: "f".repeat(64), timings: mode === "known" ? ["morning"] : []}));
    const record = {issued_on: "2026-12-18", institution: previous.institution, department: previous.department,
      prescriber: previous.prescriber, prescription_kind: "", lines, prep_groups: [], product_units: {"1": "錠", "2": "錠"},
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}};
    const calls = [], book = route === "techo_qr";
    h.writes["pharmacy/prescription.preview"] = async body => {
      const request = body.read_carryover;
      if (request) calls.push(request);
      const kept = [1, 2].flatMap(position => {
        const packing = request?.protected?.[position]?.packing;
        const origin = typeof packing === "string" ? packing : packing?.[timing];
        return origin ? [{scope: "group", position, category: "packing", current_origin: origin, timing}] : [];
      });
      const reply = rxChecked(body, {previous, comparison_state: "ok", ...(request?.preview && {read_carryover: {
        candidate_digest: "d".repeat(64), conflicts: kept,
        continuation: [1, 2].map(position => ({position, previous_position: position, eligible: true})),
        proposals: {prep_groups: kept.length ? [] :
          [{kind: "one_pack", positions: [1, 2], timings: [timing], previous_group_no: 1}],
        pack_exclusions: [], processing_candidates: []}}})});
      if (route === "paper_qr") reply.data.header.issued_on_basis = "rx_51";
      if (book) Object.assign(reply.data, {digest: null, dispensing_link: {
        source: {read_source_id: null, version: null, state: "preview", read_source_kind: "techo",
          dispensed_on: record.issued_on, lines: lines.map((v, i) => ({...v, position: i + 1}))},
        pairs: [], unmatched: [], comparisons: [], proposals: []}});
      return reply;
    };
    const read = {record, read_id: "scan-A", source_kind: book ? "techo" : "rx", source_version: book ? "08" : "11",
      date_basis: book ? "dispensed" : "issued", dispensed_on: book ? record.issued_on : null, checks: []};
    const options = route === "manual" ? {} : {read, canEnterRead: () => true,
      ...(book && {dispensingLink: {read_id: read.read_id}})};
    const form = h.run("rxForm")(1, record, () => {}, options), {grid} = form;
    if (book) h.type(form, record.issued_on, form.querySelector('[name="issued_on"]'));
    const kind = form.querySelector('[name="prescription_kind"]');
    const tick = async () => {await settle(); h.flush(); await settle();};
    const pack = async (item, change, label = "入力に反映") => {
      if (item) grid.prepTarget("prep_groups", grid.prep.groups.indexOf(item) + 1).click();
      else grid.openPrep("group", grid.rows()[0]);
      change?.(grid.prepPanel);
      button(grid.prepPanel, label).click();
      await tick();
    };
    const all = field => {for (const box of findAll(field, node => node.name === "prep_member")) box.checked = true;};
    const packing = () => calls.at(-1).protected;
    const cleared = {morning: "cleared", noon: "cleared", evening: "cleared", bedtime: "cleared", waking: "cleared"};
    const blank = () => {
      if (mode !== "known") assert.ok(grid.collect().lines.every(line => !line.timings.length), "the time fields are not filled in");
    };
    const packed = () => Array.from(grid.prep.groups, ({kind, timings, keys}) => ({kind, timings: [...timings], keys: [...keys]}));
    await tick();
    blank();
    await pack(null, all);
    assert.deepEqual(packed().map(item => [item.timings.length, item.keys.length]), [[0, 2]]);
    const [group] = grid.prep.groups;
    const undo = async () => {
      button(grid.history.bar, "直前の包装変更を戻す").click();
      await tick();
    };
    if (mode === "undo-add") await undo();
    else if (mode === "part") await pack(group, panel => {
      findAll(panel, node => node.name === "prep_member")[1].checked = false;
    });
    else if (mode.startsWith("narrow")) await pack(group, panel => {
      findAll(panel, node => node.name === "prep_timing" && node.value === "morning")[0].checked = true;
    });
    else await pack(group, null, "まとめを外す");
    if (mode.startsWith("undo-remove")) await undo();
    if (mode === "again") await pack(null, all);
    const timed = mode === "timed" || mode === "undo-remove-timed";
    if (timed) {
      const [box] = grid.rps()[0].timingBoxes;
      box.checked = true;
      h.type(form, box.value, box);
      await tick();
    } else blank();
    // 戻した後は、行に入れた時点だけを消した扱いにする。戻す前の「全時点の消去」を残さない。
    if (mode === "undo-remove-timed") await pack(grid.prep.groups[0], null, "まとめを外す");
    const before = packed();

    button(form, book ? "定期（前回の続き）にする" : "定期（前回の続き）").click();
    await tick();
    assert.equal(kind.value, "regular");
    assert.equal(calls.at(-1).entry_route, route);
    if (mode === "undo-add") {
      assert.deepEqual(packing(), {}, "undoing a mistaken entry is not a removal");
      assert.deepEqual(packed().map(item => item.timings), [["morning"]]);
      // 自動分を外しても、手で消した記録にはしない。
      button(form, "調剤の自動分を外す").click();
      await tick();
      assert.equal(grid.prep.groups.length, 0);
      h.type(form, "", kind);
      await tick();
      assert.deepEqual(packing(), {});
      blank();
      return;
    }
    assert.deepEqual(packed(), before, mode + ": the removed packing is not proposed again");
    assert.equal(grid.readCarry.request(), null);
    const expected = {
      remove: [cleared, cleared], timed: [cleared, cleared], part: ["manual", cleared],
      narrow: Array(2).fill({...cleared, morning: "manual"}), "narrow-other": Array(2).fill({...cleared, morning: "manual"}),
      "undo-remove": ["manual", "manual"], again: ["manual", "manual"],
      known: Array(2).fill({morning: "cleared"}), "undo-remove-timed": Array(2).fill({morning: "cleared"}),
    }[mode];
    assert.deepEqual([1, 2].map(position => packing()[position]?.packing), expected);
    assert.match(content(grid.readCarry.bar), (timed || mode === "remove" || mode === "known") ? /朝　消去済み/ : /引き継がない内容/);
    if (!timed) blank();
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

// 一時保存の案内は、開き直すと失われる項目だけを、その状態のときだけ示す（保存する中身は変えない）。
const RX_DRAFT_SAVED = "一時保存済み（未登録）";
const RX_DRAFT_REMOVED = "　開き直して「定期（前回の続き）」を選ぶと、外した一包化・包外が再び入ることがあります。";
async function checkRestoredCorrection() {
  const h = rxWorkspaceHarness({pharmacist: true}), {editorDrafts} = h.model, crypto = sandbox.crypto;
  try {
    h.model.editorDrafts = true;
    sandbox.crypto = {subtle: {digest: async () => new Uint8Array(32)}};
    const source = rxPreviousRecord(), {group_no, kind, positions, timings} = source.prep_groups[0];
    const onetime = {prescription_id: 7, version: 3, binding: "a".repeat(64), digest: "b".repeat(64),
      normal: null, targets: [{group_no, kind, positions, timings}]};
    const record = {...source, lines: source.lines.slice(0, 2), rp_numbers: [1, 1], mixes: [], onetime,
      medication_changes: [{relation: "care_transfer", position: 1, starts_on: "2026-11-25",
        timings: [], confirmation: "confirmed", evidence: "pharmacist"}]};
    h.writes["editor-draft"] = () => ({ok: true, data: {version: "a".repeat(64), value: '[[0,"合成の復元メモ"]]'}});
    const form = h.run("rxForm")(1, record, () => assert.fail("no registration"));
    document.body.append(form);
    // The stub DOM needs the draft selector and attribute checks for this header-only draft.
    const memo = form.querySelector('[name="note"]'), query = form.querySelectorAll.bind(form), matches = form.matches.bind(form);
    form.querySelectorAll = selector => selector.includes("select:not([multiple])") ? [memo] : query(selector);
    form.matches = selector => selector === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : matches(selector);
    Object.defineProperty(memo, "options", {value: undefined});
    memo.hasAttribute = name => memo.getAttribute(name) !== null;
    memo.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    await settle();
    await button(form, "下書きを復元").onclick();
    assert.equal(memo.value, "合成の復元メモ");
    const notice = () => {
      const node = form.querySelector(".editor-draft");
      assert.ok(!node.hidden);
      assert.match(content(node), /一時保存した項目を復元しました/);
      return content(node);
    };
    const registered = /印は登録済みの第3版.*薬ごとの変更は、登録済みの第3版/s;
    assert.match(notice(), registered);
    for (const [remove, undo] of [["「今回だけ」をすべて解除", "解除を取り消す"], ["この変更を撤回", "変更1の撤回を取り消す"]]) {
      if (remove === "この変更を撤回") form.grid.medication.targets()[0].click();
      button(form, remove).click();
      assert.match(notice(), /未保存/);
      assert.doesNotMatch(notice(), /登録済みの第3版/);
      button(form, undo).click();
      assert.match(notice(), registered);
      assert.doesNotMatch(notice(), /未保存/);
    }
    assert.deepEqual(h.posts.filter(([path]) => path.endsWith("/editor-draft")).map(([, body]) => body.op), ["read", "read"]);
    assert.equal(h.updated().length, 0);
  } finally {
    h.model.editorDrafts = editorDrafts;
    sandbox.crypto = crypto;
    h.restore();
  }
}
async function checkDraftLimits(mode) {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  const note = form => content(form.draftSavedNote).replace(/\n/g, "");
  const tick = async () => {await settle(); h.flush(); await settle();};
  const apply = (form, plan) => h.run("rxApplyPrep")(form.grid, plan);
  try {
    sandbox.crypto = {randomUUID: () => "11111111-1111-4111-8111-000000000001"};
    const previous = rxPreviousRecord();
    const two = (extra = {}) => ({...previous, prescription_id: null, rp_numbers: [1, 1], lines: previous.lines.slice(0, 2),
      mixes: [], instructions: [], ...extra});
    const schedule = {kind: "schedule", status: "unknown", targets: [{scope: "line", number: 1}], timings: ["morning"],
      origin: {kind: "manual"}};
    if (mode === "once") {
      const form = h.run("rxForm")(1, two(), () => {}), {grid} = form;
      await tick();
      assert.equal(note(form), RX_DRAFT_SAVED, "an untouched entry names nothing");
      grid.prepTarget("prep_groups", 1).click();
      grid.prepPanel.querySelector('[name="prep_kind"]').value = "separate";
      button(grid.prepPanel, "入力に反映").click();
      await tick();
      assert.equal(note(form), RX_DRAFT_SAVED, "a saved group is not lost");
      button(grid.legend, "今回だけ").click();
      assert.equal(note(form), RX_DRAFT_SAVED + "　一時保存の対象外　「今回だけ」1項目。開き直すと入れ直しが必要。");
      button(grid.legend, "印を外す").click();
      assert.equal(note(form), RX_DRAFT_SAVED);
      return;
    }
    if (mode === "default") {
      h.answers[historyRoute] = {items: [previous], previous: [previous], more: false};
      h.answers[prepRoute] = {items: [{revision: 2, effective_on: "2026-12-01",
        values: {packs: [{label: "朝の薬", timings: ["morning"]}], drugs: [], print: []}}]};
      const {form} = await openDefaultCopy(h);
      assert.equal(note(form), RX_DRAFT_SAVED, "the copied instructions can be copied again");
      await button(form, "いつもの調剤方法を入れる").onclick();
      assert.equal(note(form), RX_DRAFT_SAVED + "　一時保存の対象外　いつもの調剤方法1項目。開き直すと入れ直しが必要。");
      form.querySelector(".rx-default-bar").querySelector("button").click();
      assert.equal(note(form), RX_DRAFT_SAVED);
      await button(form, "いつもの調剤方法を入れる").onclick();
      let checked;
      h.writes["pharmacy/prescription.preview"] = body => {
        const reply = rxChecked(body, body.prep_default ? {digest: "c".repeat(64), prep_default: body.prep_default} : {});
        checked = reply.data;
        return reply;
      };
      h.writes["pharmacy/prescription.create"] = ({values, ...body}) => ({ok: true, data: {record: {...checked, ...checked.header,
        prescription_kind: values.prescription_kind, prescription_id: 50, version: 1, patient_id: 1, rp_numbers: [1, 1],
        copied_from: values.copied_from, ...(values.regular_copy && {copy_origin: {kind: "previous_do", source_version: body.expected_source_version}}),
        ...(body.confirm_periods && {period_confirmed_by: 1, period_confirmed_at: 1000})}}});
      await form.onsubmit({preventDefault() {}});
      await tick();
      assert.equal(h.created().length, 1, content(form));
      assert.match(content(form.querySelector(".rx-entry-state")), /第1版/);
      assert.equal(note(form), "下書きを一時保存済み", "the registered edition keeps the instructions");
      return;
    }
    if (mode === "added") {
      const form = h.run("rxForm")(1, two(), () => {}), {grid} = form;
      grid.instructions.push({...schedule, _scope: "line", _keys: [grid.rows()[0].dataset.key], _rps: [], _preps: []});
      grid.prepEdited();
      assert.equal(note(form), RX_DRAFT_SAVED + "　一時保存の対象外　追加指示1項目。開き直すと入れ直しが必要。");
      grid.instructions.pop();
      grid.prepEdited();
      assert.equal(note(form), RX_DRAFT_SAVED);
      return;
    }
    if (mode === "clear") {
      const {group_no, kind, positions, timings} = previous.prep_groups[0];
      const onetime = {prescription_id: 7, version: 3, binding: "a".repeat(64), digest: "b".repeat(64),
        normal: null, targets: [{group_no, kind, positions, timings}]};
      const form = h.run("rxForm")(1, two({prescription_id: 7, version: 3, onetime}), () => {});
      await tick();
      assert.match(form.draftRestoredNote.textContent, /「今回だけ」の印は登録済みの第3版の内容です。/);
      const saved = "下書きを一時保存済み";
      assert.equal(note(form), saved);
      button(form.grid.legend, "「今回だけ」をすべて解除").click();
      assert.ok(form.grid.onetime.request().onetime.clear);
      assert.equal(note(form), saved + "　一時保存の対象外　「今回だけ」1項目。開き直すと入れ直しが必要。");
      assert.doesNotMatch(form.draftRestoredNote.textContent, /印は登録済み/);
      assert.match(form.draftRestoredNote.textContent, /未保存/);
      button(form.grid.legend, "解除を取り消す").click();
      assert.equal(note(form), saved);
      assert.match(form.draftRestoredNote.textContent, /印は登録済みの第3版/);
      assert.equal(h.updated().length, 0);
      return;
    }
    if (mode === "registered") {
      const medication = {relation: "new", role: "new", position: 1, timings: []};
      const record = {...two({instructions: [schedule], medication_changes: [medication]}), prescription_id: 7, version: 3, patient_id: 1};
      const form = h.run("rxForm")(1, record, () => {}), {grid} = form;
      await tick();
      const saved = "下書きを一時保存済み";
      assert.equal(note(form), saved, "registered instructions come back with the prescription");
      assert.match(form.draftRestoredNote.textContent, /表示中の追加指示と薬ごとの変更は、登録済みの第3版の内容です。/);
      assert.doesNotMatch(form.draftRestoredNote.textContent, /いつもの調剤方法/, "a correction has no defaults to lose");
      grid.moveRow(grid.rows()[0], null);
      assert.equal(note(form), saved, "a new row order is not a changed instruction");
      const [item] = grid.instructions.splice(0, 1);
      grid.prepEdited();
      assert.equal(note(form), saved + "　一時保存の対象外　追加指示1項目。開き直すと入れ直しが必要。");
      assert.doesNotMatch(form.draftRestoredNote.textContent, /表示中の追加指示/);
      assert.match(form.draftRestoredNote.textContent, /未保存/);
      grid.instructions.push(item);
      grid.prepEdited();
      assert.equal(note(form), saved);
      grid.medication.load({...record, medication_changes: []});
      grid.changed();
      assert.equal(note(form), saved + "　一時保存の対象外　薬ごとの変更1項目。開き直すと入れ直しが必要。");
      assert.doesNotMatch(form.draftRestoredNote.textContent, /登録済みの第3版/);
      assert.match(form.draftRestoredNote.textContent, /未保存/);
      return;
    }
    // 前回と照合できる入力。手入力だけが下書きを使う。
    const lines = [1, 2].map(n => rxElectronicLine("合成錠" + n, {drug_code: String(690000000 + n),
      selection_digest: "f".repeat(64), timings: ["morning"]}));
    const record = {issued_on: "2026-12-18", institution: previous.institution, department: previous.department,
      prescriber: previous.prescriber, prescription_kind: "", lines, prep_groups: [], product_units: {"1": "錠", "2": "錠"},
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}};
    let checked;
    h.writes["pharmacy/prescription.preview"] = async body => {
      const request = body.read_carryover, known = request?.protected?.[1]?.packing;
      const first = mode === "first" || body.values.institution === "別の合成医院";
      const reply = rxChecked(body, {previous: first ? null : previous, comparison_state: first ? "none" : "ok",
        ...(request?.preview && {read_carryover: {candidate_digest: "d".repeat(64), conflicts: [],
          continuation: [1, 2].map(position => ({position, previous_position: position, eligible: true})),
          proposals: {prep_groups: known ? [] : [{kind: "one_pack", positions: [1, 2], timings: ["morning"], previous_group_no: 1}],
            pack_exclusions: [], processing_candidates: []}}})});
      if (body.read) reply.data.header.issued_on_basis = "rx_51";
      checked = reply.data;
      return reply;
    };
    const registered = body => ({ok: true, data: {record: {...checked, ...checked.header, prescription_kind: body.values.prescription_kind,
      prescription_id: 50, version: 1, patient_id: 1,
      ...(body.confirm_periods && {period_confirmed_by: 1, period_confirmed_at: 1000}),
      ...(body.read && {entry_method: "read", dispensed_on: null, read_source_kind: "rx", read_source_version: "11", rp_numbers: [1]})}}});
    const options = mode === "scan" ? {canEnterRead: () => true, origin: {kind: "read", label: "処方せんQR"},
      read: {record, read_id: "scan-A", source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null, checks: []}} : {};
    const form = h.run("rxForm")(1, record, () => {}, options), {grid} = form;
    const kind = form.querySelector('[name="prescription_kind"]'), state = () => content(form.querySelector(".rx-entry-state"));
    await tick();
    const group = {kind: "one_pack", timings: ["morning"], label: "", note: ""};
    const pack = () => apply(form, {type: "group", rows: grid.rows(), values: {...group}});
    const unpack = () => apply(form, {type: "group", item: grid.prep.groups[0], remove: true});
    pack();
    assert.equal(note(form), RX_DRAFT_SAVED);
    if (mode === "restored") {
      unpack();
      form.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
      await tick();
      assert.doesNotMatch(content(grid.readCarry.bar), /下書きに戻す前/, "nothing to check until packing is filled");
      h.type(form, "", kind);
      // 開き直した画面には、外した記録が無い。
      apply(form, {type: "defaults", groups: [], marks: new Map()});
      const fresh = h.run("rxForm")(1, record, () => {});
      await tick();
      fresh.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
      await tick();
      button(fresh, "定期（前回の続き）").click();
      await tick();
      assert.equal(fresh.grid.prep.groups.length, 1);
      assert.match(content(fresh.grid.readCarry.bar), /下書きに戻す前に外した調剤方法も入ることがあります。原本で確認してください。/);
      assert.equal(note(fresh), RX_DRAFT_SAVED + "　一時保存の対象外　前回からの調剤方法1項目。開き直すと入れ直しが必要。");
      // 登録した調剤方法は、開き直しても登録済みの版から読める。
      const kept = h.run("rxForm")(1, record, () => {});
      await tick();
      button(kept, "定期（前回の続き）").click();
      await tick();
      assert.equal(note(kept), RX_DRAFT_SAVED + "　一時保存の対象外　前回からの調剤方法1項目。開き直すと入れ直しが必要。");
      h.writes["pharmacy/prescription.create"] = registered;
      await kept.onsubmit({preventDefault() {}});
      await tick();
      assert.equal(h.created().length, 1);
      assert.match(content(kept.querySelector(".rx-entry-state")), /第1版/);
      assert.equal(note(kept), "下書きを一時保存済み");
      button(fresh, "調剤の自動分を外す").click();
      await tick();
      assert.doesNotMatch(content(fresh.grid.readCarry.bar), /下書きに戻す前/);
      assert.equal(note(fresh), RX_DRAFT_SAVED);
      assert.equal(h.created().length, 1, "restoring and continuing register nothing by themselves");
      return;
    }
    unpack();
    await tick();
    if (mode === "scan") {
      assert.match(state(), /^未登録（一時保存なし）$/);
      assert.equal(form.querySelector('[name="rx_rows"]'), null);
      assert.equal(form.dataset.draftBound, undefined);
      assert.equal(note(form), RX_DRAFT_SAVED, "a scan has no draft to describe");
      h.writes["pharmacy/prescription.create"] = registered;
      await form.onsubmit({preventDefault() {}});
      await tick();
      assert.equal(h.created().length, 1);
      assert.match(state(), /第1版/);
      h.type(form, "訂正中の合成メモ", form.querySelector('[name="note"]'));
      assert.match(state(), /・変更は未保存$/, "a registered scan uses the normal correction draft");
      return;
    }
    assert.match(state(), /^未登録$/);
    if (mode === "first") {
      assert.equal(note(form), RX_DRAFT_SAVED, "without a comparable prescription nothing can come back");
      return;
    }
    assert.equal(note(form), RX_DRAFT_SAVED + RX_DRAFT_REMOVED);
    if (mode === "press") {
      // 押している間は案内の行数を変えず、離した後に最新の内容へ更新する。
      form.dispatchEvent({type: "pointerdown", bubbles: true, isPrimary: true, button: 0, pointerId: 4, target: form});
      pack();
      assert.equal(note(form), RX_DRAFT_SAVED + RX_DRAFT_REMOVED, "the form below must not move under the pointer");
      for (const listener of listeners.pointerup || []) listener({type: "pointerup", pointerId: 4});
      await tick();
      assert.equal(note(form), RX_DRAFT_SAVED);
      return;
    }
    // 前回との照合より先に外した場合も、照合が終わった時点で案内する。
    const early = h.run("rxForm")(1, record, () => {});
    apply(early, {type: "group", rows: early.grid.rows(), values: {...group}});
    apply(early, {type: "group", item: early.grid.prep.groups[0], remove: true});
    assert.equal(note(early), RX_DRAFT_SAVED);
    await tick();
    assert.equal(note(early), RX_DRAFT_SAVED + RX_DRAFT_REMOVED);
    pack();
    assert.equal(note(form), RX_DRAFT_SAVED, "a manual replacement is saved");
    button(grid.history.bar, "直前の包装変更を戻す")?.click();
    apply(form, {type: "group", item: grid.prep.groups[0], remove: true});
    assert.equal(note(form), RX_DRAFT_SAVED + RX_DRAFT_REMOVED);
    h.type(form, "temporary", kind);
    assert.equal(note(form), RX_DRAFT_SAVED, "a temporary prescription does not continue the previous one");
    h.type(form, "", kind);
    await tick();
    assert.equal(note(form), RX_DRAFT_SAVED + RX_DRAFT_REMOVED);
    if (mode === "removed") {
      const clinic = form.querySelector('[name="institution"]');
      h.type(form, "別の合成医院", clinic);
      await tick();
      assert.equal(note(form), RX_DRAFT_SAVED, "no continuation at the new institution");
      h.type(form, previous.institution, clinic);
      await tick();
      assert.equal(note(form), RX_DRAFT_SAVED + RX_DRAFT_REMOVED);
    }
    // 登録結果が不明な間は、入れ直しを促さない。
    h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
    await form.onsubmit({preventDefault() {}});
    await tick();
    assert.equal(h.created().length, 1);
    assert.match(state(), /登録結果が不明/);
    assert.equal(note(form), "下書きを一時保存済み");
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.created().length, 1);
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    h.restore();
  }
}

module.exports = [checkRxDefaults, checkRestoredCorrection, checkPrepHistoryCoverage, checkPrepHistoryResponses,
  checkPrepRegisterReferences, checkPrepRegisterMissingPage,
  checkPrepRegisterHistoryUpdates, checkPrepRegisterMissingTarget, checkPrepRegisterOmittedSource,
  checkPrepRegisterOlderSource, checkPrepRegisterOlderSourceRevision,
  checkPrepRegisterPaginationDuringRefresh, checkPrepRegisterScope, checkPrepRegisterProfileFallback,
  checkPrepRegisterChangesActor, checkPrepRegisterPendingActorChange]
  .map(test => whenPharmacy(collected("1426 " + test.name, test)));

module.exports.push(whenPharmacy(collected("1750 checkDefaultUndo", checkDefaultUndo)));
module.exports.push(whenPharmacy(collected("1750 checkDefaultMembership", checkDefaultMembership)));
module.exports.push(whenPharmacy(collected("1750 capacity remove", () => checkDefaultCapacity(20, true))));
for (const count of [19, 20]) {
  module.exports.push(whenPharmacy(collected("1750 capacity " + count, () => checkDefaultCapacity(count))));
}
for (const mode of ["before", "remove", "removePart", "outside", "rename", "clear", "slot"]) {
  module.exports.push(whenPharmacy(collected("1750 independent " + mode, () => checkIndependentGroups(mode))));
}
for (const mode of ["blank", "withdraw", "spare", "copy", "mix", "edit", "empty", "extra", "days", "start",
  "usage", "move", "product", "code", "interval", "timing", "deleted"]) {
  module.exports.push(whenPharmacy(collected("1750 draft " + mode, () => checkDefaultDraft(mode))));
}
module.exports.push(whenPharmacy(collected("1750 checkAppliedDefaults", checkAppliedDefaults)));
module.exports.push(whenPharmacy(collected("1750 manual dispensing", () => checkDefaultDispensing(false))));
module.exports.push(whenPharmacy(collected("1750 Do dispensing", () => checkDefaultDispensing(true))));
module.exports.push(whenPharmacy(collected("1750 manual dispensing recovery", () => checkDefaultDispensing(false, true))));
module.exports.push(whenPharmacy(collected("1750 Do dispensing recovery", () => checkDefaultDispensing(true, true))));
module.exports.push(whenPharmacy(collected("1874 continuation manual", () => require("../rx_carryover").checkCarryover("manual"))));
module.exports.push(whenPharmacy(collected("1887 checkNextRegularRetirement", checkNextRegularRetirement)));
for (const route of ["manual", "techo_qr"]) {
  module.exports.push(whenPharmacy(collected("1874 untimed packing " + route, () => checkClearedUntimedPacking("timed", route))));
}
for (const mode of ["reference-mixed", "reference-gap", "reference-late", "reference-after", "reference-same", "reference-invalid",
  "blank", "split", "exclude", "instructions", "exclude-dates", "auto-exclusion", "undo-dates", "change-kind", "change-course", "book-dates",
  "paused-paper", "paused-book", "paused-manual", "paused-do", "disabled", "refused-preview", "refused-renew", "refused-dates",
  "refused-mark", "refused-linked", "refused-create"]) {
  module.exports.push(whenPharmacy(collected("1874 continuation " + mode, () => require("../rx_carryover").checkCarryover(mode))));
}
for (const mode of ["remove", "timed", "part", "narrow", "narrow-other", "again", "undo-remove", "undo-remove-timed", "undo-add", "known"]) {
  module.exports.push(whenPharmacy(collected("1874 untimed packing " + mode, () => checkClearedUntimedPacking(mode))));
}
for (const mode of ["once", "default", "added", "registered", "clear", "removed", "first", "scan", "press", "restored"]) {
  module.exports.push(whenPharmacy(collected("1750 draft limits " + mode, () => checkDraftLimits(mode))));
}
