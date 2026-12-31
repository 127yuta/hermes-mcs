"use strict";
// Prescription entry U09 (#1656), U10 (#1657), U11 (#1658), U12 (#1659):
// recovery from scan failure/interruption, review jump & status clarity, narrow-screen parity, and synthetic comparison.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {Element, StubEvent, document, sandbox, content, button, settle, listeners} = require("../runtime");
const {rxReviewLinks, rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine, rxFillLine, rxChecked, RX_TEST_AM} = require("../rx_support");
const {checkDisplaySources, checkDisplayCases, checkDisplayEditor, checkReworkScenarios} = require("../rx_display_cases");
const {whenPharmacy, collected} = require("../registry");

const fixture = require("../../../fixtures/rx_read_scan.json");
const scanPath = "api/hc/pharmacy/prescription.scan";

const sendPhoto = (panel, size = 24) => {
  const input = panel.querySelector("input");
  input.files = [{size}];
  return input.onchange();
};

async function checkU09RecoveryAndProtection() {
  const h = rxWorkspaceHarness(), navigator = sandbox.navigator;
  const originalHidden = document.hidden, originalRoot = document.documentElement;
  const beforeVis = new Set(listeners.visibilitychange || []);
  const fireVisibility = () => {
    // The shared form visibility listener predates this scan. Exercise it
    // without running unrelated listeners for the rest of the application.
    for (const form of document.body.querySelectorAll(".rx-workspace")) {
      form.entryVisibility?.(document.hidden || Boolean(document.documentElement?.hidden));
    }
    for (const fn of (listeners.visibilitychange || []).filter(f => !beforeVis.has(f))) fn({type: "visibilitychange"});
  };
  try {
    const openedDrafts = [];
    let scanReply = {ok: true, data: fixture.complete};
    h.writes["pharmacy/prescription.scan"] = () => scanReply;
    h.writes["pharmacy/prescription.scan-start"] = () => ({ok: true, data: {ok: true}});
    h.writes["pharmacy/prescription.scan-discard"] = () => ({ok: true, data: {}});
    const open = (onClose = () => {}) => h.run("openScan")(1, (area, rows, close, active) => {
      openedDrafts.push(rows);
      return h.run("rxReadQueue")(area, rows, close, active, 1, () => {});
    }, () => true, onClose);

    // 1. Reason-specific fallback actions for no_codes, unreadable, unsupported_version, and scan_limit.
    const panel = open();
    document.body.append(panel);
    for (const [reply, expected] of [
      [{ok: true, data: {...fixture.mixed, reason: "no_codes", detected: 0, ignored: 0, unreadable: 0}}, /コードが見つかりません/],
      [{ok: true, data: {...fixture.mixed, reason: "unreadable"}}, /反射やぼけ/],
      [{ok: true, data: {...fixture.mixed, reason: "unsupported_version"}}, /この版のコードには対応していません/],
      [{ok: false, data: {error: "scan_limit"}}, /混み合って/],
    ]) {
      scanReply = reply;
      await sendPhoto(panel);
      assert.match(content(panel), expected);
      const manual = button(panel, "手入力に切り替える");
      assert.ok(manual && !manual.closest(".rx-scan-actions").hidden, "manual fallback is offered for " + expected);
    }

    // 2. Incomplete continuation and patient mismatch never carry unverified lines into an editor.
    scanReply = {ok: true, data: fixture.waiting};
    await sendPhoto(panel);
    assert.equal(openedDrafts.length, 0);
    scanReply = {ok: true, data: fixture.patient_mismatch};
    await sendPhoto(panel);
    assert.match(content(panel), /一致しません/);
    assert.equal(openedDrafts.length, 0);

    // 3. Phone interruption (document.hidden true -> false): camera stops, active patient resumes, switched patient leaves.
    let stopped = false;
    sandbox.navigator = {mediaDevices: {getUserMedia: async () => ({getTracks: () => [{stop() {stopped = true;}}]})}};
    const camBtn = button(panel, "コードを撮る");
    await camBtn.onclick();
    document.hidden = true;
    fireVisibility();
    assert.ok(stopped, "camera stream stops on hidden");
    document.hidden = false;
    fireVisibility();
    assert.ok(panel.isConnected, "same patient stays active after interruption");

    // 4. Open draft, edit 1 of 12 drugs, survive interruption, and discard when patient changes.
    const twelve = Array.from({length: 12}, (_, i) => rxElectronicLine("合成錠" + (i + 1), {
      rp_no: Math.floor(i / 2) + 1, drug_code: String(690000101 + i), days: 14, selection_digest: "a".repeat(64),
    }));
    const largeDraft = {
      ...fixture.complete,
      prescription_count: 1, rp_count: 6, line_count: 12,
      drafts: [{
        read_id: "read-u09-12", source_kind: "rx", source_ref: "ref-u09-12", patient: "match",
        source_version: "11", date_basis: "issued", rp_count: 6, line_count: 12, checks: [], dispensed_on: null,
        record: {
          issued_on: "2026-12-20", institution: "合成U09医院", department: "内科", prescriber: "",
          prescription_kind: "", lines: twelve,
          product_units: Object.fromEntries(twelve.map((_, i) => [String(i + 1), "錠"])),
          direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM},
        },
      }],
    };
    scanReply = {ok: true, data: largeDraft};
    await sendPhoto(panel);
    // The shared screen can already be covered by the time scan-start returns a single prescription.
    const startScan = h.writes["pharmacy/prescription.scan-start"];
    let complete;
    h.writes["pharmacy/prescription.scan-start"] = () => new Promise(resolve => {complete = resolve;});
    const starting = button(panel, "処方入力へ").onclick();
    await settle();
    document.documentElement = {hidden: true};
    document.activeElement = document.body;
    complete(startScan());
    await starting;
    h.writes["pharmacy/prescription.scan-start"] = startScan;
    await settle();
    const form = panel.querySelector(".rx-workspace");
    assert.ok(form, "workspace opened from scan");
    const compared = [];
    h.writes["pharmacy/prescription.preview"] = body => {
      compared.push(body.values.lines[2].dosage.amount);
      const answer = rxChecked(body, {duplicate: {issued_on: body.values.issued_on, prescription_id: 6}});
      answer.data.header.issued_on_basis = "rx_51";
      return answer;
    };
    const row3 = form.grid.rows()[2];
    h.flush(); await settle();
    assert.deepEqual(compared, []);
    document.documentElement.hidden = false;
    form.entryVisibility(false);
    await settle();
    assert.equal(compared.length, 1, "the initial comparison resumes on unlock");
    assert.match(content(form.querySelector(".rx-read-notices")), /処方ID 6/);
    assert.ok(form.querySelector(".rx-entry-return").hidden && document.activeElement === document.body);
    compared.length = 0;
    h.type(form, "2", row3.inputs.amount);
    row3.inputs.amount.focus();
    row3.inputs.amount.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    document.hidden = true;
    fireVisibility();
    document.activeElement = document.body;
    h.flush(); await settle();
    assert.deepEqual(compared, [], "the comparison paused while the tab was hidden");
    document.hidden = false;
    fireVisibility();
    await settle();
    assert.deepEqual(compared, ["2"]);
    assert.match(content(form.querySelector(".rx-read-notices")), /処方ID 6/);
    assert.equal(row3.inputs.amount.value, "2", "unsaved edit survives interruption");
    assert.ok(document.activeElement === document.body, "a tab return must not summon the keyboard");
    assert.ok(!form.querySelector(".rx-entry-return").hidden);
    button(form, "編集に戻る").click();
    assert.ok(document.activeElement === row3.inputs.amount, "explicit return focuses the edited field");

    // On a shared PC the debounce can expire after the tab returns but before the screen is unlocked.
    h.type(form, "3", row3.inputs.amount);
    row3.inputs.amount.focus();
    document.hidden = true;
    fireVisibility();
    document.activeElement = document.body;
    document.documentElement = {hidden: true};
    document.hidden = false;
    fireVisibility();
    h.flush(); await settle();
    assert.deepEqual(compared, ["2"]);
    assert.ok(form.querySelector(".rx-entry-return").hidden);
    assert.doesNotMatch(content(form.querySelector(".rx-read-notices")), /処方ID 6/);
    document.documentElement.hidden = false;
    form.entryVisibility(false);
    await settle();
    assert.deepEqual(compared, ["2", "3"]);
    assert.match(content(form.querySelector(".rx-read-notices")), /処方ID 6/);
    assert.ok(!form.querySelector(".rx-entry-return").hidden && document.activeElement === document.body);
    // No tab event: checking shared-PC activity can cover just the screen.
    button(form, "編集に戻る").click();
    h.type(form, "4", row3.inputs.amount);
    document.documentElement.hidden = true;
    form.entryVisibility(true);
    document.activeElement = document.body;
    h.flush(); await settle();
    assert.deepEqual(compared, ["2", "3"]);
    document.documentElement.hidden = false;
    form.entryVisibility(false);
    await settle();
    assert.deepEqual(compared, ["2", "3", "4"]);
    assert.match(content(form.querySelector(".rx-read-notices")), /処方ID 6/);
    assert.ok(!form.querySelector(".rx-entry-return").hidden && document.activeElement === document.body);

    // A lookup completing in the background changes the comparison, not the previous focus target.
    button(form, "編集に戻る").click();
    document.hidden = true;
    fireVisibility();
    document.activeElement = document.body;
    h.type(form, "5", row3.inputs.amount);
    h.flush(); await settle();
    assert.deepEqual(compared, ["2", "3", "4"]);
    document.hidden = false;
    fireVisibility();
    await settle();
    assert.deepEqual(compared, ["2", "3", "4", "5"]);
    assert.ok(form.querySelector(".rx-entry-return").hidden && document.activeElement === document.body);
    delete h.writes["pharmacy/prescription.preview"];

    // Switching patient while hidden invalidates the scan on return.
    h.model.patient = 2;
    document.hidden = false;
    fireVisibility();
    assert.ok(!panel.isConnected, "panel closes on patient switch");
    assert.equal(h.created().length, 0);

    h.model.patient = 1;
    await checkParkedEditors(h, largeDraft, fireVisibility);
  } finally {
    document.hidden = originalHidden;
    if (originalRoot === undefined) delete document.documentElement;
    else document.documentElement = originalRoot;
    if (navigator === undefined) delete sandbox.navigator;
    else sandbox.navigator = navigator;
    h.restore();
  }
}

async function checkReturnToInstruction() {
  const h = rxWorkspaceHarness({pharmacist: true}), originalHidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null});
  h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, row = grid.rows()[3], before = JSON.stringify(grid.collect());
    const bar = form.querySelector(".rx-entry-return"), back = button(bar, "編集に戻る");
    const visibility = hidden => {
      document.hidden = hidden;
      return form.entryVisibility(hidden);
    };
    for (const [kind, title, name] of [
      ["mix", "混合", "prep_ratio"], ["processing", "加工", "ix_evidence_version"], ["narcotic_pca", "麻薬PCA", "ix_basal_amount"],
    ]) {
      const mix = kind === "mix";
      if (mix) grid.openPrep(kind, row, grid.prep.mixes[0]);
      else grid.openInstruction(kind, row);
      const editor = mix ? grid.prepPanel : grid.instructionPanel;
      if (!mix) {
        const state = editor.querySelector('[name="ix_status"]');
        state.value = "confirmed";
        state.onchange();
      }
      const input = editor.querySelector(`[name="${name}"]`);
      const value = mix ? "2:30" : kind === "processing" ? "合成第3版" : "1.50";
      h.type(form, value, input);
      input.focus();
      input.setSelectionRange(1, 3);
      assert.ok(form.draftRestoreBlock());
      for (const composing of [true, false]) {
        h.press(form, "Escape", {isComposing: composing});
        assert.ok(form.contains(input));
        assert.equal(input.value, value);
      }
      const hide = () => {
        input.focus();
        visibility(true);
        document.activeElement = document.body;
        input.setSelectionRange(0, 0);
      };
      hide();
      await visibility(false);
      const position = mix ? "剤2" : "剤2・2薬目";
      assert.ok(!bar.hidden && content(bar).includes(position + "　" + title + "の入力途中（未反映）"));
      if (mix) assert.doesNotMatch(content(bar), /薬目/, "both members of the mixture are selected");
      assert.ok(document.activeElement === document.body);
      back.click();
      assert.ok(bar.hidden && document.activeElement === input);
      assert.deepEqual([input.selectionStart, input.selectionEnd], [1, 3]);
      assert.equal(JSON.stringify(grid.collect()), before);
      // The second call interrupts a patient read. Only the last response may
      // decide whether the original selection belongs to the same patient data.
      const patients = [];
      h.answers["hc/patient"] = () => new Promise(resolve => patients.push(resolve));
      hide();
      const first = visibility(false);
      assert.equal(form.reviewPatient(), null);
      visibility(true);
      const last = visibility(false);
      assert.equal(patients.length, 2);
      patients[1]({patient: h.patient});
      await last;
      patients[0]({patient: updatedPatient(h)});
      await first;
      await settle();
      delete h.answers["hc/patient"];
      assert.ok(!bar.hidden && !back.hidden && document.activeElement === document.body, kind);
      back.click();
      assert.ok(document.activeElement === input);
      assert.deepEqual([input.value, input.selectionStart, input.selectionEnd], [value, 1, 3]);
      assert.equal(JSON.stringify(grid.collect()), before);
      // The default non-resident write level is sufficient to enter a prescription.
      const {actor, resident, meta} = h.model, level = meta.write_level;
      h.model.resident = false;
      meta.write_level = "nonclinical_write";
      hide();
      await visibility(false);
      assert.ok(!bar.hidden && document.activeElement === document.body);
      visibility(true); // A second interruption with no field focused keeps the first return point.
      await visibility(false);
      back.click();
      assert.ok(bar.hidden && document.activeElement === input);
      assert.deepEqual([input.selectionStart, input.selectionEnd], [1, 3]);
      // Until an operator is selected the same local form can resume, but a new operator must not inherit it.
      h.model.actor = null;
      hide();
      await visibility(false);
      assert.ok(!bar.hidden && document.activeElement === document.body);
      // Moving through a button with the keyboard does not select another input.
      button(editor, "やめる").focus();
      visibility(true);
      document.activeElement = document.body;
      await visibility(false);
      back.click();
      assert.ok(bar.hidden && document.activeElement === input);
      assert.deepEqual([input.selectionStart, input.selectionEnd], [1, 3]);
      hide();
      h.model.actor = actor;
      await visibility(false);
      assert.ok(bar.hidden && document.activeElement === document.body);
      h.model.resident = resident;
      meta.write_level = level;
      // Disallow a stale return both before and after the guide appeared.
      for (const [owner, key, next] of [[h.model, "patient", 2], [h.model, "actor", 8],
        [h.model, "assignmentRevision", 7], [h.model, "readOnly", true], [h.model.meta, "write_level", "nonclinical_write"],
        [record, "version", 4], [form, "hidden", true]]) {
        const old = owner[key];
        for (const late of [false, true]) {
          hide();
          if (late) await visibility(false);
          owner[key] = next;
          if (!late) await visibility(false);
          back.click();
          assert.ok(bar.hidden && document.activeElement === document.body, key);
          owner[key] = old;
        }
      }
      if (!mix) {
        grid.openInstruction("schedule", grid.rows()[0]);
        assert.ok(form.contains(input) && input.value === value);
      }
      button(editor, "やめる").click();
      assert.ok(!form.draftRestoreBlock());
      assert.equal(JSON.stringify(grid.collect()), before);
    }
    // Change the selection after opening. The return point must never name a deselected drug.
    for (const group of [true, false]) {
      if (group) grid.openPrep("group", row);
      else grid.openInstruction("processing", row);
      const editor = group ? grid.prepPanel : grid.instructionPanel;
      const checks = editor.querySelectorAll(group ? '[name="prep_member"]' : '[name="ix_target"]');
      for (const [selection, expected] of [
        [[2], /剤2・1薬目/], [[0, 1], /剤1　/], [[0, 2], /^(?!.*剤\d)/], [[], /^(?!.*剤\d)/],
      ]) {
        checks.forEach((input, i) => {input.checked = selection.includes(i);});
        checks[2].focus();
        visibility(true);
        document.activeElement = document.body;
        await visibility(false);
        assert.ok(!bar.hidden);
        assert.match(content(bar), expected);
        assert.doesNotMatch(content(bar), /剤2・2薬目/);
        back.click();
        assert.ok(document.activeElement === checks[2]);
        assert.equal(JSON.stringify(grid.collect()), before);
      }
      button(editor, "やめる").click();
    }
    for (const [kind, name, value] of [
      ["topical_mix", "ix_site_location", "合成の部位"], ["powder_liquid_mix", "ix_packets_count", "18"],
    ]) {
      grid.openInstruction(kind, row);
      const editor = grid.instructionPanel, state = editor.querySelector('[name="ix_status"]');
      state.value = "confirmed";
      state.onchange();
      const input = editor.querySelector(`[name="${name}"]`), detail = input.closest("details");
      detail.open = true;
      h.type(form, value, input);
      input.focus();
      h.press(form, "Escape", {isComposing: true});
      assert.ok(detail.open);
      h.press(form, "Escape");
      assert.ok(!detail.open && document.activeElement === detail.querySelector("summary"));
      assert.ok(form.contains(input) && input.value === value && form.draftRestoreBlock());
      assert.equal(JSON.stringify(grid.collect()), before);
      button(editor, "やめる").click();
    }
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {
    document.hidden = originalHidden;
    form.remove();
    h.restore();
  }
}

