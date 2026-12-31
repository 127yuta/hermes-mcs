"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find, findAll, button, StubEvent, document} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);

async function observations() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const visit = {patient_id: 1, visit_id: 3, version: 4, staff_id: 1, visit_date: "2026-12-24"};
    const t = {digest: "a".repeat(64), prescription_id: 4, prescription_version: 2, position: 1, drug_name: "合成錠",
      drug_code: "690000001", direction: {form: "1"}, dosage: {amount: "2", unit: "錠"}};
    const row = {patient_id: 1, visit_id: 2, current: true, observation_id: 7, version: 1, starts_on: "2026-12-21",
      ends_on: "2026-12-23", timing: "morning", place_kind: "bag", place: "合成別室", source: "family",
      observed_at: "2026-12-21", targets: [t], result: "set", actor_name: "合成職員", created_at: 1700000000};
    const previous = {...row, observation_id: 6, stale: true, place: "合成旧版の別袋", recorded_visit_date: "2026-12-20",
      visit_date: "2026-12-22", visit_version: 3, targets: [{...t, stale: true, prescription_version: 1, position: 2}]};
    const other = {...previous, observation_id: 5, place: "他院の合成同名薬", targets: [{...previous.targets[0], prescription_id: 8}]};
    const data = {patient_id: 1, items: [row, previous, other], visits: [visit], targets: [t], groups: [{ids: [7], ...row}]};
    const route = "hc/pharmacy/home-observations";
    h.answers[route] = data;
    const panel = run("pharmacyHomeObservations")(1, () => true, {visit, target: {prescription_id: 4, version: 2, position: 1}});
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /合成錠.*薬品コード 690000001.*1日量 2錠/);
    assert.match(content(panel), /合成別室.*ほかの訪問.*家族の申告.*今回の訪問.*確認記録なし/s);
    const history = find(panel, n => n.tagName === "details" && n.firstChild.textContent.includes("この処方の以前の版"));
    assert.match(content(history), /現在の行との対応は未確認.*合成旧版の別袋/s);
    assert.match(content(panel), /対象 2026-12-21.*2026-12-23.*確認 2026-12-21/s);
    assert.match(content(history), /訪問日変更.*対象の薬の記録が変更済み/s);
    const corrected = {...row, supersedes: row.observation_id, version: 2};
    assert.match(content(sandbox.homeObservationSummary(corrected, row, 1)), /訂正後・第2版.*家族の申告/s);
    assert.doesNotMatch(content(sandbox.homeObservationSummary(corrected, row, 2)), /訂正後・第2版/);
    const past = history.lastElementChild;
    past.open = true; past.ontoggle();
    assert.match(content(past), /第1版 ・ 2行目.*記録時の訪問日.*2026-12-20.*第3版.*現在の訪問日.*2026-12-22/s);
    assert.doesNotMatch(content(panel), /他院の合成同名薬/);
    assert.doesNotMatch(content(history), /新しい観察を記録|この観察を訂正/);
    assert.match(content(sandbox.homeObservationBasis({...previous, recorded_visit_date: null})), /記録時の訪問日.*不明/s);
    find(panel, n => n.tagName === "button" && n.textContent === "新しい観察を記録").onclick();
    await settle();
    assert.equal(findAll(panel, n => n.name === "target" && n.checked).length, 1);
    for (const key of ["place", "starts_on", "ends_on", "source"]) assert.equal(find(panel, n => n.name === key).value, "");
    const stale = run("pharmacyHomeObservations")(1, () => true, {visit, target: {prescription_id: 4, version: 1, position: 1}});
    stale.open = true; await stale.ontoggle();
    assert.match(content(stale), /対象の版が変わりました/);
    assert.doesNotMatch(content(stale), /新しい観察を記録|合成別室/);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成別室/);
    let resolve, signal;
    sandbox.api = (kind, params, options) => {
      assert.equal(kind, route);
      assert.equal(params.patient, 1);
      signal = options.signal;
      return new Promise(done => {resolve = done;});
    };
    for (const change of ["close", "actor", "patient"]) {
      sandbox.startPatientReads({defer: false});
      panel.open = true;
      const pending = panel.ontoggle();
      assert.equal(signal.aborted, false);
      if (change === "close") {
        panel.open = false;
        await panel.ontoggle();
      } else if (change === "actor") {
        h.model.actor = 2;
        panel.refreshActorRead();
      } else {
        h.model.patient = 2;
        sandbox.stopPatientReads();
      }
      assert.equal(signal.aborted, true, change);
      resolve(data);
      await pending;
      assert.doesNotMatch(content(panel), /合成別室|合成錠|保存しました/);
      h.model.actor = 1;
    }
    assert.deepEqual(h.posts, []);
  } finally {sandbox.stopPatientReads(); h.restore();}
}
async function savedObservation() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-observation";
    const route = "hc/pharmacy/home-observations";
    const visit = {patient_id: 1, visit_id: 2, version: 4, staff_id: 1, visit_date: "2026-12-21"};
    const empty = {patient_id: 1, items: [], groups: [], visits: [visit], targets: []};
    h.answers[route] = empty;
    const panel = sandbox.pharmacyHomeObservations(1, () => true, {visit});
    panel.open = true;
    await panel.ontoggle();
    find(panel, n => n.tagName === "button" && n.textContent === "新しい観察を記録").onclick();
    await settle();
    const form = panel.querySelector("form");
    form.querySelector('[name="unidentified"]').checked = true;
    for (const [name, value] of Object.entries({visit: "2", place_kind: "bag", place: "合成の袋", source: "family"})) {
      find(form, n => n.name === name).value = value;
    }
    let answer;
    h.writes["pharmacy/home-observation.save"] = () => {
      h.answers[route] = () => new Promise(done => {answer = done;});
      return {ok: true, data: {record: {patient_id: 1, observation_id: 6, version: 1}}};
    };
    const pending = form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].values.visit_version, 4);
    assert.equal(typeof answer, "function");
    h.model.actor = 2;
    panel.refreshActorRead();
    answer(empty);
    await pending;
    h.answers[route] = empty;
    panel.open = true;
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /保存しました|保存後の記録|合成の袋/);
    assert.equal(h.reads.length, 3);
  } finally {sandbox.newRequestKey = key; h.restore();}
}
const route = "hc/pharmacy/home-observations", save = "pharmacy/home-observation.save";
const observation = {visit: "3", place_kind: "box", place: "合成自宅の薬箱", timing: "evening", source: "direct",
  result: "set", day: "2026-06-20", starts_on: "2026-06-20", ends_on: "2026-06-26"};
const member = ({prescription_id, prescription_version, position, instruction_version}) =>
  ({prescription_id, prescription_version, position, instruction_version});
const byName = (form, name) => findAll(form, n => n.name === name);
function change(input, value) {
  if (input.type === "checkbox") input.checked = value;
  else input.value = value;
  input.dispatchEvent(new StubEvent("input", {bubbles: true}));
  input.dispatchEvent(new StubEvent("change", {bubbles: true}));
}
function fill(form, values) {
  for (const [key, value] of Object.entries(values)) change(byName(form, key)[0], value);
}
const submit = form => form.onsubmit({preventDefault() {}});
const packetDetail = form => byName(form, "packet_start")[0]?.closest("details");
function fillObserved(form) {
  for (const box of byName(form, "target")) change(box, true);
  fill(form, observation);
}
function selectPair(form, count = "1") {
  const [b, , e] = byName(form, "packet_member");
  change(b, true); change(e, true);
  fill(form, {packet_start: "2026-06-21", packets_per_dose: count});
}

async function packetCase(check) {
  const h = rxWorkspaceHarness({pharmacist: true}), original = sandbox.newRequestKey;
  try {
    let seq = 0;
    sandbox.newRequestKey = () => "synthetic-observation-" + ++seq;
    const visit = {patient_id: 1, visit_id: 3, version: 4, staff_id: 1, visit_date: "2026-06-20"};
    const targets = ["B 5mg", "D 10mg", "E 2mg"].map((name, i) => ({drug_name: "合成錠" + name, digest: "bde"[i].repeat(64),
      prescription_id: i === 2 ? 9 : 7, prescription_version: 4, position: [2, 4, 6][i], instruction_version: i === 2 ? null : 2,
      item_key: null, item_version: null, direction: {form: "1"}, dosage: {amount: "1", unit: "錠"}}));
    targets.push({drug_name: "合成残薬", digest: "a".repeat(64), item_key: 1, item_version: 1});
    const data = {patient_id: 1, visits: [{...visit}, {...visit, visit_id: 5, version: 6}], items: [], groups: [], targets};
    h.answers[route] = data;
    const [b, , e] = targets;
    const pair = {members: [member(b), member(e)], packets_per_dose: 1, starts_on: "2026-06-21", ends_on: "2026-06-21"};
    const record = ({values, supersedes, expected_version, reason, cancelled}) => {
      const old = data.items.find(row => row.observation_id === supersedes);
      if (old) old.current = false;
      const row = {...old, ...values, version: expected_version + 1, observation_id: data.items.length + 1,
        targets: cancelled ? old.targets : values.targets.map(t => ({...targets.find(c => c.digest === t.digest)})),
        packet: cancelled ? old.packet : values.packet ? {...values.packet, packet_id: "synthetic"} : null,
        reason, supersedes, cancelled, current: !cancelled, witnessed: true, actor_name: "合成職員", created_at: 1781942400,
        visit_date: visit.visit_date, recorded_visit_date: visit.visit_date};
      data.items.unshift(row);
      data.groups.unshift({ids: [row.observation_id], starts_on: row.starts_on, ends_on: row.ends_on});
      return {ok: true, data: {record: {patient_id: 1, observation_id: row.observation_id, version: row.version}}};
    };
    h.writes[save] = record;
    const open = async (options = {visit}) => {
      const panel = sandbox.pharmacyHomeObservations(1, () => true, options);
      panel.open = true;
      await panel.ontoggle();
      return panel;
    };
    const edit = async (panel, title = "新しい観察を記録") => {
      const button = find(panel, n => n.tagName === "button" && n.textContent === title);
      assert.ok(button, title);
      button.onclick();
      await settle();
      const form = button.parentNode.querySelector("form");
      assert.ok(form, content(button.parentNode));
      return form;
    };
    await check({h, data, visit, pair, record, open, edit});
  } finally {sandbox.newRequestKey = original; h.restore();}
}

