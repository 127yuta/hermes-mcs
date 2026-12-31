"use strict";
// The same review owns the preview, the decision and the write for all three entry routes.
const assert = require("node:assert/strict");
const {sandbox, Element, document, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxFillLine, rxChecked, rxPreviousRecord, RX_TEST_AM} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

const preview = "pharmacy/prescription.preview", create = "pharmacy/prescription.create", history = "hc/pharmacy/prescriptions";
const day = "2026-12-19";
const existing = rxPreviousRecord({issued_on: day, prescription_id: 21});
const match = {kind: "prescription", id: 21, version: 3, issued_on: day, date_basis: "issued", dispensed_on: null,
  institution: existing.institution, department: existing.department, conflict: true, reason: "same_source",
  differences: {drug: "different", usage: "different", days: "different"}};
const reference = {...match, reason: "same_drugs", conflict: false, institution: "合成別医院", id: 99};
const digests = {additional: "c".repeat(64), other_department: "d".repeat(64), distinct: "e".repeat(64)};
const registration = {review: "a".repeat(64), count: 1, digests};
const conflict = {registration, matches: [match, reference], more_matches: false};
const submit = form => form.onsubmit({preventDefault() {}});
const reasonOf = dialog => dialog.querySelector('[name="registration_reason"]');

async function withRegistration(test, route = "manual", pharmacist = false, supplements = []) {
  const {reviewAction, ResizeObserver} = sandbox, {showModal, close} = Element.prototype, focus = document.activeElement;
  const h = rxWorkspaceHarness({pharmacist}), dialogs = [];
  const data = {read_id: "synthetic", source_kind: "techo", source_version: "08", date_basis: "dispensed", dispensed_on: "2026-12-20",
    record: {issued_on: "", institution: existing.institution, department: "", prescriber: "", prescription_kind: "",
      lines: [rxElectronicLine("合成錠", {selection_digest: "f".repeat(64), supplements})], product_units: {"1": "錠"},
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}}, checks: []};
  const paper = route === "paper", read = route === "read" || paper;
  if (paper) {
    Object.assign(data, {source_kind: "rx", source_version: "11", date_basis: "issued", dispensed_on: null});
    data.record.issued_on = day;
  }
  let form;
  try {
    sandbox.reviewAction = reviewAction;
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    Element.prototype.showModal = function() {this.open = true; dialogs.push(this);};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    const previous = rxPreviousRecord();
    if (route === "copy") h.answers[history] = {items: [previous], previous: [previous], more: false};
    h.writes[preview] = sent => rxChecked(sent, conflict);
    if (read) h.writes[create] = ({values}) => ({ok: true, data: {record: {...values, prescription_id: 88, version: 1,
      entry_method: "read", dispensed_on: data.dispensed_on, issued_on_basis: paper ? "rx_51" : "manual",
      read_source_kind: data.source_kind, read_source_version: data.source_version, rp_numbers: [1]}}});
    const origin = {kind: "read", label: paper ? "処方せんQR" : "電子お薬手帳QR"};
    const register = document.createElement("section"), dispensingReads = h.run("rxDispensingVersions")(1, register);
    form = h.run("rxForm")(1, read ? data.record : null, () => {}, {dispensingReads, ...(read ? {origin, read: data} : {})});
    register.append(form);
    await settle();
    if (route === "copy") {await form.querySelector(".rx-do").onclick(); await settle();}
    h.type(form, day, form.querySelector('[name="issued_on"]'));
    if (route === "manual") {
      h.type(form, existing.institution, form.querySelector('[name="institution"]'));
      await rxFillLine(h, form, rxElectronicLine("別の合成薬"));
    }
    const open = async () => {
      const before = dialogs.length, done = submit(form);
      await settle();
      assert.equal(dialogs.length, before + 1, content(form.querySelector(".rx-next")));
      const dialog = dialogs.at(-1), action = dialog.querySelector(".button-primary");
      const reason = reasonOf(dialog);
      const choose = value => {reason.value = value; reason.onchange();};
      return {dialog, done, action, reason, choose, confirm: () => submit(dialog.querySelector("form"))};
    };
    await test({h, form, open, dialogs, dispensingReads});
  } finally {
    for (const dialog of dialogs.reverse()) if (dialog.open) dialog.close();
    form?.remove();
    sandbox.ResizeObserver = ResizeObserver;
    Object.assign(Element.prototype, {showModal, close});
    document.activeElement = focus;
    h.restore();
  }
}

