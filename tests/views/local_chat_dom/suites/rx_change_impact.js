"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");

const route = "hc/pharmacy/change-impact";
const ref = {patient_id: 1, prescription_id: 2, version: 3, issued_on: "2026-10-03", institution: "合成医院"};
const item = {id: 8, version: 2, kind: "order", saved_version: 1, reasons: ["changed", "remand"],
  step: "audit", group: "review"};
const page = {...ref, items: [item], revision: "a", origin: {kind: "update", at: 1797000000}};
async function open(panel) {panel.open = true; await panel.ontoggle();}

async function orderReference() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const saved = sandbox.pharmacyDispensingTarget;
  try {
    for (const [destination, edition, permitted, related] of [["inquiry", 3, true], ["change_history", 3, true],
      ["residual", 3, true], ["residual", 3, true, true], ["pack_review", 2, false], ["inquiry", 3, false]]) {
      h.model.resident = permitted || edition !== 3;
      const target = {patient: 1, prescription: related ? 90 : 2, prescriptionVersion: related ? 4 : edition,
        order: 13, orderVersion: 5, current: sandbox.careScopeGuard(),
        orderReference: {destination, inquiry: 11, prescription: 2, version: edition, current: sandbox.careScopeGuard()}};
      const current = Object.assign(() => true, {workTarget: target});
      const entry = sandbox.rxEntry(rxPreviousRecord(ref), () => {}, "read", null, current);
      document.body.append(entry);
      await open(entry);
      const panel = destination === "change_history" ? entry.querySelector(".rx-med-details") :
        entry.querySelectorAll("details").find(node => node.querySelector("summary")?.textContent === "処方の変更で見直す箇所");
      assert.equal(Boolean(panel.open), permitted);
      if (permitted) {
        assert.equal(target.orderReference, undefined);
        let next;
        sandbox.pharmacyDispensingTarget = work => {next = work;};
        const back = button(entry, "指図 13 に戻る");
        assert.ok(back);
        assert.equal(button(entry, "この処方で調剤"), null);
        back.click();
        assert.deepEqual([next.order, next.orderVersion, next.prescription, next.prescriptionVersion],
          related ? [13, 5, 90, 4] : [13, 5, 2, 3]);
        next = null;
        current.workTarget = {...target, order: 99};
        back.click();
        assert.equal(next, null);
      }
      entry.remove();
    }
    assert.deepEqual(h.posts, []);
  } finally {sandbox.pharmacyDispensingTarget = saved; h.restore();}
}

async function returnFromOrderLine() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const saved = sandbox.pharmacyDispensingTarget;
  let next = null;
  sandbox.pharmacyDispensingTarget = work => {next = work;};
  try {
    const work = {patient: 1, prescription: 2, prescriptionVersion: 3, order: 13, orderVersion: 5,
      section: "prescriptions", current: sandbox.careScopeGuard()};
    for (const patch of [{}, {prescription: 4}, {prescriptionVersion: 4}, {order: null}, {orderVersion: null}]) {
      const target = {...work, ...patch};
      const current = Object.assign(() => true, {workTarget: target});
      const entry = sandbox.rxEntry(rxPreviousRecord(ref), () => {}, "read", null, current);
      document.body.append(entry);
      if (!Object.keys(patch).length) {
        assert.ok(entry.openRegisterLine(target, 1));
        const back = button(entry, "指図 13 に戻る");
        assert.ok(back);
        back.click();
        assert.deepEqual([next.order, next.orderVersion, next.prescription, next.prescriptionVersion], [13, 5, 2, 3]);
        next = null;
        current.workTarget = {...target, order: 99};
        back.click();
        assert.equal(next, null);
      } else {
        await open(entry);
        assert.equal(button(entry, "指図 13 に戻る"), null);
      }
      entry.remove();
    }
    assert.deepEqual(h.posts, []);
  } finally {sandbox.pharmacyDispensingTarget = saved; h.restore();}
}

async function orderEvidence() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const panel = sandbox.rxImpactPanel(1, 2, 3, rx => sandbox.el("p", rx.name));
  document.body.append(panel);
  try {
    h.answers[route] = params => params.detail ? {...ref, item, detail: {
      saved: {...ref, version: 1, name: "合成薬5mg"}, current: {...ref, name: "合成薬10mg"},
      order: {...ref, order_id: 8, version: 2, events: []}}} : page;
    assert.deepEqual(h.reads, []);
    await open(panel);
    assert.match(content(panel), /見直す箇所.*調剤指図.*差し戻し.*第1版/s);
    assert.doesNotMatch(content(panel), /合成薬/);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /当時の処方.*合成薬5mg.*現在の処方.*合成薬10mg/s);
    const pair = panel.querySelector(".rx-change-pair");
    assert.deepEqual(Array.from(pair.querySelectorAll("section"), node => node.getAttribute("aria-label")),
      ["当時の処方　第1版", "現在の処方　第3版"]);
    assert.deepEqual(h.reads[1], [route, {patient: 1, prescription: 2, version: 3, revision: "a", detail: "order", id: 8}]);
    assert.deepEqual(h.posts, []);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成薬|調剤指図/);
  } finally {panel.remove(); h.restore();}
}

async function oldPatient() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxChangeImpact(1, 2, 3);
  document.body.append(panel);
  try {
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const waiting = open(panel);
    h.model.patient = 4;
    finish(page);
    await waiting;
    assert.doesNotMatch(content(panel), /合成医院|調剤指図/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function deliveredVersion() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxImpactPanel(1, 2, 3, rx => sandbox.el("p", rx.name));
  const row = {id: 7, kind: "document", patient_id: 1, document_id: 4, version: 6, confirmed_version: 1, latest: 2,
    fields: {prescription_changes: "処方の変更"}, hearing_fields: {prescription_changes: ["発言が撤回されました"]},
    recipient_organization_id: 9, recipient_contact_id: null, recipient_relation: "physician", recipient: "合成医院",
    provided_on: "2026-10-04", output_at: 1796000000, group: "review", reasons: ["changed"]};
  const doc = {patient_id: 1, document_id: 4, version: 6, confirmed_version: 1, current: false,
    kind: "pharmacy.visit_report", recipient: {organization_id: 9, contact_id: null, relation: "physician"},
    confirmed_at: 1796000000, header: {recipient: {organization: "合成医院"}}, values: {prescription_changes: ["合成薬5mg"]},
    form: [{item: "prescription_changes", label: "処方の変更", type: "lines"}]};
  document.body.append(panel);
  try {
    h.answers[route] = params => params.detail ? {...ref, item: row, detail: {
      document: doc, current: {...ref, name: "合成薬10mg"}, charts: [], provisions: []}} :
      {...page, items: [row], unavailable: ["home"]};
    await open(panel);
    assert.match(content(panel), /第1版（旧版）.*提供の記録.*患者宅の現物の根拠を照合できません/s);
    assert.doesNotMatch(content(panel), /合成薬5mg/);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /処方の内容が変わりました・発言が撤回されました.*合成薬5mg.*合成薬10mg/s);
    assert.equal(h.reads.length, 2);
    assert.deepEqual(h.posts, []);
    const returned = sandbox.rxImpactPanel(1, 2, 3, () => {}, {
      patient: 1, prescription: 2, version: 3, id: 7, kind: "document", current: () => true});
    panel.append(returned);
    assert.equal(returned.open, true);
    await returned.ontoggle();
    assert.equal(returned.querySelector("details").open, true);
    returned.refreshActor();
    await open(returned);
    assert.ok(!returned.querySelector("details").open);
  } finally {panel.remove(); h.restore();}
}