async function packetHistory() {
  await packetCase(async ({h, data, pair, open, edit}) => {
    const panel = await open(), form = await edit(panel);
    fillObserved(form);
    const detail = packetDetail(form);
    assert.equal(detail.hidden, false);
    assert.match(content(detail), /同じ包の中身を確認した.*夕の2包.*1包なら「1」/s);
    assert.equal(byName(form, "packet_member").length, 3);
    assert.doesNotMatch(content(detail), /合成残薬/);
    assert.ok(byName(form, "packet_member").every(box => !box.checked));
    for (const key of ["packet_start", "packet_end", "packets_per_dose"]) assert.equal(byName(form, key)[0].value, "");
    // The evening has two different packets. Only one contains B and E. D and the residual are observation targets.
    selectPair(form);
    detail.open = true;
    h.press(detail, "Escape");
    assert.equal(detail.open, false);
    assert.equal(document.activeElement, detail.firstChild);
    assert.match(content(detail.firstChild), /合成錠B 5mg.*合成錠E 2mg.*2026-06-21.*1包／回/s);
    await submit(form);
    assert.equal(h.reviews.length, 1);
    assert.equal(h.posts.length, 1);
    const first = h.posts[0][1].values;
    assert.deepEqual(first.packet, pair);
    assert.equal(first.targets.length, 4);
    assert.ok(first.targets.every(t => !("instruction_version" in t)));
    const packetReview = h.reviews[0].fields.find(([k]) => k === "同じ包")[1];
    assert.match(packetReview, /合成錠B 5mg.*合成錠E 2mg.*1包／回.*2026-06-21/);
    assert.doesNotMatch(packetReview, /合成錠D|合成残薬|2026-06-26/);
    assert.ok(content(panel).includes(packetReview));
    assert.equal(document.activeElement, panel.firstChild);
    const amend = await edit(panel, "この観察を訂正");
    assert.deepEqual(byName(amend, "packet_member").map(c => c.checked), [true, false, true]);
    assert.equal(byName(amend, "packet_start")[0].value, "2026-06-21");
    assert.equal(byName(amend, "packets_per_dose")[0].value, "1");
    fill(amend, {reason: "合成の数え直し", packets_per_dose: "", packet_end: "2026-06-22"});
    await submit(amend);
    const second = h.posts[1][1];
    assert.equal(second.supersedes, 1);
    assert.equal(second.expected_version, 1);
    assert.deepEqual(second.values.packet, {...pair, packets_per_dose: null, ends_on: "2026-06-22"});
    assert.match(content(panel), /訂正後・第2版.*包数不明.*2026-06-22.*訂正前.*1包／回/s);
    const cancel = await edit(panel, "観察を取り消す");
    assert.equal(packetDetail(cancel), undefined);
    fill(cancel, {reason: "合成の重複"});
    await submit(cancel);
    const third = h.posts[2][1];
    assert.deepEqual(third.values, {patient_id: 1, visit_id: 3, visit_version: 4});
    assert.ok(third.cancelled);
    assert.equal(third.supersedes, 2);
    assert.equal(third.expected_version, 2);
    assert.match(content(panel), /取消.*第3版.*合成錠B 5mg.*包数不明.*合成の重複/s);
    assert.deepEqual(data.items[0].packet, data.items[1].packet);
    assert.doesNotMatch(content(panel), /この観察を訂正|観察を取り消す|synthetic/);
  });
}

async function packetScope() {
  await packetCase(async ({h, open, edit}) => {
    const panel = await open(), first = await edit(panel);
    fillObserved(first);
    selectPair(first);
    await submit(first);
    const next = await edit(panel);
    fillObserved(next);
    assert.ok(byName(next, "packet_member").every(box => !box.checked));
    change(byName(next, "packet_member")[1], true);
    fill(next, {packet_start: "2026-06-22", packet_end: "2026-06-24"});
    await submit(next);
    const packets = h.posts.map(([, {values}]) => values.packet);
    assert.deepEqual(packets.map(packet => packet.members.map(m => m.position)), [[2, 6], [4]]);
    assert.deepEqual(packets.map(p => [p.starts_on, p.ends_on, p.packets_per_dose]),
      [["2026-06-21", "2026-06-21", 1], ["2026-06-22", "2026-06-24", null]]);
    assert.match(content(panel), /同じ包　合成錠D 10mg[^／]*包数不明.*2026-06-22 〜 2026-06-24/s);
  });
  await packetCase(async ({h, data, open, edit}) => {
    const panel = await open({}), form = await edit(panel);
    fillObserved(form);
    const detail = packetDetail(form), members = byName(form, "packet_member");
    const all = find(detail, n => n.tagName === "button" && n.textContent.includes("すべて選ぶ"));
    change(byName(form, "target")[1], false);
    all.click();
    assert.deepEqual(members.map(m => m.checked), [true, false, true]);
    assert.ok(members[1].parentNode.hidden);
    assert.match(all.textContent, /2剤/);
    fill(form, {packet_start: "2026-06-20", packet_end: "2026-06-23", packets_per_dose: "2"});
    change(members[2], false);
    for (const key of ["packet_start", "packet_end", "packets_per_dose"]) assert.equal(byName(form, key)[0].value, "");
    assert.match(content(form), /期間と包数を消しました/);
    all.click();
    fill(form, {packet_start: "2026-06-24", packets_per_dose: "1"});
    change(byName(form, "target")[1], true);
    assert.ok(members.every(m => !m.checked));
    for (const [key, value, hidden] of [["source", "family", true], ["result", "empty", true], ["result", "unclear", true],
      ["timing", "unknown", true], ["timing", "prn", true], ["timing", "noon", false], ["day", "", true],
      ["day", "2999-01-01", true], ["time", "12:00", false], ["place_kind", "bag", false], ["place", "施設の薬箱", false],
      ["place", "未観察", true], ["starts_on", "2026-06-19", false], ["ends_on", "2026-06-27", false],
      ["visit", "5", false], ["target", false, false], ["unidentified", true, true]]) {
      fillObserved(form);
      selectPair(form);
      fill(form, {[key]: value});
      assert.equal(detail.hidden, hidden, key);
      assert.ok(members.every(m => !m.checked), key);
      for (const name of ["packet_start", "packet_end", "packets_per_dose"]) assert.equal(byName(form, name)[0].value, "", key);
      fill(form, {unidentified: false, time: ""});
    }
    fillObserved(form);
    selectPair(form);
    fill(form, {source: "family", place: "合成施設", starts_on: "", ends_on: "", day: "", timing: "unknown"});
    await submit(form);
    assert.equal(h.posts.length, 1);
    assert.ok(!("packet" in h.posts[0][1].values));
    assert.equal(h.reviews.length, 1);
    const empty = await edit(panel);
    fillObserved(empty);
    fill(empty, {result: "empty"});
    await submit(empty);
    assert.ok(!("packet" in h.posts[1][1].values));
    const regular = await edit(panel);
    fillObserved(regular);
    assert.equal(packetDetail(regular).open, false);
    await submit(regular);
    assert.equal(h.reviews.length, 3);
    assert.ok(!("packet" in h.posts[2][1].values));
    for (const t of data.targets) delete t.instruction_version;
    const legacy = await edit(await open());
    fillObserved(legacy);
    assert.equal(packetDetail(legacy), undefined);
    await submit(legacy);
    assert.ok(!("packet" in h.posts[3][1].values));
  });
}