async function separateRegistration() {
  for (const [route, reason] of [["manual", "distinct"], ["copy", "other_department"], ["read", "additional"]]) {
    await withRegistration(async ({h, open, dialogs}) => {
      const review = await open();
      assert.match(content(review.dialog), /同じ交付日の処方.*1件.*処方と調剤作業が各1件/s);
      assert.match(content(review.dialog), /薬・用法・日数は異なる.*既存を開く/s);
      assert.doesNotMatch(content(review.dialog), /合成別医院/);
      assert.equal(review.dialog.querySelectorAll(".button-primary").length, 1);
      assert.equal(review.action.textContent, "別処方として登録");
      assert.equal(review.reason.value, "");
      assert.ok(review.action.disabled);
      review.confirm();
      review.choose("unknown");
      review.confirm();
      assert.ok(review.dialog.open);
      assert.equal(h.created().length, 0);
      review.choose(reason);
      assert.equal(review.action.disabled, false);
      review.confirm();
      await review.done;
      assert.equal(dialogs.length, 1);
      assert.equal(h.created().length, 1);
      const body = h.created()[0][1];
      assert.deepEqual(body.registration_choice, {action: "separate", reason, review: registration.review});
      assert.equal(body.expected_digest, "8".repeat(64), "the reason and period review share the final digest");
      assert.equal(body.expected_patient_version, 2);
      assert.equal(body.values.registration_choice, undefined);
      assert.equal(body.values.registration_reason, undefined);
      if (route === "copy") {
        assert.equal(body.values.copied_from, 7);
        assert.equal(body.expected_source_version, 3);
      }
      if (route === "read") assert.deepEqual(body.read, {id: "synthetic", row_ids: [1], excluded: []});
    }, route);
  }
}

async function openExistingRegistration() {
  await withRegistration(async ({h, form, open, dialogs}) => {
    const review = await open();
    const row = review.dialog.querySelector(".rx-registration-match");
    h.answers[history] = {items: [existing]};
    const before = h.reads.length;
    review.choose("additional");
    row.focus(); row.click();
    await settle();
    const view = dialogs.at(-1);
    assert.deepEqual(h.reads.slice(before), [[history, {patient: 1, id: 21, actor: 1}]]);
    assert.match(content(view), /見本錠A 5mg/);
    assert.equal(view.querySelector("form"), null);
    assert.equal(review.reason.value, "");
    assert.ok(review.action.disabled);
    review.confirm();
    assert.ok(review.dialog.open);
    button(view, "登録確認に戻る").click();
    assert.equal(document.activeElement, row);
    assert.equal(review.reason.value, "");
    assert.ok(review.action.disabled);
    button(review.dialog, "中止").click();
    await review.done;
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "別の合成薬");
    assert.equal(h.created().length, 0);
    assert.equal(h.updated().length, 0);
  });
}

async function changedRegistration() {
  await withRegistration(async ({h, form, open, dialogs}) => {
    h.answers[history] = {items: [{...existing, version: 4, note: "変更後のメモ"}]};
    const first = await open();
    first.dialog.querySelector(".rx-registration-match").click();
    await settle();
    const view = dialogs.at(-1);
    assert.match(content(view), /照合できません/);
    assert.doesNotMatch(content(view), /変更後のメモ/);
    view.close();
    assert.match(content(first.dialog), /もう一度確認してください/);
    first.choose("distinct");
    first.confirm();
    assert.ok(first.action.disabled);
    first.dialog.close();
    await first.done;
    assert.equal(h.created().length, 0);
    h.writes[create] = () => ({ok: false, data: {error: "invalid_fields", fields: ["expected_digest"], request_key_unused: true}});
    const second = await open();
    second.choose("additional");
    second.confirm();
    await second.done;
    assert.equal(h.created().length, 1);
    assert.match(content(form.querySelector(".rx-next")), /入力を残しています。もう一度確認/);
    assert.equal(form.grid.rows()[0].inputs.drug_name.value, "別の合成薬");
    const third = await open();
    assert.equal(third.reason.value, "");
    assert.ok(third.action.disabled);
    third.confirm();
    third.dialog.close();
    await third.done;
    assert.equal(h.created().length, 1);
  });
}

async function registrationCandidateVersions() {
  await withRegistration(async ({h, open, dialogs, dispensingReads}) => {
    const source = {read_source_id: 81, version: 4};
    const linked = {...source, prescription_id: existing.prescription_id, prescription_version: existing.version,
      layer: {present: true, header: source, lines: []}};
    h.answers[history] = {items: [{...existing, three_layer: {
      layers: {registered: {present: true, header: existing, lines: existing.lines}}, dispensing_sources: [linked],
    }}]};
    const review = await open();
    const trigger = review.dialog.querySelector(".rx-registration-match");
    trigger.click(); await settle();
    const view = dialogs.at(-1);
    assert.match(content(view), /資料ID 81・第4版/);
    dispensingReads.observe([{...source, patient_id: 1, version: 5, state: "voided"}]);
    assert.doesNotMatch(content(view), /資料ID 81・第4版/);
    assert.match(content(view), /調剤資料が更新されました/);
    h.answers[history] = {items: [{...existing, version: 4}]};
    await button(view, "もう一度読み込む").onclick();
    assert.match(content(view), /候補の処方を照合できません/);
    assert.ok(review.action.disabled);
    assert.ok(review.reason.disabled);
    button(view, "登録確認に戻る").click();
    assert.equal(document.activeElement, trigger);
    review.dialog.close();
    await review.done;
    assert.equal(h.created().length + h.updated().length, 0);
  }, "read");
}