async function correctedVisit() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxImpactPanel(1, 2, 3, () => sandbox.el("p", "処方"));
  const row = {...item, kind: "cause", visit_id: 4, target_version: 1, live_version: 3, reasons: ["same", "target_cancelled"]};
  document.body.append(panel);
  try {
    h.answers[route] = params => params.detail ? {...ref, item: row, detail: {current: ref, saved: {...ref, version: 1}, target_unavailable: true}} :
      {...page, items: [row]};
    await open(panel);
    assert.match(content(panel), /見直す箇所.*訪問4.*関連付け時は第1版.*現在は第3版.*取消済み/s);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /本文は表示していません/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function twoInquiryEditions() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxImpactPanel(1, 2, 3, rx => sandbox.el("p", rx.name));
  const row = {...item, kind: "inquiry", roles: ["original", "reflected"], status: "partial",
    sent_prescription_version: 1, saved_version: 2, reasons: ["sent_edition", "same"]};
  document.body.append(panel);
  try {
    h.answers[route] = params => params.detail ? {...ref, item: row, detail: {
      inquiry: {sent_prescription: {...ref, version: 1, name: "伝達薬"}},
      saved: {...ref, version: 2, name: "反映薬"}, current: {...ref, name: "現在薬"}}} : {...page, items: [row]};
    await open(panel);
    assert.match(content(panel), /照会元・一部反映先.*反映時の処方内容と一致.*伝達時は第1版.*反映時は第2版/s);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /伝達時の処方.*伝達薬.*反映時の処方.*反映薬.*現在の処方.*現在薬/s);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function originalInquiry() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxImpactPanel(1, 2, 3, rx => sandbox.el("p", rx.name));
  const row = {...item, kind: "inquiry", roles: ["original"], status: "partial", reasons: ["sent_edition"]};
  document.body.append(panel);
  try {
    h.answers[route] = params => params.detail ? {...ref, item: row, detail: {
      current: {...ref, name: "現在の薬"}, saved: {...ref, version: 1, name: "伝達時の薬"}}} : {...page, items: [row]};
    await open(panel);
    assert.match(content(panel), /照会元.*伝達時は第1版/s);
    assert.doesNotMatch(content(panel), /一部反映/);
    await open(panel.querySelector("details"));
    assert.match(content(panel), /当時の処方.*伝達時の薬.*現在の処方.*現在の薬/s);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function deniedSibling() {
  const h = rxWorkspaceHarness({pharmacist: true}), panel = sandbox.rxImpactPanel(1, 2, 3, rx => sandbox.el("p", rx.name));
  document.body.append(panel);
  try {
    let finish;
    const items = [item, {...item, id: 9}, {...item, id: 10}];
    h.answers[route] = params => {
      if (!params.detail) return {...page, items};
      const entry = items.find(r => r.id === params.id);
      const result = {...ref, item: entry, detail: {saved: {...ref, version: 1, name: "合成薬5mg"},
        current: {...ref, name: "合成薬10mg"}, order: {...ref, order_id: entry.id, version: 2, events: []}}};
      if (entry.id === 9) return new Promise(resolve => {finish = () => resolve(result);});
      if (entry.id === 10) throw Object.assign(new Error(), {code: "pharmacist_required"});
      return result;
    };
    await open(panel);
    const [first, delayed, last] = panel.querySelectorAll("details");
    await open(first);
    assert.match(content(panel), /合成薬5mg/);
    const waiting = open(delayed);
    await open(last);
    assert.equal(panel.open, false);
    assert.doesNotMatch(content(panel), /合成薬|合成医院|調剤指図/);
    finish();
    await waiting;
    assert.doesNotMatch(content(panel), /合成薬|合成医院|調剤指図/);
    assert.deepEqual(h.posts, []);
  } finally {panel.remove(); h.restore();}
}

async function deniedParent(kind, code, switchTo = "", embedded = false) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const rx = rxPreviousRecord(ref);
  const original = sandbox.invalidatePatient, oldPage = h.model.page;
  const host = sandbox.el("div");
  let finish, invalidated = 0;
  document.body.append(host);
  const clock = h.run("Date"), now = clock.now;
  clock.now = () => Date.UTC(2026, 11, 24, 3);
  h.model.page = embedded ? sandbox.el("div") : host;
  sandbox.invalidatePatient = () => {invalidated++; host.replaceChildren();};
  try {
    const residual = {kind: "residual", id: 3, version: 1, group: "unknown", reasons: ["unrecorded"]};
    h.answers[route] = params => params.detail ? new Promise((_, reject) => {
      finish = () => reject(Object.assign(new Error("合成の失敗"), {code}));
    }) : {...page, prescription_id: params.prescription, version: params.version, items: [residual]};
    const current = () => true;
    let parent;
    if (kind === "history") {
      parent = sandbox.rxEntry(rx, () => {}, "read", null, current);
      host.append(parent);
      await open(parent);
      assert.match(content(parent), /この処方で調剤/);
    } else {
      const sample = require("../../../fixtures/drug_timeline_reply.json").reply;
      const timeline = JSON.parse(JSON.stringify(sample));
      timeline.prescriptions = timeline.prescriptions.map(row => ({...row, patient_id: 1, institution: ref.institution}));
      h.answers["hc/pharmacy/change-reasons"] = params => ({...ref, prescription_id: params.prescription,
        version: params.version, current_version: params.version, items: [], observations: [], sources: []});
      parent = sandbox.drugTimeline(1, current, async () => ({timeline}));
      host.append(parent);
      await button(parent, "年表を開く").onclick();
      await settle();
      if (kind === "timeline") parent.querySelectorAll(".dt-hit").find(hit => hit.fill.className.includes("dt-bar")).onclick();
      parent = parent.querySelector(kind === "timeline" ? ".dt-detail" : ".dt-changes");
      await open(parent.querySelector("details"));
    }
    const panel = parent.querySelectorAll("details").find(node =>
      node.querySelector("summary")?.textContent === "処方の変更で見直す箇所");
    await open(panel);
    assert.match(content(host), /合成医院/);
    const pending = open(panel.querySelector("details"));
    if (switchTo) h.model[switchTo] = 2;
    finish();
    await pending;
    if (!switchTo && ["project_not_allowed", "bad_scope"].includes(code)) {
      assert.equal(invalidated, embedded ? 0 : 1);
      assert.doesNotMatch(content(host), /合成医院|見本錠|合成薬|調剤|印刷/);
    } else {
      assert.equal(invalidated, 0);
      assert.match(content(host), /合成医院/);
      if (code === "offline") assert.match(content(panel), /参照先を確認できませんでした/);
      if (code === "pharmacist_required") assert.doesNotMatch(content(panel), /残薬の活用/);
    }
    assert.deepEqual(h.posts, []);
  } finally {
    clock.now = now;
    sandbox.invalidatePatient = original;
    h.model.page = oldPage;
    host.remove();
    h.restore();
  }
}

async function packReview() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const previous = {prescription_id: 31, version: 2, position: 1};
  const change = {previous, relation: "stop", starts_on: "2027-01-10", first_timing: "evening", confirmation: "confirmed"};
  const rx = rxPreviousRecord({...ref, medication_changes: [change]});
  const form = sandbox.rxForm(1, rx, () => assert.fail("read only")), med = form.grid.medication;
  document.body.append(form);
  try {
    const location = {place: "自宅", place_kind: "calendar", timing: "evening"};
    const review = {reference: {...location, date: change.starts_on, origin: previous, change: ref, observation: {observation_id: 8, version: 2}},
      group: "unknown", changed: [{position: 1, drug_name: "合成薬B"}], planned_companions: [{position: 2, drug_name: "合成薬E"}],
      pending: [], medication_changes: [{...change, drug_name: "合成薬B"}], observed_set: true};
    const home = {...item, ...location, kind: "home", pack_review: [review], current: true, result: "set", source: "direct"};
    h.answers[route] = {...page, items: [home], unavailable: ["pack_review"]};
    med.targets()[0].click();
    const panel = med.panel.querySelector(".actor-restricted");
    await open(panel);
    assert.match(content(panel), /範囲未確認.*自宅.*カレンダー.*夕.*2027-01-10.*中止.*変更対象　合成薬B.*予定上の同包　合成薬E.*セット記録あり.*回収.*未確認/s);
    assert.match(content(panel), /旧包の見直し範囲の根拠を照合できません/);
    assert.doesNotMatch(content(panel), /変更対象　合成薬E|回収済み|undefined|null/);
    button(panel, "薬の変更に戻る").click();
    assert.equal(document.activeElement, med.editing);
    assert.equal(panel.open, false);
    assert.deepEqual(h.posts, []);
  } finally {form.remove(); h.restore();}
}