async function packetCorrections() {
  await packetCase(async ({h, data, pair, open, edit}) => {
    const panel = await open(), form = await edit(panel);
    fillObserved(form);
    selectPair(form);
    await submit(form);
    const amend = await edit(panel, "この観察を訂正");
    fill(amend, {source: "family", reason: "合成の情報源訂正"});
    assert.ok(packetDetail(amend).hidden);
    await submit(amend);
    assert.equal(h.posts.length, 1, "hiding the packet cannot erase it");
    assert.equal(document.activeElement.name, "remove_packet");
    fill(amend, {remove_packet: true});
    await submit(amend);
    assert.equal(h.posts[1][1].values.packet, null);
    assert.ok(h.reviews[1].fields.some(([key, text]) => key === "同じ包" && text === "記録を解除"));
    assert.match(content(panel), /訂正後・第2版.*家族の申告.*訂正前.*合成錠B 5mg.*1包／回/s);
    assert.deepEqual(data.items[1].packet.members, pair.members);
  });
  await packetCase(async ({h, data, open, edit}) => {
    const panel = await open(), form = await edit(panel);
    fillObserved(form);
    selectPair(form);
    await submit(form);
    data.visits[0].version++;
    const mismatched = await open();
    find(mismatched, n => n.tagName === "button" && n.textContent === "この観察を訂正").onclick();
    await settle();
    assert.match(content(mismatched), /担当する訪問を確認できません/);
    assert.equal(packetDetail(mismatched), undefined);
    const later = await edit(await open({}), "この観察を訂正");
    assert.ok(byName(later, "packet_member").every(m => !m.checked));
    assert.equal(byName(later, "packet_start")[0].value, "");
    fill(later, {reason: "合成の訪問版変更"});
    await submit(later);
    assert.equal(h.posts.length, 1);
    data.visits[0].version--;
    data.targets[0].instruction_version++;
    data.items[0].targets[0].stale = data.items[0].stale = true;
    const stalePanel = await open(), stale = await edit(stalePanel, "この観察を訂正");
    assert.match(content(stalePanel), /変更前の記録.*合成錠B 5mg.*1包／回/s);
    assert.equal(byName(stale, "target")[0].checked, false);
    assert.ok(byName(stale, "packet_member").every(m => !m.checked));
    fill(stale, {reason: "合成の指示版変更"});
    await submit(stale);
    assert.equal(h.posts.length, 1);
  });
  await packetCase(async ({h, data, open, edit}) => {
    const form = await edit(await open());
    fillObserved(form);
    selectPair(form);
    await submit(form);
    // An older read omitted the packet. A newer server rejects an implicit erasure on correction.
    const stored = data.items[0];
    h.answers[route] = {...data, items: [{...stored, packet: undefined}],
      targets: data.targets.map(({instruction_version, ...target}) => target)};
    const correction = await edit(await open(), "この観察を訂正");
    assert.equal(packetDetail(correction), undefined);
    fill(correction, {reason: "合成の旧画面からの訂正"});
    h.writes[save] = () => ({ok: false, status: 400, data: {error: "stale_client"}});
    await submit(correction);
    assert.ok(!("packet" in h.posts[1][1].values));
    assert.equal(h.posts[1][1].supersedes, stored.observation_id);
    assert.match(content(correction), /画面を更新する/);
    await submit(correction);
    assert.equal(h.posts.length, 2);
    assert.equal(stored.packet.packets_per_dose, 1);
  });
}
async function packetFailures() {
  await packetCase(async ({h, pair, open, edit}) => {
    const form = await edit(await open());
    fillObserved(form);
    fill(form, {packet_start: "2026-06-20"});
    await submit(form);
    assert.equal(document.activeElement.name, "packet_member");
    selectPair(form);
    for (const [key, value] of [["packet_start", "2026-06-19"], ["packet_end", "2026-06-27"], ["packet_end", "2026-06-20"],
      ["packets_per_dose", "0"], ["packets_per_dose", "21"], ["packets_per_dose", "1.5"], ["packets_per_dose", "1e1"]]) {
      fill(form, {packet_start: "2026-06-21", packet_end: "", [key]: value});
      await submit(form);
      assert.equal(document.activeElement.name, key);
      assert.equal(document.activeElement.getAttribute("aria-invalid"), "true");
    }
    assert.equal(h.reviews.length, 0);
    assert.equal(h.posts.length, 0);
    h.writes[save] = () => ({ok: false, status: 400, data: {error: "invalid_fields", fields: ["packet"]}});
    fill(form, {packets_per_dose: "１"});
    await submit(form);
    assert.match(content(form), /包の内訳を保存できません/);
    await submit(form);
    assert.deepEqual(h.posts[0][1].values.packet, pair);
    assert.deepEqual(h.posts[1], h.posts[0], "a deliberate retry of the same request keeps the receipt key and exact packet");
    fill(form, {packets_per_dose: "20"});
    h.writes[save] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    await submit(form);
    assert.notEqual(h.posts[2][1].request_key, h.posts[1][1].request_key);
    assert.equal(h.posts[2][1].values.packet.packets_per_dose, 20);
    assert.match(content(form), /画面を更新する/);
    await submit(form);
    assert.equal(h.posts.length, 3, "read back a conflict instead of falling back to an ordinary observation");
  });
  for (const error of ["outcome_unknown", "missing_packet"]) {
    await packetCase(async ({h, record, data, open, edit}) => {
      const panel = await open(), form = await edit(panel);
      fillObserved(form);
      selectPair(form);
      h.writes[save] = body => {
        if (error === "outcome_unknown") return {unknown: true};
        const result = record(body);
        data.items[0].packet = null;
        return result;
      };
      await submit(form);
      assert.doesNotMatch(content(panel), /保存しました/);
      assert.match(content(panel), /画面を更新/);
      await submit(form);
      assert.equal(h.posts.length, 1);
      assert.ok(h.posts[0][1].values.packet);
    });
  }
}
async function packetOwnership() {
  for (const change of ["patient", "operator", "visit", "version", "scope"]) {
    await packetCase(async ({h, visit, open, edit}) => {
      const form = await edit(await open());
      fillObserved(form);
      selectPair(form);
      h.review(() => {
        if (change === "patient") h.model.patient++;
        if (change === "operator") h.model.actor++;
        if (change === "visit") visit.visit_id++;
        if (change === "version") visit.version++;
        if (change === "scope") fill(form, {source: "family"});
        return true;
      });
      await submit(form);
      assert.equal(h.posts.length, 0, change);
    });
  }
}

// The stub DOM does not inherit :disabled from a fieldset, including the submit lock.
async function focusDraft(form) {
  const matches = form.matches.bind(form), query = form.querySelectorAll.bind(form), selector = run("draftSelector");
  const controls = query("input, select").filter(f => f.type !== "checkbox" || f.dataset.draftChoice);
  form.matches = s => s === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : matches(s);
  form.querySelectorAll = s => s === selector ? controls : query(s);
  for (const field of controls) {
    const match = field.matches.bind(field);
    field.matches = s => {
      if (s !== ":disabled") return match(s);
      for (let node = field; node && node !== form; node = node.parentNode) {
        if ((node === field || node.tagName === "fieldset") && node.disabled) return true;
      }
      return false;
    };
    field.hasAttribute = name => field.getAttribute(name) !== null;
    if (field.tagName !== "select") Object.defineProperty(field, "options", {value: undefined});
    else for (const option of field.options) {
      const match = option.matches.bind(option);
      option.matches = s => s === ":enabled" ? !option.disabled : match(s);
    }
  }
  controls[0].dispatchEvent(new StubEvent("focusin", {bubbles: true}));
  await settle();
  return form;
}

const hour = 60 * 60 * 1000, day = 24 * hour;
async function draftCase(check, prepare, openPanel) {
  const crypto = sandbox.crypto, clock = run("Date"), originalNow = clock.now;
  let now = Date.UTC(2026, 11, 26), expires = now + 2 * hour;
  const advance = ms => {now += ms;};
  try {
    clock.now = () => now;
    sandbox.crypto = {subtle: {digest: async (_, bytes) => require("node:crypto").createHash("sha256").update(bytes).digest()}};
    await packetCase(async ({h, open, edit, record, data}) => {
      let serial = 0, previousSave;
      const revision = () => (++serial).toString(16).padStart(64, "0");
      const draft = {value: null, version: revision()}, replies = new Map();
      const writes = () => h.posts.filter(([op]) => op.endsWith(save)).map(([, body]) => body);
      const ops = () => h.posts.filter(([op]) => op.endsWith("editor-draft")).map(([, body]) => body.op);
      h.writes["editor-draft"] = body => {
        if (now >= expires) {
          Object.assign(draft, {value: null, version: revision()});
          previousSave = undefined;
          expires = now + 2 * hour;
        }
        if (body.op !== "read") {
          // Store.apply acknowledges a repeated save of exactly the same
          // revision and value, without changing the version or expiry.
          if (body.op === "save" && body.version === previousSave && body.value === draft.value)
            return {ok: true, data: {...draft}};
          if (body.version !== draft.version) return {ok: false, status: 409};
          previousSave = body.op === "save" ? body.version : undefined;
          Object.assign(draft, {value: body.value ?? null, version: revision()});
          expires = now + 2 * hour;
        }
        return {ok: true, data: {...draft}};
      };
      h.writes[save] = body => {
        // homecare_write_requests.once checks a stored reply before the stricter age limit for unused keys.
        const key = body.request_key, prior = replies.get(key);
        if (prior && now - prior.at <= day) {
          assert.deepEqual(body, prior.body, "a receipt cannot be reused for different observations");
          return prior.reply;
        }
        const age = now - Number(key.slice(0, 13));
        if (age >= day - 5 * 60000 || age < -5 * 60000)
          return {ok: false, status: 400, data: {error: "invalid_fields", fields: ["request_key"]}};
        const reply = record(body);
        replies.set(key, {at: now, reply, body});
        return reply;
      };
      const options = prepare?.(data, record);
      const fresh = async () => {
        const panel = openPanel ? await openPanel(h, data) : await open(options);
        const form = await focusDraft(await edit(panel, options?.observation ? "この観察を訂正" : undefined));
        return {panel, form};
      };
      const restore = async () => {
        const {form} = await fresh();
        const recover = button(form, "下書きを復元");
        assert.ok(recover && !recover.disabled && !recover.hidden, content(form));
        await recover.onclick();
        return form;
      };
      const flush = async form => {
        form.dispatchEvent(new StubEvent("focusout"));
        await settle();
      };
      const {panel, form} = await fresh();
      if (!prepare) {
        fillObserved(form);
        selectPair(form);
      }
      await check({h, data, form, panel, draft, fresh, restore, flush, writes, ops, advance});
    });
  } finally {sandbox.crypto = crypto; clock.now = originalNow;}
}