async function checkParkedEditors(h, largeDraft, fireVisibility) {
  // Keep the real queue mounted. Its first editor precedes the parked manual form in DOM order.
  h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
  const previous = rxPreviousRecord();
  h.answers["hc/pharmacy/prescriptions"] = q => q?.part === "previous-regular"
    ? {patient_id: 1, issued_on: q.issued_on ?? "", on: q.issued_on ?? "", through: q.issued_on ?? "",
      items: [{...previous, source_key: h.run("rxDoSourceKey")(previous), issues: [], positions: []}],
      unresolved: []}
    : {items: [previous], previous: [previous], more: false};
  const card = h.run("rxHistory")(1, () => true, () => {});
  document.body.append(card);
  await settle();
  const manual = button(card, "手入力"), adder = card.querySelector(".hc-adder");
  manual.click();
  await settle();
  const entry = adder.firstChild, drug = entry.grid.rows()[0].inputs;
  h.type(entry, "2026-12-23", entry.querySelector('[name="issued_on"]'));
  h.type(entry, "合成未保存錠", drug.drug_name);
  h.type(entry, "1.75", drug.amount);
  const focus = input => {
    input.focus();
    input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
  };
  focus(drug.amount);
  const back = () => card.querySelector(".rx-parked-resume");
  const toScan = () => card.querySelector(".rx-parked-scan-resume");
  manual.click();
  assert.ok(adder.hidden && manual.hidden, "collapse leaves only the parked entry button");
  assert.equal(document.activeElement, back());
  back().click();
  assert.ok(!adder.hidden && !manual.hidden && document.activeElement === drug.amount);
  const launch = () => button(card, "別の処方をQRで撮る").click();
  drug.drug_name.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
  launch();
  assert.ok(!adder.hidden && !card.querySelector(".rx-scan"));
  drug.drug_name.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
  launch();
  const scan = card.querySelector(".rx-scan"), parked = card.querySelector(".rx-unsaved-parked");
  assert.ok(scan && !parked.hidden && adder.hidden && manual.hidden);
  assert.match(content(parked), /未保存の手入力（1薬）/);
  assert.equal(back().textContent, "手入力に戻る");
  let grant, stopped = false;
  sandbox.navigator = {mediaDevices: {getUserMedia: () => new Promise(resolve => {grant = resolve;})}};
  const lateCamera = button(scan, "コードを撮る").onclick();
  back().click();
  grant({getTracks: () => [{stop() {stopped = true;}}]});
  await lateCamera;
  assert.ok(stopped && scan.hidden && document.activeElement === drug.amount);
  toScan().click();
  sandbox.navigator = {mediaDevices: {async getUserMedia() {throw Object.assign(new Error(), {name: "NotAllowedError"});}}};
  await button(scan, "コードを撮る").onclick();
  assert.match(content(scan), /カメラを使えません/);
  for (const label of ["手入力に切り替える", "前回Doに切り替える"]) {
    const other = button(scan, label);
    assert.ok(other.hidden || other.parentNode.hidden);
    await other.onclick();
    assert.ok(scan.isConnected && !scan.hidden, "an unavailable fallback cannot close the scan");
  }
  back().click();
  assert.ok(scan.hidden && !adder.hidden && document.activeElement === drug.amount);
  toScan().click();
  h.writes["pharmacy/prescription.scan"] = () => ({ok: true, data: {...largeDraft, prescription_count: 3, rp_count: 18, line_count: 36,
    drafts: [1, 2, 3].map(i => ({...largeDraft.drafts[0], read_id: "u09-" + i, source_ref: "ref-" + i}))}});
  const discards = () => h.posts.filter(([path]) => path === scanPath + "-discard").length;
  const before = discards();
  await sendPhoto(scan);
  let confirmStart;
  h.writes["pharmacy/prescription.scan-start"] = () => new Promise(resolve => {confirmStart = resolve;});
  const starting = button(scan, "処方入力へ").onclick();
  back().click();
  assert.ok(!scan.hidden && adder.hidden, "an in-flight start cannot open another editor");
  confirmStart({ok: true, data: {ok: true}});
  await starting;
  scan.querySelector(".rx-read-select").click();
  await settle();
  const first = scan.querySelector(".rx-workspace"), dose = first.grid.rows()[2].inputs.amount;
  h.type(first, "2.75", dose);
  focus(dose);
  manual.click();
  assert.ok(adder.hidden && !scan.hidden, "the old toolbar action cannot bypass the active scan");
  dose.dispatchEvent(new StubEvent("compositionstart", {bubbles: true}));
  back().click();
  assert.ok(adder.hidden && !scan.hidden);
  dose.dispatchEvent(new StubEvent("compositionend", {bubbles: true}));
  for (let round = 0; round < 2; round++) {
    back().click();
    assert.ok(scan.hidden && !adder.hidden && document.activeElement === drug.amount);
    assert.equal(entry.querySelector('[name="issued_on"]').value, "2026-12-23");
    assert.equal(drug.drug_name.value, "合成未保存錠");
    assert.equal(drug.amount.value, "1.75");
    fireVisibility();
    assert.equal(document.activeElement, drug.amount, "a paused scan never takes focus on visibility change");
    toScan().click();
    assert.ok(adder.hidden && !scan.hidden && document.activeElement === dose);
    assert.equal(dose.value, "2.75");
    assert.match(content(parked), /未保存の手入力（1薬）/);
  }
  first.querySelector(".rx-read-switch").click();
  assert.equal(scan.querySelectorAll(".rx-read-select").length, 3);
  back().click();
  toScan().click();
  scan.querySelector(".rx-read-select").click();
  assert.equal(scan.querySelector(".rx-workspace"), first);
  assert.equal(dose.value, "2.75");
  assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  assert.equal(discards(), before);
  h.review(() => false);
  await button(scan, "やめる").onclick();
  assert.ok(!scan.hidden && adder.hidden && scan.isConnected);
  h.review(() => true);
  await button(scan, "やめる").onclick();
  assert.equal(discards(), before + 1);
  assert.ok(!scan.isConnected && !adder.hidden && adder.firstChild === entry && h.run("hasEditors")(entry));

  // Only discarding the manual draft explicitly makes a new 前回Do possible.
  launch();
  const denied = card.querySelector(".rx-scan");
  await button(denied, "コードを撮る").onclick();
  back().click();
  await adder.lastChild.onclick();
  assert.ok(!adder.firstChild && document.activeElement === toScan());
  toScan().click();
  const copy = button(denied, "前回Doに切り替える");
  assert.ok(!copy.hidden);
  assert.doesNotMatch(content(denied), /中断した入力は残っています/);
  await copy.onclick();
  await settle();
  assert.ok(!denied.isConnected && !adder.hidden && adder.firstChild !== entry);
  assert.equal(adder.firstChild.querySelector('[name="institution"]').value, previous.institution);
  card.remove();
}

async function checkU09RegisteredScan() {
  for (const source of ["手入力", "訂正"]) for (const destination of ["receipt", "other", "resume"]) {
    const h = rxWorkspaceHarness({readBasis: "rx_51"}), current = () => true;
    let card;
    try {
      const previous = rxPreviousRecord();
      h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
      h.answers["hc/pharmacy/prescriptions"] = {items: [previous], previous: [previous], more: false};
      const drafts = (source === "訂正" ? [1, 2] : [1]).map(i => ({
        read_id: "read-" + i, source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null, checks: [],
        record: {issued_on: "2026-12-20", institution: "合成医院" + i, department: "", prescriber: "", prescription_kind: "",
          lines: [rxElectronicLine("合成読取薬" + i, {selection_digest: "a".repeat(64)})],
          product_units: {"1": "錠"}, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}},
      }));
      h.writes["pharmacy/prescription.scan"] = () => ({ok: true, data: {...fixture.complete, drafts,
        prescription_count: drafts.length, rp_count: drafts.length, line_count: drafts.length}});
      h.writes["pharmacy/prescription.scan-start"] = () => ({ok: true, data: {ok: true}});
      h.writes["pharmacy/prescription.scan-discard"] = () => ({ok: true, data: {}});
      let finish;
      h.writes["pharmacy/prescription.create"] = ({values}) => new Promise(resolve => {
        finish = () => resolve({ok: true, data: {record: {...values, prescription_id: 50 + h.created().length, version: 1,
          rp_numbers: [1], entry_method: "read", dispensed_on: null, issued_on_basis: "rx_51",
          read_source_kind: "rx", read_source_version: "11"}}});
      });
      card = h.run("rxHistory")(1, current);
      await settle();
      const row = card.querySelector(".rx-record"), adder = card.querySelector(".hc-adder");
      if (source === "訂正") {
        row.open = true;
        row.ontoggle();
        await button(row, "直す").onclick();
      } else button(card, "手入力").click();
      const form = card.querySelector(".rx-workspace"), drug = form.grid.rows()[0].inputs;
      if (source === "手入力") h.type(form, "合成未保存錠", drug.drug_name);
      h.type(form, "1.75", drug.amount);
      drug.amount.focus();
      drug.amount.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      button(card, "別の処方をQRで撮る").click();
      const scan = card.querySelector(".rx-scan"), elsewhere = card.querySelector(".rx-open-dispensing-sources");
      await sendPhoto(scan);
      await button(scan, "処方入力へ").onclick();
      for (const [index, draft] of drafts.entries()) {
        scan.querySelector(".rx-read-select")?.click();
        await settle();
        // Chrome releases focus when the registration control is disabled.
        document.body.focus();
        const saving = scan.querySelector(".rx-workspace").onsubmit({preventDefault() {}});
        await settle();
        assert.equal(h.created()[index]?.[1].read.id, draft.read_id);
        const parked = card.querySelector(".rx-unsaved-parked");
        const moved = {other: elsewhere, resume: parked.querySelector(".rx-parked-resume")}[destination];
        if (moved) moved.focus();
        // The DOM stub does not clear focus when replaceChildren detaches a focused descendant.
        const replace = parked.replaceChildren.bind(parked);
        parked.replaceChildren = (...nodes) => {
          if (parked.contains(document.activeElement)) document.body.focus();
          replace(...nodes);
        };
        finish();
        await saving;
        assert.ok(source === "訂正" ? !row.open && form.hidden : adder.hidden, "a scan receipt never reopens another prescription");
        const next = scan.querySelector(".rx-read-select"), receipt = card.querySelector(".rx-saved-next");
        assert.equal(Boolean(next), index + 1 < drafts.length);
        assert.equal(current.workTarget.prescription, 51 + index);
        assert.equal(receipt.dataset.prescription, String(current.workTarget.prescription));
        assert.ok(document.activeElement === (moved || next || receipt.querySelector("button")));
        if (destination === "resume") {
          assert.ok(moved.isConnected && !moved.hidden && !parked.hidden, "a delayed save keeps the focused return action visible");
          assert.equal(moved.textContent, source + "に戻る");
          assert.ok(card.querySelector(".rx-open-current").hidden);
        }
      }
      assert.ok(!scan.isConnected && h.run("hasEditors")(form) && !card.rxStart.idle());
      assert.equal(h.created().length, drafts.length);
      assert.equal(h.updated().length, 0);
      const resume = button(card, source + "に戻る");
      assert.ok(!resume.hidden);
      resume.click();
      if (source === "訂正") {
        assert.notEqual(document.activeElement, drug.amount, "the edition must be checked before moving focus");
        await settle();
      }
      assert.ok(document.activeElement === drug.amount && drug.amount.value === "1.75");
      if (source === "訂正" && destination === "resume") {
        button(card, "別の処方をQRで撮る").click();
        assert.ok(form.hidden);
        form.grid.viewSource().version++;
        button(card, "訂正に戻る").click();
        assert.ok(!form.hidden && document.activeElement !== drug.amount);
        assert.match(content(form.querySelector(".rx-next")), /処方の版が変わり/);
        assert.equal(h.updated().length, 0);
      }
    } finally {card?.querySelector(".rx-scan")?.leave(); h.restore();}
  }
}

