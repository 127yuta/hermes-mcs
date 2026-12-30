"use strict";
const assert = require("node:assert/strict");
const {button, content, listeners, settle} = require("./runtime");
const {rxChecked, rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness, RX_TEST_AM} = require("./rx_support");

async function checkCarryover(mode) {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const previous = rxPreviousRecord(), day = "2026-12-18";
    const lines = [1, 2].map(n => rxElectronicLine("合成錠" + n, {drug_code: String(690000000 + n),
      selection_digest: "f".repeat(64), timings: ["morning"]}));
    const record = {issued_on: day, institution: previous.institution, department: previous.department,
      prescriber: previous.prescriber, prescription_kind: "", lines, prep_groups: [], product_units: {"1": "錠", "2": "錠"},
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}};
    const book = ["same", "foreign", "book-dates"].includes(mode);
    const read = {record, read_id: "scan-A", source_kind: book ? "techo" : "rx", source_version: book ? "08" : "11",
      date_basis: book ? "dispensed" : "issued", dispensed_on: book ? day : null, checks: []};
    const options = mode === "manual" ? {} : {read, canEnterRead: () => true,
      ...(book && {dispensingLink: {read_id: mode === "foreign" ? "scan-B" : read.read_id}})};
    const calls = [];
    const item = {kind: "one_pack", positions: [1, 2], timings: ["morning"], previous_group_no: 1};
    const withDates = ["exclude-dates", "undo-dates", "change-kind", "change-course", "book-dates"].includes(mode);
    const automatic = mode === "auto-exclusion";
    const edits = [["other", "合成", "a"], ["other", "補足を修正", "b"], ["light", "補足を修正", "c"]];
    let release;
    h.writes["pharmacy/prescription.preview"] = async body => {
      const req = body.read_carryover;
      if (req) calls.push(req);
      if (req?.preview && ["late", "held"].includes(mode) && !release) await new Promise(resolve => {release = resolve;});
      const protectedTime = req?.protected?.[1]?.packing?.morning;
      const manual = body.values.lines[automatic ? 1 : 0];
      const edit = edits.find(([reason, note]) => manual.pack_exclusion === reason && manual.pack_exclusion_note === note);
      const digest = (edit?.[2] || "d").repeat(64);
      const read_carryover = {candidate_digest: digest, continuation: [1, 2].map(position =>
        ({position, previous_position: position, eligible: true})), proposals: {
        prep_groups: protectedTime || automatic || edit ? [] : [item], processing_candidates: [],
        pack_exclusions: automatic ? [{position: 1, pack_exclusion: "preference", pack_exclusion_note: "前回分"}] : []}};
      const reply = rxChecked(body, {previous, comparison_state: "ok", ...(req?.preview && {read_carryover}),
        ...(book && {digest: null, dispensing_link: {source: {read_source_id: null, version: null, state: "preview",
          read_source_kind: "techo", dispensed_on: day, lines: lines.map((v, i) => ({...v, position: i + 1}))},
          pairs: [], unmatched: [], comparisons: [], proposals: []}})});
      if (withDates && body.regular_starts) {
        if (book) delete reply.data.period_review;
        reply.data.regular_starts = {
          lines: lines.map(({rp_no}, i) => ({position: i + 1, rp_no, previous_ended_on: "2026-12-17",
            decision: "auto_initial", reasons: []})),
          carryover: {patient_id: 1, source_key: "source:1", prescription_id: previous.prescription_id, version: previous.version,
            targets: [1, 2].map(number => ({target: {scope: "line", number}, source: {scope: "line", number},
              on: day, through: "2026-12-24", fields: ["started_on", "ended_on"], manual: []}))},
        };
      }
      if (mode === "unavailable" && !req && body.values.prescription_kind === "regular") {
        reply.data.previous = null;
        reply.data.comparison_state = "none";
      }
      if (body.read && !book) reply.data.header.issued_on_basis = "rx_51";
      return reply;
    };
    const form = h.run("rxForm")(1, record, () => {}, options), grid = form.grid;
    const kind = form.querySelector('[name="prescription_kind"]');
    if (mode === "blank") {
      grid.insertRow(grid.rps()[0], grid.rows()[0]);
      assert.equal(grid.rows()[1].inputs.drug_name.value, "");
    }
    const offered = () => !!form.querySelector(".rx-continue");
    const choices = [...kind.children].map(item => item.value);
    const tick = async () => {await settle(); h.flush(); await settle();};
    if (book) h.type(form, day, form.querySelector('[name="issued_on"]'));
    await tick();
    if (mode === "foreign") {
      assert.equal(calls.length, 0);
      assert.ok(!offered());
      return;
    }
    if (mode === "late" || mode === "held") {
      assert.ok(release);
      const normal = h.posts.find(([, body]) => body.values?.lines && !body.read_carryover);
      assert.equal(normal[1].entry_summary, true);
      form.listeners.pointerdown({pointerId: 1, button: 0, target: kind});
      release();
      await settle();
      assert.ok(!offered(), "never move the control under a held pointer");
      if (mode === "late") h.type(form, "temporary", kind);
      listeners.pointerup.at(-1)({type: "pointerup", pointerId: 1});
      await tick();
      assert.equal(offered(), mode === "held");
      assert.equal(grid.prep.groups.length, 0);
      assert.equal(h.created().length, 0);
      return;
    }
    assert.ok(offered(), mode);
    assert.deepEqual([...kind.children].map(item => item.value), choices, "the draft select stays stable");
    assert.equal(calls[0].entry_route, book ? "techo_qr" : mode === "manual" ? "manual" : "paper_qr");
    assert.equal(grid.prep.groups.length, 0);
    if (mode === "cleared") {
      const group = {kind: item.kind, keys: grid.rows().map(row => row.dataset.key), timings: ["morning"]};
      const apply = h.run("rxApplyPrep");
      apply(grid, {type: "cell", groups: [group]});
      apply(grid, {type: "cell", groups: []});
      await tick();
      assert.equal(calls.at(-1).protected[1].packing.morning, "cleared");
      assert.equal(grid.prep.groups.length, 0);
      return;
    }
    if (book) button(form, "定期（前回の続き）にする").click();
    else button(form, "定期（前回の続き）").click();
    await tick();
    assert.equal(kind.value, "regular");
    if (mode === "unavailable") {
      assert.match(content(grid.readCarry.bar), /前回と照合できません/);
      assert.equal(grid.prep.groups.length, 0);
      assert.equal(grid.readCarry.request(), null);
      return;
    }
    if (withDates || automatic) {
      const [first, second] = grid.rows(), rp = grid.rps()[0], apply = h.run("rxApplyPrep");
      const checkDates = () => {
        assert.equal(rp.inputs.started_on.value, day);
        assert.equal(rp.inputs.ended_on.value, "2026-12-24");
        assert.equal(rp.periodOrigin, "auto");
      };
      if (withDates) {
        checkDates();
        assert.equal(grid.readCarry.retained().size, 1);
      }
      if (mode === "book-dates") {
        const note = form.querySelector(".rx-kind-note");
        assert.match(note.textContent, /手帳と処方の対応/);
        assert.match(content(form), /前回から（期間未確定）/);
        button(form, "開始日の自動分を外す").click();
        await tick();
        assert.equal(rp.inputs.started_on.value, "");
        assert.doesNotMatch(note.textContent, /仮の案/);
        h.type(form, "2026-12-17", form.querySelector('[name="issued_on"]'));
        await tick();
        h.type(form, day, rp.inputs.started_on);
        await tick();
        assert.equal(rp.inputs.started_on.value, day);
        assert.equal(grid.readCarry.request(true), undefined);
        assert.match(note.textContent, /手帳と処方の対応/);
        assert.doesNotMatch(note.textContent, /仮の案/);
        assert.equal(h.created().length, 0);
        return;
      }
      if (mode === "change-kind" || mode === "change-course") {
        button(form, "開始日の自動分を外す").click();
        await tick();
        const restore = button(form, "前回の続きに戻す");
        assert.ok(!restore.hidden && form.contains(restore));
        assert.equal(rp.inputs.started_on.value, "");
        if (mode === "change-kind") h.type(form, "temporary", kind);
        else h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
        await tick();
        assert.ok(restore.hidden || !form.contains(restore));
        assert.doesNotMatch(content(form), /前回からの開始日を外しました/);
        assert.equal(grid.readCarry.request(true), undefined);
        assert.equal(grid.prep.groups.length, 0);
        restore.click();
        await tick();
        assert.equal(rp.inputs.started_on.value, "");
        assert.equal(h.created().length, 0);
        return;
      }
      if (mode === "undo-dates") {
        button(form, "調剤の自動分を外す").click();
        await tick();
        const remember = h.run("rxPrepUndo")(grid, first.inputs.drug_name, "包装変更");
        apply(grid, {type: "group", rows: [first], values: {kind: "separate", timings: ["morning"]}});
        remember();
        await tick();
        assert.equal(grid.prep.groups[0].kind, "separate");
        checkDates();
        const count = h.posts.length;
        h.writes["pharmacy/prescription.preview"] = () => ({ok: false, data: {error: "照会失敗"}});
        button(grid.history.bar, "直前の包装変更を戻す").click();
        checkDates();
        await tick();
        assert.ok(h.posts.length > count);
        checkDates();
        assert.equal(grid.prep.groups.length, 0);
        assert.equal(grid.readCarry.request(), null);
        return;
      }
      const row = automatic ? second : first;
      for (const [reason, note, digit] of edits) {
        const count = h.posts.length;
        apply(grid, {type: "exclude", row, reason, note});
        await tick();
        const probes = h.posts.slice(count).map(([, body]) => body).filter(body => body.read_carryover?.preview);
        assert.equal(probes.length, 1);
        const probe = probes[0].values.lines, sent = h.posts.at(-1)[1];
        assert.equal(probe[automatic ? 1 : 0].pack_exclusion, reason);
        assert.equal(probe[automatic ? 1 : 0].pack_exclusion_note, note);
        assert.equal(sent.read_carryover.candidate_digest, digit.repeat(64));
        assert.equal(grid.prep.groups.length, 0);
        if (automatic) {
          assert.equal(probe[0].pack_exclusion, "");
          assert.equal(probe[0].pack_exclusion_note, "");
          assert.equal(sent.values.lines[0].pack_exclusion, "preference");
          assert.equal(first.line.pack_exclusion_note, "前回分");
        } else {
          checkDates();
          assert.equal(probe[0].started_on, null);
          assert.equal(sent.values.lines[0].started_on, day);
          assert.equal(sent.carryover.targets.length, 2);
        }
      }
      return;
    }
    assert.equal(grid.prep.groups.length, 1);
    assert.equal(grid.readCarry.retained().size, 1);
    assert.equal(grid.readCarry.draft(grid.rows()[0]).one_pack, null);
    assert.equal(grid.readCarry.request().adopted.prep_groups.length, 1);
    if (mode === "instructions") {
      const carry = grid.readCarry;
      const request = carry.request();
      const input = {instructions: [{kind: "packing", note: "合成"}],
        lines: [{started_on: day, ended_on: day}, {started_on: day, ended_on: day}]};
      const periods = {read_carryover: request, period_origins: [{origin: "auto"}, {origin: "manual"}],
        carryover: {targets: [{target: {number: 1}, source: {number: 2}}]}};
      const next = "a".repeat(64);
      await carry.renew({input, rows: grid.rows(), periods, matches: () => true}, async (probe, options) => {
        assert.equal(probe.periods.carryover, undefined);
        assert.equal(probe.periods.read_carryover, undefined);
        assert.equal(probe.periods.period_origins[0].origin, "unknown_draft");
        assert.equal(probe.input.lines[0].started_on, null);
        assert.equal(probe.input.lines[1].started_on, day);
        assert.equal(probe.input.instructions[0].note, "合成");
        assert.equal(options.read_carryover.preview, true);
        assert.equal(options.read_carryover.candidate_digest, undefined);
        assert.equal(options.read_carryover.adopted, undefined);
        return {read_carryover: {candidate_digest: next, proposals: request.adopted,
          continuation: [{position: 1, previous_position: 2, eligible: true}]}};
      }, () => true);
      assert.equal(periods.read_carryover.candidate_digest, next);
      assert.equal(carry.request().candidate_digest, next);
      assert.equal(input.lines[0].started_on, day);
    }
    if (mode === "split" || mode === "exclude") {
      const [first, second] = grid.rows();
      const original = grid.prep.groups[0];
      const remember = h.run("rxPrepUndo")(grid, first.inputs.drug_name, "包装変更");
      const replacement = {kind: "separate", keys: [first.dataset.key], timings: ["morning"]};
      const rest = {...original, keys: [second.dataset.key]};
      h.run("rxApplyPrep")(grid, mode === "split" ?
        {type: "cell", item: original, groups: [rest, replacement], values: replacement} :
        {type: "exclude", row: first, reason: "other", note: "合成"});
      remember();
      await tick();
      assert.equal(grid.prep.groups.length, mode === "split" ? 1 : 0);
      if (mode === "split") assert.equal(grid.prep.groups[0], replacement);
      else assert.equal(first.line.pack_exclusion, "other");
      assert.equal(second.line.one_pack, null);
      assert.equal(grid.readCarry.request(), null);
      const n = calls.length;
      grid.history.bar.querySelector("button").click();
      await tick();
      assert.equal(grid.prep.groups[0], original);
      assert.equal(grid.readCarry.retained().size, 1);
      assert.ok(calls.slice(n).some(req => req.preview), "undo revalidates the proposal");
      assert.equal(grid.readCarry.request().adopted.prep_groups.length, 1);
    }
    button(form, "調剤の自動分を外す").click();
    await tick();
    assert.equal(grid.prep.groups.length, 0);
    assert.equal(grid.readCarry.request(), null);
    assert.equal(kind.value, "regular");
    assert.ok(!offered());
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}
module.exports = {checkCarryover};