async function expiredDraft() {
  await draftCase(async ({h, form, draft, flush, writes}) => {
    await flush(form);
    const original = JSON.parse(draft.value).request_key;
    h.writes[save] = () => ({ok: false, status: 400, data: {error: "invalid_fields", fields: ["request_key"]}});
    await submit(form);
    assert.equal(button(form, "履歴を確認して再開"), null, "a fresh refused key is not an expired draft");
    await submit(form);
    assert.deepEqual(writes().map(body => body.request_key), [original, original]);
  });
  for (const edit of ["", "before", "after"]) {
    await draftCase(async ({h, data, form, panel, draft, flush, restore, writes, advance}) => {
      fill(form, {source: "family"});
      await flush(form);
      const original = JSON.parse(draft.value).request_key;
      advance(day);
      if (edit === "before") {
        fill(form, {note: "翌日の補足"});
        await flush(form);
      }
      await submit(form);
      if (edit === "before") assert.ok(writes()[0].request_key.startsWith(original + "_"));
      else assert.equal(writes()[0].request_key, original);
      assert.equal(data.items.length, 0);
      assert.ok(button(form, "履歴を確認して再開"));
      if (edit === "after") {
        fill(form, {note: "翌日の補足"});
        await flush(form); // The server has already retired the two-hour draft.
        await togglePanel(panel, false);
        await togglePanel(panel, true);
        assert.equal(button(form, "履歴を確認して再開"), null, "a changed payload needs its own refusal");
        await submit(form);
        assert.equal(h.reviews.at(-1).accept, "新しい観察を記録");
        assert.ok(writes()[1].request_key.startsWith(original + "_"));
        assert.ok(button(form, "履歴を確認して再開"));
        assert.equal(data.items.length, 0);
      }
      const refusals = edit === "after" ? 2 : 1;
      h.answers[route] = () => {throw new Error("合成の取得失敗");};
      await submit(form);
      assert.equal(h.reviews.length, refusals);
      assert.equal(writes().length, refusals);
      h.answers[route] = data;
      h.review(() => false);
      await submit(form);
      assert.equal(h.reviews.at(-1).accept, "未登録を確認して再開");
      assert.equal(draft.value, null, "returning from history must not issue a new key");
      assert.match(content(form), /一時保存した下書きが見つかりません/);
      h.review(() => true);
      await submit(form);
      assert.equal(writes().length, refusals, "restarting saves only the draft");
      const next = JSON.parse(draft.value).request_key;
      assert.notEqual(next, original);
      assert.equal(byName(form, "source")[0].value, "family");
      assert.equal(byName(form, "note")[0].value, edit ? "翌日の補足" : "");
      const send = h.writes[save];
      if (edit) h.writes[save] = body => {send(body); return {unknown: true};};
      await submit(form);
      assert.equal(writes()[refusals].request_key, next);
      assert.equal(data.items[0].source, "family");
      assert.equal(data.items[0].note, edit ? "翌日の補足" : "");
      if (edit) {
        await submit(form);
        assert.equal(writes().length, refusals + 1, "an uncertain submission stays locked");
        h.writes[save] = send;
        await submit(await restore());
        assert.deepEqual(writes()[refusals + 1], writes()[refusals]);
      }
      assert.equal(data.items.length, 1);
      assert.equal(draft.value, null);
    });
  }
}

async function expiredConcurrentDraft() {
  await draftCase(async ({h, form, draft, flush, writes, advance}) => {
    await flush(form);
    advance(day);
    await submit(form);
    h.review(() => {h.model.actor++; return true;});
    await submit(form);
    assert.equal(draft.value, null, "a changed operator cannot restart a previous operator's draft");
    assert.equal(writes().length, 1);
  });
  for (const retained of [true, false]) {
    await draftCase(async ({h, data, form, panel, flush, restore, writes, advance}) => {
      await flush(form);
      const other = await restore(), send = h.writes[save];
      if (retained) advance(day - 5 * 60000 - 1);
      h.writes[save] = body => {send(body); return {unknown: true};};
      await submit(other);
      h.writes[save] = send;
      advance(retained ? hour : day + 1);
      await submit(form);
      assert.deepEqual(writes()[1], writes()[0]);
      assert.equal(data.items.length, 1);
      if (retained) {
        assert.match(content(panel), /保存しました。 観察 1 ・ 第1版/);
        assert.match(content(panel), /下書きの削除を確認できません/);
        assert.equal(button(form, "履歴を確認して再開"), null);
        return;
      }
      assert.ok(button(form, "履歴を確認して再開"));
      h.review(() => false);
      await submit(form);
      assert.match(content(h.reviews.at(-1).controls[0]), /この訪問の観察履歴.*合成錠B.*観察 1/s);
      assert.doesNotMatch(content(panel), /現時点の確認記録はありません/);
      assert.match(content(panel), /観察 1 ・ 第1版/);
      assert.equal(writes().length, 2, "a pruned reply must not cause a fresh observation");
    });
  }
  for (const identical of [true, false]) await draftCase(async ({h, data, form, draft, flush, restore, writes, advance}) => {
    await flush(form);
    const second = await restore();
    if (!identical) {
      fill(second, {note: "合成の別の補足"});
      await flush(second);
    }
    advance(day - 5 * 60000);
    await submit(form);
    await submit(second);
    let approve;
    h.review(() => new Promise(resolve => {approve = resolve;}));
    const first = submit(form);
    await settle();
    h.review(() => true);
    await submit(second);
    const winner = {...draft};
    approve(true);
    await first;
    assert.deepEqual(draft, winner);
    assert.equal(writes().length, 2);
    if (identical) {
      assert.match(content(form), /入力を残して再開しました/);
      const send = h.writes[save];
      h.writes[save] = body => {send(body); return {unknown: true};};
      await submit(form);
      h.writes[save] = send;
    } else assert.match(content(form), /下書きの状態を確認できません/);
    await submit(await restore());
    assert.equal(writes()[2].request_key, JSON.parse(winner.value).request_key);
    if (identical) assert.deepEqual(writes()[3], writes()[2]);
    assert.equal(data.items.length, 1);
  });
}

async function staggeredRestart(delay) {
  await draftCase(async ({h, data, form, draft, flush, restore, writes, advance}) => {
    await flush(form);
    const other = await restore();
    advance(day - 5 * 60000);
    await submit(form);
    await submit(other);
    assert.deepEqual(writes()[0], writes()[1]);
    await submit(form);
    const first = JSON.parse(draft.value).request_key;
    advance(delay); // Even the first tab's replacement draft is gone.
    await submit(other);
    assert.equal(writes().length, 2);
    assert.equal(data.items.length, 0);
    assert.equal(h.reviews.filter(r => r.accept === "未登録を確認して再開").length, 2);
    const second = JSON.parse(draft.value).request_key;
    const send = h.writes[save];
    h.writes[save] = body => {send(body); return {unknown: true};};
    await submit(form);
    h.writes[save] = send;
    advance(1); // At the boundary, the stored reply must still win.
    await submit(other);
    assert.equal(data.items.length, 1, "two empty history reviews must converge even across draft expiry");
    assert.notEqual(first, writes()[0].request_key);
    assert.equal(first, second);
    assert.equal(writes()[2].request_key, first);
    assert.deepEqual(writes()[3], writes()[2]);
  });
}

async function restartOtherVisit() {
  for (const resume of ["same", "restore", "before-review"]) {
    await draftCase(async ({h, data, form, draft, flush, restore, writes, advance}) => {
      fillObserved(form);
      selectPair(form);
      await flush(form);
      const other = await restore(), send = h.writes[save];
      advance(day - 6 * 60000);
      h.writes[save] = body => {send(body); return {unknown: true};};
      await submit(other);
      h.writes[save] = send;
      fill(form, {visit: "5"});
      selectPair(form);
      advance(60000);
      await submit(form);
      assert.ok(button(form, "履歴を確認して再開"));
      assert.equal(writes()[1].values.visit_id, 5);
      if (resume !== "before-review") {
        await submit(form);
        assert.equal(h.reviews.at(-1).accept, "未登録を確認して再開");
        assert.equal(writes().length, 2);
        const renewed = JSON.parse(draft.value).request_key;
        assert.notEqual(renewed, writes()[1].request_key);
        if (resume === "restore") {
          form = await restore();
          fill(form, {note: "合成の補足"});
          await flush(form);
          form = await restore();
          fill(form, {note: ""});
          await flush(form);
          assert.equal(JSON.parse(draft.value).request_key, renewed);
        }
      }
      fill(form, {visit: "3"});
      selectPair(form, "１");
      await flush(form);
      if (resume === "restore") form = await restore();
      await submit(form);
      assert.equal(data.items.length, 1, resume);
      assert.deepEqual(writes()[2], writes()[0], "visit 3 still has a stored answer");
      assert.equal(h.reviews.at(-1).accept, "新しい観察を記録");
    }, () => ({}));
  }
}

async function packetRetryEdits() {
  for (const edit of ["undo", "restore-again", "whitespace", "width", "one-day", "changed"]) {
    await draftCase(async ({h, data, form, draft, flush, restore, writes}) => {
      await flush(form);
      const saveOnce = h.writes[save];
      h.writes[save] = body => {saveOnce(body); return {unknown: true};};
      await submit(form);
      let resumed = await restore();
      if (edit === "undo" || edit === "restore-again") {
        fill(resumed, {note: "合成の補足"});
        await flush(resumed);
        if (edit === "restore-again") resumed = await restore();
        fill(resumed, {note: ""});
      } else if (edit === "whitespace") fill(resumed, {note: "　", place: "　" + observation.place + " "});
      else if (edit === "one-day") fill(resumed, {packet_end: "2026-06-21"});
      else fill(resumed, {packets_per_dose: edit === "width" ? "１" : "2"});
      await flush(resumed);
      const stored = JSON.parse(draft.value);
      assert.deepEqual(Object.keys(stored).sort(), ["entries", "request_key"]);
      assert.match(stored.request_key, /^[0-9]{13}-[a-zA-Z0-9_-]{16,106}$/);
      assert.doesNotMatch(draft.value, /合成の補足/);
      h.writes[save] = saveOnce;
      await submit(await restore());
      const [first, second] = writes();
      assert.equal(second.request_key, stored.request_key);
      if (edit === "changed") {
        assert.notEqual(second.request_key, first.request_key);
        assert.equal(data.items[0].packet.packets_per_dose, 2);
        assert.equal(data.items.length, 2);
      } else {
        assert.deepEqual(second, first, edit);
        assert.equal(data.items.length, 1, edit);
      }
    });
  }
}