async function checkU10ConfirmReturnAndStates() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [
      rxElectronicLine("合成錠A", {rp_no: 1, drug_code: "690000201", amount: "1", days: 14}),
      rxElectronicLine("合成錠B", {rp_no: 2, drug_code: "690000202", amount: "2", days: 14}),
    ];
    const form = h.run("rxForm")(1, null, async () => {
      if (failHistory) throw new Error("history refresh failed");
    });
    let failHistory = false;
    document.body.append(form);
    await settle();
    assert.equal(form.dataset.rxStatus, "unsaved");
    assert.equal(button(form, "登録前に確認").getAttribute("aria-label"), null, "visible button name 登録前に確認 is not overridden by aria-label");
    assert.equal(button(form, "登録前に確認").title, "登録内容を確認して登録");

    // Missing required fields mark invalid status without creating.
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(form.dataset.rxStatus, "invalid");
    assert.equal(h.created().length, 0);

    // Fill 2 RPs and inspect review dialog.
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    await rxFillLine(h, form, lines[0]);
    const second = form.grid.pendingRow();
    h.type(form, lines[1].drug_name, second.inputs.drug_name);
    await rxFillLine(h, form, lines[1], second);
    assert.equal(form.dataset.rxStatus, "unsaved");

    // Each correction takes one action in its own review and leaves the draft untouched.
    let reviewSeen = null;
    const origReview = sandbox.reviewAction;
    try {
      for (const [pattern, field] of [
        [/処方日.*修正/, form.querySelector('[name="issued_on"]')],
        [/剤2 .*服用開始日.*修正/, form.grid.rps()[1].inputs.started_on],
        [/合成錠B.*薬品名.*修正/, form.grid.rows()[1].inputs.drug_name],
      ]) {
        sandbox.reviewAction = async opts => {
          reviewSeen = opts;
          assert.equal(form.dataset.rxStatus, "reviewing");
          const links = rxReviewLinks(opts).filter(b => pattern.test(b.getAttribute("aria-label")));
          assert.equal(links.length, 1);
          links[0].click();
          return null;
        };
        await form.onsubmit({preventDefault() {}});
        await settle();
        assert.ok(document.activeElement === field, String(pattern));
        assert.equal(h.created().length + h.updated().length, 0);
      }
    } finally {sandbox.reviewAction = origReview;}

    assert.ok(reviewSeen.fields.some(([k, v]) => k === "作成される記録" && /処方 \+1・調剤作業 \+1/.test(v)));
    assert.equal(form.grid.rows()[0].inputs.amount.value, "1", "unchanged row keeps its value");

    // Edit drug 2 amount, then test unknown outcome -> cannot open new create, only resend.
    h.type(form, "3", form.grid.rows()[1].inputs.amount);
    const origCrypto = sandbox.crypto;
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000010"};
    h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
    try {
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(form.dataset.rxStatus, "unknown");
      assert.match(content(form.querySelector(".rx-entry-state")), /登録結果が不明/);
      assert.ok(!form.querySelector(".rx-resend").hidden);

      // Resend succeeds, but history refresh fails -> saved_history_failed, no duplicate write.
      delete h.writes["pharmacy/prescription.create"];
      failHistory = true;
      await form.querySelector(".rx-resend").onclick();
      await settle();
      assert.equal(form.dataset.rxStatus, "saved_history_failed");
      assert.match(content(form.querySelector(".rx-entry-state")), /登録済み（履歴更新に失敗）/);
      assert.equal(h.created().length, 2, "only the identical request_key resend is issued");
      assert.deepEqual(h.created()[0][1], h.created()[1][1]);

      // Edit saved prescription -> review shows update (+0 new reception).
      h.type(form, "28", form.grid.rps()[0].inputs.days);
      failHistory = false;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.ok(h.reviews.at(-1).fields.some(([k, v]) => k === "作成される記録" && /新規受付 \+0/.test(v)));
      assert.equal(h.updated().length, 1);
      assert.equal(form.dataset.rxStatus, "saved");
    } finally {
      delete h.writes["pharmacy/prescription.create"];
      if (origCrypto === undefined) delete sandbox.crypto;
      else sandbox.crypto = origCrypto;
    }
    form.remove();

    // U10 60-drug review jumps stay structured and compact (no 60-button bloat), and Q17 dispensingLink is wired.
    const sixty = Array.from({length: 60}, (_, i) => rxElectronicLine("合成大処方" + (i + 1), {
      rp_no: Math.floor(i / 2) + 1, drug_code: String(690000701 + i), amount: "1", days: 14,
    }));
    const dl = {read_source_id: 88, expected_version: 2};
    const pairs = [{prescription_position: 1, source_position: 1},
      ...sixty.slice(1).map((line, i) => ({prescription_position: i + 2, unmatched_reason: "missing"}))];
    h.model.staff[0].qualifications = ["pharmacy.pharmacist"];
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {
      digest: body.dispensing_link.pairs ? "c".repeat(64) : null,
      dispensing_link: {source: {read_source_id: 88, version: 2, state: "pending", read_source_kind: "techo",
        dispensed_on: "2026-12-21", lines: [{position: 1, drug_name: "合成大処方1"}]},
        proposals: body.dispensing_link.pairs ? [] : [pairs[0]], pairs: body.dispensing_link.pairs || [],
        unmatched: pairs.slice(1), comparisons: []},
      three_layer: {layers: {dispensed: {present: true}}},
    });
    h.writes["pharmacy/prescription.create"] = body => ({ok: true, data: {
      record: {...body.values, prescription_id: 50, version: 1},
      dispensing_source: {patient_id: 1, read_source_id: 88, version: 3, state: "linked", prescription_id: 50, prescription_version: 1},
    }});
    const bigForm = h.run("rxForm")(1, {
      issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "regular",
      lines: sixty, rp_numbers: sixty.map(l => l.rp_no), prep_groups: [], mixes: [],
    }, () => {}, {dispensingLink: dl});
    document.body.append(bigForm);
    await settle();
    let bigJumps = null, bigFields = null, failure = null;
    const origReview2 = sandbox.reviewAction;
    sandbox.reviewAction = async opts => {
      bigJumps = rxReviewLinks(opts).filter(b => b.getAttribute("aria-label").includes("薬品名"));
      bigFields = opts.fields;
      const owner = document.createElement("div"), submit = document.createElement("button");
      owner.append(...opts.decision.evidence, opts.decision.field, submit);
      document.body.append(owner);
      try {
        opts.decision.bind(submit);
        await settle();
        assert.equal(submit.disabled, false, content(opts.decision.field));
        return opts.collect();
      } catch (error) {failure = error; throw error;} finally {owner.remove();}
    };
    try {
      await bigForm.onsubmit({preventDefault() {}});
      await settle();
    } finally {sandbox.reviewAction = origReview2;}
    if (failure) throw failure;
    assert.equal(bigJumps.length, 60, "one direct correction per medicine, paged by reviewAction");
    assert.deepEqual(bigJumps.map(b => b.textContent), sixty.map(line => line.drug_name + "　修正"));
    assert.ok(bigFields.some(([k, v]) => k === "調剤資料の関連付け" && /資料ID 88・第2版/.test(v)), "review shows dispensingLink summary");
    const lastCreate = h.created().at(-1)[1];
    assert.equal(lastCreate.entry_summary, undefined, "entry counts are read-only");
    assert.deepEqual(lastCreate.dispensing_link, {...dl, pairs}, "all 60 lines have a reviewed decision");
    assert.equal(lastCreate.expected_digest, "c".repeat(64));
    bigForm.remove();
  } finally {h.restore();}
}

async function checkU11MobileUnifiedAndEquivalence() {
  const h = rxWorkspaceHarness();
  try {
    // Gate only new entries. An editor opened before rotating a tablet stays reachable.
    const previousCss = sandbox.CSS, previousDialog = sandbox.HTMLDialogElement;
    try {
      for (const [layout, dialog] of [[true, true], [false, true], [true, false], [false, false]]) {
        sandbox.CSS = layout ? {supports: (name, value) => name === "container-type" && value === "inline-size"} : undefined;
        sandbox.HTMLDialogElement = dialog ? class {showModal() {}} : undefined;
        const section = h.run("rxHistory")(1, () => true, () => {});
        document.body.append(section);
        await settle();
        assert.equal(section.dataset.rxMobile, layout && dialog ? "enabled" : undefined,
          "narrow entry needs both container layout and the native confirmation dialog");
        const manual = button(section, "手入力"), area = section.querySelector(".hc-adder");
        assert.ok(area.matches(".rx-create-entry") && manual.matches(".rx-create-entry"));
        if (!layout || !dialog) {
          // The DOM fixture keeps classList and className separate.
          for (const node of [area, manual]) node.classList.add("rx-create-entry");
          manual.click();
          await settle();
          assert.ok(area.querySelector(".rx-workspace") && !area.classList.contains("rx-create-entry"));
          assert.ok(!manual.classList.contains("rx-create-entry"));
          assert.ok(section.querySelector(".rx-open-do").matches(".rx-create-entry"));
        }
        section.remove();
      }
    } finally {
      if (previousCss === undefined) delete sandbox.CSS;
      else sandbox.CSS = previousCss;
      if (previousDialog === undefined) delete sandbox.HTMLDialogElement;
      else sandbox.HTMLDialogElement = previousDialog;
    }
    const css = fs.readFileSync(path.join(path.dirname(process.argv[2]), "homecare.css"), "utf8");
    assert.match(css, /\.rx-register\[data-rx-mobile="enabled"\] \.rx-create-entry \{ display: inline-flex; \}/);
    assert.match(css, /\.rx-register\[data-rx-mobile="enabled"\] \.rx-mobile-note \{ display: none; \}/);
    assert.match(css, /env\(safe-area-inset-bottom\)/);
    assert.match(css, /scroll-margin-bottom: calc\(max\(var\(--mobile-nav-height, 0px\), var\(--keyboard-inset, 0px\)\) \+ var\(--space-4\)\)/);
    assert.match(css, /@media \(max-height: 480px\) and \(max-width: 899px\)/);

    // 2. Stage switching preserves unsaved inputs without reinitialization.
    const form = h.run("rxForm")(1, null, () => {});
    document.body.append(form);
    await settle();
    h.type(form, "2026-12-21", form.querySelector('[name="issued_on"]'));
    await rxFillLine(h, form, rxElectronicLine("合成狭幅錠", {drug_code: "690000301", amount: "1.5", days: 7}));
    for (const label of ["受付・処方元", "差分・確認", "処方内容"]) {
      button(form, label).click();
      await settle();
    }
    assert.equal(form.querySelector('[name="issued_on"]').value, "2026-12-21");
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "合成狭幅錠");
    assert.equal(form.grid.rows()[0].inputs.amount.value, "1.5");
    form.remove();

    // 3. Same synthetic prescription via manual vs 前回Do produces identical drug lines.
    const targetLines = [
      rxElectronicLine("合成一致錠1", {rp_no: 1, drug_code: "690000311", amount: "1", days: 14}),
      rxElectronicLine("合成一致錠2", {rp_no: 2, drug_code: "690000312", amount: "2", days: 14}),
    ];
    const manual = h.run("rxForm")(1, null, () => {});
    await settle();
    h.type(manual, "2026-12-22", manual.querySelector('[name="issued_on"]'));
    await rxFillLine(h, manual, targetLines[0]);
    const r2 = manual.grid.pendingRow();
    h.type(manual, targetLines[1].drug_name, r2.inputs.drug_name);
    await rxFillLine(h, manual, targetLines[1], r2);
    await manual.onsubmit({preventDefault() {}});
    await settle();

    const prev = rxPreviousRecord({lines: targetLines, rp_numbers: [1, 2], prep_groups: [], mixes: []});
    const src = {patient_id: 1, prescription_id: prev.prescription_id, version: prev.version,
      issued_on: prev.issued_on, institution: prev.institution, department: prev.department, effective_source_id: 90};
    h.answers["hc/pharmacy/prescriptions"] = {items: [prev], previous: [src], more: false};
    const copied = h.run("rxForm")(1, null, () => {}, {doFrom: src});
    await settle();
    h.type(copied, "2026-12-22", copied.querySelector('[name="issued_on"]'));
    await copied.onsubmit({preventDefault() {}});
    await settle();

    const normalize = lines => lines.map(({rp_no, drug_name, drug_code, dosage, direction, days}) =>
      ({rp_no, drug_name, drug_code, amount: dosage.amount, unit: dosage.unit, potency: dosage.potency,
        code: direction.code, days}));
    assert.deepEqual(normalize(h.created()[0][1].values.lines), normalize(h.created()[1][1].values.lines),
      "manual and 前回Do submit identical normalized prescription lines");
  } finally {h.restore();}
}

async function checkU12SyntheticComparisonAndA11y() {
  const h = rxWorkspaceHarness();
  try {
    // 1. 3 RPs x 2 drugs (6 drugs total) entered without mouse; single normal review, zero incidents.
    const form = h.run("rxForm")(1, null, () => {});
    document.body.append(form);
    await settle();
    h.type(form, "2026-12-25", form.querySelector('[name="issued_on"]'));
    for (let rpIdx = 0; rpIdx < 3; rpIdx++) {
      const firstRow = rpIdx === 0 ? form.grid.rows()[0] : form.grid.pendingRow();
      const d1 = rxElectronicLine(`合成比較薬${rpIdx * 2 + 1}`, {rp_no: rpIdx + 1, drug_code: String(690000401 + rpIdx * 2), days: 14});
      if (rpIdx > 0) h.type(form, d1.drug_name, firstRow.inputs.drug_name);
      await rxFillLine(h, form, d1, firstRow);
      // Add second drug in same RP via Shift+Enter (keyboard only).
      h.press(form, "Enter", {shiftKey: true, target: firstRow.inputs.potency});
      const secondRow = form.grid.rowsOf(form.grid.rpOf(firstRow))[1];
      const d2 = rxElectronicLine(`合成比較薬${rpIdx * 2 + 2}`, {rp_no: rpIdx + 1, drug_code: String(690000402 + rpIdx * 2), days: 14});
      await rxFillLine(h, form, d2, secondRow);
    }
    // Submit via Ctrl+Enter (keyboard only).
    h.press(form, "Enter", {ctrlKey: true, target: form.grid.rows()[5].inputs.potency});
    await settle();
    assert.equal(h.reviews.length, 1, "exactly one normal review for 3-RP 6-drug entry");
    assert.equal(h.created().length, 1, "exactly one create request (zero duplicates)");
    const submitted = h.created()[0][1].values;
    assert.equal(submitted.lines.length, 6);
    assert.equal(new Set(submitted.lines.map(l => l.rp_no)).size, 3);
    assert.equal(form.dataset.rxStatus, "saved");
    // Accessibility checks: live status region and non-overriding title on primary action.
    assert.equal(form.querySelector(".state-note").getAttribute("role"), "status");
    assert.equal(button(form, "保存前に確認").getAttribute("aria-label"), null);
    assert.equal(button(form, "保存前に確認").title, "訂正内容を確認して保存");
    form.remove();

    // 2. 12-drug partial correction: edit 1 drug only, 0 re-entry on other 11 drugs, 1 review.
    const twelve = Array.from({length: 12}, (_, i) => rxElectronicLine(`合成長期錠${i + 1}`, {
      rp_no: Math.floor(i / 2) + 1, drug_code: String(690000501 + i), amount: "1", days: 28,
    }));
    const saved12 = rxPreviousRecord({prescription_id: 99, version: 1, lines: twelve,
      rp_numbers: twelve.map(l => l.rp_no), prep_groups: [], mixes: []});
    const editForm = h.run("rxForm")(1, saved12, () => {});
    document.body.append(editForm);
    await settle();
    h.type(editForm, "2", editForm.grid.rows()[5].inputs.amount);
    await editForm.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 2, "one review for partial edit");
    assert.equal(h.updated().length, 1);
    const editedLines = h.updated()[0][1].values.lines;
    assert.equal(editedLines[5].dosage.amount, "2");
    for (let i = 0; i < 12; i++) {
      if (i === 5) continue;
      assert.equal(editedLines[i].dosage.amount, "1", `unchanged line ${i + 1} needs zero re-entry`);
    }
    editForm.remove();
  } finally {h.restore();}
}