async function registrationEvidence() {
  await withRegistration(async ({h, open}) => {
    h.writes[preview] = sent => rxChecked(sent, {...conflict, previous: null, comparison_state: "unreadable_targets"});
    const review = await open();
    assert.match(content(review.dialog), /前回の処方で指示の対象の薬を特定できないため、今回の処方と比べていません。原本を確認/);
    assert.doesNotMatch(content(review.dialog), /比べる前回の処方はありません|変更なし/);
    assert.equal(review.action.disabled, true);
    review.confirm();
    assert.equal(h.created().length, 0);
    review.dialog.close();
    await review.done;
  });
  await withRegistration(async ({h, form, open, dialogs}) => {
    const matches = Array.from({length: 5}, (_, i) => ({...match, id: 21 + i, reason: "same_institution"}));
    const all = {...conflict, matches, more_matches: true, registration: {...registration, count: 7}};
    for (const fields of [{...conflict, registration: undefined}, {...conflict, registration: {...registration, review: ""}},
      {...conflict, registration: {...registration, digests: {...digests, distinct: "invalid"}}}, {...all, more_matches: false},
      {...conflict, matches: [{...match, version: 0}]}, {...conflict, matches: [{...match, issued_on: "2026-12-15"}]}]) {
      h.writes[preview] = sent => rxChecked(sent, fields);
      await submit(form);
      assert.equal(dialogs.length, 0);
      assert.match(content(form.querySelector(".rx-next")), /同じ交付日の処方を照合できません/);
    }
    h.writes[preview] = sent => rxChecked(sent, {...all, previous: null, comparison_state: "unreadable_direction"});
    const review = await open();
    assert.match(content(review.dialog), /前回の処方の用法を読み取れないため/);
    assert.doesNotMatch(content(review.dialog), /比べる前回の処方はありません/);
    assert.match(content(review.dialog), /7件のうち5件を表示.*診療科は未確認/s);
    assert.doesNotMatch(content(review.dialog), /同じ交付日|同日交付/);
    assert.equal(review.dialog.querySelectorAll(".rx-registration-match").length, 5);
    assert.equal(review.dialog.querySelectorAll('[name="registration_reason"]').length, 1);
    review.choose("distinct");
    h.model.actor = 2;
    const before = h.reads.length;
    review.dialog.querySelector(".rx-registration-match").click();
    assert.equal(h.reads.length, before);
    review.confirm();
    if (review.dialog.open) review.dialog.close();
    await review.done;
    assert.equal(h.created().length, 0);
  });
}

async function legacyProjectionRegistration() {
  await withRegistration(async ({h, form, open, dialogs}) => {
    const legacy = {...match, reason: "legacy_projection_only", issued_on: "2026-12-15", read_source_kind: "rx"};
    const checked = {header: {issued_on: day}, ...conflict, matches: [legacy]};
    const submission = {input: {lines: []}, periods: {period_origins: [], period_context: {auto_used: false}}};
    const reviewOf = data => h.run("rxRegistrationReview")(1, {...data, digest: null}, () => true,
      {submission, pharmacist: false}).decision;
    for (const change of [{issued_on: ""}, {issued_on: "2026-02-30"}, {reason: "same_institution"},
      {reason: "same_scan_legacy_projection"}, {conflict: false}, {date_basis: "dispensed"}]) {
      assert.throws(() => reviewOf({...checked, matches: [{...legacy, ...change}]}), /照合できません/);
    }
    assert.throws(() => reviewOf({...checked, registration: undefined}), /照合できません/);
    const sameDay = reviewOf({...checked, matches: [{...legacy, issued_on: day}]});
    assert.doesNotMatch(sameDay.evidence.map(content).join(""), /別日/);
    const trigger = h.run("rxMatchButton")(1, {record: checked.header, matches: [legacy]}, () => true);
    form.append(trigger);
    trigger.click();
    assert.match(content(dialogs.at(-1)), /12\/15.*旧方式.*12\/19.*別日/s);
    dialogs.at(-1).close();
    h.writes[preview] = sent => {
      const result = rxChecked(sent, {...conflict, matches: [legacy]});
      result.data.header.issued_on_basis = "rx_51";
      return result;
    };
    const review = await open();
    assert.match(content(review.dialog), /登録済みの処方.*要確認.*12\/15.*旧方式.*12\/19.*別日/s);
    assert.doesNotMatch(content(review.dialog), /同じ交付日|同日交付/);
    assert.ok(review.action.disabled);
    review.confirm();
    assert.equal(h.created().length, 0);
    review.choose("distinct");
    review.confirm();
    await review.done;
    assert.equal(h.created().length, 1);
    const body = h.created()[0][1];
    assert.deepEqual(body.registration_choice, {action: "separate", reason: "distinct", review: registration.review});
    assert.equal(body.expected_digest, "8".repeat(64), "the reason and period review share the final digest");
    assert.deepEqual(body.read, {id: "synthetic", row_ids: [1], excluded: []});
  }, "paper");
}

async function registrationPeriods() {
  await withRegistration(async ({h, form, open}) => {
    h.type(form, day, form.querySelector('[name="start_all"]'));
    const review = await open();
    const box = review.dialog.querySelector('[name="confirm_periods"]');
    assert.ok(box.checked);
    assert.match(review.action.textContent, /別処方として登録・期間確定/);
    box.checked = false;
    box.onchange();
    assert.equal(review.action.textContent, "別処方として登録");
    assert.ok(review.action.disabled);
    box.checked = true;
    box.onchange();
    review.choose("additional");
    h.model.staff[0].qualifications = [];
    review.confirm();
    assert.ok(review.action.disabled);
    assert.match(content(review.dialog), /もう一度確認/);
    review.dialog.close();
    await review.done;
    assert.equal(h.created().length, 0);
  }, "manual", true);
}