async function concurrentReceipt() {
  await draftCase(async ({h, data, form, draft, flush, restore, writes}) => {
    const saveOnce = h.writes[save];
    h.writes[save] = body => {saveOnce(body); return {unknown: true};};
    // A stays open. B restores A's draft and commits it, but loses the reply.
    await flush(form);
    await submit(await restore());
    const first = writes()[0];
    const keys = [];
    for (const note of ["合成の仮入力", "別の合成入力", "合成の仮入力", ""]) {
      fill(form, {note});
      await flush(form);
      const key = JSON.parse(draft.value).request_key;
      keys.push(key);
      if (note) assert.notEqual(key, first.request_key);
      else assert.doesNotMatch(draft.value, /合成の仮入力|別の合成入力/);
    }
    h.writes[save] = saveOnce;
    await submit(await restore());
    assert.deepEqual(writes()[1], first);
    assert.equal(keys[0], keys[2]);
    assert.notEqual(keys[0], keys[1]);
    assert.equal(data.items.length, 1);
  });
}

async function withoutSubtleCrypto() {
  const crypto = sandbox.crypto;
  try {
    sandbox.crypto = {};
    await packetCase(async ({h, open, edit}) => {
      const panel = await open(), form = await edit(panel);
      fillObserved(form);
      selectPair(form);
      h.writes[save] = () => ({unknown: true});
      await submit(form);
      assert.equal(h.posts.length, 1);
      assert.match(h.posts[0][1].request_key, /^[0-9]{13}-synthetic-observation-1$/);
      assert.equal(byName(form, "packets_per_dose")[0].value, "1");
      assert.ok(sandbox.hasEditors(panel));
      assert.match(content(form), /画面を更新する/);
    });
  } finally {sandbox.crypto = crypto;}
}

async function repeatedReceipt() {
  await draftCase(async ({h, data, form, draft, flush, restore, writes}) => {
    const saveOnce = h.writes[save];
    h.writes[save] = body => {saveOnce(body); return {unknown: true};};
    await flush(form);
    await submit(form);
    for (const count of ["2", "3", "２", "１"]) {
      const other = await restore();
      fill(other, {packets_per_dose: count});
      await flush(other);
      assert.match(JSON.parse(draft.value).request_key, /^[0-9]{13}-[a-zA-Z0-9_-]{16,106}$/);
      await submit(await restore());
    }
    const [a, b, c, againB, againA] = writes();
    assert.equal(new Set([a.request_key, b.request_key, c.request_key]).size, 3);
    assert.deepEqual(againB, b);
    assert.deepEqual(againA, a);
    assert.equal(data.items.length, 3);
  });
  // Finish calculating the receipt after another input or a change of owner.
  // The old request must not be sent with the newer draft's key or entries.
  for (const next of ["edit", "actor"]) {
    await draftCase(async ({h, form, draft, flush, restore, ops}) => {
      await flush(form);
      const resumed = await restore(), saved = {...draft}, digest = sandbox.draftDigest;
      let release;
      try {
        sandbox.draftDigest = value => {
          sandbox.draftDigest = digest;
          return new Promise(resolve => {release = () => resolve(digest(value));});
        };
        fill(resumed, {note: "合成の仮入力"});
        await flush(resumed);
        if (next === "actor") h.model.actor++;
        else fill(resumed, {note: "合成の新しい入力"});
        release();
        await settle();
        assert.deepEqual(draft, saved);
        if (next === "edit") {
          await flush(resumed);
          assert.match(draft.value, /合成の新しい入力/);
          assert.doesNotMatch(draft.value, /合成の仮入力/);
        }
        assert.equal(ops().filter(op => op === "save").length, next === "edit" ? 2 : 1);
      } finally {sandbox.draftDigest = digest;}
    });
  }
}

async function ordinaryTargetDraft() {
  for (const residual of [true, false]) {
    await draftCase(async ({h, form, draft, flush, restore, writes, data}) => {
      assert.equal(packetDetail(form), undefined);
      assert.deepEqual(byName(form, "target").map(t => t.checked), [true, false]);
      fill(form, {...observation, source: "family"});
      await flush(form);
      const saveOnce = h.writes[save];
      h.writes[save] = body => {saveOnce(body); return {unknown: true};};
      await submit(form);
      const other = await restore();
      change(byName(other, "target")[0], false);
      change(byName(other, "target")[1], true);
      await flush(other);
      const resumed = await restore();
      assert.deepEqual(byName(resumed, "target").map(t => t.checked), [false, true]);
      await submit(resumed);
      const [first, second] = writes();
      assert.notEqual(second.request_key, first.request_key);
      assert.equal(second.values.targets[0].digest, data.targets[1].digest);
      assert.equal(second.request_key, JSON.parse(draft.value).request_key);
      const unknown = await restore();
      change(byName(unknown, "target")[1], false);
      fill(unknown, {unidentified: true});
      await flush(unknown);
      const final = await restore();
      assert.ok(byName(final, "unidentified")[0].checked);
      assert.ok(byName(final, "target").every(t => !t.checked));
      await submit(final);
      assert.deepEqual(writes()[2].values.targets, []);
      assert.notEqual(writes()[2].request_key, second.request_key);
    }, data => {
      if (residual) {
        const first = data.targets.at(-1);
        data.targets.splice(0, data.targets.length, first, {...first, item_key: 2, digest: "2".repeat(64)});
        return {visit: data.visits[0], target: {item_key: 1, version: 1}};
      }
      data.targets.splice(2);
      for (const t of data.targets) delete t.instruction_version;
      return {visit: data.visits[0], target: {prescription_id: 7, version: 4, position: 2}};
    });
  }
}

async function packetSubmissionDraft() {
  await draftCase(async ({h, form, panel, draft, fresh, flush, ops}) => {
    await flush(form);
    assert.ok(draft.value);
    const apply = h.writes["editor-draft"];
    let finish;
    h.writes["editor-draft"] = body => body.op !== "drop" ? apply(body) :
      new Promise(resolve => {finish = () => resolve(apply(body));});
    const saving = submit(form);
    await settle();
    assert.equal(ops().at(-1), "drop");
    assert.equal(h.reads.length, 1, "keep the owner mounted until deletion is acknowledged");
    assert.equal(panel.querySelector("form"), form);
    finish();
    await saving;
    assert.equal(draft.value, null);
    assert.equal(button((await fresh()).form, "下書きを復元"), null);
  });
  for (const failure of ["lost", "drop"]) {
    await draftCase(async ({h, data, panel, form, flush, restore, writes}) => {
      await flush(form);
      const saveOnce = h.writes[save], apply = h.writes["editor-draft"];
      if (failure === "lost") h.writes[save] = body => {saveOnce(body); return {unknown: true};};
      else h.writes["editor-draft"] = body => body.op === "drop" ? {ok: false, status: 503} : apply(body);
      await submit(form);
      assert.equal(writes().length, 1);
      if (failure === "drop") assert.match(content(panel), /下書きの削除を確認できません/);
      else assert.doesNotMatch(content(panel), /未登録|保存しました/);
      h.writes[save] = saveOnce;
      h.writes["editor-draft"] = apply;
      const resumed = await restore();
      assert.match(content(resumed), /同じ観察が履歴にないか確認/);
      assert.equal(byName(resumed, "packets_per_dose")[0].value, "1");
      await submit(resumed);
      assert.deepEqual(writes()[1], writes()[0], failure);
      assert.equal(data.items.length, 1, failure);
    });
  }
  await draftCase(async ({h, form, draft, flush, restore}) => {
    await flush(form);
    const saveOnce = h.writes[save];
    let answer;
    h.writes[save] = body => new Promise(resolve => {answer = () => resolve(saveOnce(body));});
    const saving = submit(form);
    await settle();
    const other = await restore();
    fill(other, {packets_per_dose: "2"});
    await flush(other);
    const newer = {...draft};
    answer();
    await saving;
    assert.deepEqual(draft, newer, "an older receipt cannot retire another tab's edit");
    assert.equal(byName(await restore(), "packets_per_dose")[0].value, "2");
  });
  await draftCase(async ({h, form, draft, flush, restore, writes}) => {
    await flush(form);
    // An explicitly chosen pre-upgrade draft still restores. Its next submission
    // must be recoverable, while a correction gets a different receipt.
    draft.value = JSON.stringify(JSON.parse(draft.value).entries);
    const legacy = await restore();
    await flush(legacy);
    h.writes[save] = () => ({unknown: true});
    await submit(legacy);
    const resumed = await restore();
    await submit(resumed);
    assert.deepEqual(writes()[1], writes()[0]);
    const changed = await restore();
    fill(changed, {packets_per_dose: "2"});
    await submit(changed);
    assert.notEqual(writes()[2].request_key, writes()[0].request_key);
  });
}