function packetCase() {
  const previous = {prescription_id: 31, version: 2, position: 1};
  const item = {previous, relation: "stop", starts_on: "2027-01-10", first_timing: "evening", timings: ["evening"],
    evidence: "prescription", confirmation: "confirmed"};
  const rx = rxPreviousRecord({medication_changes: [item], issued_on: "2027-01-10"});
  const {patient_id, prescription_id, version} = rx;
  const identity = {patient_id, prescription_id, version};
  const target = {prescription_id: 31, prescription_version: 2, position: 7, instruction_version: 4};
  const companion = {...target, position: 9};
  const change = {prescription_id, version, number: 1, relation: "stop", current_position: null, current_drug_name: null};
  const slots = Array.from({length: 5}, (_, i) => ({day: "2027-01-" + (10 + i), timing: "evening", target_lines: [target],
    changes: [{change, target, drug_name: "合成薬B", planned_companions: [companion]}]}));
  const candidates = slots.slice(0, 3).map(({day, timing}) => ({day, timing, packets: 1, observed_at: "2027-01-09T16:30",
    matched_targets: [target], copacked_lines: [companion]}));
  const unconfirmed = slots.slice(3).map(({day, timing}) => ({day, timing, reason: "packet_count_unknown", target_lines: [target],
    place_kind: "calendar", place: "自宅", observations: []}));
  const packets = {...identity, revision: "synthetic-packets", complete: false, pending: [], incomplete_history: false,
    companion_names: [{...companion, drug_name: "合成薬E"}], scheduled_dose_count: 5, candidate_packet_count: 3,
    confirmed_slot_count: 3, unconfirmed_slot_count: 2, slots, unconfirmed, handling: {}, places: [
      {place: "施設", place_kind: "box", slots: slots.slice(0, 3), confirmed_copacked_lines: [companion],
        candidates, unconfirmed: [], candidate_packet_count: 3, confirmed_slot_count: 3},
      {place: "自宅", place_kind: "calendar", slots: slots.slice(3), confirmed_copacked_lines: [],
        candidates: [], unconfirmed, candidate_packet_count: null, confirmed_slot_count: 0}]};
  const before = {...previous, issued_on: "2027-01-01", line: {...rx.lines[0], drug_name: "合成薬B"}};
  const history = on => ({...identity, current_version: version, historical: false, voided: false, on,
    lines: rx.lines.map((line, i) => ({prescription_id, version, position: i + 1, line})), withdrawals: [],
    events: [{prescription_id, version, number: 1, item, before, after: null, issues: [],
      timings: {morning: {state: "unaffected", applies: "before"}, evening: {state: "active", applies: "none"}}}]});
  return {rx, packets, history};
}

async function impactPageLifetime() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const panel = sandbox.rxChangeImpact(1, 2, 3), other = sandbox.el("button", "別の操作");
  const parent = sandbox.el("details", null, "rx-record", panel);
  parent.open = true;
  document.body.append(parent, other);
  try {
    let finish;
    const more = () => button(panel, "続きを表示");
    const result = {...page, items: [{...item, id: 9}]};
    const request = () => new Promise((resolve, reject) => {finish = error => error ? reject(error) : resolve(result);});
    h.answers[route] = p => p.offset || p.detail ? request() : {...page, more: true};
    await open(panel);
    const folded = more().onclick();
    parent.open = false;
    finish();
    await folded;
    parent.open = true;
    assert.equal(more().disabled, false);
    assert.equal(panel.querySelectorAll("details").length, 1);
    more().focus();
    const conflict = more().onclick();
    panel.querySelector("details").querySelector("summary").focus();
    finish(Object.assign(new Error("一覧の版が変わりました"), {code: "version_conflict"}));
    await conflict;
    assert.equal(document.activeElement === panel.querySelector("summary"), true);
    more().focus();
    const failed = more().onclick();
    finish(new Error("合成通信エラー"));
    await failed;
    assert.match(content(document.activeElement), /続きを読み込めませんでした/);
    await button(panel, "もう一度読み込む").onclick();
    const next = more().onclick();
    other.focus();
    finish();
    await next;
    assert.equal(document.activeElement, other);
    assert.equal(panel.querySelectorAll("details").length, 2);
    assert.equal(more(), null);
    const detail = panel.querySelector("details");
    detail.querySelector("summary").focus();
    const loading = open(detail);
    other.focus();
    finish(Object.assign(new Error("一覧の版が変わりました"), {code: "version_conflict"}));
    await loading;
    assert.equal(document.activeElement, other);
    assert.ok(!panel.querySelector("details").open);
    assert.deepEqual(h.reads.at(-1), [route, {patient: 1, prescription: 2, version: 3}]);
    const delayed = more().onclick();
    h.model.staff[0].qualifications = ["core.clerk"];
    panel.refreshActorRead();
    finish();
    await delayed;
    assert.equal(panel.hidden, true);
    assert.equal(panel.querySelector(".rx-impact"), null);
    assert.equal(document.activeElement, other);
    assert.deepEqual(h.posts, []);
  } finally {parent.remove(); other.remove(); h.restore();}
}