async function removedSupplementRegistration() {
  await withRegistration(async ({h, form, open}) => {
    const rp = form.grid.rps()[0];
    rp.directions.supplements.fields[0].remove.click();
    h.type(form, day, rp.inputs.started_on);
    h.writes[preview] = sent => {
      const result = rxChecked(sent, conflict);
      result.data.header.issued_on_basis = "rx_51";
      return result;
    };
    const review = await open();
    const box = review.dialog.querySelector('[name="confirm_periods"]');
    const size = review.dialog.querySelector(".review-accept-size");
    const full = "項目を外して別処方として登録・期間確定";
    assert.equal(size.getAttribute("aria-hidden"), "true");
    assert.equal(review.dialog.querySelectorAll(".button-primary").length, 1);
    for (const checked of [true, false, true]) {
      box.checked = checked;
      box.onchange();
      assert.equal(review.action.textContent, checked ? full : "項目を外して別処方として登録");
      assert.equal(size.dataset.label, full);
      assert.ok(review.action.disabled, "the separate registration still needs a reason");
    }
    review.dialog.close();
    await review.done;
    assert.equal(h.created().length, 0);
  }, "paper", true, [{kind: "5", text: "合成の補足"}]);
}

async function lateRegistrationRead() {
  await withRegistration(async ({h, open, dialogs}) => {
    const review = await open();
    let release;
    h.answers[history] = () => new Promise(resolve => {release = resolve;});
    review.dialog.querySelector(".rx-registration-match").click();
    const view = dialogs.at(-1);
    assert.match(content(view), /読み込んでいます/);
    view.close();
    release({items: [existing]});
    await settle();
    assert.equal(view.querySelector(".rx-read"), null);
    assert.ok(review.action.disabled);
    review.dialog.close();
    await review.done;
    assert.equal(h.created().length, 0);
  });
}

async function interruptedRegistration(route) {
  await withRegistration(async ({h, form, open, dialogs}) => {
    const hidden = document.hidden, original = h.answers[history];
    const patient = {...h.patient, version: route === "read" ? 2 : 5, allergies_digest: "f".repeat(64),
      allergies: {items: [{kind: "allergy", cause: "合成の新しい原因"}], none: {}}, caution_note: "新しい合成注意"};
    const latest = {...existing, version: 4, note: "合成の最新版"};
    const checked = {...conflict, matches: [{...match, version: 4}],
      registration: {...registration, review: "f".repeat(64), digests: {...digests, additional: "3".repeat(64)}}};
    const input = form.grid.rows()[0].inputs.drug_name;
    const name = input.value;
    try {
      const first = await open();
      let release;
      h.answers[history] = ({id}) => id === match.id ? new Promise(resolve => {release = resolve;}) : original;
      first.dialog.querySelector(".rx-registration-match").click();
      const detail = dialogs.at(-1);
      assert.match(content(detail), /読み込んでいます/);
      document.hidden = true;
      form.entryVisibility(true);
      assert.ok(!detail.open && !first.dialog.open);
      h.answers["hc/patient"] = {patient};
      h.writes[preview] = sent => rxChecked(sent, checked);
      h.answers[history] = ({id}) => id === match.id ? {items: [latest]} : original;
      document.hidden = false;
      await form.entryVisibility(false);
      await first.done;
      assert.ok(form.entryResume.ready() && !form.querySelector(".rx-main-area").inert);
      assert.equal(input.value, name);
      const second = await open();
      assert.match(content(second.dialog), /第4版/);
      second.dialog.querySelector(".rx-registration-match").click();
      const view = dialogs.at(-1);
      release({items: [existing]});
      await settle();
      assert.ok(!detail.open && !detail.querySelector(".rx-read"));
      assert.match(content(view), /新しい合成注意.*合成の最新版/s);
      first.choose("additional");
      first.confirm();
      assert.equal(h.created().length, 0);
      button(view, "登録確認に戻る").click();
      assert.ok(second.action.disabled && !second.reason.value);
      second.choose("additional");
      second.confirm();
      await second.done;
      assert.equal(h.created().length, 1);
      const body = h.created()[0][1];
      assert.equal(body.registration_choice.review, checked.registration.review);
      assert.equal(body.expected_digest, "8".repeat(64), "the reason and period review share the final digest");
      assert.equal(body.expected_patient_version, patient.version);
      assert.equal(body.expected_allergies_digest, patient.allergies_digest);
    } finally {document.hidden = hidden;}
  }, route);
}

async function referenceOnlyRegistration() {
  await withRegistration(async ({h, open}) => {
    h.writes[preview] = sent => rxChecked(sent, {matches: [reference], more_matches: false});
    const review = await open();
    assert.equal(review.reason, null);
    assert.equal(review.action.textContent, "処方を登録");
    review.confirm();
    await review.done;
    const body = h.created()[0][1];
    assert.equal(body.expected_digest, "b".repeat(64));
    assert.equal(body.registration_choice, undefined);
  });
}