async function packetSiblingReadBack() {
  for (const scenario of ["match", "missing", "collapsed", "out-of-order"]) {
    await packetCase(async ({h, data, open, edit, record}) => {
      const missing = scenario === "missing" || scenario === "out-of-order";
      const panel = await open(), original = await edit(panel);
      fillObserved(original);
      selectPair(original);
      await submit(original);
      const next = await edit(panel);
      fillObserved(next);
      change(byName(next, "packet_member")[1], true);
      fill(next, {packet_start: "2026-06-21", packets_per_dose: "1", note: "合成の別包"});
      const correction = await edit(panel, "この観察を訂正");
      fill(correction, {packets_per_dose: "2", reason: "合成の数え直し"});
      h.writes[save] = body => {
        const result = record(body);
        if (missing && body.supersedes) data.items[0].packet = null;
        return result;
      };
      const notes = byName(next, "note")[0];
      notes.focus();
      const reads = h.reads.length;
      let finish;
      if (scenario === "out-of-order" || scenario === "collapsed") {
        h.answers[route] = () => new Promise(resolve => {finish = () => resolve(data);});
      }
      const saving = submit(correction);
      await settle();
      assert.equal(h.reads.length, reads + 1);
      if (scenario === "collapsed") {
        panel.open = false;
        await panel.ontoggle();
        finish();
        await saving;
        h.answers[route] = data;
        panel.open = true;
        await panel.ontoggle();
        assert.equal(h.reads.length, reads + 2);
      } else if (scenario === "out-of-order") {
        h.answers[route] = data;
        await submit(next);
        finish();
        await saving;
        const status = find(panel, n => n.getAttribute("role") === "status" && content(n).includes("保存後の記録"));
        assert.match(content(status), /保存後の記録を確認できません.*合成錠B.*合成錠E.*2包／回.*保存しました.*合成錠D 10mg.*1包／回/s);
        return;
      } else await saving;
      assert.equal(document.activeElement, notes);
      assert.equal(panel.querySelector("form"), next);
      assert.equal(notes.value, "合成の別包");
      assert.deepEqual(byName(next, "packet_member").map(t => t.checked), [false, true, false]);
      if (missing) {
        assert.match(content(panel), /保存後の記録を確認できません/);
        assert.doesNotMatch(content(panel), /保存しました/);
      } else assert.match(content(panel), /訂正後・第2版.*2包／回.*訂正前.*1包／回/s);
      await submit(next);
      assert.deepEqual(h.posts[2][1].values.packet.members.map(m => m.position), [4]);
      assert.match(content(panel), /同じ包　合成錠D 10mg.*1包／回/s);
      if (missing) assert.match(content(panel), /保存後の記録を確認できません/);
    });
  }
}

function delayFirstDraft(h) {
  const apply = h.writes["editor-draft"];
  let answer;
  h.writes["editor-draft"] = body => {
    const reply = apply(body);
    if (body.op !== "save" || answer) return reply;
    return new Promise(resolve => {answer = () => resolve(reply);});
  };
  return () => answer();
}

async function lockedSubmissionDraft() {
  for (const scenario of ["open", "collapsed", "before-toggle", "read-only", "other-tab"]) {
    await draftCase(async ({h, data, form, panel, draft, flush, restore, writes, ops}) => {
      const answer = delayFirstDraft(h);
      await flush(form);
      assert.match(draft.value, /direct/);
      fill(form, {source: "family"});
      await flush(form);
      h.writes[save] = () => ({unknown: true});
      await submit(form);
      const source = byName(form, "source")[0];
      assert.ok(source.matches(":disabled"));
      assert.match(content(form), /画面を更新する/);
      assert.equal(writes()[0].values.source, "family");
      assert.equal(data.items.length, 0);
      if (scenario !== "open") {
        panel.open = false;
        if (scenario !== "before-toggle") await panel.ontoggle();
      }
      const note = byName(form, "note")[0];
      if (scenario === "collapsed") {
        // A protected field is neither a new edit nor part of the submitted snapshot.
        note.disabled = true;
        change(note, "合成の保護欄");
      }
      if (scenario === "read-only") h.model.readOnly = true;
      answer();
      await settle();
      if (scenario === "before-toggle") await panel.ontoggle();
      if (!panel.open) {
        assert.deepEqual(ops(), ["read", "save"]);
        if (scenario === "other-tab") {
          const other = await restore();
          fill(other, {source: "self", note: "合成の別画面"});
          await flush(other);
        }
        panel.open = true;
        await panel.ontoggle();
        h.flush();
        await settle();
      }
      assert.ok(source.matches(":disabled"), "a lost reply must leave the submitted controls locked");
      await submit(form);
      assert.equal(writes().length, 1);
      if (scenario === "read-only") return assert.deepEqual(ops(), ["read", "save"]);
      if (scenario === "other-tab") {
        assert.match(content(form), /下書きの状態を確認できません/);
        assert.match(draft.value, /合成の別画面/);
        return;
      }
      assert.deepEqual(ops(), ["read", "save", "save"]);
      assert.equal(JSON.parse(draft.value).request_key, writes()[0].request_key);
      if (scenario === "collapsed") assert.ok(note.disabled);
      assert.doesNotMatch(draft.value, /合成の保護欄/);
      const resumed = await restore();
      assert.equal(byName(resumed, "source")[0].value, "family");
      assert.equal(byName(resumed, "packets_per_dose")[0].value, "");
      assert.ok(byName(resumed, "packet_member").every(box => !box.checked));
    });
  }
}

async function packetCollapsedDraft() {
  for (const change of ["reopen", "patient", "actor", "before-toggle", "other-tab"]) {
    await draftCase(async ({h, form, panel, flush, restore, ops, draft}) => {
      const answer = delayFirstDraft(h);
      await flush(form);
      fill(form, {source: "family"});
      const early = change === "before-toggle" || change === "other-tab";
      if (early) await flush(form); // Focus leaves the form before the disclosure toggles.
      panel.open = false;
      if (early) {
        answer();
        await settle();
        assert.deepEqual(ops(), ["read", "save"], "no writes while collapsed");
      }
      await panel.ontoggle();
      const moved = change === "patient" || change === "actor";
      if (moved) h.model[change]++;
      if (!early) {
        answer();
        await settle();
      }
      if (change === "other-tab") {
        const other = await restore();
        fill(other, {source: "self", note: "合成の別画面"});
        await flush(other);
      }
      const saved = {...draft};
      panel.open = true;
      await panel.ontoggle();
      h.flush();
      await settle();
      if (moved) return assert.deepEqual(ops(), ["read", "save"]);
      if (change === "other-tab") {
        assert.match(content(form), /下書きの状態を確認できません/);
        assert.deepEqual(draft, saved);
        assert.equal(byName(form, "source")[0].value, "family");
        assert.equal(byName(await restore(), "source")[0].value, "self");
        return;
      }
      assert.deepEqual(ops(), ["read", "save", "save"]);
      assert.doesNotMatch(draft.value, /direct|2026-06-21/);
      const recovered = await restore();
      assert.equal(byName(recovered, "source")[0].value, "family");
      assert.equal(byName(recovered, "packets_per_dose")[0].value, "");
      assert.ok(byName(recovered, "packet_member").every(box => !box.checked));
      assert.ok(packetDetail(recovered).hidden);
    });
  }
}

function familyCorrection(data, record) {
  const visit = data.visits[0];
  record({values: {...observation, patient_id: 1, visit_id: visit.visit_id, visit_version: visit.version,
    observed_at: observation.day, source: "family", targets: data.targets}, expected_version: 0});
  return {visit, observation: 1};
}

async function togglePanel(panel, open) {
  panel.open = open;
  await panel.ontoggle();
}

async function impactObservation(h, data) {
  const rx = {patient_id: 1, prescription_id: 7, version: 4, institution: "合成医院", issued_on: "2026-06-18"};
  const home = data.items[0];
  const item = {...home, kind: "home", id: home.observation_id, group: "review", reasons: ["changed"], saved_version: 4};
  h.answers["hc/pharmacy/change-impact"] = params => params.detail ?
    {...rx, item, detail: {home, saved: rx, current: rx}} :
    {...rx, items: [item], revision: "synthetic", origin: {kind: "update", at: 1781942400}};
  const impact = sandbox.rxImpactPanel(1, 7, 4, () => sandbox.el("p", "合成処方"));
  await togglePanel(impact, true);
  const evidence = impact.querySelector("details");
  assert.match(content(evidence), /患者宅の現物/);
  await togglePanel(evidence, true);
  const panel = evidence.querySelector("details");
  await togglePanel(panel, true);
  return panel;
}

async function foldedImpact(scenario) {
  await draftCase(async ({h, panel, form, draft, flush, ops, writes, restore, fresh}) => {
    const evidence = panel.parentElement.closest("details"), impact = evidence.parentElement.closest("details");
    const answer = delayFirstDraft(h);
    fill(form, {source: "direct"});
    selectPair(form);
    await flush(form);
    assert.match(draft.value, /direct/);
    fill(form, {source: "family"});
    if (scenario !== "revert") {
      fill(form, {reason: "合成の申告に訂正"});
      await flush(form);
      h.writes[save] = () => ({unknown: true});
      await submit(form);
      assert.equal(writes()[0].values.source, "family");
      assert.ok(byName(form, "source")[0].matches(":disabled"));
    }
    const parent = scenario === "outer" ? impact : evidence;
    await togglePanel(parent, false);
    if (scenario === "qualification") h.model.staff[0].qualifications = [];
    if (scenario === "actor" || scenario === "patient") h.model[scenario]++;
    answer();
    await settle();
    assert.deepEqual(ops(), ["read", "save"]);
    await togglePanel(parent, true);
    h.flush();
    await settle();
    if (["qualification", "actor", "patient"].includes(scenario)) return assert.deepEqual(ops(), ["read", "save"]);
    if (scenario === "revert") {
      assert.deepEqual(ops(), ["read", "save", "drop"]);
      assert.equal(draft.value, null);
      assert.ok(!sandbox.hasEditors(impact));
      assert.equal(button((await fresh()).form, "下書きを復元"), null);
      return;
    }
    assert.deepEqual(ops(), ["read", "save", "save"]);
    assert.equal(JSON.parse(draft.value).request_key, writes()[0].request_key);
    await submit(form);
    assert.equal(writes().length, 1);
    const recovered = await restore();
    assert.equal(byName(recovered, "source")[0].value, "family");
    assert.equal(byName(recovered, "packets_per_dose")[0].value, "");
    assert.ok(byName(recovered, "packet_member").every(box => !box.checked));
  }, familyCorrection, impactObservation);
}