async function orderChangeTargets() {
  const h = rxWorkspaceHarness({pharmacist: true}), {rx, history, packets} = packetCase();
  const first = rx.medication_changes[0], second = {...first, starts_on: "2027-01-11", previous: {...first.previous, position: 2}};
  rx.medication_changes.push(second);
  const order = {patient_id: 1, prescription_id: 7, current_version: 3, current_digest: "synthetic",
    order_id: 13, version: 5, step: "packaging", status: "open"};
  const work = {patient: 1, prescription: 7, prescriptionVersion: 3, order: 13, orderVersion: 5};
  const links = [], homes = [], targets = rx.medication_changes.map((item, i) => {
    const number = i + 1, target_key = "change:" + number, day = item.starts_on, timing = "evening";
    const target = {...packets.slots[0].target_lines[0], position: item.previous.position};
    const packet = {day, timing, packets: 1, observation_id: 30 + i, version: 2, matched_targets: [target],
      place_kind: "calendar", place: "自宅"};
    const location = {place: "自宅", place_kind: "calendar", timing};
    const review = {reference: {...location, date: day, origin: {prescription_id: 31, version: 2},
      change: {prescription_id: 7, version: 3}, observation: {observation_id: packet.observation_id, version: 2}},
      group: "unknown", changed: [{position: number, drug_name: "合成薬"}], planned_companions: [], pending: [],
      medication_changes: [{...item, origin_position: number, drug_name: "合成薬"}], observed_set: true};
    homes.unshift({...location, id: packet.observation_id, version: 2, kind: "home", group: "unknown", reasons: [],
      pack_review: [review], current: true, stale: false, result: "set", source: "direct", witnessed: true});
    links.push({target: work, target_key, kind: "change_first", destination: "change_history", dated_on: day},
      {target: work, target_key, kind: "same_pack", destination: "pack_review", dated_on: day,
        change_number: number, change_relation: item.relation, origin_prescription_id: target.prescription_id,
        origin_prescription_version: target.prescription_version, origin_position: target.position,
        origin_instruction_version: target.instruction_version, timing, packet_state: "confirmed",
        place_kind: packet.place_kind, place: packet.place, observation_id: packet.observation_id,
        observation_version: packet.version, old_pack_complete: false});
    return {target_key, old_pack_scope: {origin: "packet_impact", prescription_id: 7, prescription_version: 3,
      incomplete_history: false, complete: false, slots: [{day, timing, target, drug_name: "合成薬B", change: {number, relation: item.relation},
        evidence: {state: "confirmed", candidates: [packet]}}]}};
  });
  const diff = {...order, order_version: 5, versions: {current: {prescription_id: 7, prescription_version: 3,
    digest: order.current_digest}, work_started: {}}, inquiries: [], residual_uses: [], unavailable_sources: [], targets};
  const review = (verified = true) => sandbox.rxOrderReview(order, rx, diff, work, () => true, links, verified);
  const board = review(), saved = sandbox.pharmacyOpenRegister, back = sandbox.pharmacyDispensingTarget;
  let entry, next;
  document.body.append(board);
  try {
    sandbox.pharmacyOpenRegister = target => {next = {...target, current: sandbox.careRangeGuard()};};
    const changeLinks = root => root.querySelectorAll("button").filter(b => /^変更[12]/.test(b.textContent));
    const actions = changeLinks(board);
    let screen = 0;
    const visit = async index => {
      const generation = ++screen;
      entry?.remove();
      actions[index].click();
      const current = Object.assign(() => generation === screen, {workTarget: next});
      entry = sandbox.rxEntry(rx, () => {}, "read", null, current);
      document.body.append(entry);
      await open(entry);
      const panel = document.activeElement.parentNode;
      assert.ok(panel.open);
      await panel.ontoggle();
      return panel;
    };
    h.answers["hc/pharmacy/prescriptions"] = p => {
      const data = history(p.on), event = data.events[0];
      data.events.push({...event, number: 2, item: second, before: {...event.before, position: 2}});
      return data;
    };
    h.answers[route] = p => p.part === "packets" ? packets : {...page, prescription_id: 7, items: homes};
    // A different date or an ambiguous key is not a destination.
    const countLinks = () => changeLinks(review()).length;
    links[2].dated_on = first.starts_on;
    assert.equal(countLinks(), 3);
    links[2].dated_on = second.starts_on;
    targets.push(targets[1]);
    assert.equal(countLinks(), 2);
    targets.pop();
    const scope = targets[1].old_pack_scope;
    // A transfer can change the edition of the observed pack without changing its instructions.
    second.previous.version = 1;
    assert.equal(changeLinks(review(false)).length, 3, "版が違う旧包には照合済みの参照が必要");
    const transferred = changeLinks(review());
    assert.equal(transferred.length, 4);
    transferred[3].click();
    assert.equal(next.orderReference.change.originVersion, 2, "元の指示を上書きせず、観測した版へ戻る");
    second.previous.prescription_id++;
    assert.equal(countLinks(), 3, "別処方の旧包は開かない");
    second.previous.prescription_id--;
    second.previous.version = 2;
    scope.prescription_version++;
    assert.equal(countLinks(), 3);
    scope.prescription_version--;
    scope.slots[0].change.number = 1;
    assert.equal(countLinks(), 3);
    scope.slots[0].change.number = 2;
    const pendingRow = timing => ({day: second.starts_on, timing, target: scope.slots[0].target,
      change: {prescription_id: 7, version: 3, number: 2}});
    scope.pending = [pendingRow("evening")];
    assert.equal(countLinks(), 3);
    scope.pending = [pendingRow("morning")];
    assert.equal(countLinks(), 4);
    const med = await visit(2);
    assert.equal(med.querySelector("input").value, second.starts_on);
    assert.equal(h.reads.find(([, p]) => p.part === "medication-changes")[1].on, second.starts_on);
    assert.match(content(document.activeElement), /第3版.*変更2/);
    const medRead = h.answers["hc/pharmacy/prescriptions"];
    h.answers["hc/pharmacy/prescriptions"] = p => ({...medRead(p), on: first.starts_on});
    const wrongDay = await visit(2);
    assert.match(content(wrongDay), /処方の版と薬の行を照合できません/);
    assert.equal(wrongDay.querySelector(".rx-change-entry"), null);
    h.answers["hc/pharmacy/prescriptions"] = medRead;
    assert.equal(actions.length, 4);
    for (const [index, number, day] of [[1, 1, first.starts_on], [3, 2, second.starts_on]]) {
      const label = actions[index].getAttribute("aria-label");
      assert.ok(label.includes("同包") && label.includes("変更" + number) && label.includes(day + "夕"));
      assert.equal(actions[index].textContent, "変更" + number + "の旧包を開く");
      assert.ok(content(actions[index].closest("tr")).replaceAll("\n", "").includes("同包 合成薬B 自宅 " + day + "夕"));
      const count = h.reads.length;
      await visit(index);
      assert.match(content(document.activeElement), new RegExp("変更" + number + ".*" + day + "夕"));
      assert.equal(h.reads.length, count + 1);
      assert.deepEqual(h.reads.at(-1), [route, {patient: 1, prescription: 7, version: 3}]);
      sandbox.pharmacyDispensingTarget = target => {next = target;};
      next = null;
      button(entry, "指図 13 に戻る").click();
      assert.deepEqual([next.order, next.orderVersion, next.prescription, next.prescriptionVersion], [13, 5, 7, 3]);
      assert.equal(next.orderReference, undefined);
      assert.equal(typeof next.returnReference, "string");
    }
    const record = homes[0].pack_review[0], source = record.reference;
    for (const [object, key, value] of [[source.origin, "version", 4], [source.change, "version", 7],
      [source.observation, "version", 9], [source, "date", first.starts_on], [homes[0], "stale", true],
      [record.medication_changes[0], "previous", first.previous], [record, "observed_set", false],
      [homes[0], "witnessed", false], [source, "timing", "morning"]]) {
      const prior = object[key];
      object[key] = value;
      await visit(3);
      assert.match(content(document.activeElement), /旧包.*照合できません/);
      object[key] = prior;
    }
    const read = h.answers[route];
    h.answers[route] = () => {throw new Error("合成通信エラー");};
    const panel = await visit(3);
    assert.match(content(panel), /読み込めませんでした.*合成通信エラー/s);
    h.answers[route] = read;
    await button(panel, "もう一度読み込む").onclick();
    assert.match(content(document.activeElement), /変更2.*2027-01-11夕/);
    // The list is paged at 50. Only an explicit request extends the current revision.
    const pages = async (firstPage, continuation) => {
      const first = {...read({}), items: firstPage, more: true};
      h.answers[route] = p => p.offset ? continuation(p) : first;
      const count = h.reads.length;
      const panel = await visit(3);
      assert.equal(h.reads.length, count + 1);
      return panel;
    };
    const fillers = Array.from({length: 50}, (_, id) => ({...item, id: id + 1}));
    const last = {...read({}), items: [homes[0]], more: false};
    const more = panel => button(panel, "続きを表示");
    const marked = /変更2.*2027-01-11夕/;
    const known = await pages([homes[0], ...fillers.slice(1)], p => p.offset === 50 ?
      {...last, items: fillers, more: true} : {...last, items: [homes[1]]});
    more(known).focus();
    await more(known).onclick();
    assert.equal(document.activeElement === more(known), true);
    await more(known).onclick();
    assert.equal(more(known), null);
    assert.equal(document.activeElement === known.querySelector("summary"), true);
    assert.match(content(known), marked);
    const paged = await pages(fillers, params => {
      assert.deepEqual({...params}, {patient: 1, prescription: 7, version: 3, revision: "a", offset: 50});
      return last;
    });
    assert.match(content(paged), /「続きを表示」/);
    await more(paged).onclick();
    assert.match(content(document.activeElement), marked);
    assert.doesNotMatch(content(paged), /続きを表示|旧包をこの一覧で照合できません/);
    const missing = await pages(fillers, () => ({...last, items: [homes[1]]}));
    await more(missing).onclick();
    assert.match(content(document.activeElement), /指図を開き直して/);
    assert.doesNotMatch(content(missing), /続きを表示/);
    const multiple = await pages(fillers, p => p.offset === 50 ?
      {...last, items: [homes[0], ...fillers.slice(1)], more: true} : last);
    await more(multiple).onclick();
    assert.match(content(document.activeElement), marked);
    assert.doesNotMatch(content(multiple), /旧包をこの一覧で照合できません/);
    await more(multiple).onclick();
    assert.equal(h.reads.at(-1)[1].offset, 100);
    assert.doesNotMatch(content(multiple), marked);
    assert.match(content(document.activeElement), /指図を開き直して/);
    const duplicate = await pages([homes[0], ...fillers.slice(1)], () => last);
    assert.match(content(document.activeElement), marked);
    await more(duplicate).onclick();
    assert.doesNotMatch(content(duplicate), marked);
    assert.match(content(document.activeElement), /指図を開き直して/);
    for (const patch of [{version: 4}, {patient_id: 2}, {prescription_id: 5}, {revision: "another"}]) {
      const changed = await pages(fillers, () => ({...last, ...patch}));
      await more(changed).onclick();
      assert.match(content(changed), /続きを読み込めませんでした/);
      assert.doesNotMatch(content(changed), marked);
    }
    let fail = true;
    const failed = await pages(fillers, () => {
      if (fail) throw new Error("合成通信エラー");
      return last;
    });
    await more(failed).onclick();
    assert.doesNotMatch(content(failed), /「続きを表示」/);
    assert.match(content(failed), /続きを読み込めませんでした/);
    fail = false;
    await button(failed, "もう一度読み込む").onclick();
    assert.match(content(failed), /「続きを表示」/);
    await more(failed).onclick();
    assert.match(content(document.activeElement), marked);
    // A folded prescription retains this panel. The pending page must not
    // advance the offset or leave its action disabled when the row reopens.
    for (const failWhileFolded of [false, true]) {
      let complete;
      const folded = await pages(fillers, () => new Promise((resolve, reject) => {
        complete = () => failWhileFolded ? reject(new Error("合成通信エラー")) : resolve(last);
      }));
      const count = h.reads.length;
      const loading = more(folded).onclick();
      entry.open = false;
      await entry.ontoggle();
      complete();
      await loading;
      await open(entry);
      assert.equal(h.reads.length, count + 1);
      assert.equal(more(folded).disabled, false);
      assert.doesNotMatch(content(folded), marked);
      h.answers[route] = last;
      await more(folded).onclick();
      assert.equal(h.reads.at(-1)[1].offset, 50);
      assert.match(content(document.activeElement), marked);
    }
    const inspect = async (panel, close) => {
      const detail = panel.querySelector("details");
      const initial = h.answers[route];
      h.answers[route] = p => p.detail ? {...last, item: fillers[0], detail: {target_unavailable: true}} : initial(p);
      await open(detail);
      assert.match(content(detail), /本文は表示していません/);
      if (close) {
        detail.open = false;
        await detail.ontoggle();
      }
    };
    const inspected = await pages(fillers, () => {throw new Error("合成通信エラー");});
    await inspect(inspected, true);
    await more(inspected).onclick();
    await button(inspected, "もう一度読み込む").onclick();
    assert.match(content(inspected), /「続きを表示」/);
    h.answers[route] = last;
    await more(inspected).onclick();
    assert.match(content(document.activeElement), marked);
    let resolvePage;
    const delayed = () => new Promise(resolve => {resolvePage = resolve;});
    for (const conflict of [false, true]) {
      const list = await pages(fillers, delayed);
      more(list).focus();
      const loading = more(list).onclick();
      const row = list.querySelector("details").querySelector("summary");
      row.focus();
      resolvePage(conflict ? Promise.reject(Object.assign(new Error("版が変わりました"), {code: "version_conflict"})) : last);
      await loading;
      assert.equal(document.activeElement === (conflict ? list.querySelector("summary") : row), true);
      assert.equal(list.querySelectorAll("summary").includes(row), !conflict);
    }
    const heldPage = await pages(fillers, delayed);
    const reads = h.reads.length;
    const load = more(heldPage).onclick();
    await more(heldPage).onclick();
    assert.equal(h.reads.length, reads + 1);
    const elsewhere = button(entry, "指図 13 に戻る");
    elsewhere.focus();
    resolvePage(last);
    await load;
    assert.equal(document.activeElement, elsewhere);
    assert.match(content(heldPage), marked);
    const interrupted = await pages(fillers, () => new Promise((_, reject) => {resolvePage = reject;}));
    await inspect(interrupted, false);
    const refresh = more(interrupted).onclick();
    const stay = button(entry, "指図 13 に戻る");
    stay.focus();
    resolvePage(Object.assign(new Error("版が変わりました"), {code: "version_conflict"}));
    await refresh;
    assert.equal(document.activeElement === stay, true, "an interrupted page refresh must not take focus");
    assert.match(content(interrupted), /「続きを表示」/);
    assert.ok(!interrupted.querySelector("details").open);
    assert.deepEqual(h.reads.at(-1), [route, {patient: 1, prescription: 7, version: 3}]);
    const revoked = await pages(fillers, delayed);
    const response = more(revoked).onclick();
    h.model.staff[0].qualifications = ["core.clerk"];
    revoked.refreshActorRead();
    resolvePage(last);
    await response;
    assert.equal(revoked.querySelector(".rx-impact"), null);
    h.model.staff[0].qualifications = ["pharmacy.pharmacist"];
    revoked.refreshActorRead();
    h.answers[route] = last;
    await open(revoked);
    assert.doesNotMatch(content(revoked), marked);
    const retired = await pages(fillers, delayed);
    const previous = more(retired).onclick();
    const live = await visit(1);
    const active = document.activeElement;
    resolvePage(last);
    await previous;
    assert.equal(document.activeElement, active);
    assert.doesNotMatch(content(live), marked);
    assert.doesNotMatch(content(retired), marked);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    for (const field of ["patient", "actor"]) {
      const inflight = visit(3);
      await settle();
      const original = h.model[field];
      h.model[field] = 2;
      finish(read({}));
      await inflight;
      assert.equal(entry.querySelector(".rx-impact"), null);
      h.model[field] = original;
    }
    const held = visit(3);
    await settle();
    const backButton = button(entry, "指図 13 に戻る");
    backButton.focus();
    h.model.staff[0].qualifications = ["core.clerk"];
    finish(read({}));
    await held;
    assert.equal(document.activeElement, backButton);
    assert.equal(entry.querySelector(".rx-impact"), null);
    next = null;
    backButton.click();
    assert.equal(next, null);
    assert.deepEqual(h.posts, []);
  } finally {
    entry?.remove();
    board.remove();
    sandbox.pharmacyOpenRegister = saved;
    sandbox.pharmacyDispensingTarget = back;
    h.restore();
  }
}