async function checkInterruptedPreview() {
  const h = rxWorkspaceHarness(), hidden = document.hidden;
  const record = rxPreviousRecord({lines: [rxElectronicLine()], rp_numbers: [1], prep_groups: [], mixes: []});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  const reads = [];
  try {
    await settle();
    h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
    h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve => {
      reads.push(institution => resolve(rxChecked(body, {previous: {issued_on: "2026-10-10", institution}})));
    });
    h.type(form, "2", form.grid.rows()[0].inputs.amount);
    h.flush();
    await settle();
    assert.equal(reads.length, 1);
    document.hidden = true;
    form.entryVisibility(true);
    document.hidden = false;
    await form.entryVisibility(false);
    assert.equal(reads.length, 2, "the interrupted comparison is not reused");
    reads[1]("合成の新しい比較");
    await settle();
    reads[0]("合成の古い比較");
    await settle();
    const shown = content(form.querySelector(".rx-outlook"));
    assert.match(shown, /合成の新しい比較/);
    assert.doesNotMatch(shown, /合成の古い比較/);
    const outlook = form.querySelector(".rx-outlook");
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body,
      {previous: {issued_on: "2026-10-10", institution: "合成の復帰後の比較"}});
    h.review(async () => {
      document.hidden = true;
      form.entryVisibility(true);
      document.hidden = false;
      await form.entryVisibility(false);
      assert.doesNotMatch(content(outlook), /合成の新しい比較/);
      return false;
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.match(content(outlook), /合成の復帰後の比較/);
    assert.equal(h.updated().length, 0);
  } finally {
    form.remove();
    document.hidden = hidden;
    h.restore();
  }
}

async function checkParkedQrComparison(destination) {
  const h = rxWorkspaceHarness();
  const draft = id => ({
    read_id: "synthetic-" + id, source_kind: "rx", source_version: "11", date_basis: "issued", checks: [], patient: "match",
    record: {issued_on: "2026-12-20", institution: "合成病院" + id, department: "内科", prescriber: "", prescription_kind: "",
      lines: [rxElectronicLine("合成QR錠" + id, {selection_digest: "a".repeat(64)})],
      product_units: {1: "錠"}, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}},
  });
  h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
  h.writes["pharmacy/prescription.scan"] = () => ({ok: true, data: {...fixture.complete,
    prescription_count: 2, rp_count: 2, line_count: 2, drafts: [draft(1), draft(2)]}});
  h.writes["pharmacy/prescription.scan-start"] = () => ({ok: true, data: {ok: true}});
  h.writes["pharmacy/prescription.scan-discard"] = () => ({ok: true, data: {}});
  const card = h.run("rxHistory")(1, () => true, () => {});
  document.body.append(card);
  try {
    await settle();
    button(card, "手入力").click();
    button(card, "別の処方をQRで撮る").click();
    const scan = card.querySelector(".rx-scan"), reads = [];
    await sendPhoto(scan);
    await button(scan, "処方入力へ").onclick();
    const select = i => scan.querySelectorAll(".rx-read-select")[i].click();
    h.writes["pharmacy/prescription.preview"] = body => new Promise(resolve => {
      assert.equal(body.read.id, "synthetic-1");
      reads.push(institution => {
        const reply = rxChecked(body, {previous: {issued_on: "2026-11-20", institution}});
        reply.data.header.issued_on_basis = "rx_51";
        resolve(reply);
      });
    });
    select(0);
    await settle();
    const form = scan.querySelector(".rx-workspace");
    h.type(form, "2.75", form.grid.rows()[0].inputs.amount);
    h.flush();
    await settle();
    assert.equal(reads.length, 1);
    if (destination === "manual") {
      card.querySelector(".rx-parked-resume").click();
      card.querySelector(".rx-parked-scan-resume").click();
    } else {
      form.querySelector(".rx-read-switch").click();
      select(1);
      scan.querySelector(".rx-read-switch").click();
      select(0);
    }
    await settle();
    assert.equal(form.grid.rows()[0].inputs.amount.value, "2.75");
    h.review(() => false);
    const submit = form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(reads.length, 2, "registration may only share the new comparison");
    reads[0]("合成・中断前の比較");
    await settle();
    assert.equal(h.reviews.length, 0);
    reads[1]("合成・復帰後の比較");
    await submit;
    const shown = h.reviews[0].controls.map(content).join(" ");
    assert.match(shown, /合成・復帰後の比較/);
    assert.doesNotMatch(shown, /合成・中断前の比較/);
    assert.equal(h.created().length, 0);
  } finally {
    card.querySelector(".rx-scan")?.leave();
    card.remove();
    h.restore();
  }
}

async function checkReviewAcrossQr() {
  const hidden = document.hidden;
  for (const [mode, order, fail] of [
    ["edit", "changed"], ["period", "changed"], ["do", "changed"],
    ["edit", "first"], ["edit", "first", true], ["edit", "last"], ["edit", "last", true],
    ["edit", "never"], ["period", "never"],
  ]) {
    const changed = order === "changed";
    const h = rxWorkspaceHarness({pharmacist: true});
    const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null,
      lines: [rxElectronicLine("見本錠A", {days: 28, started_on: "2026-11-20", ended_on: "2026-12-17"})],
      rp_numbers: [1], prep_groups: [], mixes: []});
    const route = "hc/pharmacy/prescriptions";
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[route] = {items: [record], previous: [record], more: false};
    const card = h.run("rxHistory")(1, () => true, () => {});
    document.body.append(card);
    try {
      await settle();
      if (mode === "do") card.openPrevious(record);
      else {
        const row = card.querySelector(".rx-record");
        row.open = true;
        row.ontoggle();
        await button(row, "直す").onclick();
      }
      await settle();
      const form = card.querySelector(".rx-workspace");
      const manual = form.querySelector(".rx-start-manual");
      if (mode === "do") {
        assert.equal(form.querySelector(".rx-start-suggestion"), null);
        assert.ok(manual && !manual.disabled);
        manual.click();
        assert.ok(document.activeElement === form.querySelector('[name="start_all"]'));
        assert.equal(form.grid.rps()[0].inputs.started_on.value, "");
      }
      if (mode === "edit") h.type(form, "2", form.grid.rows()[0].inputs.amount);
      const checks = [];
      const interrupt = () => {
        h.answers[route] = params => params.id ? new Promise((resolve, reject) => checks.push({resolve, reject})) :
          {items: [record], previous: [record]};
        document.hidden = true;
        form.entryVisibility(true);
        document.hidden = false;
        form.entryVisibility(false);
      };
      h.review(options => {
        interrupt();
        return options.collect ? options.collect() : true;
      });
      let action;
      if (mode === "do") interrupt();
      else if (mode === "period") action = button(form, "服用期間を確定する（薬剤師）").onclick();
      else action = form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(checks.length, 1, mode);
      let finished = false;
      action?.then(() => {finished = true;});
      button(card, "別の処方をQRで撮る").click();
      assert.ok(card.querySelector(".rx-scan") && !card.querySelector(".rx-scan").hidden);
      if (!changed) {
        await settle();
        assert.ok(finished, "parking retires the approval without waiting for the old read");
      }
      const compared = [];
      h.writes["pharmacy/prescription.preview"] = body => {
        compared.push(body.expected_version);
        return rxChecked(body, {previous: {issued_on: "2026-10-10", institution: "合成の再比較"}});
      };
      card.querySelector(".rx-parked-resume").click();
      await settle();
      assert.equal(checks.length, 2, "the QR round trip must invalidate the pending read");
      const elsewhere = card.querySelector(".rx-parked-scan-resume");
      elsewhere.focus();
      const stale = () => fail ? checks[0].reject(new Error("offline")) : checks[0].resolve({items: [record], previous: [record]});
      if (order === "first") {stale(); await settle();}
      assert.equal(form.entryResume.ready(), false);
      assert.deepEqual(compared, []);
      const latest = changed ? {...record, version: record.version + 1} : record;
      checks[1].resolve({items: [latest], previous: [latest]});
      await settle();
      if (order === "last" || changed) stale();
      await action;
      await settle();
      assert.equal(h.posts.filter(([path]) => /prescription\.(confirm-periods|create|update)$/.test(path)).length, 0, mode);
      assert.equal(checks.length, 2, mode);
      assert.ok(document.activeElement === elsewhere);
      assert.equal(form.querySelector(".rx-entry-return").hidden, !changed);
      if (!changed) {
        assert.ok(!form.querySelector(".rx-main-area").inert && form.entryResume.ready());
        assert.deepEqual(compared, [record.version]);
        assert.match(content(form.querySelector(".rx-outlook")), /合成の再比較/);
      }
      if (mode === "do") {
        manual.click();
        assert.ok(document.activeElement === elsewhere, "a stale Do action cannot move focus after the source changed");
        assert.equal(form.querySelector('[name="start_all"]').value, "");
        assert.equal(form.grid.rps()[0].inputs.started_on.value, "");
      }
      if (mode === "edit") {
        assert.equal(form.grid.rows()[0].inputs.amount.value, "2");
        assert.match(content(form.querySelector(".rx-next")), /送信していません/);
        if (order === "never") {
          h.review(options => options.collect());
          await form.onsubmit({preventDefault() {}});
          assert.deepEqual(h.updated().map(([, body]) => body.expected_version), [record.version]);
        }
      }
    } finally {
      card.querySelector(".rx-scan")?.leave();
      card.remove();
      document.hidden = hidden;
      h.restore();
    }
  }
}

function conflictEntry(mode, preflight = false) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden, root = document.documentElement;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const history = mode === "history", op = history ? "confirm-periods" : mode;
  const opened = [], openLatest = latest => opened.push(latest.version);
  const form = history ? h.run("rxReadView")(record) : h.run("rxForm")(1, record, () => {}, {openLatest});
  if (history) form.append(h.run("rxConfirmation")(1, record, () => {}, form, null, openLatest));
  document.body.append(form);
  h.answers["hc/pharmacy/prescriptions"] = {items: [{...record, version: 4}]};
  h.writes["pharmacy/prescription." + (preflight ? "preview" : op)] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
  const confirm = button(form, "服用期間を確定する（薬剤師）");
  const submit = () => {
    if (op === "confirm-periods") return confirm.onclick();
    h.type(form, "未保存の合成メモ", form.querySelector('[name="note"]'));
    return form.onsubmit({preventDefault() {}});
  };
  const checkRetained = () => {
    assert.deepEqual(opened, [], "an obsolete conflict must not open another edition");
    assert.equal(h.posts.filter(([path]) => /prescription\.(update|confirm-periods)$/.test(path)).length, preflight ? 0 : 1);
    if (op === "update") assert.equal(form.querySelector('[name="note"]').value, "未保存の合成メモ");
    if (history) assert.ok(!confirm.disabled);
    else assert.ok(!form.querySelector(".rx-main-area").inert);
  };
  const restore = () => {
    document.hidden = hidden;
    document.documentElement = root;
    form.remove();
    h.restore();
  };
  return {h, record, form, op, history, submit, checkRetained, restore};
}

async function checkEditDuringPeriodRead() {
  const {h, form, submit, checkRetained, restore} = conflictEntry("confirm-periods", true);
  try {
    await settle();
    let refuse;
    h.writes["pharmacy/prescription.preview"] = () => new Promise(resolve => {refuse = resolve;});
    const action = submit();
    await settle();
    const note = form.querySelector('[name="note"]');
    h.type(form, "照合中の合成メモ", note);
    refuse({ok: false, status: 409, data: {error: "version_conflict"}});
    await action;
    assert.equal(h.reviews.length, 0);
    assert.equal(note.value, "照合中の合成メモ");
    assert.equal(button(form, "服用期間を確定する（薬剤師）").getAttribute("aria-disabled"), "true");
    checkRetained();
  } finally {restore();}
}

async function checkPeriodRefusal() {
  for (const preflight of [true, false]) for (const mode of ["history", "confirm-periods"]) {
    for (const voided of [false, true]) {
      const {h, record, form, history, op, submit, checkRetained, restore} = conflictEntry(mode, preflight);
      try {
        await settle();
        const route = "hc/pharmacy/prescriptions", confirm = button(form, "服用期間を確定する（薬剤師）");
        const note = form.querySelector('[name="note"]');
        const latest = {...record, version: 4, voided_at: voided ? 1796000000 : null, note: "別の訂正"};
        h.answers[route] = {items: [latest]};
        h.writes["pharmacy/prescription." + (preflight ? "preview" : op)] = () =>
          ({ok: false, status: 409, data: {error: voided ? "prescription_voided" : "version_conflict"}});
        h.review(({title}) => title === "保存済みの服用期間を確認");
        await submit();
        await settle();
        assert.equal(h.reviews.at(-1).title, voided ? "取り消された処方" : "最新の処方を確認");
        assert.equal(h.reviews.length, preflight ? 1 : 2);
        assert.equal(h.reads.filter(([path, params]) => path === route && params.id === record.prescription_id).length, 1);
        assert.equal(confirm.getAttribute("aria-disabled"), "true");
        if (history) assert.ok(!form.reviewPatient());
        else h.type(form, "保持する合成メモ", note);
        const posts = h.posts.length;
        await submit();
        assert.equal(h.posts.length, posts);
        form.entryVisibility(true);
        await form.entryVisibility(false);
        await settle();
        assert.equal(confirm.getAttribute("aria-disabled"), "true");
        if (!history) assert.equal(note.value, "保持する合成メモ");
        checkRetained();
      } finally {restore();}
    }
  }
}

async function checkOpenConflictAfterReturn(mode, preflight = false) {
  const {reviewAction, ResizeObserver} = sandbox, {showModal, close} = Element.prototype;
  const {h, record, form, history, submit, checkRetained, restore} = conflictEntry(mode, preflight);
  let dialog;
  h.review(options => options.title === "最新の処方を確認" ? reviewAction(options) : options.collect?.() ?? true);
  try {
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    await settle();
    const action = submit();
    await settle();
    assert.ok(dialog?.open);
    assert.match(content(dialog), /第4版/);
    h.answers["hc/pharmacy/prescriptions"] = {items: [{...record, version: 5}]};
    document.hidden = true;
    form.entryVisibility(true);
    document.hidden = false;
    form.entryVisibility(false);
    await settle();
    assert.ok(!dialog.open && !dialog.isConnected);
    await action;
    checkRetained();
    if (!history) assert.ok(!form.entryResume.ready() && !form.querySelector(".rx-entry-return").hidden);
  } finally {
    if (dialog?.open) dialog.close();
    Object.assign(Element.prototype, {showModal, close});
    sandbox.ResizeObserver = ResizeObserver;
    restore();
  }
}

