"use strict";
const assert = require("node:assert/strict");
const {button, content, document, Element, settle, StubEvent} = require("../runtime");
const {rxChecked, rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxStarts() {
  const h = rxWorkspaceHarness();
  try {
    const open = async days => {
      const lines = [rxElectronicLine("合成甲"), rxElectronicLine("合成乙", {rp_no: 2, days}),
        rxElectronicLine("合成隔日", {rp_no: 3, interval_days: 2}),
        rxElectronicLine("合成頓服", {rp_no: 4, form: "2"}), rxElectronicLine("合成外用", {rp_no: 5, form: "3"})];
      const source = rxPreviousRecord({lines, rp_numbers: [1, 2, 3, 4, 5], prep_groups: [], mixes: []});
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      return form;
    };
    const form = await open(7);
    button(form, "同じ内容").click();
    const issued = form.querySelector('[name="issued_on"]');
    assert.equal(document.activeElement, issued);
    button(form, "変わった所を直す").click();
    assert.equal(document.activeElement, form.grid.rows()[0].inputs.drug_name);
    button(form, "日数だけ違う").click();
    h.type(form, "14", form.querySelector('[name="bulk_days"]'));
    button(form, "日数を反映").click();
    assert.equal(JSON.stringify(form.grid.collect().lines.map(line => line.days)), "[14,14,7,null,null]");
    const mixed = await open(8);
    button(mixed, "日数だけ違う").click();
    assert.equal(mixed.querySelector('[name="bulk_days"]'), null);
    assert.equal(document.activeElement, mixed.grid.rps()[0].inputs.days);
    assert.equal(mixed.grid.rps()[1].inputs.days.value, "8");
    h.review(() => null);
    h.type(form, "2026-12-10", issued);
    await button(form, "同じ内容").onclick();
    assert.ok(h.reviews.length);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}
async function checkRegularStarts() {
  const day = "2026-12-18", preview = "pharmacy/prescription.preview";
  for (const mode of ["same", "key", "preview", "keyAfter", "during", "remove", "restore", "group", "partial", "paper", "later", "manual", "end",
    "clear", "clearEnd", "retype", "retypeEnd", "stale", "failure", "empty", "link", "linkAfter"]) {
    const linked = mode === "link" || mode === "linkAfter";
    const h = rxWorkspaceHarness({pharmacist: linked});
    try {
      const lines = Array.from({length: 6}, (_, i) => rxElectronicLine("合成錠" + i, {
        rp_no: Math.floor(i / 2) + 1, drug_code: String(690000001 + i),
        started_on: "2026-12-11", ended_on: "2026-12-17",
      }));
      const source = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), effective_source_id: 31,
        prep_groups: [], mixes: []});
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      const book = {patient_id: 1, read_source_id: 81, version: 4, state: "pending", read_source_kind: "techo",
        dispensed_on: day, source_institution: "合成医院", lines: [{position: 1, drug_name: "合成錠0"}]};
      h.answers["hc/pharmacy/dispensing-sources"] = {items: [book], revision: "1", more: false};
      let release;
      h.writes[preview] = async body => {
        if (body.dispensing_link || mode === "empty") return rxChecked(body, {
          ...(body.regular_starts && {regular_starts: {lines: [], carryover: null}}),
          ...(body.dispensing_link && {digest: null, dispensing_link: {source: book, pairs: [], unmatched: [],
            comparisons: [], proposals: [{source_position: 1, prescription_position: 1}]},
            three_layer: {layers: {dispensed: {present: true, lines: book.lines}}}}),
        });
        if (!body.regular_starts) return rxChecked(body);
        if (mode === "failure") throw new Error("合成の取得失敗");
        if (["during", "stale"].includes(mode)) await new Promise(resolve => {release = resolve;});
        const targets = lines.map((_, i) => ({target: {scope: "line", number: i + 1}, source: {scope: "line", number: i + 1},
          on: day, through: "2026-12-24", fields: ["started_on", "ended_on"], manual: []}));
        if (mode === "partial") targets.shift();
        const regular_starts = {
          lines: lines.map(({rp_no}, i) => ({position: i + 1, rp_no, previous_ended_on: "2026-12-17",
            decision: mode === "paper" ? "reference_only" : "auto_initial", reference_started_on: day,
            reasons: mode === "paper" ? ["paper_schedule_untranscribed"] : []})),
          carryover: mode === "paper" ? null : {patient_id: 1, source_key: "source:31", prescription_id: 7, version: 3, targets},
        };
        return rxChecked(body, {regular_starts});
      };
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      const issued = form.querySelector('[name="issued_on"]'), {started_on, ended_on} = form.grid.rps()[0].inputs;
      assert.equal(issued.value, "");
      assert.equal(started_on.value, "");
      if (["manual", "clear"].includes(mode)) h.type(form, "2026-12-21", started_on);
      if (["end", "clearEnd"].includes(mode)) h.type(form, "2026-12-26", ended_on);
      if (mode === "clear") h.type(form, "", started_on);
      if (mode === "clearEnd") h.type(form, "", ended_on);
      h.type(form, mode === "later" ? "2026-12-19" : day, issued);
      if (["preview", "keyAfter", "remove", "restore", "group", "during", "retype", "retypeEnd", "stale", "paper"].includes(mode)) {
        h.flush();
        await settle();
        if (mode === "stale") {
          h.type(form, "2026-12-19", issued);
          release();
          await settle();
          assert.equal(started_on.value, "");
          continue;
        }
        if (mode === "paper") assert.match(content(form.querySelector(".rx-starts")), /紙の原文/);
        if (mode !== "during" && mode !== "paper") {
          assert.equal(started_on.value, day, mode);
          assert.equal(document.activeElement, issued);
          assert.match(content(form.querySelector(".rx-starts")), /期間未確定.*3剤6薬/s);
        }
        if (mode === "remove" || mode === "restore") {
          button(form, "前回からの開始日を外す").click();
          h.flush();
          await settle();
          assert.ok(form.grid.collect().lines.every(line => !line.started_on && !line.ended_on));
          if (mode === "restore") button(form, "前回の続きに戻す").click();
        }
        if (mode === "group") {
          const {showModal, close} = Element.prototype;
          let dialog;
          Element.prototype.showModal = function() {dialog = this; this.open = true;};
          Element.prototype.close = function() {this.open = false; this.onclose?.();};
          try {
            button(form, "2026-12-18開始 3剤6薬").click();
            assert.match(content(dialog), /対象 3剤6薬.*表示外/s);
            const date = document.activeElement;
            date.value = "2026-12-20";
            date.dispatchEvent(new StubEvent("input", {bubbles: true}));
            button(dialog, "開始日を反映").click();
            await settle();
            assert.ok(form.grid.collect().lines.every(line => line.started_on === "2026-12-20"));
            button(form, "開始日を戻す").click();
            h.flush();
            await settle();
            assert.equal(started_on.value, day);
          } finally {
            if (dialog?.open) dialog.close();
            if (showModal) Element.prototype.showModal = showModal; else delete Element.prototype.showModal;
            if (close) Element.prototype.close = close; else delete Element.prototype.close;
          }
        }
        if (mode === "retype") h.type(form, day, started_on);
        if (mode === "retypeEnd") h.type(form, "2026-12-24", ended_on);
      }
      if (linked) {
        if (mode === "linkAfter") {
          h.flush();
          await settle();
          assert.equal(started_on.value, day);
        }
        const choice = form.querySelector(".rx-dispensing-choice");
        choice.value = "load";
        await choice.onchange();
        choice.value = "held-81";
        await choice.onchange();
        h.review(() => null);
      }
      if (mode === "key" || mode === "keyAfter" || mode === "linkAfter") h.press(form, "Enter", {ctrlKey: true});
      else {
        const pending = button(form, "同じ内容").onclick();
        if (mode === "during") {
          await settle();
          assert.equal(h.reviews.length, 0);
          h.press(form, "Enter", {ctrlKey: true});
          release();
        }
        await pending;
      }
      await settle();
      assert.equal(form.querySelector('[name="start_all"]').value, "");
      if (linked) {
        const body = h.posts.at(-1)[1];
        assert.equal(body.dispensing_link.read_source_id, 81);
        assert.equal(body.regular_starts, undefined);
        assert.equal(body.carryover, undefined);
        assert.ok(body.values.lines.every(line => !line.started_on && !line.ended_on));
        assert.equal(h.reviews.length, 1);
        assert.equal(h.created().length, 0);
        continue;
      }
      if (mode === "failure" || mode === "empty") {
        assert.equal(h.reviews.length + h.created().length, 0);
        assert.equal(started_on.value, "");
        continue;
      }
      assert.equal(h.reviews.length, 1, mode + content(form.querySelector(".rx-next")));
      assert.equal(h.created().length, 1, mode);
      const [[, body]] = h.created();
      const count = ["paper", "later", "remove"].includes(mode) ? 0 :
        ["same", "key", "preview", "keyAfter", "during", "restore", "group"].includes(mode) ? 6 : 4;
      assert.equal(body.carryover?.targets.length || 0, count, mode);
      assert.equal(!!body.confirm_periods, false);
      assert.equal(body.period_context.auto_used, count > 0 || mode === "remove");
      assert.equal(body.regular_starts, undefined);
      const last = h.posts.filter(([path]) => path.endsWith(preview)).at(-1)[1];
      for (const field of ["carryover", "period_context", "period_origins"]) assert.deepEqual(last[field], body[field], mode);
      if (count) assert.ok(body.period_origins.slice(-count).every(item => item.origin === "auto"));
      const first = body.values.lines[0];
      assert.equal(first.started_on, mode === "manual" ? "2026-12-21" : mode === "retype" || count === 6 ? day : null, mode);
      if (mode === "retype") assert.equal(body.period_origins[0].origin, "manual_retype_auto");
      if (mode === "end" || mode === "retypeEnd") assert.equal(first.ended_on, mode === "end" ? "2026-12-26" : "2026-12-24");
      if (mode === "clearEnd") assert.equal(first.ended_on, null);
    } finally {h.restore();}
  }
}
module.exports = [whenPharmacy(collected("1423 checkRxStarts", checkRxStarts)),
  whenPharmacy(collected("1878 checkRegularStarts", checkRegularStarts))];