async function unconfirmedPacketTarget() {
  const h = rxWorkspaceHarness({pharmacist: true}), {rx, history, packets} = packetCase();
  const item = rx.medication_changes[0], target = packets.slots[0].target_lines[0];
  target.position = item.previous.position;
  const day = "2027-01-14", timing = "evening";
  const order = {patient_id: 1, prescription_id: 7, current_version: 3, current_digest: "synthetic",
    order_id: 13, version: 5, step: "packaging", status: "open"};
  const work = {patient: 1, prescription: 7, prescriptionVersion: 3, order: 13, orderVersion: 5};
  const change = {number: 1, relation: item.relation};
  const unconfirmed = {day, timing, reason: "no_observation", target_lines: [target],
    place_kind: "calendar", place: "自宅"};
  const targetRow = {target_key: "change:1", old_pack_scope: {origin: "packet_impact",
    prescription_id: 7, prescription_version: 3, incomplete_history: false, complete: false,
    slots: [{day, timing, target, drug_name: target.drug_name || "合成薬B", change, evidence: {state: "unconfirmed", unconfirmed: [unconfirmed]}}]}};
  const diff = {...order, order_version: 5, versions: {current: {prescription_id: 7, prescription_version: 3,
    digest: order.current_digest}, work_started: {}}, inquiries: [], residual_uses: [], unavailable_sources: [],
    targets: [targetRow]};
  const link = {target: work, target_key: "change:1", kind: "same_pack", destination: "pack_review", dated_on: day,
    change_number: 1, change_relation: item.relation, origin_prescription_id: target.prescription_id,
    origin_prescription_version: target.prescription_version, origin_position: target.position,
    origin_instruction_version: target.instruction_version, timing, packet_state: "unconfirmed",
    place_kind: "calendar", place: "自宅", old_pack_complete: false};
  const board = sandbox.rxOrderReview(order, rx, diff, work, () => true, [link], true);
  const savedOpen = sandbox.pharmacyOpenRegister, savedTarget = sandbox.pharmacyDispensingTarget;
  let next, entry;
  document.body.append(board);
  try {
    sandbox.pharmacyOpenRegister = opened => {next = {...opened, current: sandbox.careRangeGuard()};};
    const action = button(board, "変更1の旧包の未確認を開く");
    assert.ok(action);
    action.click();
    const current = Object.assign(() => true, {workTarget: next});
    entry = sandbox.rxEntry(rx, () => {}, "read", null, current);
    document.body.append(entry);
    h.answers["hc/pharmacy/prescriptions"] = p => history(p.on);
    h.answers[route] = p => p.part === "packets" ? packets : {...page, prescription_id: 7, items: []};
    await open(entry);
    const panel = entry.querySelector(".rx-med-details");
    assert.equal(panel.open, true);
    await panel.ontoggle();
    assert.equal(panel.querySelector("input").value, day);
    const scope = panel.querySelector(".rx-pack-scope");
    assert.equal(scope.querySelector("details").open, true);
    assert.match(content(document.activeElement), /対象[\s\S]*現物未確認　合成薬B/);
    assert.match(content(scope), new RegExp(day.slice(5) + "夕"));
    assert.equal(h.reads.filter(([, p]) => p.part === "medication-changes").at(-1)[1].on, day);
    sandbox.pharmacyDispensingTarget = opened => {next = opened;};
    button(entry, "指図 13 に戻る").click();
    assert.deepEqual([next.order, next.orderVersion, next.prescription, next.prescriptionVersion], [13, 5, 7, 3]);
    assert.equal(next.orderReference, undefined);
    assert.equal(typeof next.returnReference, "string");
    assert.deepEqual(h.posts, []);
  } finally {
    entry?.remove();
    board.remove();
    sandbox.pharmacyOpenRegister = savedOpen;
    sandbox.pharmacyDispensingTarget = savedTarget;
    h.restore();
  }
}