async function checkConflictWhileHidden(mode) {
  const {h, record, form, op, history, submit, checkRetained, restore} = conflictEntry(mode === "curtain" ? "history" : mode);
  const root = document.documentElement, reads = [];
  let refuse;
  h.writes["pharmacy/prescription." + op] = () => new Promise(resolve => {refuse = resolve;});
  try {
    await settle();
    h.answers["hc/pharmacy/prescriptions"] = () => new Promise(resolve => reads.push(resolve));
    const action = submit();
    await settle();
    if (mode === "curtain") document.documentElement = {hidden: true};
    else document.hidden = true;
    form.entryVisibility(true);
    refuse({ok: false, status: 409, data: {error: mode === "curtain" ? "prescription_voided" : "version_conflict"}});
    await settle();
    const covered = reads.splice(0);
    document.hidden = false;
    document.documentElement = root;
    form.entryVisibility(false);
    await settle();
    for (const resolve of covered) resolve({items: [{...record, version: 4}]});
    await settle();
    for (const resolve of reads) resolve({items: [{...record, version: 5}]});
    await action;
    await settle();
    checkRetained();
    assert.equal(covered.length, 0, "a conflict cannot start a read while covered");
    assert.equal(h.reviews.length, 1);
    if (history) {
      assert.match(content(form.querySelector(".rx-period-status")), /服用期間を確定できませんでした。履歴を更新/);
    } else {
      assert.equal(reads.length, 1);
      assert.ok(!form.entryResume.ready() && !form.querySelector(".rx-entry-return").hidden);
    }
  } finally {restore();}
}

async function checkUpdateAfterReturn(result) {
  const {h, record, form, submit, checkRetained, restore} = conflictEntry("update");
  const route = "hc/pharmacy/prescriptions", lookups = [], compared = [];
  let answer;
  h.writes["pharmacy/prescription.update"] = body => new Promise(resolve => {
    answer = () => resolve(result === "saved" ? {ok: true, data: {record: {...record, ...body.values, version: 4}}} :
      {ok: false, status: 409, data: {error: result === "voided" ? "prescription_voided" : "version_conflict"}});
  });
  h.writes["pharmacy/prescription.preview"] = body => {
    compared.push(body.expected_version);
    return rxChecked(body, {previous: {issued_on: "2026-10-01", institution: "合成の比較元"},
      differences: [compared.length === 1 ? "中断前の差分" : "復帰後の差分"], expected_next: "2026-12-25"});
  };
  h.answers[route] = ({id}) => new Promise(resolve => lookups.push({id, resolve}));
  const outlook = form.querySelector(".rx-outlook"), guide = form.querySelector(".rx-entry-return");
  const interrupt = () => {
    document.hidden = true;
    form.entryVisibility(true);
    document.hidden = false;
    form.entryVisibility(false);
  };
  try {
    await settle();
    const action = submit();
    await settle();
    assert.match(content(outlook), /中断前の差分.*次回の見込み/s);
    interrupt();
    await settle();
    assert.equal(lookups.length, 0, "wait for the actual write result");
    assert.equal(form.getAttribute("aria-busy"), "true");
    answer();
    await action;
    await settle();
    checkRetained();
    assert.deepEqual(lookups.map(read => read.id), [record.prescription_id]);
    assert.doesNotMatch(content(outlook), /中断前の差分|次回の見込み/);
    assert.ok(!form.entryResume.ready());
    if (result === "again") interrupt();
    const same = result === "same" || result === "saved";
    const latest = result === "same" ? record : {...record, version: 4, voided_at: result === "voided" ? 123 : null};
    lookups.at(-1).resolve(result === "failed" ? null : {items: [latest]});
    await settle();
    h.flush(); // The saved rows schedule their comparison on the normal edit timer.
    await settle();
    if (result === "again") {
      assert.equal(lookups.length, 2);
      lookups[0].resolve({items: [record]});
      await settle();
    }
    assert.equal(form.entryResume.ready(), same);
    assert.equal(guide.hidden, same);
    assert.deepEqual(compared, same ? [3, latest.version] : [3]);
    if (same) assert.match(content(outlook), /復帰後の差分/);
    else {
      assert.doesNotMatch(content(outlook), /中断前の差分|次回の見込み/);
      await form.onsubmit({preventDefault() {}});
    }
    assert.equal(h.reviews.length, 1);
    checkRetained();
  } finally {restore();}
}

function updatedPatient(h, version = 5) {
  return {...h.patient, version, allergies_digest: "e".repeat(64), caution_note: "更新後の合成注意",
    allergies: {items: [{kind: "allergy", cause: "合成の新しい原因"}], none: {}}};
}

async function checkHistoryPatientRecovery(order) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const route = "hc/pharmacy/prescriptions", op = "pharmacy/prescription.confirm-periods";
  const patient = updatedPatient(h);
  const item = h.run("rxEntry")(record, () => {});
  document.body.append(item);
  const toggle = open => {item.open = open; item.ontoggle();};
  try {
    toggle(true);
    await settle();
    const view = item.querySelector(".rx-read"), confirm = button(view, "服用期間を確定する（薬剤師）");
    const refresh = order === "refresh";
    let old;
    h.answers[route] = {items: [refresh ? record : {...record, version: 4}]};
    h.answers["hc/patient"] = () => new Promise(resolve => {old = resolve;});
    h.writes[op] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    h.review(options => options.title !== "最新の処方を確認" || (order === "close" ? false : new Promise(() => {})));
    const action = confirm.onclick();
    await settle();
    assert.equal(h.reviews.length, refresh ? 1 : 2);
    if (order !== "close") {
      document.hidden = true;
      view.entryVisibility(true);
      document.hidden = false;
      view.entryVisibility(false);
    }
    await action;
    toggle(false);
    toggle(true);
    assert.equal(view.reviewPatient(), null);
    const retry = view.querySelector(".rx-reload-person");
    assert.ok(retry && !retry.disabled, "an invalidated history row can reload patient details");
    await confirm.onclick();
    assert.ok(document.activeElement === retry);
    h.answers["hc/patient"] = null;
    await retry.onclick();
    assert.match(content(view), /読み込めません/);
    assert.equal(view.reviewPatient(), null);
    h.answers["hc/patient"] = {patient};
    await button(view.querySelector(".rx-allergies"), "更新する").onclick();
    if (refresh) {old({patient: h.patient}); await settle();}
    assert.equal(view.reviewPatient().expected_patient_version, patient.version);
    assert.equal(view.reviewPatient().expected_allergies_digest, patient.allergies_digest);
    assert.match(content(view), /合成の新しい原因/);
    assert.match(content(view), /更新後の合成注意/);
    assert.equal(h.posts.filter(([name]) => name.endsWith(op)).length, 1);
  } finally {
    item.remove();
    document.hidden = hidden;
    h.restore();
  }
}

async function checkHistoryPeriodEdition(result) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const op = "pharmacy/prescription.confirm-periods", same = result === "same";
  const item = h.run("rxEntry")(record, () => {});
  document.body.append(item);
  try {
    item.open = true;
    item.ontoggle();
    await settle();
    const confirm = () => button(item, "服用期間を確定する（薬剤師）").onclick();
    const latest = same ? record : {...record, version: 4, voided_at: result === "voided" ? 123 : null};
    h.answers["hc/pharmacy/prescriptions"] = result === "unavailable" ? null : {items: [latest]};
    h.writes[op] = () => ({ok: false, status: 409, data: {error: result === "voided" ? "prescription_voided" : "version_conflict"}});
    h.review(options => options.accept === "服用期間を確定");
    h.answers["hc/patient"] = {patient: updatedPatient(h)};
    await confirm();
    if (!same) await button(item, "患者情報の表示を更新する").onclick();
    if (result === "panel" || result === "edit") {
      await button(item, "直す").onclick();
      if (result === "panel") await button(item, "内容").onclick();
      await settle();
    }
    const form = item.querySelector(".rx-workspace") || item.querySelector(".rx-read");
    assert.equal(form.reviewPatient().expected_patient_version, 5);
    assert.equal(button(form, "服用期間を確定する（薬剤師）").getAttribute("aria-disabled") === "true", !same);
    assert.equal(h.posts.filter(([path]) => path.endsWith(op)).length, 1);
    await confirm();
    const attempts = h.posts.filter(([path]) => path.endsWith(op));
    assert.equal(attempts.length, same ? 2 : 1);
    assert.equal(h.reviews.filter(options => options.accept === "服用期間を確定").length, attempts.length);
    if (same) assert.equal(attempts[1][1].expected_patient_version, 5);
    else assert.match(content(form.querySelector(".rx-period-status")), /履歴を更新/);
  } finally {
    item.remove();
    h.restore();
  }
}

async function checkHistoryApproval(result) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const item = h.run("rxEntry")(record, () => {}), op = "pharmacy/prescription.confirm-periods";
  document.body.append(item);
  try {
    item.open = true;
    item.ontoggle();
    await settle();
    const view = item.querySelector(".rx-read"), confirm = button(view, "服用期間を確定する（薬剤師）");
    const sent = () => h.posts.filter(([path]) => path.endsWith(op));
    let answer;
    h.review(() => new Promise(resolve => {answer = resolve;}));
    h.writes[op] = () => ({ok: true, data: {record: {...record, version: 4, period_confirmed_at: 1, period_confirmed_by: 1}}});
    const action = confirm.onclick();
    await settle();
    const reads = [];
    h.answers["hc/pharmacy/prescriptions"] = ({id}) => new Promise(resolve => {
      assert.equal(id, record.prescription_id);
      reads.push(resolve);
    });
    const changed = ["allergy", "patient"].includes(result);
    h.answers["hc/patient"] = {patient: changed ? updatedPatient(h, result === "allergy" ? 2 : 5) : h.patient};
    const interrupt = () => {
      document.hidden = true;
      view.entryVisibility(true);
      document.hidden = false;
      view.entryVisibility(false);
    };
    interrupt();
    if (result === "again") interrupt();
    answer(true);
    await settle();
    assert.equal(sent().length, 0, "acceptance waits for both reads");
    assert.equal(reads.length, result === "again" ? 2 : 1);
    if (result === "again") {
      await action;
      interrupt();
      assert.equal(reads.length, 3, "dismissing a stale approval must not retire the check");
      reads[1]({items: [{...record, version: 4}]});
    }
    const latest = result === "newer" ? {...record, version: 4} : result === "voided" ? {...record, voided_at: 1} : record;
    reads.at(-1)(result === "failed" ? null : {items: [latest]});
    if (result === "again") reads[0]({items: [record]});
    await action;
    await settle();
    assert.equal(sent().length, Number(result === "same"));
    assert.equal(h.reviews.length, 1);
    if (changed) {
      assert.match(content(view), /合成の新しい原因/);
      assert.match(content(view), /患者情報が変わりました/);
      h.review(() => true);
      await confirm.onclick();
      assert.equal(sent().length, 1);
      assert.equal(sent()[0][1].expected_allergies_digest, "e".repeat(64));
    } else if (["newer", "voided", "failed"].includes(result)) {
      await button(item, "直す").onclick();
      await settle();
      await button(item, "服用期間を確定する（薬剤師）").onclick();
      assert.equal(h.reviews.length, 1);
      assert.equal(sent().length, 0);
    }
  } finally {
    item.remove();
    document.hidden = hidden;
    h.restore();
  }
}

async function checkPeriodPanelWhileChecking(edit, result) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const item = h.run("rxEntry")(record, () => {}), op = "pharmacy/prescription.confirm-periods";
  document.body.append(item);
  try {
    item.open = true;
    item.ontoggle();
    if (edit) await button(item, "直す").onclick();
    await settle();
    const form = item.querySelector(edit ? ".rx-workspace" : ".rx-read");
    const confirm = () => button(item, "服用期間を確定する（薬剤師）");
    const sent = () => h.posts.filter(([path]) => path.endsWith(op));
    h.writes[op] = () => ({ok: true, data: {record: {...record, version: 4, period_confirmed_at: 1, period_confirmed_by: 1}}});
    let dismiss, release, nextPatient;
    h.review(() => new Promise(resolve => {dismiss = resolve;}));
    const first = confirm().onclick();
    await settle();
    document.hidden = true;
    form.entryVisibility(true);
    const patient = updatedPatient(h);
    const delayed = result === "patient" || result === "retry";
    const same = delayed || result === "same";
    const newer = {items: [{...record, version: 4}]};
    const page = same || result === "again" ? {items: [record]} : newer;
    const route = "hc/pharmacy/prescriptions";
    h.answers[route] = result === "slow" ? () => new Promise(resolve => {release = () => resolve(page);}) : page;
    h.answers["hc/patient"] = result === "slow" ? {patient} : () => new Promise(resolve => {release = () => resolve({patient: h.patient});});
    document.hidden = false;
    const returning = form.entryVisibility(false);
    await settle();
    assert.equal(typeof release, "function");
    dismiss(false);
    await first;
    h.answers["hc/patient"] = delayed ? () => new Promise(resolve => {nextPatient = resolve;}) : {patient};
    h.answers[route] = newer;
    h.review(() => true);
    await button(item, edit ? "内容" : "直す").onclick();
    await settle();
    const next = item.querySelector(edit ? ".rx-read" : ".rx-workspace");
    assert.equal(next.reviewPatient()?.expected_patient_version, delayed ? undefined : 5);
    await confirm().onclick();
    assert.equal(sent().length, 0, "the other panel must hold the edition before the original reads finish");
    assert.equal(confirm().getAttribute("aria-disabled"), "true");
    assert.equal(h.reviews.length, 1);
    if (result === "again") {
      document.hidden = true;
      next.entryVisibility(true);
      document.hidden = false;
      await next.entryVisibility(false);
      assert.equal(h.reads.filter(([path]) => path === route).length, 2);
    }
    release();
    await returning;
    await settle();
    if (delayed) {
      assert.equal(confirm().getAttribute("aria-disabled"), "true");
      await confirm().onclick();
      assert.equal(h.reviews.length, 1);
      nextPatient(result === "retry" ? null : {patient});
      await settle();
      if (result === "retry") {
        assert.equal(confirm().getAttribute("aria-disabled"), "true");
        h.answers["hc/patient"] = {patient};
        await button(next.querySelector(".rx-allergies"), "更新する").onclick();
      }
    }
    assert.equal(confirm().getAttribute("aria-disabled") === "true", !same);
    await confirm().onclick();
    assert.equal(sent().length, Number(same));
    assert.equal(h.reviews.length, same ? 2 : 1);
    if (same) {
      assert.equal(sent()[0][1].expected_version, record.version);
      assert.equal(sent()[0][1].expected_patient_version, patient.version);
      assert.equal(sent()[0][1].expected_allergies_digest, patient.allergies_digest);
    }
  } finally {
    item.remove();
    document.hidden = hidden;
    h.restore();
  }
}

