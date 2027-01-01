"use strict";
const assert = require("node:assert/strict");
const {button, content, document, Element, listeners, settle, StubEvent} = require("../runtime");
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
    await h.applyBatch(button(form, "日数を反映"));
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
  const manualCases = [];
  for (const all of [true, false]) for (const issuedFirst of [true, false]) {
    for (const date of ["2026-12-20", "2026-12-16"]) manualCases.push({all, issuedFirst, date});
  }
  for (const mode of [...manualCases,
    "same", "key", "preview", "keyAfter", "during", "delivery-conflict", "remove", "restore", "group", "partial", "paper", "later", "manual", "end",
    "clear", "clearEnd", "retype", "retypeEnd", "stale", "failure", "empty", "link", "linkAfter"]) {
    const manual = typeof mode === "object" ? mode : null;
    const linked = mode === "link" || mode === "linkAfter";
    const h = rxWorkspaceHarness({pharmacist: linked});
    try {
      const lines = Array.from({length: 6}, (_, i) => rxElectronicLine("合成錠" + i, {
        rp_no: Math.floor(i / 2) + 1, drug_code: String(690000001 + i),
        started_on: "2026-12-11", ended_on: "2026-12-17",
      }));
      const source = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), effective_source_id: 31,
        prep_groups: [], mixes: []});
      const previous = [source];
      if (mode === "preview") previous.push({...source, prescription_id: 8, effective_source_id: 32, institution: "合成別院"});
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous, more: false};
      const book = {patient_id: 1, read_source_id: 81, version: 4, state: "pending", read_source_kind: "techo",
        dispensed_on: day, source_institution: "合成医院", lines: [{position: 1, drug_name: "合成錠0"}]};
      h.answers["hc/pharmacy/dispensing-sources"] = {items: [book], revision: "1", more: false};
      let release;
      if (mode === "delivery-conflict") h.writes["pharmacy/prescription.create"] = () =>
        ({ok: false, data: {error: "invalid_fields", fields: ["carryover"]}});
      h.writes[preview] = async body => {
        if (body.dispensing_link || mode === "empty") return rxChecked(body, {
          ...(body.regular_starts && {regular_starts: {lines: [], carryover: null}}),
          ...(body.dispensing_link && {digest: null, dispensing_link: {source: book, pairs: [], unmatched: [],
            comparisons: [], proposals: [{source_position: 1, prescription_position: 1}]},
            three_layer: {layers: {dispensed: {present: true, lines: book.lines}}}}),
        });
        if (!body.regular_starts) return rxChecked(body);
        if (manual?.all && manual.issuedFirst) form.listeners.pointerdown({pointerId: 2, button: 0});
        if (mode === "failure") throw new Error("合成の取得失敗");
        if (["during", "stale"].includes(mode)) await new Promise(resolve => {release = resolve;});
        const targets = lines.map((_, i) => ({target: {scope: "line", number: i + 1}, source: {scope: "line", number: i + 1},
          on: day, through: "2026-12-24", fields: ["started_on", "ended_on"], manual: []}));
        const eligible = i => !manual || body.period_origins[i].origin === "unknown_draft";
        const selected = targets.filter((_, i) => eligible(i));
        if (mode === "partial") selected.shift();
        const regular_starts = {
          lines: lines.map(({rp_no}, i) => ({position: i + 1, rp_no, previous_ended_on: "2026-12-17",
            decision: !eligible(i) ? "excluded" : mode === "paper" ? "reference_only" : "auto_initial", reference_started_on: day,
            reasons: mode === "paper" ? ["paper_schedule_untranscribed"] : []})),
          carryover: mode === "paper" ? null : {patient_id: 1, source_key: "source:31", prescription_id: 7, version: 3,
            targets: selected},
        };
        if (mode === "delivery-conflict" && h.created().length) {
          Object.assign(regular_starts.lines[2], {decision: "reference_only", reasons: ["delivery_conflict"]});
          Object.assign(regular_starts.lines[3], {decision: "reference_only", reasons: ["rp_mixed_eligibility"]});
          regular_starts.carryover.targets.splice(2, 2);
        }
        return rxChecked(body, {regular_starts});
      };
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      if (mode === "preview") {
        h.press(form, "1");
        await settle();
      }
      const issued = form.querySelector('[name="issued_on"]'), {started_on, ended_on} = form.grid.rps()[0].inputs;
      assert.equal(issued.value, "");
      assert.equal(started_on.value, "");
      if (manual) {
        const rps = form.grid.rps(), entered = manual.all ? rps : rps.slice(0, 1);
        if (manual.issuedFirst) h.type(form, day, issued);
        for (const rp of entered) h.type(form, manual.date, rp.inputs.started_on);
        if (!manual.issuedFirst) h.type(form, day, issued);
        await settle();
        for (let i = 0; i < 3; i++) {
          h.flush();
          await settle();
        }
        if (manual.all && manual.issuedFirst) {
          assert.doesNotMatch(content(rps[0]), /空白2日|重複2日/);
          listeners.pointerup.at(-1)({type: "pointerup", pointerId: 2});
          h.flush();
          await settle();
        }
        for (const rp of entered) {
          assert.equal(rp.inputs.started_on.value, manual.date);
          assert.match(content(rp), manual.date > day ? /空白2日/ : /重複2日.*処方日より2日前/s);
        }
        assert.equal(h.posts.filter(([, body]) => body.regular_starts).length, manual.all ? 1 : 2);
        assert.equal(h.created().length, 0);
        await button(form, "同じ内容").onclick();
        await settle();
        assert.equal(h.created().length, 1);
        const [[, saved]] = h.created();
        assert.equal(saved.carryover?.targets.length || 0, manual.all ? 0 : 4);
        saved.values.lines.forEach((line, i) => {
          const typed = manual.all || i < 2;
          assert.equal(line.started_on, typed ? manual.date : day);
          assert.equal(saved.period_origins[i].origin, typed ? "manual" : "auto");
        });
        continue;
      }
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
          button(form, "開始日の自動分を外す").click();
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
            await h.applyBatch(button(dialog, "開始日を反映"));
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
      if (mode === "delivery-conflict") {
        const bar = form.querySelector(".rx-shortcuts");
        assert.match(content(bar), /3行目.*合成錠2.*前回の交付記録/s);
        assert.doesNotMatch(content(bar), /合成錠0|合成錠3|合成錠4/);
        button(bar, "服用期間を見直す").click();
        assert.equal(document.activeElement, form.grid.rps()[1].inputs.started_on);
        assert.ok(form.grid.rps().every(rp => rp.inputs.started_on.value === day));
        assert.equal(h.created().length, 1);
        continue;
      }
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
      if (["preview", "manual", "end", "clear", "clearEnd"].includes(mode)) {
        if (mode === "preview") assert.match(content(form.querySelector(".rx-do-next")), /合成別院/);
        const periods = lines => Array.from(lines, line => [line.started_on, line.ended_on]);
        const saved = periods(body.values.lines);
        assert.deepEqual(periods(form.grid.collect().lines), saved);
        h.flush();
        await settle();
        const comparison = h.posts.filter(([path]) => path.endsWith(preview)).at(-1)[1];
        assert.equal(comparison.id, 50);
        assert.deepEqual(periods(comparison.values.lines), saved, "保存後の再照合には登録済みの期間を使う");
        assert.deepEqual(periods(form.grid.collect().lines), saved, "保存後の再照合で登録済みの服用期間を消さない");
        h.type(form, "合成メモ", form.querySelector('[name="note"]'));
        await form.onsubmit({preventDefault() {}});
        await settle();
        const [[, update]] = h.updated();
        assert.equal(form.dataset.rxStatus, "saved");
        assert.equal(update.values.note, "合成メモ");
        assert.deepEqual(periods(update.values.lines), saved, mode);
        assert.equal(update.carryover, undefined);
        assert.equal(update.period_origins, undefined);
        assert.deepEqual(periods(form.grid.collect().lines), saved);
        if (mode === "preview") {
          const rp = form.grid.rps()[0];
          h.type(form, "8", rp.inputs.days);
          await settle();
          assert.equal(rp.inputs.ended_on.value, "2026-12-24", "日数を直しても前回から採用して登録した終了日を自動で変えない");
        }
      }
    } finally {h.restore();}
  }
}
async function checkStartDifferences() {
  const next = "2026-12-18";
  for (const mode of ["choose", "manual", "stale", "mixed", "missing", "invalid", "blocked", "unverified", "auto",
    "retypeAuto", "retypeChoice",
    "earlyGap", "earlyOverlap", "earlyClear", "earlyChange", "earlyPatient", "earlyVersion", "earlyUnconfirmed",
    "earlyAutoBefore", "earlyAutoMixed", "earlyAutoVersion", "earlyAutoPartial",
    "earlyExcluded", "earlyFailure", "earlySame", "earlyKey"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    try {
      const retype = mode.startsWith("retype"), fortnight = retype || mode === "choose";
      const lines = [1, 2].map(i => rxElectronicLine("合成錠" + i, {drug_code: String(690000001 + i),
        days: fortnight ? 14 : 7, started_on: fortnight ? "2026-12-04" : "2026-12-11", ended_on: "2026-12-17"}));
      const source = rxPreviousRecord({lines, rp_numbers: [1, 1], effective_source_id: 31, prep_groups: [], mixes: []});
      if (mode === "earlyUnconfirmed") source.period_confirmed_at = null;
      const early = mode.startsWith("early"), auto = mode === "auto" || mode === "retypeAuto" || mode.startsWith("earlyAuto");
      let release;
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      h.writes["pharmacy/prescription.preview"] = async body => {
        if (!body.regular_starts) return rxChecked(body);
        if (mode === "earlyFailure") throw new Error("合成の照合失敗");
        const moved = retype && body.values.lines[1].rp_no === 2;
        if (!release && (moved || ["earlyClear", "earlyChange", "earlyPatient", "earlyVersion", "earlySame", "earlyKey"].includes(mode))) {
          await new Promise(resolve => {release = resolve;});
        }
        const entries = lines.map((line, i) => ({position: i + 1, rp_no: body.values.lines[i].rp_no, previous_ended_on: line.ended_on,
          reference_started_on: next, decision: auto ? "auto_initial" : "reference_only",
          reasons: auto ? [] : ["issued_on_after_next_day", "period_conflict", "shared_period"],
          ...(!auto && {before_issued_diff: 1, paper_source_check_required: true, start_choices: [
            {kind: "from_previous_next_day", label: "前回終了翌日から", started_on: next},
            {kind: "specify_start_date", label: "開始日を指定", started_on: null}]})}));
        if (mode === "earlyExcluded" || fortnight && body.values.lines[0].days === 28) entries[1].decision = "excluded";
        if (mode === "mixed") entries[1].start_choices[0].started_on = "2026-12-16";
        if (mode === "missing") delete entries[1].start_choices;
        if (mode === "invalid") entries[1].previous_ended_on = "2026-11-31";
        if (mode === "blocked") entries[1].reasons.push("period_unconfirmed");
        const carryover = auto ? {patient_id: 1, source_key: "source:31", prescription_id: 7, version: 3,
          targets: [1, 2].map(number => ({target: {scope: "line", number}, source: {scope: "line", number},
            on: next, through: body.values.lines[0].days === 28 ? "2027-01-14" : retype ? "2026-12-31" : "2026-12-24",
            fields: ["started_on", "ended_on"], manual: []}))} : null;
        if (mode === "earlyAutoMixed") entries[1].decision = "excluded";
        if (mode === "earlyAutoVersion") carryover.version++;
        if (mode === "earlyAutoPartial") carryover.targets.pop();
        return rxChecked(body, {regular_starts: {lines: entries, carryover},
          ...(mode === "unverified" && {period_review: {can_register: false}})});
      };
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      const issued = form.querySelector('[name="issued_on"]'), rp = form.grid.rps()[0];
      const {started_on, ended_on} = rp.inputs, band = form.querySelector(".rx-starts");
      h.type(form, mode === "earlyAutoBefore" ? "2026-12-17" : auto ? next : "2026-12-19", issued);
      if (early) {
        const date = mode === "earlyOverlap" ? "2026-12-16" : "2026-12-20";
        h.type(form, date, started_on);
        await settle();
        h.flush();
        await settle();
        const probes = () => h.posts.filter(([, body]) => body.regular_starts);
        assert.equal(probes().length, mode === "earlyUnconfirmed" ? 0 : 1, mode);
        for (const [, body] of probes()) {
          assert.ok(body.values.lines.every(line => !line.started_on && !line.ended_on));
          assert.ok(body.period_origins.every(item => item.origin === "unknown_draft"));
          assert.equal(body.expected_source_version, 3);
          assert.equal(body.expected_previous_key, "source:31");
        }
        if (mode === "earlySame" || mode === "earlyKey") {
          if (mode === "earlyKey") h.press(form, "Enter", {ctrlKey: true});
          else button(form, "同じ内容").click();
          await settle();
          assert.equal(h.created().length, 1, mode);
          const [[, saved]] = h.created();
          assert.ok(saved.values.lines.every(line => line.started_on === date && line.ended_on === "2026-12-26"));
          assert.ok(saved.period_origins.every(item => item.origin === "manual"));
          assert.equal(saved.period_context.auto_used, false);
          assert.equal(saved.carryover, undefined);
        }
        if (mode === "earlyPatient") h.model.patient = 2;
        if (mode === "earlyVersion") source.version++;
        if (mode === "earlyClear") h.type(form, "", started_on);
        if (mode === "earlyChange") h.type(form, "2026-12-16", started_on);
        release?.();
        await settle();
        assert.doesNotMatch(content(band), /前回終了翌日から/);
        if (mode === "earlyFailure") assert.match(content(band), /差を取得できません/);
        if (mode === "earlyGap" || mode === "earlyAutoBefore") assert.match(content(rp), /空白2日.*原本で確認/s);
        else if (mode === "earlyOverlap") assert.match(content(rp), /重複2日.*処方日より3日前/s);
        else assert.doesNotMatch(content(rp), /空白2日|重複2日/, mode);
        if (mode === "earlySame" || mode === "earlyKey") continue;
        assert.equal(started_on.value, mode === "earlyClear" ? "" : mode === "earlyChange" ? "2026-12-16" : date);
        h.flush();
        await settle();
        if (mode === "earlyChange") assert.match(content(rp), /重複2日.*処方日より3日前/s);
        assert.equal(probes().length, mode === "earlyChange" ? 2 : mode === "earlyUnconfirmed" ? 0 : 1, mode);
        continue;
      }
      h.flush();
      await settle();
      assert.equal(started_on.value, auto ? next : "", mode);
      if (["mixed", "missing", "invalid", "blocked", "unverified"].includes(mode)) {
        assert.doesNotMatch(content(band), /前回終了翌日から/);
        h.type(form, "2026-12-20", started_on);
        assert.doesNotMatch(content(rp), /空白2日/);
        continue;
      }
      if (retype) {
        if (!auto) button(band, "前回終了翌日から").click();
        const preview = async () => {await settle(); h.flush(); await settle();};
        const probes = () => h.posts.filter(([, body]) => body.regular_starts).length;
        await preview();
        assert.equal(started_on.value, next);
        h.type(form, "2026-12-20", started_on);
        await preview();
        assert.match(content(rp), /空白2日/);
        assert.equal(probes(), 1);
        button(form, "日数だけ違う").click();
        h.type(form, "28", form.querySelector('[name="bulk_days"]'));
        await h.applyBatch(button(form, "日数を反映"));
        assert.doesNotMatch(content(rp), /空白2日/);
        await preview();
        assert.equal(ended_on.value, "2027-01-16");
        assert.doesNotMatch(content(rp), /空白2日/);
        if (auto) h.type(form, "14", rp.inputs.days);
        else button(form, "日数を戻す").click();
        await preview();
        assert.equal(started_on.value, "2026-12-20");
        assert.equal(ended_on.value, "2027-01-02");
        assert.equal(rp.periodOrigin, "manual_retype_auto");
        assert.match(content(rp), /空白2日.*原本で確認/s);
        assert.equal(probes(), 3);
        assert.doesNotMatch(content(band), /前回終了翌日から/);
        if (auto) {
          form.grid.moveRow(form.grid.rows()[1], null);
          await preview();
          assert.equal(form.grid.rps().length, 2);
          assert.doesNotMatch(content(rp), /空白2日/);
          button(form, "行の操作を戻す").click();
          release();
          await settle();
          assert.doesNotMatch(content(rp), /空白2日/);
          await preview();
          assert.match(content(rp), /空白2日/);
          await button(form, "同じ内容").onclick();
          await settle();
          const [[, saved]] = h.created();
          assert.ok(saved.period_origins.every(item => item.origin === "manual_retype_auto"));
          assert.ok(saved.values.lines.every(line => line.started_on === "2026-12-20" && line.ended_on === "2027-01-02"));
          assert.equal(saved.carryover, undefined);
          assert.equal(!!saved.confirm_periods, false);
          continue;
        }
        h.type(form, "", ended_on);
        await preview();
        assert.equal(ended_on.value, "");
        assert.equal(probes(), 3);
        h.type(form, "", started_on);
        h.type(form, "28", rp.inputs.days);
        await preview();
        assert.equal(started_on.value, "");
        assert.equal(ended_on.value, "");
        assert.equal(rp.periodOrigin, "cleared");
        assert.doesNotMatch(content(rp), /空白2日/);
        assert.equal(probes(), 3);
        continue;
      }
      if (mode !== "auto") {
        assert.match(content(band), /2026-12-18は処方日より1日前。原本で確認/);
        const choose = button(band, "前回終了翌日から");
        if (mode === "stale") {
          h.type(form, "2026-12-21", issued);
          choose.click();
          assert.equal(started_on.value, "");
          assert.doesNotMatch(content(band), /前回終了翌日から/);
          continue;
        }
        if (mode === "choose") {
          choose.click();
          h.flush();
          await settle();
          assert.equal(started_on.value, next);
          assert.equal(ended_on.value, "2026-12-31");
          const warning = /処方日より1日前.*原本で確認/s;
          assert.match(content(rp), warning);
          for (const days of ["28", "14"]) {
            h.type(form, days, rp.inputs.days);
            assert.doesNotMatch(content(rp), warning);
            await settle();
            h.flush();
            await settle();
            assert.equal(started_on.value, next);
            assert.equal(ended_on.value, days === "28" ? "2027-01-14" : "2026-12-31");
            assert.equal(rp.periodOrigin, "batch_reference");
            assert.doesNotMatch(content(band), /前回終了翌日から/);
            if (days === "28") assert.doesNotMatch(content(rp), warning);
            else assert.match(content(rp), warning);
          }
          await button(form, "同じ内容").onclick();
          await settle();
          const [[, body]] = h.created();
          assert.ok(body.period_origins.every(item => item.origin === "batch_reference"));
          assert.equal(body.period_context.auto_used, true);
          assert.equal(body.carryover, undefined);
          assert.equal(!!body.confirm_periods, false);
          continue;
        }
        button(band, "開始日を指定").click();
        assert.equal(document.activeElement, started_on);
        assert.equal(started_on.value, "");
      }
      h.type(form, "2026-12-20", started_on);
      h.flush();
      await settle();
      assert.match(content(rp), /空白2日/);
      h.type(form, "2026-12-16", started_on);
      assert.match(content(rp), mode === "auto" ? /重複2日.*処方日より2日前.*原本で確認/s : /重複2日.*処方日より3日前.*原本で確認/s);
      h.type(form, "2027-01-01", started_on);
      assert.match(content(rp), /空白14日/);
      h.type(form, "", started_on);
      assert.doesNotMatch(content(rp), /空白14日|重複2日/);
      assert.doesNotMatch(content(band), /前回終了翌日から/);
    } finally {h.restore();}
  }
}
function captureStartDialog() {
  const {showModal, close} = Element.prototype;
  let dialog;
  Element.prototype.showModal = function() {dialog = this; this.open = true;};
  Element.prototype.close = function() {this.open = false; this.onclose?.();};
  return {
    opened: () => dialog,
    restore() {
      if (dialog?.open) dialog.close();
      if (showModal) Element.prototype.showModal = showModal; else delete Element.prototype.showModal;
      if (close) Element.prototype.close = close; else delete Element.prototype.close;
    },
  };
}
async function clearReferenceEnd(h, form, rp) {
  const trigger = form.querySelector(".rx-start-manual");
  assert.ok(!trigger.hidden);
  for (const value of ["2026-01-29", ""]) {
    h.type(form, value, rp.inputs.ended_on);
    h.flush();
    await settle();
    assert.ok(!trigger.hidden);
    assert.equal(rp.inputs.ended_on.value, value);
  }
  assert.ok(rp.carry().endCleared && !rp.inputs.started_on.value && !rp.inputs.ended_on.value);
}
async function checkUnconfirmedStarts() {
  for (const mode of ["manual", "clerk", "version", "partial", "missing", "changed", "closed", "revised", "endOnly", "lostEnd", "clearEnd"]) {
    const h = rxWorkspaceHarness({pharmacist: mode !== "clerk"});
    const modal = captureStartDialog();
    try {
      const end = "2026-01-14";
      const lines = [1, 2].map(i => rxElectronicLine("合成薬" + i, {rp_no: i, days: 14,
        drug_code: "69000000" + i, started_on: mode === "endOnly" ? null : "2026-01-01", ended_on: end}));
      lines.push(rxElectronicLine("合成頓服薬", {rp_no: 3, drug_code: "690000003", form: "2", days: null,
        times: 5, started_on: null, ended_on: null, timings: []}));
      const previous = rxPreviousRecord({lines, rp_numbers: [1, 2, 3], issued_on: "2026-01-01",
        effective_source_id: 31, prep_groups: [], mixes: [], period_confirmed_at: null, period_confirmed_by: null});
      h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
      let previews = 0;
      h.writes["pharmacy/prescription.preview"] = body => {
        if (!body.regular_starts) return rxChecked(body);
        previews++;
        const unconfirmed = {reference_prescription_id: 7, reference_previous_version: mode === "version" ? 2 : 3,
          reference_previous_ended_on: end, unconfirmed_reason: {code: "non_regular_mixed", has_non_regular_mix: true},
          eligible_rps: [1, 2].map(i => ({rp_no: i, positions: mode === "partial" ? [3] : [i], days: 14,
            previous_ended_on: end, previous_prescription_id: 7, previous_version: 3, selected: false})),
          excluded_rps: [{rp_no: 3, positions: [3], reasons: ["direction", "prn_not_eligible"]}],
          preselected_rp_nos: [], initial_filled_count: 0, initial_confirm_periods: false, confirm_periods: false};
        const cleared = body.period_origins[0].origin === "cleared";
        if (cleared || body.values.lines[0].ended_on) {
          const {rp_no, positions} = unconfirmed.eligible_rps.shift();
          unconfirmed.excluded_rps.unshift({rp_no, positions, reasons: [cleared ? "explicitly_cleared" : "existing_period_preserved"]});
        }
        if (mode === "revised" && previews > 1) unconfirmed.eligible_rps.pop();
        return rxChecked(body, {regular_starts: {carryover: null, unconfirmed: mode === "missing" ? null : unconfirmed,
          lines: lines.map(({rp_no, started_on}, i) => ({rp_no, position: i + 1,
            previous_ended_on: started_on && mode !== "lostEnd" ? end : null,
            decision: i < 2 ? "reference_only" : "excluded", reasons: ["period_unconfirmed"],
            reference_started_on: started_on ? "2026-01-15" : null}))}});
      };
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      h.type(form, "2026-01-15", form.querySelector('[name="issued_on"]'));
      h.flush();
      await settle();
      const {grid} = form, [one, two, prn] = grid.rps();
      const clearEnd = mode === "clearEnd";
      if (clearEnd) await clearReferenceEnd(h, form, one);
      const trigger = form.querySelector(".rx-start-manual");
      assert.ok(grid.rps().every(rp => !rp.inputs.started_on.value));
      assert.doesNotMatch(content(form.querySelector(".rx-starts")), /参考 2026-01-15から/);
      if (mode === "missing") {
        assert.ok(!trigger.hidden && !trigger.getAttribute("aria-haspopup"));
        trigger.click();
        assert.equal(document.activeElement, form.querySelector('[name="start_all"]'));
        assert.ok(grid.rps().every(rp => !rp.inputs.started_on.value));
        continue;
      }
      if (["version", "partial", "lostEnd"].includes(mode)) {
        assert.ok(!trigger || trigger.hidden && !trigger.getAttribute("aria-haspopup"));
        continue;
      }
      assert.ok(!trigger.hidden);
      assert.match(content(trigger), clearEnd ? /開始日を指定.*1剤/ : /開始日を指定.*2剤/);
      trigger.click();
      const dialog = modal.opened();
      assert.match(content(dialog), /2026-01-14まで.*第3版.*期間未確定.*対象外.*頓服/s);
      const inputs = [...dialog.querySelectorAll("input")];
      const checks = inputs.filter(node => node.type === "checkbox"), date = inputs.find(node => node.type === "date");
      assert.equal(checks.length, clearEnd ? 1 : 2);
      if (clearEnd) assert.match(content(dialog), /剤2.*対象外.*剤1　日付を消去済み/s);
      assert.ok([...checks].every(check => !check.checked));
      assert.ok(!date.value);
      const apply = button(dialog, "選んだ剤に反映");
      assert.ok(apply.disabled);
      if (mode === "closed") {
        dialog.close();
        assert.equal(document.activeElement, trigger);
        assert.ok(!grid.usedStartReference);
        continue;
      }
      for (const check of checks) {
        check.checked = true;
        check.dispatchEvent(new StubEvent("change", {bubbles: true}));
      }
      date.value = "2026-01-15";
      date.dispatchEvent(new StubEvent("input", {bubbles: true}));
      if (mode === "changed") h.type(form, "2026-01-16", one.inputs.started_on);
      await h.applyBatch(apply);
      if (mode === "revised") {
        assert.equal(previews, 2);
        assert.ok(h.posts.every(([, body]) => !Object.hasOwn(body, "reference_ended_on")));
        assert.ok(dialog.open && apply.disabled && !grid.usedStartReference);
        assert.ok(grid.rps().every(rp => !rp.inputs.started_on.value));
        continue;
      }
      if (mode === "changed") {
        assert.equal(one.inputs.started_on.value, "2026-01-16");
        assert.equal(two.inputs.started_on.value, "");
        continue;
      }
      await settle();
      if (clearEnd) {
        assert.ok(!dialog.open && one.carry().endCleared && !one.inputs.started_on.value && !one.inputs.ended_on.value);
        assert.equal(two.inputs.started_on.value, "2026-01-15");
        assert.equal(two.inputs.ended_on.value, "2026-01-28");
        assert.equal(prn.inputs.started_on.value, "");
        h.type(form, "2026-01-17", one.inputs.started_on);
        await button(form, "同じ内容").onclick();
        await settle();
        const [[, saved]] = h.created();
        assert.equal(saved.period_origins[0].origin, "manual");
        assert.equal(saved.values.lines[0].started_on, "2026-01-17");
        assert.equal(saved.values.lines[0].ended_on, null);
        continue;
      }
      for (const rp of [one, two]) {
        assert.equal(rp.inputs.started_on.value, "2026-01-15");
        assert.equal(rp.periodOrigin, "manual");
      }
      assert.equal(prn.inputs.started_on.value, "");
      assert.equal(grid.usedStartReference, true);
      assert.match(content(grid.history.bar), /剤1・剤2.*前回第3版/);
      const period = h.run("rxConfirmation")(1, {...previous, lines: grid.collect().lines}, () => {}, form);
      assert.match(content(period), /未確定.*開始日未入力　1薬/);
      assert.doesNotMatch(content(period), /入力して保存/);
      h.type(form, "2026-01-17", one.inputs.started_on);
      button(form, "開始日を戻す").click();
      await settle();
      assert.equal(one.inputs.started_on.value, "2026-01-17");
      assert.equal(two.inputs.started_on.value, "");
      assert.equal(prn.inputs.started_on.value, "");
      assert.equal(h.created().length, 0);
    } finally {
      modal.restore();
      h.restore();
    }
  }
}
async function checkReferenceDates() {
  const early = "2026-01-12", late = "2026-01-14", start = "2026-01-15";
  for (const mode of ["switch", "tie", "clearEnd", "endOnly", "wrongEnd", "retry", "reverse", "incomplete", "missing", "digest", "id", "version",
    "date", "unselected", "members", "dropped", "drug", "period", "patient", "permission", "input", "cleared", "cancel", "retype", "changeDay"]) {
    const h = rxWorkspaceHarness({pharmacist: mode !== "switch"});
    const modal = captureStartDialog();
    let release;
    try {
      const endOnly = mode === "endOnly" || mode === "wrongEnd";
      const tie = mode === "tie" || mode === "clearEnd";
      const numbers = mode === "tie" ? [1, 1, 2, 3] : mode === "clearEnd" ? [1, 1, 2, 3, 3, 4] : [1, 1, 2, 3, 4];
      const lines = numbers.map((rp_no, i) => rxElectronicLine("合成薬" + (i + 1), {rp_no, drug_code: "69000000" + (i + 1),
        ...(i === numbers.length - 1 ? {form: "2", times: 3} :
          {days: 14, started_on: endOnly ? null : rp_no === 1 ? "2025-12-30" : "2026-01-01", ended_on: rp_no === 1 ? early : late})}));
      const previous = rxPreviousRecord({lines, rp_numbers: numbers, issued_on: "2025-12-30", effective_source_id: 31,
        prep_groups: [], mixes: [], period_confirmed_at: null, period_confirmed_by: null});
      h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
      const requests = [];
      h.writes["pharmacy/prescription.preview"] = async body => {
        if (!body.regular_starts) return rxChecked(body);
        const cleared = body.period_origins[3]?.origin === "cleared" && body.period_origins[4]?.origin === "cleared";
        const protectedEnd = cleared || body.values.lines[3]?.ended_on;
        const sameCount = mode === "tie" || protectedEnd;
        const lateRps = sameCount ? [2] : [2, 3];
        const day = body.reference_ended_on ?? (sameCount ? null : late);
        const groups = [{ended_on: early, rp_nos: [1], positions: [1, 2]},
          {ended_on: late, rp_nos: lateRps, positions: numbers.flatMap((n, i) => lateRps.includes(n) ? [i + 1] : [])}];
        const source = {reference_prescription_id: 7, reference_previous_version: 3, reference_previous_ended_on: day,
          reference_end_groups: groups, unconfirmed_reason: {code: "non_regular_mixed", has_non_regular_mix: true},
          eligible_rps: [], excluded_rps: [], preselected_rp_nos: [], initial_filled_count: 0,
          initial_confirm_periods: false, confirm_periods: false};
        for (const rp_no of new Set(numbers)) {
          const positions = numbers.flatMap((n, i) => rp_no === n ? [i + 1] : []);
          const end = lines[positions[0] - 1].ended_on;
          if (protectedEnd && rp_no === 3) source.excluded_rps.push({rp_no, positions,
            reasons: [cleared ? "explicitly_cleared" : "existing_period_preserved", "mixed_rp"]});
          else if (day && end === day) source.eligible_rps.push({rp_no, positions, days: 14, previous_ended_on: day,
            previous_prescription_id: 7, previous_version: 3, selected: false});
          else source.excluded_rps.push({rp_no, positions, reasons: [end ? "different_previous_end" : "prn_not_eligible"]});
        }
        const result = rxChecked(body, {regular_starts: {unconfirmed: source, carryover: null,
          lines: lines.map(({rp_no, ended_on}, i) => ({rp_no, position: i + 1, previous_ended_on: endOnly ? null : ended_on,
            decision: ended_on ? "reference_only" : "excluded", reasons: ["period_unconfirmed"]}))}});
        if (mode === "incomplete") groups[0].positions.pop();
        if (!body.reference_ended_on) return result;
        requests.push(day);
        if (requests.length === 1) {
          if (mode === "reverse") await new Promise(resolve => {release = resolve;});
          if (mode === "retry") throw new Error("合成の取得失敗");
          return result;
        }
        if (requests.length > 2) return result;
        switch (mode) {
          case "missing": delete source.reference_end_groups; break;
          case "digest": result.data.digest = "c".repeat(64); break;
          case "id": source.reference_prescription_id++; break;
          case "version": source.reference_previous_version++; break;
          case "date": source.reference_previous_ended_on = late; break;
          case "wrongEnd": source.eligible_rps[0].previous_ended_on = late; break;
          case "unselected": groups[1].ended_on = "2026-01-16"; break;
          case "members": groups[1].rp_nos.pop(); break;
          case "dropped": source.eligible_rps[0].positions.pop(); break;
          case "drug": result.data.lines[0].drug_name = "合成別薬"; break;
          case "period": result.data.period_review.can_register = false; break;
          case "patient": case "permission": case "input": case "cleared": case "cancel": case "retype": case "changeDay":
            await new Promise(resolve => {release = resolve;});
        }
        return result;
      };
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      h.type(form, start, form.querySelector('[name="issued_on"]'));
      h.flush();
      await settle();
      const trigger = form.querySelector(".rx-start-manual"), {grid} = form;
      if (mode === "incomplete") {assert.ok(trigger.hidden); continue;}
      if (mode === "clearEnd") {
        await clearReferenceEnd(h, form, grid.rps()[2]);
        assert.match(content(trigger), /定期2剤/);
      }
      trigger.click();
      const dialog = modal.opened();
      const inputs = type => dialog.querySelectorAll("input").filter(node => node.type === type);
      const radios = inputs("radio"), checks = () => inputs("checkbox"), [date] = inputs("date");
      const apply = button(dialog, "選んだ剤に反映");
      const choose = async node => {
        if (node.type === "radio") for (const radio of radios) radio.checked = false;
        node.checked = true;
        node.dispatchEvent(new StubEvent("change", {bubbles: true}));
        await settle();
      };
      const enter = value => {date.value = value; date.dispatchEvent(new StubEvent("input", {bubbles: true}));};
      if (mode === "clearEnd") assert.match(content(dialog), /剤3　日付を消去済み/);
      assert.equal(requests.length, 0);
      assert.deepEqual(radios.map(r => r.checked), [false, !tie]);
      assert.equal(document.activeElement, radios[tie ? 0 : 1]);
      assert.equal(checks().length, tie ? 0 : 2);
      assert.ok(!date.value && apply.disabled);
      if (!tie) {await choose(checks()[0]); enter("2026-01-16");}
      await choose(radios[0]);
      assert.deepEqual(requests, [early]);
      if (mode === "reverse" || mode === "retry") {
        assert.ok(apply.disabled && !checks().length && !date.value);
        if (mode === "retry") assert.match(content(dialog), /照合できません/);
        await choose(radios[1]);
        release?.();
        await settle();
        assert.equal(checks().length, 2);
        assert.ok(checks().every(check => !check.checked));
        assert.ok(!date.value && apply.disabled);
        continue;
      }
      assert.equal(checks().length, 1);
      assert.match(content(dialog), /剤1.*合成薬1、合成薬2.*対象外.*剤2.*頓服/s);
      assert.ok(!checks()[0].checked && !date.value && apply.disabled);
      await choose(checks()[0]);
      enter(start);
      await h.applyBatch(apply, true);
      assert.deepEqual(requests, [early, early], mode);
      const [one, two] = grid.rps();
      if (mode === "patient") h.model.patient = 2;
      if (mode === "permission") h.model.meta.write_level = "none";
      if (mode === "input" || mode === "cleared") h.type(form, "2026-01-18", two.inputs.started_on);
      if (mode === "cleared") h.type(form, "", two.inputs.started_on);
      if (mode === "cancel") dialog.close();
      if (mode === "retype") {enter("2026-01-16"); enter(start);}
      if (mode === "changeDay") {
        await choose(radios[1]);
        assert.ok(!date.value && apply.disabled);
        assert.deepEqual(requests, [early, early, late]);
      }
      release?.();
      await settle();
      if (mode === "changeDay") assert.equal(checks().length, 2);
      if (mode === "switch" || tie || mode === "endOnly") {
        assert.ok(!dialog.open && grid.usedStartReference);
        assert.equal(document.activeElement, one.inputs.started_on);
        assert.equal(one.inputs.started_on.value, start);
        assert.ok(grid.rps().slice(1).every(rp => !rp.inputs.started_on.value));
        assert.ok(grid.collect().lines.slice(0, 2).every(line => line.started_on === start && line.ended_on === "2026-01-28"));
        assert.equal(one.periodOrigin, "manual");
        await button(form, "同じ内容").onclick();
        await settle();
        const [[, saved]] = h.created();
        assert.ok(!saved.confirm_periods && !saved.carryover && !Object.hasOwn(saved, "reference_ended_on"));
        assert.ok(!Object.hasOwn(saved.values, "reference_ended_on"));
        assert.ok(saved.period_origins.slice(0, 2).every(item => item.origin === "manual"));
        if (mode === "clearEnd") {
          assert.ok(grid.rps()[2].carry().endCleared);
          assert.ok(saved.period_origins.slice(3, 5).every(item => item.origin === "cleared"));
          assert.ok(saved.values.lines.slice(3, 5).every(line => !line.started_on && !line.ended_on));
        }
      } else {
        assert.equal(one.inputs.started_on.value, "", mode);
        assert.equal(two.inputs.started_on.value, mode === "input" ? "2026-01-18" : "");
        if (mode === "cleared") assert.equal(two.periodOrigin, "cleared");
        assert.ok(!grid.usedStartReference && !h.created().length);
      }
      assert.ok(h.posts.every(([path, body]) => !Object.hasOwn(body, "reference_ended_on") ||
        path.endsWith("prescription.preview") && body.regular_starts === true && !body.schedule_preview));
    } finally {
      modal.restore();
      h.restore();
    }
  }
}
module.exports = [whenPharmacy(collected("1869 unconfirmed groups by recorded end date", checkReferenceDates)),
  whenPharmacy(collected("1869 explicit manual date for unconfirmed regular courses", checkUnconfirmedStarts)),
  whenPharmacy(collected("1423 checkRxStarts", checkRxStarts)),
  whenPharmacy(collected("1878 checkRegularStarts", checkRegularStarts)),
  whenPharmacy(collected("1878 checkStartDifferences", checkStartDifferences))];