async function sameTimePacketPlaces() {
  const h = rxWorkspaceHarness({pharmacist: true}), {rx} = packetCase();
  const item = rx.medication_changes[0];
  const target = {...item.previous, prescription_version: item.previous.version, instruction_version: 4};
  const day = "2027-01-14", timing = "evening";
  const order = {patient_id: 1, prescription_id: 7, current_version: 3, current_digest: "synthetic",
    order_id: 13, version: 5, step: "packaging", status: "open"};
  const work = {patient: 1, prescription: 7, prescriptionVersion: 3, order: 13, orderVersion: 5};
  const change = {number: 1, relation: item.relation};
  const packet = (observation, place) => ({day, timing, packets: 1, observation_id: observation, version: 2,
    place_kind: "calendar", place, matched_targets: [target]});
  const targetRow = {target_key: "change:1", old_pack_scope: {origin: "packet_impact",
    prescription_id: 7, prescription_version: 3, incomplete_history: false, complete: false,
    slots: [{day, timing, target, drug_name: "合成薬A", change, evidence: {state: "confirmed",
      candidates: [packet(31, "自宅 居間"), {...packet(33, "自宅 玄関"), matched_targets: [{...target, position: 9}]},
        packet(32, "施設 保管庫")]}}]}};
  const diff = {...order, order_version: 5, versions: {current: {prescription_id: 7, prescription_version: 3,
    digest: order.current_digest}, work_started: {}}, inquiries: [], residual_uses: [], unavailable_sources: [],
    targets: [targetRow]};
  const link = row => ({target: work, target_key: "change:1", kind: "same_pack", destination: "pack_review",
    dated_on: day, change_number: 1, change_relation: item.relation,
    origin_prescription_id: target.prescription_id, origin_prescription_version: target.prescription_version,
    origin_position: target.position, origin_instruction_version: target.instruction_version, timing,
    packet_state: "confirmed", place_kind: "calendar", place: row.place, observation_id: row.observation_id,
    observation_version: row.version, old_pack_complete: false});
  const links = [link(packet(31, "自宅 居間")), link(packet(32, "施設 保管庫"))];
  const render = () => sandbox.rxOrderReview(order, rx, diff, work, () => true, links, true);
  const board = render();
  document.body.append(board);
  try {
    assert.match(content(board), /同包 合成薬A 自宅 居間[\s\S]*同包 合成薬A 施設 保管庫/);
    assert.equal(Array.from(board.querySelectorAll("button")).filter(b => /^変更1の旧包を開く$/.test(b.textContent)).length, 2);
    links[0].observation_id = 99;
    assert.equal(Array.from(render().querySelectorAll("button")).filter(b => /^変更1の旧包を開く$/.test(b.textContent)).length, 1);
    links[0].observation_id = 31;
    delete targetRow.old_pack_scope.slots[0].drug_name;
    assert.equal(Array.from(render().querySelectorAll("button")).filter(b => /^変更1の旧包を開く$/.test(b.textContent)).length, 0);

    targetRow.old_pack_scope.slots[0].drug_name = "合成薬A";
    const missing = {day, timing, reason: "no_observation", target_lines: [target],
      place_kind: "calendar", place: "自宅 玄関"};
    const aggregate = {...missing, place: null, place_kind: null};
    targetRow.old_pack_scope.slots[0].evidence = {state: "unconfirmed",
      candidates: [packet(31, "自宅 居間"), packet(32, "施設 保管庫")], unconfirmed: [aggregate, missing]};
    links.length = 0;
    links.push(link(packet(31, "自宅 居間")), link(packet(32, "施設 保管庫")),
      {...link(packet(31, "自宅 居間")), packet_state: "unconfirmed", place: missing.place,
        observation_id: null, observation_version: null},
      {...link(packet(31, "自宅 居間")), packet_state: "unconfirmed", place: null, place_kind: null,
        observation_id: null, observation_version: null});
    const mixed = render();
    assert.equal(Array.from(mixed.querySelectorAll("button")).filter(b => /^変更1の旧包を開く$/.test(b.textContent)).length, 2);
    assert.equal(Array.from(mixed.querySelectorAll("button")).filter(b => b.textContent === "変更1の旧包の未確認を開く").length, 1);
    missing.place = "廊下";
    const corrected = render();
    assert.equal(Array.from(corrected.querySelectorAll("button")).filter(b => /^変更1の旧包を開く$/.test(b.textContent)).length, 2);
    assert.equal(Array.from(corrected.querySelectorAll("button")).filter(b => b.textContent === "変更1の旧包の未確認を開く").length, 0);

    targetRow.old_pack_scope.slots[0].evidence = {state: "unknown", candidates: [], unconfirmed: []};
    links.length = 0;
    links.push({...link(packet(31, "自宅 居間")), packet_state: "unknown", place: null, place_kind: null,
      observation_id: null, observation_version: null});
    const unknown = render();
    assert.equal(button(unknown, "変更1の旧包を開く"), null);
    assert.match(content(unknown), /旧包の確認先を特定できません。指図を開き直してください/);
  } finally {
    board.remove();
    h.restore();
  }
}