async function checkPeriodAcrossTasks(task, delayed, edit, order) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const item = h.run("rxEntry")(record, () => {}), route = "hc/pharmacy/prescriptions";
  const op = "pharmacy/prescription.confirm-periods", same = order === "same";
  const confirm = () => button(item, "服用期間を確定する（薬剤師）");
  const sent = () => h.posts.filter(([path]) => path.endsWith(op));
  const interrupt = async () => {
    for (const covered of [true, false]) {
      document.hidden = covered;
      // Only this history row and its mounted panel belong to this fixture.
      item.entryVisibility?.(covered);
      for (const panel of item.querySelectorAll(".rx-workspace, .rx-read")) panel.entryVisibility?.(covered);
      await settle();
    }
  };
  document.body.append(item);
  try {
    item.open = true;
    item.ontoggle();
    if (!edit) await button(item, "直す").onclick();
    await settle();
    let dismiss, release, latest;
    h.review(() => new Promise(resolve => {dismiss = resolve;}));
    h.writes[op] = () => ({ok: true, data: {record: {...record, version: 4, period_confirmed_at: 1, period_confirmed_by: 1}}});
    const action = confirm().onclick();
    await settle();
    const old = (key, data) => key === delayed ? () => new Promise(resolve => {release = () => resolve(data);}) : data;
    h.answers[route] = old("source", {items: [record]});
    h.answers["hc/patient"] = old("patient", {patient: h.patient});
    await interrupt();
    dismiss(false);
    await action;
    await button(item, task).onclick();
    h.answers[route] = () => new Promise(resolve => {latest = resolve;});
    h.answers["hc/patient"] = {patient: updatedPatient(h)};
    await interrupt();
    if (order === "early") {release(); await settle();}
    if (order === "again") {
      await button(item, "内容").onclick();
      await settle();
      const intermediate = latest;
      await button(item, "この処方から作る").onclick();
      await interrupt();
      intermediate({items: [record]});
      await settle();
    }
    await button(item, edit ? "直す" : "内容").onclick();
    await settle();
    h.review(() => true);
    if (order === "during") {release(); await settle();}
    const status = () => item.querySelector(".rx-period-status").children.find(node => node.getAttribute("role") === "status").textContent;
    assert.match(status(), /確定を保留/);
    await confirm().onclick();
    assert.equal(sent().length, 0);
    assert.equal(confirm().getAttribute("aria-disabled"), "true");
    assert.equal(h.reads.filter(([name]) => name === route).length, order === "again" ? 3 : 2);
    latest(order === "failed" ? null : {items: [same ? record : {...record, version: 4}]});
    await settle();
    if (same) assert.equal(status(), "");
    else assert.match(status(), /履歴を更新して最新の処方を確認/);
    if (!["early", "during"].includes(order)) {release(); await settle();}
    assert.equal(confirm().getAttribute("aria-disabled") === "true", !same);
    assert.doesNotMatch(status(), /確定を保留/);
    await confirm().onclick();
    assert.equal(h.reviews.length, same ? 2 : 1);
    assert.equal(sent().length, Number(same));
    if (same) assert.equal(sent()[0][1].expected_patient_version, 5);
  } finally {
    document.hidden = hidden;
    item.remove();
    h.restore();
  }
}

async function checkPeriodPatientFailure(edit, source) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const item = h.run("rxEntry")(record, () => {}), route = "hc/pharmacy/prescriptions";
  document.body.append(item);
  try {
    item.open = true;
    item.ontoggle();
    if (edit) await button(item, "直す").onclick();
    await settle();
    const panel = item.querySelector(edit ? ".rx-workspace" : ".rx-read");
    const confirm = button(panel, "服用期間を確定する（薬剤師）");
    const status = () => panel.querySelector(".rx-period-status").children.find(node => node.getAttribute("role") === "status").textContent;
    const interrupt = () => {
      document.hidden = true;
      item.entryVisibility(true);
      panel.entryVisibility(true);
      document.hidden = false;
      return panel.entryVisibility(false);
    };
    h.answers[route] = source === "failed" ? null : {items: [source === "changed" ? {...record, version: 4} : record]};
    h.answers["hc/patient"] = null;
    if (edit) {
      button(panel, "差分・確認").click();
      assert.equal(panel.querySelector(".rx-options").nextElementSibling, panel.querySelector(".rx-comparison"));
      const note = panel.querySelector('[name="note"]');
      h.type(panel, "残す合成メモ", note);
      await interrupt();
    } else {
      h.review(async () => {await interrupt(); return true;});
      await confirm.onclick();
    }
    await settle();
    assert.equal(confirm.getAttribute("aria-disabled"), "true");
    const guide = panel.querySelector(".rx-entry-return");
    if (source === "same") {
      assert.match(content(guide), /患者情報を確認できません/);
      assert.match(status(), /確定を保留/);
      assert.doesNotMatch(status(), /できませんでした|履歴を更新/);
      h.answers["hc/patient"] = {patient: h.patient};
      await button(guide, "もう一度確認").onclick();
      assert.equal(status(), "");
      assert.ok(guide.hidden && confirm.getAttribute("aria-disabled") !== "true");
    } else assert.match(status(), /履歴を更新/);
    if (edit) {
      assert.equal(panel.querySelector('[name="note"]').value, "残す合成メモ");
      assert.equal(panel.dataset.unsaved, "true");
    }
    assert.equal(h.reviews.length, Number(!edit));
    assert.ok(!h.posts.some(([path]) => /prescription\.(update|confirm-periods)$/.test(path)));
  } finally {
    document.hidden = hidden;
    item.remove();
    h.restore();
  }
}

async function checkCorrectionPeriodEdition(result) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const item = h.run("rxEntry")(record, () => {}), op = "pharmacy/prescription.confirm-periods";
  document.body.append(item);
  try {
    item.open = true;
    item.ontoggle();
    await button(item, "直す").onclick();
    await settle();
    const form = item.querySelector(".rx-workspace"), route = "hc/pharmacy/prescriptions";
    const confirm = () => button(item, "服用期間を確定する（薬剤師）");
    let finish;
    h.answers[route] = result === "failed" ? null : () => new Promise(resolve => {finish = resolve;});
    h.writes[op] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    const action = confirm().onclick();
    await settle();
    if (result !== "failed") {
      assert.equal(typeof finish, "function");
      document.hidden = true;
      form.entryVisibility(true);
      h.answers[route] = {items: [result === "same" ? record : {...record, version: 4}]};
      document.hidden = false;
      form.entryVisibility(false);
      await settle();
      finish({items: [record]});
    }
    await action;
    await settle();
    const same = result === "same";
    assert.equal(confirm().getAttribute("aria-disabled") === "true", !same);
    if (result !== "failed") {
      await button(item, "内容").onclick();
      await settle();
      assert.equal(confirm().getAttribute("aria-disabled") === "true", !same);
    }
    h.review(() => true);
    await confirm().onclick();
    assert.equal(h.reviews.length, same ? 2 : 1);
    assert.equal(h.posts.filter(([path]) => path.endsWith(op)).length, same ? 2 : 1);
  } finally {
    item.remove();
    document.hidden = hidden;
    h.restore();
  }
}

async function checkSendPermission(change, mode, clinical) {
  const h = rxWorkspaceHarness({pharmacist: true}), crypto = sandbox.crypto;
  const retrying = mode === "retry", editing = mode === "update";
  const allowed = ["same", "local"].includes(change) || !clinical && change === "qualification";
  if (!clinical) h.model.meta.write_level = "nonclinical_write";
  if (change === "local") {
    h.model.resident = false;
    h.model.staff = [];
  }
  const form = h.run("rxForm")(1, editing ? rxPreviousRecord() : null, () => {
    assert.ok(!retrying && allowed, "only an authorized initial write can finish");
  });
  document.body.append(form);
  try {
    await settle();
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
    if (!editing) await rxFillLine(h, form);
    if (clinical) h.type(form, "2026-12-19", form.querySelector('[name="start_all"]'));
    await settle();
    const changeStaff = () => {
      if (change === "qualification") h.model.staff[0].qualifications = [];
      if (change === "active") h.model.staff[0].active = false;
      if (change === "missing") h.model.staff = [];
      if (change === "disabled") h.model.enabled = false;
    };
    if (retrying) h.writes["pharmacy/prescription.create"] = () => ({unknown: true});
    else h.review(options => {changeStaff(); return options.collect();});
    await form.onsubmit({preventDefault() {}});
    await settle();
    if (!retrying) {
      assert.equal(h.reviews.length, 1);
      assert.equal(h.created().length, Number(!editing && allowed));
      assert.equal(h.updated().length, Number(editing && allowed));
      if (!editing && allowed) assert.equal(Boolean(h.created()[0][1].confirm_periods), clinical);
      if (!allowed) {
        if (change !== "disabled") assert.match(content(form.querySelector(".rx-next")), /操作者/);
        assert.equal(form.querySelector('[name="issued_on"]').value, "2026-12-19");
      }
      return;
    }
    const retry = form.querySelector(".rx-resend");
    assert.ok(!retry.hidden);
    assert.equal(h.created().length, 1);
    const [, body] = h.created()[0];
    assert.ok(body.request_key);
    assert.equal(Boolean(body.confirm_periods), clinical);
    assert.ok(!body.dispensing_link);
    changeStaff();
    await retry.onclick();
    await settle();
    if (allowed) {
      assert.equal(h.created().length, 2);
      assert.deepEqual(h.created()[1], h.created()[0]);
    } else {
      assert.equal(h.created().length, 1);
      assert.ok(retry.hidden && form.querySelector(".rx-next").querySelector(".button-primary").disabled);
      assert.match(content(form), /再登録せず、処方履歴を確認/);
      assert.equal(form.dataset.rxStatus, "unknown");
    }
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    form.remove();
    h.restore();
  }
}

async function checkInterruptedRefusal(mode, timing) {
  const period = mode === "confirm-periods", create = mode === "unused" || mode === "unknown";
  const h = rxWorkspaceHarness({pharmacist: period}), hidden = document.hidden, crypto = sandbox.crypto;
  const op = "pharmacy/prescription." + (create ? "create" : mode);
  const record = rxPreviousRecord(period ? {period_confirmed_at: null, period_confirmed_by: null} : {});
  const writes = () => h.posts.filter(([path]) => path.endsWith(op));
  const page = {items: [record], previous: [record], more: false}, route = "hc/pharmacy/prescriptions";
  h.answers[route] = page;
  const form = h.run("rxForm")(1, create ? null : record, () => {});
  document.body.append(form);
  const submit = () => period ? button(form, "服用期間を確定する（薬剤師）").onclick() : form.onsubmit({preventDefault() {}});
  const save = form.querySelector(".rx-next").querySelector(".button-primary"), resend = form.querySelector(".rx-resend");
  const note = form.querySelector('[name="note"]'), main = form.querySelector(".rx-main-area");
  let answer, serial = 0;
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-00000000000" + (++serial)};
    await settle();
    if (create) {
      await form.querySelector(".rx-do").onclick();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    }
    if (!period) h.type(form, "未保存の合成メモ", note);
    h.writes[op] = () => create && writes().length === 1 ? {unknown: true} :
      new Promise(resolve => {answer = resolve;});
    if (create) {
      await submit();
      assert.ok(main.inert && !resend.hidden && save.disabled);
    }
    const action = create ? resend.onclick() : submit();
    await settle();
    const sent = writes().length;
    assert.equal(sent, create ? 2 : 1);
    if (create) {
      assert.ok(writes()[0][1].request_key);
      assert.deepEqual(writes()[1][1], writes()[0][1]);
    }
    const refuse = () => answer({ok: false, status: 409, data: {
      error: "version_conflict", ...(mode === "unused" ? {request_key_unused: true} : {}),
    }});
    let obsolete;
    if (timing === "checking" || timing === "refreshing") {
      if (timing === "refreshing") {
        h.answers["hc/patient"] = () => new Promise(resolve => {obsolete = () => resolve({patient: h.patient});});
      } else h.answers[route] = () => new Promise(resolve => {obsolete = resolve;});
      refuse();
      await settle();
      assert.ok(obsolete);
    }
    const reads = [];
    h.answers[route] = ({id}) => {reads.push(id); return page;};
    document.hidden = true;
    form.entryVisibility(true);
    if (timing === "hidden") {refuse(); await settle();}
    assert.deepEqual(reads, []);
    document.hidden = false;
    form.entryVisibility(false);
    await settle();
    if (timing === "returned") {assert.deepEqual(reads, []); refuse();}
    if (obsolete) {
      assert.ok(!main.inert, "a retired conflict read cannot keep the form locked");
      obsolete({items: [{...record, version: 4}], previous: [{...record, version: 4}]});
    }
    await action;
    await settle();
    assert.equal(note.value, period ? record.note : "未保存の合成メモ");
    assert.ok(resend.hidden);
    assert.equal(writes().length, sent);
    if (mode === "unknown") {
      assert.ok(main.inert && save.disabled);
      assert.equal(form.dataset.rxStatus, "unknown");
      assert.match(content(form.querySelector(".rx-next")), /登録結果が不明.*履歴/);
      await submit();
      assert.equal(writes().length, sent);
      return;
    }
    assert.ok(!main.inert && !save.disabled && !save.hidden && form.entryResume.ready());
    assert.deepEqual(reads, [record.prescription_id], "reuse the return check for the refused write");
    assert.ok(form.querySelector(".rx-reload-person"));
    assert.equal(form.reviewPatient(), null);
    if (period) {
      assert.match(content(form.querySelector(".rx-next")), /服用期間を確定できませんでした/);
      assert.doesNotMatch(content(form), /訂正は保存していません/);
    }
    assert.doesNotMatch(content(form.querySelector(".rx-next")), /写せる処方がありません|処方元を選び直して/);
    await submit();
    assert.equal(h.reviews.length, 1, "do not offer the refused patient details for review");
    assert.equal(writes().length, sent);
    const patient = updatedPatient(h);
    h.answers["hc/patient"] = {patient};
    await button(form, "患者情報の表示を更新する").onclick();
    assert.equal(writes().length, sent);
    delete h.writes[op];
    if (period) h.writes[op] = () => ({ok: true,
      data: {record: {...record, version: 4, period_confirmed_at: 1796000000, period_confirmed_by: 1}}});
    await submit();
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /合成の新しい原因.*更新後の合成注意/);
    assert.equal(writes().length, sent + 1);
    const body = writes().at(-1)[1];
    assert.equal(body.expected_patient_version, patient.version);
    assert.equal(body.expected_allergies_digest, patient.allergies_digest);
    if (period) assert.deepEqual([body.id, body.expected_version], [record.prescription_id, record.version]);
    else assert.deepEqual(body.values, writes()[0][1].values);
    if (create) assert.notEqual(body.request_key, writes()[0][1].request_key);
  } finally {
    if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto;
    document.hidden = hidden;
    form.remove();
    h.restore();
  }
}