async function foldedTimeline(waitFor, separateRow = false) {
  await packetCase(async ({h, data, visit, pair, record, edit}) => {
    record({values: {...observation, patient_id: 1, visit_id: visit.visit_id, visit_version: visit.version,
      observed_at: observation.day, targets: data.targets, packet: pair}, expected_version: 0});
    const day = visit.visit_date;
    const row = {...data.targets[0], day, scene: "dinner", timing: "evening", events: [], observations: [], uses: [], rules: [], reports: []};
    const items = separateRow ? [row, {...row, ...data.targets[1]}] : [row];
    h.answers["hc/pharmacy/life-timeline"] = {patient_id: 1, day, unmatched: [], rules: [], exceptions: [], items};
    const timeline = sandbox.pharmacyLifeTimeline(1, () => true);
    await togglePanel(timeline, true);
    const [panel, sibling] = timeline.querySelectorAll(".life-order-actions").map(actions => actions.querySelector("details"));
    await togglePanel(panel, true);
    if (sibling) await togglePanel(sibling, true);
    const other = await edit(sibling || panel);
    fill(other, {note: "合成の別の観察"});
    const correction = await edit(panel, "この観察を訂正");
    fill(correction, {reason: "合成の数え直し", packets_per_dose: "2"});
    let finish;
    const delay = value => new Promise(resolve => {finish = () => resolve(value);});
    if (waitFor === "save") h.writes[save] = body => delay(record(body));
    else h.answers[route] = () => delay(data);
    const saving = submit(correction);
    await settle();
    const reads = h.reads.length;
    assert.equal(data.items[0].version, 2);
    if (waitFor === "both-closed") await togglePanel(panel, false);
    await togglePanel(timeline, false);
    finish();
    await saving;
    assert.doesNotMatch(content(panel), /訂正後・第2版|保存しました/);
    assert.equal(h.reads.length, reads);
    h.answers[route] = data;
    timeline.firstChild.focus();
    await togglePanel(timeline, true);
    if (waitFor === "both-closed") {
      assert.equal(h.reads.length, reads);
      await togglePanel(panel, true);
    }
    assert.equal(h.reads.length, reads + 1);
    assert.equal(h.reads.at(-1)[0], route);
    assert.match(content(panel), /保存しました.*訂正後・第2版.*2包／回.*訂正前.*1包／回/s);
    assert.equal((sibling || panel).querySelector("form"), other);
    assert.equal(byName(other, "note")[0].value, "合成の別の観察");
    assert.equal(document.activeElement, timeline.firstChild);
    await togglePanel(timeline, false);
    await togglePanel(timeline, true);
    assert.equal(h.reads.length, reads + 1);
    assert.equal(h.posts.length, 1);
  });
}

async function revertedCorrection() {
  for (const scenario of ["reopen", "before-toggle", "other-edit", "other-drop", "new-edit", "actor", "patient"]) {
    await draftCase(async ({h, form, panel, draft, fresh, restore, flush, ops}) => {
      const answer = delayFirstDraft(h);
      fill(form, {source: "direct"});
      selectPair(form);
      await flush(form);
      assert.match(draft.value, /direct/);
      fill(form, {source: "family"});
      assert.ok(!form.dataset.unsaved);
      assert.ok(sandbox.hasEditors(panel), "the in-flight copy still belongs to this correction");
      panel.open = false;
      if (scenario === "before-toggle") {
        answer();
        await settle();
      }
      await panel.ontoggle();
      const moved = scenario === "actor" || scenario === "patient";
      if (moved) h.model[scenario]++;
      if (scenario !== "before-toggle") answer();
      await settle();
      assert.deepEqual(ops(), ["read", "save"]);
      if (scenario === "other-edit") {
        const other = await restore();
        fill(other, {source: "self", note: "合成の別画面"});
        await flush(other);
      }
      if (scenario === "other-drop") await button((await fresh()).form, "前の下書きを破棄").onclick();
      await settle();
      const saved = {...draft};
      let release;
      const apply = h.writes["editor-draft"];
      if (scenario === "new-edit") h.writes["editor-draft"] = body => body.op === "drop" ?
        new Promise(resolve => {release = () => resolve(apply(body));}) : apply(body);
      panel.open = true;
      await panel.ontoggle();
      await settle();
      if (moved) return assert.deepEqual(ops(), ["read", "save"]);
      assert.equal(panel.querySelector("form"), form);
      assert.equal(byName(form, "source")[0].value, "family");
      assert.equal(byName(form, "packets_per_dose")[0].value, "");
      if (scenario.startsWith("other-")) {
        assert.ok(scenario === "other-edit" ? saved.value.includes("合成の別画面") : saved.value === null);
        assert.deepEqual(draft, saved);
        assert.match(content(form), /下書きの状態を確認できません/);
      } else if (scenario === "new-edit") {
        fill(form, {note: "合成の新しい入力"});
        release();
        await flush(form);
        assert.ok(sandbox.hasEditors(panel));
        assert.match(draft.value, /合成の新しい入力/);
        assert.doesNotMatch(draft.value, /direct|2026-06-21/);
      } else {
        assert.deepEqual(ops(), ["read", "save", "drop"]);
        assert.equal(draft.value, null);
        assert.ok(!sandbox.hasEditors(panel));
        assert.equal(button((await fresh()).form, "下書きを復元"), null);
      }
    }, familyCorrection);
  }
}

async function failedReadAfterSave() {
  for (const scenario of ["alone", "sibling", "denied", "denied-collapsed", "wrong-target", "wrong-edition"]) {
    await packetCase(async ({h, data, open, edit, record}) => {
      const panel = await open(), original = await edit(panel);
      fillObserved(original);
      selectPair(original);
      await submit(original);
      const other = ["sibling", "denied-collapsed"].includes(scenario) && await edit(panel);
      const correction = await edit(panel, "この観察を訂正");
      fill(correction, {reason: "合成の数え直し", packets_per_dose: "2"});
      if (other) {
        fill(other, {note: "合成の別入力"});
        byName(other, "note")[0].focus();
      }
      let rejectRead;
      h.writes[save] = body => {
        const result = record(body);
        if (scenario === "wrong-target") data.items[0].targets.splice(1, 1);
        else if (scenario === "wrong-edition") data.items[0].targets[1].prescription_version++;
        else if (scenario === "denied-collapsed") h.answers[route] = () => new Promise((resolve, reject) => {rejectRead = reject;});
        else h.answers[route] = () => {throw Object.assign(new Error("合成の読込失敗"), {status: scenario === "denied" ? 403 : 503});};
        return result;
      };
      const saving = submit(correction);
      if (scenario === "denied-collapsed") {
        await settle();
        panel.open = false;
        await panel.ontoggle();
        rejectRead(Object.assign(new Error("合成の権限変更"), {status: 403}));
      }
      await saving;
      if (scenario.startsWith("denied")) {
        assert.match(content(panel), /閲覧権限/);
        assert.doesNotMatch(content(panel), /保存しました|合成錠|2包／回|観察 2|合成の別入力/);
        assert.equal(panel.querySelector("form"), null);
        return;
      }
      if (scenario.startsWith("wrong-")) {
        assert.doesNotMatch(content(panel), /保存しました/);
        assert.match(content(panel), /保存後の記録を確認できません.*観察 2.*第2版.*合成錠D/s);
        return;
      }
      const problem = panel.querySelector(".read-problem");
      assert.match(content(panel), /保存しました.*観察 2.*第2版.*合成錠B.*合成錠E.*2包／回/s);
      assert.match(content(problem), /保存後の記録を確認できません.*もう一度読み込む/s);
      if (other) assert.equal(document.activeElement, byName(other, "note")[0]);
      h.answers[route] = data;
      await button(problem, "もう一度読み込む").onclick();
      await settle();
      assert.equal(h.posts.length, 2);
      assert.match(content(panel), /訂正後・第2版.*2包／回.*訂正前.*1包／回/s);
      assert.equal(panel.querySelector(".read-problem"), null);
      if (other) {
        assert.equal(panel.querySelector("form"), other);
        assert.equal(byName(other, "note")[0].value, "合成の別入力");
      }
    });
  }
}

async function correctedOutsideFilter() {
  await packetCase(async ({h, open, edit, visit}) => {
    const original = await edit(await open());
    fillObserved(original);
    selectPair(original);
    await submit(original);
    const panel = await open({visit, target: {prescription_id: 7, version: 4, position: 2}});
    const correction = await edit(panel, "この観察を訂正");
    byName(correction, "target").forEach((input, i) => change(input, i === 1));
    change(byName(correction, "packet_member")[1], true);
    fill(correction, {packet_start: "2026-06-21", packets_per_dose: "2", reason: "合成の対象変更"});
    await submit(correction);
    const status = find(panel, n => n.getAttribute("role") === "status" && content(n).includes("保存しました"));
    assert.match(content(status), /観察 2.*第2版.*合成錠D.*2包／回/s);
    assert.doesNotMatch(content(status), /合成錠B|合成錠E|1包／回/);
    assert.match(content(panel), /絞り込み.*合成錠B.*訂正前.*1包／回/s);
    assert.doesNotMatch(content(panel), /現時点の確認記録はありません|この観察を訂正/);
    assert.deepEqual(byName(await edit(panel), "target").map(input => input.checked), [true, false, false, false]);
    assert.equal(h.posts.length, 2);
  });
}