async function packetHistory() {
  const h = rxWorkspaceHarness({pharmacist: true}), {rx, packets, history} = packetCase();
  const impact = sandbox.rxChangeImpact(1, 7, 3), panel = sandbox.rxMedicationHistory(rx, impact);
  document.body.append(panel, impact);
  try {
    h.answers["hc/pharmacy/prescriptions"] = p => history(p.on);
    h.answers[route] = p => p.part === "packets" ? packets : {...page, prescription_id: 7, items: []};
    await open(panel);
    assert.deepEqual(h.reads[1], [route, {patient: 1, prescription: 7, version: 3, part: "packets"}]);
    assert.equal(panel.querySelectorAll(".rx-pack-scope").length, 1);
    const scope = panel.querySelector(".rx-change-entry").querySelector(".rx-pack-scope");
    assert.match(content(scope), /現物確認日.*施設.*01-12夕.*3回.*3包（確認分）.*自宅.*01-14夕.*2回.*包数不明/s);
    assert.match(content(scope), /変更薬　合成薬B.*中止.*同包薬　合成薬E/s);
    assert.doesNotMatch(content(scope), /変更薬　合成薬E|対象5包|対象0包|回収済み|朝/);
    scope.querySelector("details").open = true;
    button(scope, "影響一覧へ").click();
    assert.equal(impact.open, true);
    const back = button(impact, "旧包の対象時点に戻る");
    assert.equal(document.activeElement, back);
    packets.places[0].candidate_packet_count = null;
    packets.places[0].candidates = [];
    packets.revision = "corrected";
    await back.onclick();
    assert.doesNotMatch(content(panel), /3包（確認分）/);
    assert.equal(panel.querySelector(".rx-pack-scope").querySelector("details").open, true);
    assert.equal(document.activeElement, button(panel, "影響一覧へ"));
    assert.deepEqual(h.posts, []);
    h.answers[route] = {...packets, version: 4};
    await open(panel);
    assert.match(content(panel), /旧包の範囲を取得できません/);
    assert.doesNotMatch(content(panel), /3包（確認分）|合成薬E/);
    h.answers[route] = {...packets, slots: [], places: [], unconfirmed: [], pending: [{reason: "schedule_unknown"}]};
    await open(panel);
    assert.match(content(panel), /未確認の範囲.*予定日不明/s);
    assert.doesNotMatch(content(panel), /対象0包|予定0回/);
    h.answers[route].pending = [];
    await open(panel);
    assert.equal(panel.querySelector(".rx-pack-scope"), null);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    const late = open(panel);
    await settle();
    h.model.patient = 2;
    finish(packets);
    await late;
    assert.doesNotMatch(content(panel), /合成薬B|合成薬E|候補/);
  } finally {panel.remove(); impact.remove(); h.restore();}
}