async function checkInterruptedPeriodNotice(kind, timing) {
  const h = rxWorkspaceHarness({pharmacist: true}), hidden = document.hidden;
  const medChange = {position: 1, role: "continue", relation: "total", previous: {prescription_id: 2, version: 1, position: 1},
    starts_on: "2026-12-01", evidence: "prescription", confirmation: "confirmed"};
  const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null,
    ...(kind === "med" ? {medication_changes: [medChange]} : {})});
  const route = "hc/pharmacy/prescriptions", op = "pharmacy/prescription.confirm-periods";
  h.answers[route] = p => p.part === "medication-changes" ? {patient_id: 1, prescription_id: record.prescription_id,
    version: record.version, current_version: record.version, on: p.on, historical: false, voided: false,
    lines: record.lines.map((line, i) => ({prescription_id: record.prescription_id, version: record.version, position: i + 1, line})),
    events: [{prescription_id: record.prescription_id, version: record.version, number: 1, item: medChange,
      before: {prescription_id: 2, version: 1, position: 1, line: record.lines[0]},
      after: {prescription_id: record.prescription_id, version: record.version, position: 1, line: record.lines[0]}, issues: [], timings: {}}],
    withdrawals: []} : {items: [record], previous: [record], more: false};
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  let answer;
  try {
    await settle();
    const confirm = button(form, "服用期間を確定する（薬剤師）");
    h.writes[op] = () => new Promise(resolve => {answer = resolve;});
    const action = confirm.onclick();
    await settle();
    const fail = () => answer(kind === "med" ? {ok: false, status: 409, data: {error: "version_conflict", fields: ["medication_changes.1.previous"]}} :
      {unknown: true});
    document.hidden = true;
    form.entryVisibility(true);
    if (timing === "hidden") {fail(); await settle();}
    document.hidden = false;
    form.entryVisibility(false);
    await settle();
    if (timing === "returned") {fail(); await settle();}
    await action;
    await settle();
    const statusNode = form.querySelector(".rx-period-status").children.find(node => node.getAttribute("role") === "status");
    const statusText = content(statusNode);
    if (kind === "med") {
      assert.match(statusText, /薬の変更1の旧指示を確認できないため、服用期間を確定できません/);
      assert.equal(confirm.disabled, false);
    } else {
      assert.match(statusText, /保存結果を確認できませんでした/);
      assert.equal(confirm.disabled, true);
    }
    // Returning from a second interruption must keep the refusal notice for the same edition.
    document.hidden = true;
    form.entryVisibility(true);
    document.hidden = false;
    form.entryVisibility(false);
    await settle();
    assert.equal(content(statusNode), statusText);
    assert.equal(confirm.disabled, kind !== "med");
  } finally {
    document.hidden = hidden;
    form.remove();
    h.restore();
  }
}

async function checkPatientOnReturn(copy, change) {
  const h = rxWorkspaceHarness(), hidden = document.hidden, record = rxPreviousRecord();
  const route = "hc/pharmacy/prescriptions", patient = updatedPatient(h, change === "allergy" ? 2 : 5);
  h.model.patientIdentity = {...h.patient};
  h.answers[route] = {items: [record], previous: [record]};
  const form = h.run("rxForm")(1, copy ? null : record, () => {});
  document.body.append(form);
  const submit = () => form.onsubmit({preventDefault() {}});
  const writes = copy ? h.created : h.updated;
  const hide = () => {document.hidden = true; form.entryVisibility(true);};
  const show = () => {document.hidden = false; return form.entryVisibility(false);};
  try {
    await settle();
    if (copy) {
      await form.querySelector(".rx-do").onclick();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    }
    const note = form.querySelector('[name="note"]');
    h.type(form, "残す合成メモ", note);
    const reads = [], before = h.reads.length;
    h.answers["hc/patient"] = () => new Promise(resolve => reads.push(resolve));
    const reviewing = change === "allergy" || change === "remote";
    let previous;
    if (reviewing) {
      h.review(options => {const choice = options.collect(); hide(); show(); return choice;});
      previous = submit();
    } else {
      note.focus();
      hide();
      document.activeElement = document.body;
      if (change === "basic") h.model.patientIdentity = {...patient};
      else Object.assign(h.model.patientIdentity, patient);
      show();
    }
    await settle();
    assert.equal(reads.length, 1);
    assert.equal(h.reads.slice(before).filter(([path]) => path === route).length, 1);
    assert.ok(!form.entryResume.ready());
    await submit();
    assert.equal(writes().length, 0);
    if (change === "again") {
      hide();
      show();
      assert.equal(reads.length, 2);
    }
    const response = {...patient};
    if (change === "basic") delete response.caution_note; // Supplied on the register for this edition.
    reads.at(-1)(change === "failed" ? null : {patient: response});
    await previous;
    await settle();
    if (change === "failed") {
      const guide = form.querySelector(".rx-entry-return");
      assert.ok(!guide.hidden && !form.entryResume.ready());
      assert.match(content(guide), /患者情報を確認できません/);
      await submit();
      assert.equal(writes().length, 0);
      h.answers["hc/patient"] = {patient};
      await button(guide, "もう一度確認").onclick();
    }
    if (change === "again") {reads[0]({patient: h.patient}); await settle();}
    assert.ok(form.entryResume.ready() && form.querySelector(".rx-entry-return").hidden);
    assert.ok(!form.querySelector(".rx-main-area").inert);
    assert.equal(writes().length, 0, "returning cannot accept the earlier approval");
    assert.equal(note.value, "残す合成メモ");
    assert.equal(h.reviews.length, Number(reviewing));
    h.review(options => options.collect());
    await submit();
    assert.equal(writes().length, 1);
    assert.match(JSON.stringify(h.reviews.at(-1).fields), /合成の新しい原因.*更新後の合成注意/);
    const body = writes()[0][1];
    assert.equal(body.expected_patient_version, patient.version);
    assert.equal(body.expected_allergies_digest, patient.allergies_digest);
    assert.equal(body.values.note, note.value);
  } finally {
    document.hidden = hidden;
    form.remove();
    h.restore();
  }
}

async function checkChangedConflictTarget() {
  for (const mode of ["history", "update"]) {
    const {h, record, op, submit, checkRetained, restore} = conflictEntry(mode);
    try {
      await settle();
      const reads = [];
      h.answers["hc/pharmacy/prescriptions"] = params => {
        reads.push(params.id);
        return {items: [{...record, version: 4}]};
      };
      h.writes["pharmacy/prescription." + op] = () => {
        record.prescription_id++;
        return {ok: false, status: 409, data: {error: "version_conflict"}};
      };
      await submit();
      assert.deepEqual(reads, [], "a refusal for the old prescription cannot start a read for a new one");
      checkRetained();
    } finally {restore();}
  }
  for (const change of ["permission", "version", "patient", "qualification"]) {
    const mode = change === "patient" || change === "qualification" ? "history" : "update";
    const {h, record, submit, checkRetained, restore} = conflictEntry(mode);
    try {
      await settle();
      h.review(options => {
        if (options.title !== "最新の処方を確認") return options.collect?.() ?? true;
        if (change === "permission") h.model.meta.write_level = "read_only";
        if (change === "version") record.version = 5;
        if (change === "patient") h.model.patient = 2;
        if (change === "qualification") h.model.staff[0].qualifications = [];
        return true;
      });
      await submit();
      assert.equal(h.reviews.at(-1).title, "最新の処方を確認");
      checkRetained();
    } finally {restore();}
  }
}

async function checkConflictAfterReturn() {
  for (const op of ["update", "confirm-periods", "preview"]) {
    const h = rxWorkspaceHarness({pharmacist: true}), route = "hc/pharmacy/prescriptions";
    const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[route] = {items: [record], previous: [record], more: false};
    const card = h.run("rxHistory")(1, () => true, () => {});
    document.body.append(card);
    try {
      await settle();
      const row = card.querySelector(".rx-record");
      row.open = true;
      row.ontoggle();
      await button(row, "直す").onclick();
      await settle();
      const form = card.querySelector(".rx-workspace"), reads = [];
      h.answers[route] = () => new Promise(resolve => reads.push(resolve));
      h.writes["pharmacy/prescription." + op] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
      if (op !== "confirm-periods") h.type(form, "未保存の合成メモ", form.querySelector('[name="note"]'));
      const action = op === "confirm-periods" ? button(form, "服用期間を確定する（薬剤師）").onclick() :
        form.onsubmit({preventDefault() {}});
      let finished = false;
      action.then(() => {finished = true;});
      await settle();
      assert.equal(reads.length, 1, op);
      const reviews = h.reviews.length;
      button(card, "別の処方をQRで撮る").click();
      card.querySelector(".rx-parked-resume").click();
      await settle();
      assert.ok(finished && !form.querySelector(".rx-main-area").inert, op);
      assert.equal(reads.length, 2);
      reads[1]({items: [{...record, version: 5}]});
      await settle();
      reads[0]({items: [{...record, version: 4}]});
      await settle();
      assert.equal(h.reviews.length, reviews, "the older edition cannot be offered as latest");
      assert.ok(card.contains(form) && !form.entryResume.ready() && !form.querySelector(".rx-entry-return").hidden);
      assert.equal(h.posts.filter(([path]) => /prescription\.(update|confirm-periods)$/.test(path)).length, Number(op !== "preview"));
    } finally {
      card.querySelector(".rx-scan")?.leave();
      card.remove();
      h.restore();
    }
  }
}

async function checkFirstOperatorAfterFailure() {
  const h = rxWorkspaceHarness(), record = rxPreviousRecord();
  h.model.resident = false;
  h.model.actor = null;
  h.model.meta.write_level = "nonclinical_write";
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    const route = "hc/pharmacy/prescriptions", submit = () => form.onsubmit({preventDefault() {}});
    h.type(form, "未保存の合成メモ", form.querySelector('[name="note"]'));
    h.answers[route] = null;
    form.entryVisibility(true);
    await form.entryVisibility(false);
    assert.ok(!form.entryResume.ready());
    h.model.actor = 1;
    form.refreshActor();
    await settle();
    await submit();
    await settle();
    assert.equal(h.reviews.length + h.updated().length, 0);
    assert.ok(!form.entryResume.ready() && !form.querySelector(".rx-entry-return").hidden);
    h.answers[route] = {items: [record]};
    await button(form, "もう一度確認").onclick();
    assert.ok(form.entryResume.ready());
    await submit();
    assert.equal(h.updated().length, 1);
    assert.equal(h.updated()[0][1].values.note, "未保存の合成メモ");
  } finally {
    form.remove();
    h.restore();
  }
}

async function checkParkedBeforeWrite() {
  for (const [phase, order] of [
    ["preview", "first"], ["preview", "last"], ["preview", "failed"], ["preview", "never"],
    ["preview", "again"], ["preview", "actor"], ["preview", "patient"],
    ["dates", "last"], ["dates", "never"], ["review", "last"], ["review", "never"], ["period", "last"],
    ["end", "last"], ["end", "never"],
  ]) {
    const h = rxWorkspaceHarness({pharmacist: true}), route = "hc/pharmacy/prescriptions";
    const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null,
      lines: [rxElectronicLine("見本錠A", {days: 28, started_on: "2026-11-20", ended_on: "2026-12-17"})],
      rp_numbers: [1], prep_groups: [], mixes: []});
    if (phase === "end") record.lines[0].ended_on = null;
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[route] = {items: [record], previous: [record], more: false};
    const card = h.run("rxHistory")(1, () => true, () => {});
    document.body.append(card);
    try {
      await settle();
      const row = card.querySelector(".rx-record");
      row.open = true;
      row.ontoggle();
      await button(row, "直す").onclick();
      await settle();
      const form = card.querySelector(".rx-workspace"), field = form.grid.rows()[0].inputs.amount;
      const submit = () => form.onsubmit({preventDefault() {}});
      const checks = [], compared = [];
      let release, finished = false;
      const hold = value => new Promise((resolve, reject) => {
        release = () => order === "failed" ? reject(new Error("offline")) : resolve(value);
      });
      if (phase === "dates") form.grid.rps()[0].periodRead = hold();
      if (phase === "end") {
        h.answers["hc/pharmacy/period-end"] = () => hold({ended_on: "2026-12-30"});
        h.type(form, "2026-11-21", form.grid.rps()[0].inputs.started_on);
      }
      if (phase === "preview") h.writes["pharmacy/prescription.preview"] = body => hold(rxChecked(body));
      if (phase === "review" || phase === "period") h.review(options => hold(options.collect ? options.collect() : true));
      if (phase !== "period") h.type(form, "2", field);
      const action = phase === "period" ? button(form, "服用期間を確定する（薬剤師）").onclick() : submit();
      action.then(() => {finished = true;});
      await settle();
      assert.equal(typeof release, "function", phase);
      const reviews = h.reviews.length;
      let freshEnd;
      if (phase === "end") h.answers["hc/pharmacy/period-end"] = () => new Promise(resolve => {freshEnd = resolve;});
      h.answers[route] = ({id}) => new Promise(resolve => {
        assert.equal(id, record.prescription_id);
        checks.push(() => resolve({items: [record]}));
      });
      h.writes["pharmacy/prescription.preview"] = body => {
        compared.push(body.values.lines[0].dosage.amount);
        return rxChecked(body, {previous: {issued_on: "2026-10-10", institution: "合成の再比較"}});
      };
      button(card, "別の処方をQRで撮る").click();
      assert.ok(card.querySelector(".rx-scan") && !card.querySelector(".rx-scan").hidden);
      if (order === "first") release();
      card.querySelector(".rx-parked-resume").click();
      await settle();
      assert.ok(finished, phase + " should not hold the editor until the old response");
      assert.equal(checks.length, 1);
      if (order === "again") {
        card.querySelector(".rx-parked-scan-resume").click();
        card.querySelector(".rx-parked-resume").click();
        assert.equal(checks.length, 2);
        checks[0]();
      }
      const elsewhere = card.querySelector(".rx-parked-scan-resume");
      elsewhere.focus();
      if (order === "actor") {
        h.model.actor = 9;
        form.refreshActorRead();
        h.model.actor = 1;
        form.refreshActorRead();
      }
      if (order === "patient") h.model.patient = 2;
      checks.at(-1)();
      await settle();
      const expired = ["actor", "patient"].includes(order);
      assert.deepEqual(compared, expired ? [] : [phase === "period" ? "1" : "2"]);
      assert.ok(!form.querySelector(".rx-main-area").inert && form.getAttribute("aria-busy") !== "true");
      if (!expired) {
        assert.ok(form.entryResume.ready());
        assert.match(content(form.querySelector(".rx-outlook")), /合成の再比較/);
        h.type(form, "3", field);
      }
      if (phase === "end") {
        assert.ok(document.activeElement === elsewhere);
        h.review(() => false);
        submit();
        await settle();
        assert.equal(h.reviews.length, 0, "only the fresh calculation may hold the review");
        assert.equal(typeof freshEnd, "function");
        freshEnd({ended_on: "2026-12-18"});
        await settle();
        assert.ok(!form.querySelector(".rx-main-area").inert, "a second review cannot wait for the retired end date");
        assert.equal(h.reviews.length, 1);
        assert.equal(form.grid.rps()[0].inputs.ended_on.value, "2026-12-18");
      }
      if (!["first", "never"].includes(order)) release();
      await settle();
      assert.equal(field.value, expired ? "2" : "3");
      if (phase === "end") assert.equal(form.grid.rps()[0].inputs.ended_on.value, "2026-12-18");
      else assert.ok(document.activeElement === elsewhere);
      assert.equal(h.reviews.length, reviews + Number(phase === "end"));
      assert.equal(h.posts.filter(([path]) => /prescription\.(confirm-periods|create|update)$/.test(path)).length, 0);
      if (order === "never") {
        h.review(options => options.collect());
        await submit();
        assert.deepEqual(h.updated().map(([, body]) => body.values.lines[0].dosage.amount), ["3"]);
      }
    } finally {
      card.querySelector(".rx-scan")?.leave();
      card.remove();
      h.restore();
    }
  }
}