async function packetSelectedHistory() {
  await packetCase(async ({h, open, edit, visit}) => {
    const panel = await open(), original = await edit(panel);
    fillObserved(original);
    selectPair(original);
    await submit(original);
    const other = await edit(panel);
    fillObserved(other);
    change(byName(other, "packet_member")[1], true);
    fill(other, {packet_start: "2026-06-21", packets_per_dose: "3", note: "合成の別包"});
    await submit(other);
    const specific = await open({visit, observation: 1});
    const amendment = await edit(specific, "この観察を訂正");
    fill(amendment, {packets_per_dose: "2", reason: "合成の数え直し"});
    await submit(amendment);
    assert.match(content(specific), /保存しました.*訂正後・第2版.*2包／回.*訂正前.*1包／回/s);
    assert.doesNotMatch(content(specific), /現時点の確認記録はありません|合成の別包|3包／回/);
    const cancellation = await edit(specific, "観察を取り消す");
    fill(cancellation, {reason: "合成の取消理由"});
    await submit(cancellation);
    assert.equal(h.posts.at(-1)[1].supersedes, 3);
    for (const id of [1, 3, 4]) {
      const history = await open({observation: id});
      assert.match(content(history), /現時点の確認記録はありません.*取消.*第3版.*2包／回.*訂正前.*第2版.*2包／回.*訂正前.*1包／回/s);
      assert.doesNotMatch(content(history), /訂正後|この観察を訂正|合成の別包|3包／回/);
    }
    const unrelated = await open({observation: 2});
    assert.match(content(unrelated), /3包／回.*合成の別包/s);
    assert.doesNotMatch(content(unrelated), /訂正前|1包／回|2包／回|合成の取消理由/);
  });
}

async function countedReference() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const visit = {patient_id: 1, visit_id: 3, version: 4, staff_id: 1, visit_date: "2026-12-24"};
    const rxTarget = {digest: "b".repeat(64), prescription_id: 4, prescription_version: 2, position: 1,
      drug_name: "合成参照錠", drug_code: "690000002", direction: {form: "1"}, dosage: {amount: "2", unit: "錠"}};
    const itemTarget = {digest: "c".repeat(64), item_key: 7, item_version: 2, drug_name: "合成参照残薬"};
    const base = {patient_id: 1, visit_id: 3, current: true, version: 1, starts_on: "2026-12-21",
      ends_on: "2026-12-23", timing: "morning", place_kind: "bag", source: "direct", observed_at: "2026-12-21",
      result: "set", actor_name: "合成職員", created_at: 1700000000, visit_date: "2026-12-24", recorded_visit_date: "2026-12-24"};
    const rows = [
      {...base, observation_id: 10, place: "残薬へ直接記録", targets: [itemTarget]},
      {...base, observation_id: 11, place: "処方行へ記録", targets: [rxTarget]},
      {...base, observation_id: 12, place: "両方を対象にした観察", targets: [itemTarget, rxTarget]},
      {...base, observation_id: 13, place: "処方の別行", targets: [{...rxTarget, position: 2}]},
      {...base, observation_id: 14, place: "残薬の前版", stale: true, targets: [{...itemTarget, item_version: 1, stale: true}]},
      {...base, observation_id: 15, place: "処方の前版", stale: true, targets: [{...rxTarget, prescription_version: 1, position: 2, stale: true}]},
      {...base, observation_id: 16, place: "別の処方", targets: [{...rxTarget, prescription_id: 8}]},
      {...base, observation_id: 17, place: "現行残薬と処方前版", targets: [itemTarget, {...rxTarget, prescription_version: 1, stale: true}]},
      {...base, observation_id: 18, place: "残薬前版と現行処方", targets: [{...itemTarget, item_version: 1, stale: true}, rxTarget]}
    ];
    const data = {patient_id: 1, items: rows, visits: [visit], targets: [itemTarget, rxTarget],
      groups: rows.map(row => ({ids: [row.observation_id], ...row}))};
    h.answers[route] = data;
    const target = {item_key: 7, version: 2, prescription_target: {prescription_id: 4, version: 2, position: 1}};
    const panel = run("pharmacyHomeObservations")(1, () => true, {visit, target});
    panel.open = true; await panel.ontoggle();
    assert.equal(h.reads.length, 1, "the reference uses the same observation read");
    assert.match(content(panel), /絞り込み.*合成参照残薬/s);
    assert.match(content(panel), /参照.*合成参照錠.*現物確認も表示/s);
    for (const label of ["残薬へ直接記録", "処方行へ記録", "両方を対象にした観察"]) assert.match(content(panel), new RegExp(label));
    for (const label of ["処方の別行", "別の処方"]) assert.doesNotMatch(content(panel), new RegExp(label));
    assert.equal((content(panel).match(/観察 12 ・ 第1版/g) || []).length, 1, "one observation is not duplicated");
    for (const id of [17, 18]) assert.equal((content(panel).match(new RegExp("観察 " + id + " ・ 第1版", "g")) || []).length, 1,
      "a current match is not repeated as a previous edition");
    assert.equal(sandbox.homeMatches(rxTarget, target), false, "the counted item itself does not become the prescription line");
    assert.equal(sandbox.homeReferenceMatches(rxTarget, target), true, "the confirmed counting reference is visible");
    assert.equal(sandbox.homeReferenceMatches(rxTarget, {...target, prescription_target: {prescription_id: 4, version: 2}}), false,
      "an incomplete line reference is ignored");
    const itemHistory = find(panel, n => n.tagName === "details" && n.firstChild.textContent === "この残薬の以前の版");
    const rxHistory = find(panel, n => n.tagName === "details" && n.firstChild.textContent.includes("参照した処方の以前の版"));
    assert.match(content(itemHistory), /残薬の前版/);
    assert.match(content(rxHistory), /現在の行との対応は未確認.*処方の前版/s);
    find(panel, n => n.tagName === "button" && n.textContent === "新しい観察を記録").onclick();
    await settle();
    const checked = findAll(panel, n => n.name === "target" && n.checked);
    assert.equal(checked.length, 1, "the reference does not widen the direct observation target");
    assert.equal(checked[0].value, itemTarget.digest);
  } finally {sandbox.stopPatientReads(); h.restore();}
}

module.exports = [whenPharmacy(collected("1585 separate observation editions, visits and operators", observations)),
  whenPharmacy(collected("1972 a counted residual references its exact prescription observation without merging targets", countedReference)),
  whenPharmacy(collected("1585 a save acknowledgement belongs to its original operator and read-back", savedObservation)),
  whenPharmacy(collected("1778 record only the witnessed subset and preserve its editions through cancellation", packetHistory)),
  whenPharmacy(collected("1778 a changed scope never carries a packet into a new observation or legacy server", packetScope)),
  whenPharmacy(collected("1778 correction needs the same editions or an explicit replacement or removal", packetCorrections)),
  whenPharmacy(collected("1778 refused or unverified writes never drop or resend a packet silently", packetFailures)),
  whenPharmacy(collected("1778 a review cannot outlive its patient, staff, visit, edition or scope", packetOwnership)),
  whenPharmacy(collected("1778 retire only the submitted draft and reuse its receipt after an uncertain reply", packetSubmissionDraft)),
  whenPharmacy(collected("1778 an expired observation restarts only after checking history and keeps the input", expiredDraft)),
  whenPharmacy(collected("1778 a retained reply wins over expiry and concurrent restarts preserve the winning draft", expiredConcurrentDraft)),
  whenPharmacy(collected("1778 staggered restarts converge after the replacement draft expires", () => staggeredRestart(2 * hour))),
  whenPharmacy(collected("1778 restarting just before the next expiry keeps the same key", () => staggeredRestart(day - 5 * 60000 - 1))),
  whenPharmacy(collected("1778 restarting another visit preserves a retained receipt", restartOtherVisit)),
  whenPharmacy(collected("1778 retries use the normalized submission after an edit and a second restore", packetRetryEdits)),
  whenPharmacy(collected("1778 the original tab and restored tabs share the receipt of each submission", concurrentReceipt)),
  whenPharmacy(collected("1778 without SubtleCrypto keep the first submission and its unsaved form", withoutSubtleCrypto)),
  whenPharmacy(collected("1778 a submission lock must not turn a queued draft save into a deletion", lockedSubmissionDraft)),
  whenPharmacy(collected("1778 repeated restores preserve each earlier submission without retaining its text", repeatedReceipt)),
  whenPharmacy(collected("1778 keep a reverted correction until its own draft removal settles", revertedCorrection)),
  ...["evidence", "outer", "revert", "qualification", "actor", "patient"].map(scenario =>
    whenPharmacy(collected("1778 retain only the original draft through a folded prescription reference: " + scenario,
      () => foldedImpact(scenario)))),
  ...["save", "read", "both-closed"].map(waitFor =>
    whenPharmacy(collected("1778 resume only visible observation history after reopening the timeline: " + waitFor,
      () => foldedTimeline(waitFor)))),
  ...["save", "read"].map(waitFor =>
    whenPharmacy(collected("1778 retain another medicine's observation and focus while rereading a correction: " + waitFor,
      () => foldedTimeline(waitFor, true)))),
  whenPharmacy(collected("1778 identify the saved observation when reading back fails", failedReadAfterSave)),
  whenPharmacy(collected("1778 display a corrected packet outside the active medicine filter", correctedOutsideFilter)),
  whenPharmacy(collected("1778 residual and legacy observations restore only the selected targets", ordinaryTargetDraft)),
  whenPharmacy(collected("1778 a single observation shows only its linked corrections and cancellation", packetSelectedHistory)),
  whenPharmacy(collected("1778 verify each correction while retaining a separate observation in progress", packetSiblingReadBack)),
  whenPharmacy(collected("1778 collapsing an editor never revives a superseded witnessed packet", packetCollapsedDraft))];