function partialPackets() {
  const {packets, history} = packetCase();
  const event = history("2027-01-10").events[0];
  const other = {...event, number: 2, before: {...event.before, position: 2, line: {drug_name: "合成薬D"}}};
  const slot = packets.slots[0], row = slot.changes[0], target = {...row.target, position: 11};
  const added = {...row, target, change: {...row.change, number: 2}, drug_name: "合成薬D", planned_companions: []};
  // A single time may have a located target and a second one without any known place.
  packets.slots[0] = {...slot, changes: [row, added]};
  const detail = () => sandbox.rxPacketScope(packets, [event, other], () => {}).area.querySelector("details");
  assert.match(content(detail()), /場所未確認.*01-10夕.*現物未確認　合成薬D/s);
  // Only B is covered by the package, even if both drugs are stored at the same site.
  packets.places[0].slots[0] = packets.slots[0];
  const text = content(detail());
  assert.match(text, /現物　合成薬B　1回1包の候補.*同包薬　合成薬E.*現物未確認　合成薬D/s);
  assert.doesNotMatch(text, /現物　合成薬D|現物　合成薬B、合成薬D/);
}

function unconfirmedPacketPlaceFocus() {
  const {packets, history} = packetCase();
  const event = history("2027-01-13").events[0], target = packets.slots[3].target_lines[0];
  const copy = JSON.parse(JSON.stringify(packets));
  const homeRows = copy.unconfirmed.map(row => ({...row}));
  const facilityRows = homeRows.map(row => ({...row, place: "施設"}));
  copy.unconfirmed.push(...facilityRows);
  copy.places.push({place: "施設", place_kind: "calendar", slots: copy.slots.slice(3),
    confirmed_copacked_lines: [], candidates: [], unconfirmed: facilityRows,
    candidate_packet_count: null, confirmed_slot_count: 0});
  const focus = place => ({number: 1, day: "2027-01-13", timing: "evening", packetState: "unconfirmed",
    origin: target.prescription_id, originVersion: target.prescription_version, originPosition: target.position,
    originInstructionVersion: target.instruction_version, place, placeKind: "calendar"});
  for (const place of ["自宅", "施設"]) {
    const scoped = sandbox.rxPacketScope(copy, [event], () => {}, focus(place));
    assert.match(content(scoped.focus), /対象[\s\S]*現物未確認　合成薬B/);
    assert.equal(scoped.focus.closest("section").querySelector("strong").textContent, place);
  }
  assert.throws(() => sandbox.rxPacketScope(copy, [event], () => {},
    {...focus("自宅"), place: null, placeKind: null}));
}

async function packetBoundaries() {
  const h = rxWorkspaceHarness({pharmacist: true}), {rx, packets, history} = packetCase();
  const impact = sandbox.rxChangeImpact(1, 7, 3);
  const regular = sandbox.rxMedicationHistory({...rx, medication_changes: []}, impact);
  const panel = sandbox.rxMedicationHistory(rx, impact);
  document.body.append(regular, panel, impact);
  try {
    h.answers["hc/pharmacy/prescriptions"] = p => ({...history(p.on), events: []});
    await open(regular);
    assert.equal(h.reads.length, 1);
    assert.doesNotMatch(content(regular), /旧包/);
    h.answers["hc/pharmacy/prescriptions"] = p => history(p.on);
    impact.hidden = true;
    await open(panel);
    assert.equal(h.reads.length, 2);
    assert.match(content(panel), /薬剤師のログイン/);
    impact.hidden = false;
    h.answers[route] = () => {throw new Error("offline");};
    await open(panel);
    assert.match(content(panel), /旧包の範囲を取得できません.*合成薬B/s);
    for (const [reason, label] of [["empty_packet", "空包の記録"], ["not_direct", "現認なし"],
      ["legacy_without_packet", "包の内訳なし"], ["stale_observation", "旧記録"]]) {
      const row = {...packets.unconfirmed[0], reason};
      h.answers[route] = {...packets, unconfirmed: [row], places: [packets.places[0], {...packets.places[1], unconfirmed: [row]}]};
      await open(panel);
      assert.ok(content(panel).includes(label));
      assert.doesNotMatch(content(panel), /対象5包|回収済み/);
    }
    const event = packets.slots[0].changes[0];
    event.change.number = 2;
    h.answers[route] = packets;
    await open(panel);
    assert.match(content(panel), /旧包の範囲を取得できません/);
    assert.doesNotMatch(content(panel), /3包（確認分）/);
    assert.deepEqual(h.posts, []);
  } finally {regular.remove(); panel.remove(); impact.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("1882 変更影響の追加取得と明細の再取得で別の操作から移動しない", impactPageLifetime)),
  whenPharmacy(collected("1882 指図から変更日と現物を照合して同じ指図に戻る", orderChangeTargets)),
  whenPharmacy(collected("2023 指図から旧包の未確認の日時点へ直接戻る", unconfirmedPacketTarget)),
  whenPharmacy(collected("2023 同時刻の別場所の旧包を区別する", sameTimePacketPlaces)),
  whenPharmacy(collected("2023 未確認の旧包を場所ごとの対象へ戻す", unconfirmedPacketPlaceFocus)),
  whenPharmacy(collected("1882 指図の番号を示し、処方行から同じ版の指図だけに戻る", returnFromOrderLine)),
  whenPharmacy(collected("1882 指図から指定した版の確認先を開き、同じ指図へ戻る", orderReference)),
  whenPharmacy(collected("1780 retain unlocated targets at the same dose time", partialPackets)),
  whenPharmacy(collected("1780 no extra regular read or inferred physical status", packetBoundaries)),
  whenPharmacy(collected("1780 packet candidates, shared drugs and return after correction", packetHistory)),
  whenPharmacy(collected("1860 distinguish planned companions and return to the open medication", packReview)),
  ...["history", "timeline", "changes"].map(kind => whenPharmacy(collected("1586 patient scope denial in " + kind,
    () => deniedParent(kind, kind === "changes" ? "bad_scope" : "project_not_allowed")))),
  whenPharmacy(collected("1586 distinguish connection loss, operator and patient changes", async () => {
    for (const kind of ["history", "timeline"]) await deniedParent(kind, "bad_scope", "", true);
    await deniedParent("history", "offline");
    await deniedParent("history", "pharmacist_required");
    for (const key of ["actor", "patient"]) await deniedParent("history", "project_not_allowed", key);
  })),
  whenPharmacy(collected("1586 qualification loss clears sibling and delayed comparisons", deniedSibling)),
  whenPharmacy(collected("1586 compare both editions of one inquiry", twoInquiryEditions)),
  whenPharmacy(collected("1586 transmitted edition belongs to the original prescription", originalInquiry)),
  whenPharmacy(collected("1586 linked visit changed independently", correctedVisit)),
  whenPharmacy(collected("1586 delivery history and independent source failures", deliveredVersion)),
  whenPharmacy(collected("1586 two steps to the original order and prescription", orderEvidence)),
  whenPharmacy(collected("1586 no delayed impact after switching charts", oldPatient)),
];