async function checkConfirmedWhileParked() {
  for (const order of ["parked", "refresh", "early", "changed", "again"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const route = "hc/pharmacy/prescriptions", op = "pharmacy/prescription.confirm-periods";
    const record = rxPreviousRecord({effective_source_id: 21, prep_groups: [], mixes: [], rp_numbers: [1],
      lines: [rxElectronicLine("見本錠A", {days: 28, started_on: "2026-11-20", ended_on: "2026-12-17"})]});
    const other = {...record, effective_source_id: 22, prescription_id: 8, institution: "合成別院"};
    const page = {items: [record], previous: [record, other], more: false};
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    h.answers[route] = page;
    const card = h.run("rxHistory")(1, () => true, () => {});
    document.body.append(card);
    try {
      await settle();
      card.openPrevious(record);
      await settle();
      const form = card.querySelector(".rx-workspace");
      const submit = () => form.onsubmit({preventDefault() {}});
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      assert.equal(form.querySelector(".rx-start-suggestion"), null);
      const band = form.querySelector('[name="start_all"]');
      form.querySelector(".rx-start-manual").click();
      assert.ok(document.activeElement === band);
      assert.equal(band.value, "");
      assert.equal(form.grid.rps()[0].inputs.started_on.value, "");
      h.type(form, "2026-12-18", band);
      await settle();
      h.review(options => {
        const box = options.controls?.map(node => node.querySelector('[name="confirm_periods"]')).find(Boolean);
        if (box) box.checked = false;
        return options.collect ? options.collect() : true;
      });
      await submit();
      assert.ok(form.querySelector(".rx-do-next"));
      assert.equal(h.created()[0][1].values.lines[0].started_on, "2026-12-18");
      assert.deepEqual(h.created()[0][1].period_origins, [{origin: "manual"}]);
      const confirmed = {...h.created()[0][1].values, prescription_id: 50, version: 2,
        period_confirmed_at: 1796000000, period_confirmed_by: 1};
      let finish, refreshed;
      h.writes[op] = () => new Promise(resolve => {finish = () => resolve({ok: true, data: {record: confirmed}});});
      const confirming = button(form, "服用期間を確定する（薬剤師）").onclick();
      await settle();
      button(card, "別の処方をQRで撮る").click();
      const back = card.querySelector(".rx-parked-resume");
      back.focus();
      const checks = [], compared = [];
      const latest = order === "changed" ? {...confirmed, version: 3} : confirmed;
      const history = {...page, items: [latest]};
      h.writes["pharmacy/prescription.preview"] = body => {
        compared.push(body.expected_version);
        return rxChecked(body);
      };
      h.answers[route] = params => {
        if (!params.id) return order === "refresh" && !refreshed ? new Promise(resolve => {refreshed = resolve;}) : history;
        checks.push(params.id);
        return {items: [latest]};
      };
      const early = !["parked", "refresh"].includes(order);
      if (!early) {
        finish();
        await settle();
        assert.ok(document.activeElement === back && card.querySelector(".hc-adder").hidden);
        assert.deepEqual(checks, []);
      }
      back.click();
      if (order === "again") {
        card.querySelector(".rx-parked-scan-resume").click();
        card.querySelector(".rx-parked-resume").click();
      }
      const elsewhere = card.querySelector(".rx-parked-scan-resume");
      elsewhere.focus();
      if (early) {
        await settle();
        assert.equal(form.getAttribute("aria-busy"), "true");
        assert.deepEqual(checks, []);
        finish();
      }
      if (order === "refresh") refreshed(history);
      await confirming;
      await settle();
      assert.deepEqual(checks, [50]);
      assert.ok(document.activeElement === elsewhere, order);
      assert.equal(h.posts.filter(([path]) => path.endsWith(op)).length, 1);
      if (order === "changed") {
        assert.ok(!form.entryResume.ready() && !form.querySelector(".rx-entry-return").hidden);
        assert.deepEqual(compared, []);
        h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
        await submit();
        assert.equal(h.reviews.length, 2, "no approval from a stale comparison");
        assert.equal(h.updated().length, 0);
        continue;
      }
      assert.deepEqual(compared, [2]);
      assert.ok(form.entryResume.ready() && form.querySelector(".rx-entry-return").hidden);
      h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
      await submit();
      assert.deepEqual(h.updated().map(([, body]) => [body.id, body.expected_version]), [[50, 2]]);
      assert.equal(h.posts.filter(([path]) => path.endsWith(op)).length, 1);
    } finally {
      card.querySelector(".rx-scan")?.leave();
      card.remove();
      h.restore();
    }
  }
}

async function checkInterruptionInReview() {
  const hidden = document.hidden;
  const cases = ["superseded", "changed", "same", "actor", "permission", "failed", "patient"];
  for (const period of [false, true]) for (const result of cases) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const record = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null,
      lines: [rxElectronicLine("見本錠A", {days: 28, started_on: "2026-11-20", ended_on: "2026-12-17"})],
      rp_numbers: [1], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, record, () => {});
    document.body.append(form);
    try {
      await settle();
      const writes = () => h.posts.filter(([path]) => /prescription\.(confirm-periods|create|update)$/.test(path));
      h.writes["pharmacy/prescription.confirm-periods"] = () => ({ok: true,
        data: {record: {...record, version: 4, period_confirmed_at: 1796000000, period_confirmed_by: 1}}});
      if (!period) h.type(form, "2", form.grid.rows()[0].inputs.amount);
      const save = () => period ? button(form, "服用期間を確定する（薬剤師）").onclick() :
        form.onsubmit({preventDefault() {}});
      const answer = options => options.collect ? options.collect() : true;
      let resolve;
      h.review(options => {
        // An acceptance may reach the editor before the unlock read completes.
        document.hidden = true;
        form.entryVisibility(true);
        document.hidden = false;
        h.answers["hc/pharmacy/prescriptions"] = () => new Promise(done => {resolve = done;});
        form.entryVisibility(false);
        return answer(options);
      });
      const action = save();
      await settle();
      assert.equal(h.reviews.length, 1, `one confirmation: ${period} / ${result} / ${form.dataset.rxStatus}`);
      assert.equal(typeof resolve, "function");
      assert.equal(writes().length, 0, "nothing is written before verification");
      if (result === "actor") {
        h.model.actor = 9;
        form.refreshActorRead();
        h.model.actor = 1;
        form.refreshActorRead();
      }
      if (result === "permission") h.model.meta.write_level = "nonclinical_write";
      if (result === "superseded") {
        const first = resolve;
        document.hidden = true;
        form.entryVisibility(true);
        document.hidden = false;
        const second = form.entryVisibility(false);
        assert.notEqual(first, resolve);
        resolve(null);
        await second;
        h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
        await button(form.querySelector(".rx-entry-return"), "もう一度確認").onclick();
        first(null);
      } else {
        if (result === "patient") h.patient.version++;
        resolve(result === "failed" ? null : {items: [result === "changed" ? {...record, version: 4} : record]});
      }
      await action;
      await settle();
      assert.equal(writes().length, Number(result === "same"), `${period ? "period" : "update"} / ${result}`);
      assert.equal(h.reviews.length, 1, "no repeated question");
      if (!period && result !== "same") assert.equal(form.grid.rows()[0].inputs.amount.value, "2");
      if (result === "changed" || result === "failed") {
        const guide = form.querySelector(".rx-entry-return");
        assert.ok(!guide.hidden && button(guide, "編集に戻る").hidden);
        await save();
        assert.equal(h.reviews.length, 1);
        assert.equal(writes().length, 0);
        if (result === "changed") {
          form.hidden = true;
          document.hidden = true;
          form.entryVisibility(true);
          document.hidden = false;
          await form.entryVisibility(false);
          form.hidden = false;
          h.answers["hc/pharmacy/prescriptions"] = {items: [{...record, version: 4}]};
          h.review(answer);
          form.focusEntry();
          await settle();
          await save();
          assert.equal(h.reviews.length, 1, "parking the form cannot clear the newer version");
          assert.equal(writes().length, 0);
          assert.ok(!guide.hidden);
        }
        if (result === "failed") {
          h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
          await button(guide, "もう一度確認").onclick();
          assert.ok(guide.hidden);
          assert.equal(writes().length, 0, "a retry cannot replay the acceptance");
          h.review(answer);
          await save();
          assert.equal(writes().length, 1);
          assert.equal(h.reviews.length, 2);
        }
      }
    } finally {
      document.hidden = hidden;
      form.remove();
      h.restore();
    }
  }
}

const acrossTasks = ["写す", "訪問候補"].flatMap(task => ["source", "patient"].flatMap(delayed =>
  [false, true].flatMap(edit => ["early", "during", "late", "again", "failed", "same"].map(order =>
    whenPharmacy(collected(["u09_period_task", task, delayed, edit ? "edit" : "read", order].join("_"),
      () => checkPeriodAcrossTasks(task, delayed, edit, order)))))));
const sendPermissions = [false, true].flatMap(clinical => (clinical ? ["create", "retry"] : ["create", "update", "retry"])
  .flatMap(mode => ["same", "active", "missing", "qualification", "disabled", ...(!clinical ? ["local"] : [])].map(change =>
    whenPharmacy(collected(["u09", mode, "permission", clinical ? "period" : "ordinary", change].join("_"),
      () => checkSendPermission(change, mode, clinical))))));

module.exports = [
  ...sendPermissions, ...acrossTasks,
  ...[false, true].flatMap(edit => ["same", "changed", "failed"].map(source =>
    whenPharmacy(collected("u09_patient_failure_" + (edit ? "edit_" : "read_") + source,
      () => checkPeriodPatientFailure(edit, source))))),
  ...[false, true].flatMap(edit => ["newer", "same", "slow", "again", "patient", "retry"].map(result =>
    whenPharmacy(collected("u09_period_switch_" + (edit ? "edit_" : "read_") + result,
      () => checkPeriodPanelWhileChecking(edit, result))))),
  ...["newer", "voided", "allergy", "patient", "same", "failed", "again"].map(result =>
    whenPharmacy(collected("u09_history_approval_" + result, () => checkHistoryApproval(result)))),
  ...["newer", "failed", "same"].map(result =>
    whenPharmacy(collected("u09_correction_edition_" + result, () => checkCorrectionPeriodEdition(result)))),
  ...["close", "interrupt", "refresh"].map(order =>
    whenPharmacy(collected("u09_history_recovery_" + order, () => checkHistoryPatientRecovery(order)))),
  ...[false, true].flatMap(copy => ["basic", "remote", "allergy", "failed", "again"].map(change =>
    whenPharmacy(collected("u09_patient_" + (copy ? "copy_" : "edit_") + change, () => checkPatientOnReturn(copy, change))))),
  ...["newer", "voided", "unavailable", "panel", "edit", "same"].map(result =>
    whenPharmacy(collected("u09_history_edition_" + result, () => checkHistoryPeriodEdition(result)))),
  ...["unused", "unknown", "update", "confirm-periods"].flatMap(mode =>
    [...(mode === "unknown" ? [] : ["checking"]), ...(mode === "confirm-periods" ? ["refreshing"] : []),
      "hidden", "returned"].map(timing =>
      whenPharmacy(collected("u09_refusal_" + mode + "_" + timing, () => checkInterruptedRefusal(mode, timing))))),
  ...["med", "unknown"].flatMap(kind => ["hidden", "returned"].map(timing =>
    whenPharmacy(collected("u09_period_notice_" + kind + "_" + timing, () => checkInterruptedPeriodNotice(kind, timing))))),
  ...["changed", "voided", "same", "failed", "again", "saved"].map(result =>
    whenPharmacy(collected("u09_update_after_return_" + result, () => checkUpdateAfterReturn(result)))),
  ...["update", "confirm-periods", "history", "curtain"].map(op =>
    whenPharmacy(collected("u09_hidden_conflict_" + op, () => checkConflictWhileHidden(op)))),
  whenPharmacy(collected("u09_changed_conflict_target", checkChangedConflictTarget)),
  whenPharmacy(collected("1750 期間の照合中に始めた入力を保持し旧版を保留", checkEditDuringPeriodRead)),
  whenPharmacy(collected("1750 期間の照合と確定で訂正・取消を確認し、復帰後も旧版を保留", checkPeriodRefusal)),
  ...["confirm-periods", "history"].map(op => whenPharmacy(collected("1750_preflight_return_" + op, () => checkOpenConflictAfterReturn(op, true)))),
  ...["update", "confirm-periods", "history"].map(op => whenPharmacy(collected("u09_open_conflict_" + op, () => checkOpenConflictAfterReturn(op)))),
  ...["manual", "queue"].map(to => whenPharmacy(collected("u09_parked_qr_" + to, () => checkParkedQrComparison(to)))),
  whenPharmacy(collected("u09_conflict_after_return", checkConflictAfterReturn)),
  whenPharmacy(collected("u09_first_operator_after_failure", checkFirstOperatorAfterFailure)),
  whenPharmacy(collected("u09_interrupt_review", checkInterruptionInReview)),
  whenPharmacy(collected("u09_interrupt_park", checkReviewAcrossQr)),
  whenPharmacy(collected("u09_before_write_parked", checkParkedBeforeWrite)),
  whenPharmacy(collected("u09_confirm_parked", checkConfirmedWhileParked)),
  whenPharmacy(collected("u09_interrupt_preview", checkInterruptedPreview)),
  whenPharmacy(collected("u09_recovery_and_protection", checkU09RecoveryAndProtection)),
  whenPharmacy(collected("u09_return_to_instruction", checkReturnToInstruction)),
  whenPharmacy(collected("u09_registered_scan", checkU09RegisteredScan)),
  whenPharmacy(collected("u10_confirm_return_and_states", checkU10ConfirmReturnAndStates)),
  whenPharmacy(collected("u11_mobile_unified_and_equivalence", checkU11MobileUnifiedAndEquivalence)),
  whenPharmacy(collected("u12_synthetic_comparison_and_a11y", checkU12SyntheticComparisonAndA11y)),
  whenPharmacy(collected("rx_display_sources", checkDisplaySources)),
  whenPharmacy(collected("rx_display_cases", checkDisplayCases)),
  whenPharmacy(collected("rx_display_editor", checkDisplayEditor)),
  whenPharmacy(collected("rx_rework_scenarios", checkReworkScenarios)),
];