async function laterDispensedRegistration() {
  await withRegistration(async ({h, open}) => {
    const later = {...match, issued_on: "2026-12-20", dispensed_on: "2026-12-20", read_source_kind: "techo",
      reason: "later_dispensed", conflict: false};
    h.writes[preview] = sent => rxChecked(sent, {matches: [later], more_matches: false});
    const review = await open();
    assert.match(content(review.dialog), /電子お薬手帳QRから登録した処方.*処方履歴から訂正/s);
    review.confirm();
    assert.ok(review.dialog.open);
    assert.equal(h.created().length, 0);
    review.dialog.querySelector('[name="separate_prescription"]').checked = true;
    review.confirm();
    await review.done;
    assert.equal(h.created().length, 1);
  });
}

async function checkPausedSummary() {
  await withRegistration(async ({h, form}) => {
    const choice = form.querySelector(".rx-dispensing-choice"), summary = form.querySelector(".rx-entry-summary");
    h.answers["hc/pharmacy/dispensing-sources"] = {items: [{patient_id: 1, read_source_id: 81, version: 3,
      state: "pending", source_institution: "合成医院", dispensed_on: "2026-12-18"}], revision: "3", more: false};
    h.writes[preview] = sent => rxChecked(sent, {entry_summary: {
      status: "ready", dispensing: {show_comparison: true, same_count: 1}}});
    const choose = async value => {
      choice.value = value;
      await choice.onchange();
      h.flush(); await settle();
    };
    const requests = () => h.posts.filter(([path]) => path.endsWith(preview)).length;
    await choose("");
    for (const [value, reason] of [["load", /登録する調剤資料か/], ["held-81", /調剤日が交付日より前/]]) {
      assert.match(content(summary), /前回どおり 1薬/);
      const count = requests();
      await choose(value);
      assert.match(content(form.querySelector(".rx-outlook")), reason);
      assert.doesNotMatch(content(summary), /照合中|前回どおり/);
      assert.equal(requests(), count);
      await choose("");
      assert.match(content(summary), /前回どおり 1薬/);
    }
    assert.equal(h.created().length, 0);
  }, "manual", true);
}

async function paperLinkSelection() {
  const h = rxWorkspaceHarness({pharmacist: true, readBasis: "rx_51"});
  const area = document.createElement("div");
  document.body.append(area);
  const draft = (id, source_kind, date, patient = "match") => ({
    source_kind, patient, read_id: id, source_version: source_kind === "rx" ? "11" : "08", checks: [],
    date_basis: source_kind === "rx" ? "issued" : "dispensed", dispensed_on: source_kind === "rx" ? null : date,
    record: {issued_on: source_kind === "rx" ? date : "", institution: "合成" + id, department: "", prescriber: "",
      prescription_kind: "", lines: [rxElectronicLine("合成錠", {selection_digest: "f".repeat(64)})],
      product_units: {"1": "錠"}, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}},
  });
  const drafts = [draft("A", "rx", "2026-12-17"), draft("B", "rx", "2026-12-17", "unknown"),
    draft("C", "techo", "2026-12-16"), draft("D", "techo", "2026-12-18", "unknown")];
  const queue = h.run("rxReadQueue")(area, drafts, () => {}, () => true, 1, () => {});
  const pick = async index => {
    area.querySelectorAll(".rx-read-select")[index].onclick(); await settle();
    return area.querySelectorAll(".rx-workspace").find(form => !form.parentNode.hidden);
  };
  try {
    h.writes[preview] = () => ({ok: false, data: {error: "version_conflict"}});
    const first = await pick(0);
    const select = first.querySelector(".rx-dispensing-choice");
    select.value = "scan-0"; await select.onchange(); h.flush(); await settle();
    assert.equal(first.querySelector(".rx-next").querySelector(".button-primary").disabled, false, "a wrong book must not expire the other draft");
    assert.match(content(first), /交付日より前/);
    await submit(first);
    assert.equal(h.posts.filter(([path]) => path.endsWith(preview)).length, 0);
    first.querySelector(".rx-read-switch").onclick();
    const form = await pick(1);
    const choice = form.querySelector(".rx-dispensing-choice");
    choice.value = "scan-1"; await choice.onchange();
    const paper = form.querySelector('[name="paper_patient_confirmed"]');
    const book = form.querySelector('[name="patient_confirmed"]');
    const outside = form.leaveReview();
    assert.equal(outside.fields[0][1], "調剤資料1項目");
    assert.match(content(outside.controls[0]), /QR未登録　資料2.*原本で患者を確認/);
    let left = false;
    h.review(() => false);
    await h.run("leaveEditors")(form, () => {left = true;});
    assert.equal(left, false);
    assert.equal(document.activeElement, paper);
    await submit(form);
    paper.checked = true; paper.onchange();
    await submit(form);
    assert.equal(h.posts.filter(([path]) => path.endsWith(preview)).length, 0);
    book.checked = true; book.onchange();
    h.writes[preview] = () => ({ok: false, data: {error: "invalid_fields", fields: ["dispensing_link.dispensed_on"]}});
    await submit(form);
    assert.deepEqual(h.posts.at(-1)[1].dispensing_link, {read_id: "D", paper_patient_confirmed: true, patient_confirmed: true});
    assert.match(content(form), /交付日より前/);
    h.answers["hc/pharmacy/dispensing-sources"] = {items: [{patient_id: 1, read_source_id: 81, version: 3,
      state: "pending", source_institution: "合成医院", dispensed_on: "2026-12-18"}], revision: "3", more: false};
    choice.value = "load"; await choice.onchange();
    choice.value = "held-81"; await choice.onchange();
    assert.equal(form.querySelector('[name="patient_confirmed"]'), null);
    const heldPaper = form.querySelector('[name="paper_patient_confirmed"]');
    assert.ok(!heldPaper.checked && heldPaper !== paper);
    const count = h.posts.length;
    await submit(form);
    assert.equal(h.posts.length, count);
    heldPaper.checked = true; heldPaper.onchange();
    h.writes[preview] = () => ({ok: false, data: {error: "version_conflict"}});
    await submit(form);
    assert.deepEqual(h.posts.at(-1)[1].dispensing_link, {read_source_id: 81, expected_version: 3, paper_patient_confirmed: true});
    assert.ok(form.querySelector(".rx-next").querySelector(".button-primary").disabled, "patient or settings changes still block the entire scan");
    assert.equal(h.created().length, 0);
  } finally {queue.stop(); area.remove(); h.restore();}
}

