"use strict";
const assert = require("node:assert/strict");
const {button, content, settle} = require("./runtime");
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
    const book = mode === "same" || mode === "foreign";
    const read = {record, read_id: "scan-A", source_kind: book ? "techo" : "rx", source_version: book ? "08" : "11",
      date_basis: book ? "dispensed" : "issued", dispensed_on: book ? day : null, checks: []};
    const options = mode === "manual" ? {} : {read, canEnterRead: () => true,
      ...(book && {dispensingLink: {read_id: mode === "foreign" ? "scan-B" : read.read_id}})};
    const calls = [];
    const item = {kind: "one_pack", positions: [1, 2], timings: ["morning"], previous_group_no: 1};
    let release;
    h.writes["pharmacy/prescription.preview"] = async body => {
      const req = body.read_carryover;
      if (req) calls.push(req);
      if (req?.preview && mode === "late" && !release) await new Promise(resolve => {release = resolve;});
      const protectedTime = req?.protected?.[1]?.packing?.morning;
      const read_carryover = {candidate_digest: "d".repeat(64), continuation: [1, 2].map(position =>
        ({position, previous_position: position, eligible: true})), proposals: {
        prep_groups: protectedTime ? [] : [item], pack_exclusions: [], processing_candidates: []}};
      const reply = rxChecked(body, {previous, comparison_state: "ok", ...(req?.preview && {read_carryover}),
        ...(book && {digest: null, dispensing_link: {source: {read_source_id: null, version: null, state: "preview",
          read_source_kind: "techo", dispensed_on: day, lines: lines.map((v, i) => ({...v, position: i + 1}))},
          pairs: [], unmatched: [], comparisons: [], proposals: []}})});
      if (mode === "unavailable" && !req && body.values.prescription_kind === "regular") {
        reply.data.previous = null;
        reply.data.comparison_state = "none";
      }
      if (body.read && !book) reply.data.header.issued_on_basis = "rx_51";
      return reply;
    };
    const form = h.run("rxForm")(1, record, () => {}, options), grid = form.grid;
    const kind = form.querySelector('[name="prescription_kind"]');
    const offered = () => [...kind.children].some(item => item.value === "continue");
    const tick = async () => {await settle(); h.flush(); await settle();};
    if (book) h.type(form, day, form.querySelector('[name="issued_on"]'));
    await tick();
    if (mode === "foreign") {
      assert.equal(calls.length, 0);
      assert.ok(!offered());
      return;
    }
    if (mode === "late") {
      assert.ok(release);
      h.type(form, "temporary", kind);
      release();
      await settle();
      assert.ok(!offered());
      assert.equal(grid.prep.groups.length, 0);
      return;
    }
    assert.ok(offered(), mode);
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
    else h.type(form, "continue", kind);
    await tick();
    assert.equal(kind.value, "regular");
    if (mode === "unavailable") {
      assert.match(content(grid.readCarry.bar), /前回と照合できません/);
      assert.equal(grid.prep.groups.length, 0);
      assert.equal(grid.readCarry.request(), null);
      return;
    }
    assert.equal(grid.prep.groups.length, 1);
    assert.equal(grid.readCarry.retained().size, 1);
    assert.equal(grid.readCarry.draft(grid.rows()[0]).one_pack, null);
    assert.equal(grid.readCarry.request().adopted.prep_groups.length, 1);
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