module.exports = [paperLinkSelection, separateRegistration, openExistingRegistration, changedRegistration, registrationEvidence, laterDispensedRegistration,
  registrationPeriods, lateRegistrationRead, referenceOnlyRegistration]
  .map(test => whenPharmacy(collected("1610 " + test.name, test)));
module.exports.push(whenPharmacy(collected("1876 調剤資料を選び直す間は照合中の要約を残さない", checkPausedSummary)));
module.exports.push(whenPharmacy(collected("1627 legacyProjectionRegistration", legacyProjectionRegistration)));
for (const route of ["manual", "copy", "read"]) {
  module.exports.push(whenPharmacy(collected("1720 interrupted registration " + route, () => interruptedRegistration(route))));
}
module.exports.push(whenPharmacy(collected("1730 registrationCandidateVersions", registrationCandidateVersions)));

async function periodRegistration() {
  for (const mode of ["unconfirmed", "confirm", "retype", "clear", "undo", "manual", "declined", "missing", "changed"]) {
    await withRegistration(async ({h, form, open}) => {
      const [first, second] = form.grid.rps();
      const day = "2026-12-18", band = form.querySelector('[name="start_all"]');
      assert.equal(form.querySelector(".rx-start-suggestion"), null);
      form.querySelector(".rx-start-manual").click();
      assert.ok(document.activeElement === band);
      assert.equal(band.value, "");
      assert.equal(first.inputs.started_on.value, "");
      assert.equal(second.inputs.started_on.value, "");
      const type = (value, input = first.inputs.started_on) => h.type(form, value, input);
      if (mode === "clear" || mode === "manual") {
        type(day);
        type("");
      }
      type(day, band);
      assert.equal(first.inputs.started_on.value, mode === "clear" || mode === "manual" ? "" : day);
      assert.equal(second.inputs.started_on.value, day, "explicit batch entry includes the topical mixture");
      if (mode === "clear") type("");
      if (mode === "retype" || mode === "undo") type(day);
      if (mode === "undo") {
        button(form, "開始日を戻す").click();
        assert.equal(first.inputs.started_on.value, day);
        assert.equal(second.inputs.started_on.value, "");
      }
      if (mode === "manual" || mode === "retype") {
        type("2026-12-22", band);
        assert.equal(second.inputs.started_on.value, day);
        await h.applyBatch(button(form, "開始日を反映"));
        assert.equal(second.inputs.started_on.value, "2026-12-22");
        if (mode === "manual") {
          assert.equal(first.inputs.started_on.value, "", "the explicit clear survives both entries");
          type("2026-12-22");
        } else assert.equal(first.inputs.started_on.value, day, "retyping the same day fixes the individual start");
      }
      await settle();
      h.writes[preview] = body => {
        const result = rxChecked(body, conflict);
        if (mode === "declined") result.data.period_review.can_register = false;
        if (mode === "missing") delete result.data.period_review;
        if (mode === "changed" && body.registration_choice) result.data.period_review.digest = "7".repeat(64);
        return result;
      };
      if (["declined", "missing"].includes(mode)) {
        await submit(form);
        assert.equal(h.created().length, 0);
        assert.equal(first.inputs.started_on.value, day);
        assert.match(content(form.querySelector(".rx-next")), /登録できません|照合できません/);
        return;
      }
      const review = await open();
      const box = review.dialog.querySelector('[name="confirm_periods"]');
      if (mode === "clear" || mode === "undo") {
        assert.ok(!box);
        assert.match(content(review.dialog), /未確定で登録/);
      } else {
        assert.equal(box.checked, true, "all dates were entered manually");
        box.checked = false;
        box.onchange();
        if (mode === "confirm") {box.checked = true; box.onchange();}
      }
      const release = review.dialog.querySelector('[name="release_mixes"]');
      if (release) release.checked = true;
      review.choose("additional");
      review.confirm();
      assert.ok(!review.dialog.open, mode);
      await review.done;
      if (mode === "changed") {
        assert.equal(h.created().length, 0);
        assert.match(content(form.querySelector(".rx-next")), /根拠が変わりました/);
        return;
      }
      assert.equal(h.created().length, 1);
      const body = h.created()[0][1];
      assert.equal(body.confirm_periods, mode === "confirm" ? true : undefined);
      assert.equal(body.expected_period_digest, "9".repeat(64));
      assert.equal(body.period_context.auto_used, false);
      const a = mode === "clear" ? "cleared" : "manual";
      const b = mode === "undo" ? "unknown_draft" : "manual";
      assert.deepEqual(body.period_origins.map(item => item.origin), [a, a, b, b]);
      const oral = mode === "clear" ? null : mode === "manual" ? "2026-12-22" : day;
      const topical = mode === "undo" ? null : ["manual", "retype"].includes(mode) ? "2026-12-22" : day;
      assert.deepEqual(body.values.lines.map(line => line.started_on), [oral, oral, topical, topical]);
    }, "copy", true);
  }
}
module.exports.push(whenPharmacy(collected("1863 periodRegistration", periodRegistration)));
module.exports.push(whenPharmacy(collected("1863 用法補足を外す別処方の登録ボタン", removedSupplementRegistration)));

async function restoredStartDates() {
  let saved;
  await withRegistration(async ({h, form}) => {
    const rows = h.run("rxDraftRows")(form, form.grid);
    const field = form.querySelector('[name="rx_rows"]');
    const initial = field.value;
    assert.equal(JSON.parse(initial)[0], 1, "keep the existing key for recovery");
    h.type(form, "2026-12-18", form.querySelector('[name="start_all"]'));
    await settle();
    for (const rp of form.grid.rps()) {
      assert.equal(rp.inputs.started_on.value, "2026-12-18");
      h.type(form, "", rp.inputs.started_on);
    }
    await settle();
    rows.sync();
    assert.notEqual(field.value, initial, "retain the edit even after clearing all dates");
    h.type(form, "21", form.grid.rps()[0].inputs.days);
    await settle();
    rows.sync();
    saved = field.value;
    const bad = JSON.parse(saved);
    bad[4] = null;
    assert.equal(field.draftAccept(JSON.stringify(bad)), false);
    bad[4] = true;
    bad[1][0][5][3] = "false";
    assert.equal(field.draftAccept(JSON.stringify(bad)), false);
  }, "copy", true);

  const issued = "2026-12-18";
  const changeIssued = async (h, form) => {
    const previous = rxPreviousRecord();
    const sameDay = {...conflict, matches: conflict.matches.map(item => ({...item, issued_on: issued}))};
    h.writes[preview] = sent => {
      if (!sent.regular_starts) return rxChecked(sent, sameDay);
      const lines = sent.values.lines.map(({rp_no}, i) => ({position: i + 1, rp_no,
        previous_ended_on: rp_no === 1 ? "2026-12-17" : null, decision: rp_no === 1 ? "auto_initial" : "excluded",
        reference_started_on: rp_no === 1 ? issued : null, reasons: []}));
      const targets = [1, 2].map(number => ({target: {scope: "line", number}, source: {scope: "line", number},
        on: issued, through: "2027-01-07", fields: ["started_on", "ended_on"], manual: []}));
      const carryover = {patient_id: previous.patient_id, prescription_id: previous.prescription_id, version: previous.version,
        source_key: h.run("rxDoSourceKey")(previous), targets};
      return rxChecked(sent, {...sameDay, regular_starts: {lines, carryover}});
    };
    h.type(form, issued, form.querySelector('[name="issued_on"]'));
    h.flush();
    await settle();
  };

  // Restoring a cleared draft can suppress the request itself. Prove the same 21-day copy accepts the candidate.
  await withRegistration(async ({h, form}) => {
    const {days, started_on, ended_on} = form.grid.rps()[0].inputs;
    h.type(form, "21", days);
    await changeIssued(h, form);
    assert.equal(started_on.value, issued);
    assert.equal(ended_on.value, "2027-01-07");
  }, "copy", true);

  for (const [mode, changeDate] of [["reference", true], ["manual", false], ["manual", true], ["legacy", true]]) {
    const scenario = changeDate ? mode + " after issue date change" : mode;
    await withRegistration(async ({h, form, open}) => {
      h.run("rxDraftRows")(form, form.grid);
      const field = form.querySelector('[name="rx_rows"]');
      const [, parts, groups, mixes] = JSON.parse(saved);
      if (mode === "legacy") for (const part of parts) part[5] = part[5].slice(0, 3);
      // Older clients could save a cleared draft after using the previous-date shortcut.
      field.value = mode === "legacy" ? JSON.stringify([1, parts, groups, mixes]) :
        mode === "reference" ? JSON.stringify([3, parts, groups, mixes, true, "batch_reference"]) : saved;
      assert.ok(field.draftAccept(field.value));
      field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
      await settle();
      assert.equal(form.grid.rps()[0].inputs.days.value, "21");
      if (changeDate) {
        await changeIssued(h, form);
        assert.equal(form.querySelector(".rx-start-suggestion"), null, scenario);
      }
      for (const rp of form.grid.rps()) {
        assert.equal(rp.inputs.started_on.value, "", scenario);
        assert.equal(rp.inputs.ended_on.value, "", scenario);
      }
      for (const rp of form.grid.rps()) h.type(form, "2026-12-22", rp.inputs.started_on);
      await settle();
      const review = await open();
      assert.equal(review.dialog.querySelector('[name="confirm_periods"]').checked, mode === "manual", mode);
      assert.equal(h.posts.findLast(([path]) => path.endsWith(preview))[1].period_context.auto_used, mode !== "manual");
      review.dialog.close();
      await review.done;
    }, "copy", true);
  }
}
module.exports.push(whenPharmacy(collected("1863 restoredStartDates", restoredStartDates)));

async function restoredBatchStart() {
  const fields = form => ["start_all", "rx_rows"].map(name => form.querySelector('[name="' + name + '"]'));
  for (const mode of ["copy", "manual", "reference", "confirm", "legacy", "bandOnly", "undo", "clear"]) {
    const route = mode === "manual" ? "manual" : "copy";
    let entries;
    await withRegistration(async ({h, form}) => {
      const rows = h.run("rxDraftRows")(form, form.grid);
      for (const rp of form.grid.rps()) h.type(form, "2026-12-22", rp.inputs.started_on);
      h.type(form, "2026-12-18", fields(form)[0]);
      assert.ok(form.grid.rps().every(rp => rp.inputs.started_on.value === "2026-12-22"));
      rows.sync();
      entries = fields(form).map((field, i) => [i, field.value]);
      if (["reference", "confirm", "undo", "clear"].includes(mode)) {
        const [, parts, groups, mixes] = JSON.parse(entries[1][1]);
        entries[1][1] = JSON.stringify([3, parts, groups, mixes, true, "batch_reference"]);
      }
      if (mode === "bandOnly") entries.pop();
      if (mode === "legacy") {
        const [, parts, groups, mixes] = JSON.parse(entries[1][1]);
        entries[1][1] = JSON.stringify([2, parts, groups, mixes, false]);
      }
    }, route, true);
    await withRegistration(async ({h, form, open}) => {
      h.run("rxDraftRows")(form, form.grid);
      // The DOM stub gives every input a select-only options collection.
      for (const input of fields(form)) Object.defineProperty(input, "options", {value: undefined});
      const values = h.run("draftRestoreValues")(form, fields(form), entries);
      assert.ok(values && h.run("applyDraftValues")(form, values, () => true, () => true, () => true));
      await settle();
      for (const rp of form.grid.rps()) h.type(form, "2026-12-23", rp.inputs.started_on);
      if (mode === "clear") h.type(form, "", fields(form)[0]);
      const manual = mode === "manual" || mode === "copy";
      const check = async () => {
        await settle();
        const review = await open();
        assert.equal(review.dialog.querySelector('[name="confirm_periods"]').checked, manual, mode);
        assert.equal(h.posts.findLast(([path]) => path.endsWith(preview))[1].period_context.auto_used, !manual, mode);
        review.dialog.close();
        await review.done;
      };
      await check();
      const row = form.grid.pendingRow();
      h.type(form, "合成追加錠", row.inputs.drug_name);
      await rxFillLine(h, form, rxElectronicLine("合成追加錠"), row);
      const added = form.grid.rpOf(row);
      if (mode === "undo") {
        h.type(form, "2026-12-24", fields(form)[0]);
        await h.applyBatch(button(form, "開始日を反映"));
        assert.equal(added.inputs.started_on.value, "2026-12-24");
        button(form, "開始日を戻す").click();
      }
      assert.equal(added.inputs.started_on.value, mode === "clear" ? "" : "2026-12-18", mode);
      if (mode === "clear") h.type(form, "2026-12-23", added.inputs.started_on);
      assert.equal(added.periodOrigin, manual || mode === "clear" ? "manual" :
        ["legacy", "bandOnly"].includes(mode) ? "unknown_draft" : "batch_reference", mode);
      await check();
      if (mode === "reference") {
        h.type(form, "2026-12-18", added.inputs.started_on);
        assert.equal(added.periodOrigin, "manual_retype_auto");
      }
      if (mode === "reference" || mode === "confirm") {
        const review = await open();
        const box = review.dialog.querySelector('[name="confirm_periods"]');
        assert.equal(box.checked, false);
        if (mode === "confirm") {box.checked = true; box.onchange();}
        const release = review.dialog.querySelector('[name="release_mixes"]');
        if (release) release.checked = true;
        review.choose("additional");
        review.confirm();
        assert.ok(!review.dialog.open);
        await review.done;
        assert.equal(h.created().length, 1);
        const body = h.created()[0][1];
        assert.equal(body.period_context.auto_used, true);
        assert.equal(body.period_origins.at(-1).origin, mode === "reference" ? "manual_retype_auto" : "batch_reference");
        assert.equal(body.confirm_periods, mode === "confirm" ? true : undefined);
      }
    }, route, true);
  }
}
module.exports.push(whenPharmacy(collected("1863 restoredBatchStart", restoredBatchStart)));

module.exports.push(whenPharmacy(collected("1874 continuation same", () => require("../rx_carryover").checkCarryover("same"))));
