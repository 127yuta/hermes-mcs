"use strict";
// Synthetic visits, no fetches or writes outside this harness.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find, findAll, button, document} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);

async function checkDischargeRead() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const data = {patient_id: 1, counts: {pending: 1, unassigned: 1}, items: [
      {root_id: 2, entry_id: 2, version: 1, patient_id: 1, state: "inquiring", transition_id: 1, stale: true,
        details: {drug: "合成の旧規格", observed: "合成薬あり", used: "未使用", remaining: "0", unit: "錠"}},
      {root_id: 1, entry_id: 1, version: 1, patient_id: 1, state: "schedule", details: {hospital: "合成病院"}},
    ]};
    const panel = run("pharmacyDischarge")(1, () => true, {...data.counts, verify_posts: 2});
    assert.match(content(panel), /投稿の再照合待ち 2件/);
    assert.match(content(panel), /未解決 1件.*担当未定 1件/);
    assert.deepEqual(h.reads, []);
    h.answers["hc/pharmacy/discharge"] = data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /合成の旧規格.*再確認が必要/s);
    assert.match(content(panel), /実際の使い方.*未使用/s);
    assert.doesNotMatch(content(panel), /投稿の再照合待ち/);
    h.answers["hc/pharmacy/discharge"] = {patient_id: 1, meetings: [{meeting_id: 3, version: 4, meeting_date: "2026-12-23"}],
      posts: {state: "ok", items: [{kind: "post", source_id: 8, row_key: 11, source_version: "new",
        recorded: "2026-12-25T12:00", situation: "合成の資料"}]}};
    const choices = await run("dischargeSources")(1, {post_stale: true, details: {meeting_id: 3, meeting_version: 2}});
    assert.equal(choices.defaults.message, "pending");
    assert.equal(choices.defaults.meeting, "pending");
    assert.equal(choices.references.get("11:8").source_version, "new");
    panel.open = false;
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /合成の旧規格/);
    let resolve;
    h.answers["hc/pharmacy/discharge"] = () => new Promise(done => {resolve = done;});
    panel.open = true;
    const late = panel.ontoggle();
    await settle();
    panel.refreshActorRead();
    resolve(data);
    await late;
    assert.doesNotMatch(content(panel), /合成の旧規格|担当未定 1件/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}
// Four saved rows: one is affected, one candidate cannot be tied to a row. The other rows are never named as affected.
const CARE_ROUTE = "hc/pharmacy/discharge";
const careItem = extra => ({scope: "linked", positions: [2], timing: "morning", starts_on: "2027-01-05", ends_on: "2027-01-05",
  hold: true, reasons: ["discharged", "reconciliation_pending", "check_remaining", "check_restart"], destination: "discharge",
  reference: {transition_id: 1, transition_version: 3, root_id: 2, version: 1}, ...extra});
const careReply = (items, extra = {}) => ({patient_id: 1, prescription_id: 31, version: 4, position: 2,
  drug_name: "合成薬乙", through: null, revision: "r1", items: [
  // The server adds this to every course read without a proposed end. It is a condition of the read, not a finding.
  careItem({starts_on: null, ends_on: null, reasons: ["proposed_end_unknown"], destination: "prescriptions",
    reference: {prescription_id: 31, version: 4}}), ...items], ...extra});
const careLine = extra => ({root_id: 2, entry_id: 2, version: 1, patient_id: 1, state: "unchecked", transition_id: 1, stale: false,
  owner_id: 1, owner_active: true, prescription_id: 31, prescription_version: 4, position: 2, details: {drug: "合成薬乙"}, ...extra});
const careHeader = extra => ({root_id: 1, entry_id: 1, version: 3, patient_id: 1, state: "schedule", transition_id: null, stale: false,
  details: {hospital: "合成病院", discharged_on: "2027-01-05"}, ...extra});
async function openDischarge(h, data, care) {
  h.answers[CARE_ROUTE] = params => params.part === "care-transitions" ? care(params) : data;
  const panel = run("pharmacyDischarge")(1, () => true, data.counts);
  document.body.append(panel);
  panel.open = true;
  await panel.ontoggle();
  return panel;
}
const toggle = async (summary, open = true) => {summary.parentNode.open = open; await summary.parentNode.ontoggle();};

async function checkContinuationOneDrug() {
  const h = rxWorkspaceHarness({pharmacist: true});
  let panel;
  try {
    const seen = [];
    const data = {patient_id: 1, counts: {pending: 1, unassigned: 0}, handoff_counts: [], items: [
      careLine({details: {drug: "退院明細の合成薬甲"}}),
      careLine({root_id: 4, entry_id: 4, position: null, details: {drug: "行番号のない薬"}}),
      careLine({root_id: 5, entry_id: 5, prescription_id: null, prescription_version: null, position: null, details: {drug: "合成薬丁"}}),
      careHeader()]};
    let reply = careReply([careItem(),
      careItem({scope: "unknown", timing: null, starts_on: "2027-01-08", ends_on: null, reasons: ["hospital", "open_end", "check_inpatient_use"],
        reference: {absence_id: 9, version: 2}}),
      careItem({hold: false, starts_on: "2027-01-03", ends_on: "2027-01-03", reasons: ["plan_replaced"]})]);
    panel = await openDischarge(h, data, params => {seen.push({...params}); return reply;});
    // Nothing is read for the rows until one is opened, and a row without a prescription has nothing to read.
    assert.equal(seen.length, 0);
    const entries = findAll(panel, n => n.tagName === "summary" && /^この薬の継続を確認/.test(n.textContent));
    assert.equal(entries.length, 1);
    assert.match(content(entries[0].parentNode.parentNode), /退院明細の合成薬甲/);
    await toggle(entries[0]);
    assert.deepEqual(seen, [{patient: 1, part: "care-transitions", prescription: 31, version: 4, position: 2}]);
    const shown = content(entries[0].parentNode);
    assert.match(shown, /処方 31 ・ 第4版 ・ 2行目　合成薬乙/);
    assert.doesNotMatch(shown, /退院明細の合成薬甲|行番号のない薬/);
    assert.match(shown, /対象薬.*合成薬乙（2行目）.*時点・期間.*朝.*2027-01-05.*退院時の照合が未完了/s);
    assert.match(shown, /対象の薬を特定できません.*影響を否定できない薬.*合成薬乙（2行目）.*入院、終了日が未定、入院中の持参薬の使用を確認/s);
    assert.match(shown, /参考.*変更前の退院予定/s);
    // The missing end is said once. A hold is never worded as stopping the medicine.
    assert.equal(shown.match(/今回の終了日を指定せずに照合/g).length, 1);
    assert.doesNotMatch(shown, /proposed_end|中止|全薬|再開日|false|undefined/);
    assert.match(shown, /元の記録\s*この退院記録/);
    // The absence is read only on request, and only after the same check is confirmed to be current.
    h.answers["hc/patient"] = {patient: {patient_id: 1}, absences: [{absence_id: 9, version: 2, kind: "hospital",
      started_on: "2027-01-08", ended_on: null, note: "合成のメモ"}]};
    const origins = findAll(entries[0].parentNode, n => n.tagName === "summary" && /^不在の記録 9/.test(n.textContent));
    await toggle(origins[0]);
    assert.equal(seen.at(-1).revision, "r1");
    assert.match(content(origins[0].parentNode), /入院.*2027-01-08.*合成のメモ/s);
    // Evidence corrected in between is not opened: the check itself is read again instead.
    const held = reply, before = seen.length, sheets = h.reads.filter(([route]) => route === "hc/patient").length;
    reply = null;
    h.answers[CARE_ROUTE] = params => {
      seen.push({...params});
      if (params.revision) throw Object.assign(new Error("409"), {code: "version_conflict", status: 409});
      return params.part ? held : data;
    };
    await toggle(origins[0], false);
    await toggle(origins[0]);
    assert.deepEqual(seen.slice(before).map(params => params.revision), ["r1", undefined]);
    assert.equal(h.reads.filter(([route]) => route === "hc/patient").length, sheets);
    assert.doesNotMatch(content(entries[0].parentNode), /合成のメモ/);
    h.answers[CARE_ROUTE] = params => {seen.push({...params}); return reply;};
    // A reply for another row, edition or patient stops at the heading.
    for (const wrong of [{position: 3}, {version: 5}, {prescription_id: 32}, {patient_id: 2}, {drug_name: undefined},
      {drug_name: "  "}, {items: [careItem({positions: [2, 3]})]}]) {
      reply = careReply([careItem()], wrong);
      await toggle(entries[0], false);
      await toggle(entries[0]);
      assert.match(entries[0].textContent, /照合できません/);
      assert.doesNotMatch(content(entries[0].parentNode), /対象薬|2027-01-05/);
    }
    // An edition replaced since is explained once, without retrying by itself.
    const count = seen.length;
    reply = Promise.reject(Object.assign(new Error("409"), {code: "version_conflict", status: 409}));
    reply.catch(() => {});
    await toggle(entries[0], false);
    await toggle(entries[0]);
    assert.equal(seen.length, count + 1);
    assert.match(content(entries[0].parentNode), /処方の版が変わりました/);
    // A new parent edition invalidates unchanged lines shown on the earlier discharge page.
    for (const reference of [{transition_id: 1, transition_version: 4}, {transition_id: 7, transition_version: 3}]) {
      reply = careReply([careItem({reference: {...reference, root_id: 2, version: 1}})]);
      await toggle(entries[0], false);
      await toggle(entries[0]);
      assert.match(content(entries[0].parentNode), /退院記録が変わりました/);
      assert.doesNotMatch(content(entries[0].parentNode), /この退院記録|退院時の照合が未完了/);
    }
    // Correcting the date to before the prescription can remove both references from the result.
    reply = careReply([]);
    let latest = data, lookups = 0;
    h.answers[CARE_ROUTE] = params => {
      if (params.part) return reply;
      lookups++;
      return latest;
    };
    for (const items of [
      [careHeader({version: 4, details: {discharged_on: "2027-01-04"}}), careLine()],
      [careHeader(), careLine({version: 2})], [careHeader()], [careHeader(), careLine({transition_id: 8})],
    ]) {
      latest = {...data, items};
      await toggle(entries[0], false);
      await toggle(entries[0]);
      assert.match(content(entries[0].parentNode), /退院記録が変わりました/);
      assert.doesNotMatch(content(entries[0].parentNode), /確認が必要なものは見つかりません/);
    }
    // A truly unchanged origin can still have no relevant events.
    latest = data;
    await toggle(entries[0], false);
    await toggle(entries[0]);
    assert.equal(lookups, 5);
    assert.match(content(entries[0].parentNode), /確認が必要なものは見つかりません/);
    // Revalidation must not open an original for another edition of the evidence.
    reply = held;
    await toggle(entries[0], false);
    await toggle(entries[0]);
    assert.equal(lookups, 5, "the exact edition in the reply needs no extra read");
    reply = {...held, revision: "r2"};
    await toggle(find(entries[0].parentNode, n => n.tagName === "summary" && /^不在の記録 9/.test(n.textContent)));
    assert.match(content(entries[0].parentNode), /照合の根拠が変わりました/);
    assert.equal(h.reads.filter(([route]) => route === "hc/patient").length, sheets);
    assert.deepEqual(h.posts, []);
  } finally {panel?.remove(); h.restore();}
}

async function checkRegularContinuation() {
  const h = rxWorkspaceHarness();
  const route = "hc/pharmacy/prescriptions";
  try {
    const source = rxPreviousRecord({effective_source_id: 21});
    const candidate = {patient_id: 1, prescription_id: 7, version: 3, issued_on: source.issued_on,
      prescription_kind: "regular", effective_source_id: 21, source_key: "source:21", institution: source.institution,
      department: source.department, rp_count: 1, drug_count: 2, issues: [], positions: []};
    const other = {...candidate, department: "別科", prescription_id: 8};
    const dated = item => ({...item, revision: "a".repeat(64), positions: [1], review_count: 1, excluded_count: 0,
      rows: source.lines.slice(0, 2).map((line, i) => ({line, prescription_id: item.prescription_id, version: item.version,
        issued_on: item.issued_on, position: i + 1, stored_position: i ? (item === other ? null : 9) : 4,
        status: i ? "review" : "eligible", checks: [{status: i ? "review" : "eligible", reasons: i ? ["care_transfer"] : []}]}))});
    h.answers[route] = q => q.part === "previous-regular" ?
      {patient_id: 1, issued_on: q.issued_on, on: q.issued_on, through: q.issued_on, unresolved: [],
        items: [candidate, other].map(item => q.issued_on ? dated(item) : item)} :
      {items: [source], previous: [candidate], more: false};
    const form = h.run("rxForm")(1, null, () => assert.fail("read only"));
    document.body.append(form);
    await settle();
    const area = form.querySelector(".rx-regular-sources");
    const checks = () => findAll(area, n => n.tagName === "summary" && /^この薬の継続を確認/.test(n.textContent));
    assert.equal(checks().length, 0);
    h.type(form, "2026-12-25", form.querySelector('[name="issued_on"]'));
    await settle();
    assert.match(content(area), /保留　元の2行目 見本錠B/);
    assert.equal(checks().length, 1);
    const [entry] = checks();
    const before = form.grid.collect().lines, start = h.reads.length;
    assert.ok(!h.reads.some(([path]) => path === CARE_ROUTE));
    const reply = {patient_id: 1, prescription_id: 7, version: 3, position: 9, drug_name: source.lines[1].drug_name,
      through: null, revision: "r1", items: [careItem({positions: [9], reasons: ["readmitted"]})]};
    h.answers[CARE_ROUTE] = reply;
    await toggle(entry);
    assert.deepEqual(h.reads.slice(start), [[CARE_ROUTE, {patient: 1, part: "care-transitions", prescription: 7, version: 3, position: 9}]]);
    assert.match(content(entry.parentNode), /対象薬.*見本錠B 10mg（9行目）.*再入院/s);
    assert.doesNotMatch(content(entry.parentNode), /見本錠A|別科/);
    await toggle(entry, false);
    h.answers[CARE_ROUTE] = {...reply, drug_name: source.lines[0].drug_name};
    await toggle(entry);
    assert.match(content(entry.parentNode), /照合できません/);
    assert.doesNotMatch(content(entry.parentNode), /再入院|見本錠A/);
    await toggle(entry, false);
    let finish;
    h.answers[CARE_ROUTE] = () => new Promise(resolve => {finish = resolve;});
    const pending = toggle(entry);
    h.model.staff.push({staff_id: 2, active: true, name: "合成薬剤師", qualifications: ["pharmacy.pharmacist"]});
    h.model.actor = 2;
    form.refreshActorRead();
    finish(reply);
    await pending;
    assert.doesNotMatch(content(area), /再入院|この薬の継続を確認/);
    assert.deepEqual(form.grid.collect().lines, before);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

// A room or a visit may be corrected between the continuity check and the original read.
async function checkContinuationOriginals() {
  const h = rxWorkspaceHarness({pharmacist: true});
  let panel;
  try {
    const ends = {starts_on: "2027-01-08", ends_on: "2027-01-08", timing: null, scope: "unknown", hold: false};
    const data = {patient_id: 1, counts: {pending: 1, unassigned: 0}, handoff_counts: [], items: [careLine(), careHeader()]};
    panel = await openDischarge(h, data, () => careReply([
      careItem({...ends, reasons: ["residency_start"], reference: {residency_id: 4, version: 3}}),
      careItem({reasons: ["pack_unclear"], reference: {observation_id: 7, version: 1, visit_version: 3}})]));
    const entry = find(panel, n => n.tagName === "summary" && /^この薬の継続を確認/.test(n.textContent));
    await toggle(entry);
    const origin = async start => {
      const summary = find(entry.parentNode, n => n.tagName === "summary" && n.textContent.startsWith(start));
      await toggle(summary, false);
      await toggle(summary);
      return content(summary.parentNode);
    };
    const stay = {patient_id: 1, residency_id: 4, version: 3, facility_id: 2, started_on: "2027-01-08", ended_on: null, label: "合成ホーム / 201"};
    const sheet = current_residency => {h.answers["hc/patient"] = {patient: {patient_id: 1, current_residency}, absences: []};};
    sheet(stay);
    assert.match(await origin("入退居の記録 4"), /合成ホーム \/ 201.*2027-01-08/s);
    // The boundary moved after the check, or the resident has moved on: neither is shown as this record.
    sheet({...stay, started_on: "2027-01-09"});
    assert.match(await origin("入退居の記録 4"), /表示後に記録が変わりました/);
    for (const version of [undefined, 4]) {
      sheet({...stay, version, label: "合成ホーム / 301"});
      const changed = await origin("入退居の記録 4");
      assert.match(changed, /表示後に記録が変わりました/);
      assert.doesNotMatch(changed, /301/);
    }
    for (const other of [{...stay, residency_id: 5}, undefined]) {
      sheet(other);
      assert.match(await origin("入退居の記録 4"), /現在の入居先の記録ではありません/);
    }
    const seen = {patient_id: 1, visit_id: 2, current_visit_version: 3, current: true, observation_id: 7, version: 1, starts_on: "2027-01-05",
      ends_on: "2027-01-05", timing: "morning", place_kind: "bag", place: "合成別室", source: "direct", targets: [], result: "unclear",
      actor_name: "合成職員", created_at: 1700000000};
    h.answers["hc/pharmacy/home-observations"] = {patient_id: 1, items: [seen]};
    assert.match(await origin("訪問先の現物記録 7"), /合成別室/);
    for (const diff of [{version: 2}, {current: false}, {current_visit_version: 4}, {visit_cancelled: true}]) {
      h.answers["hc/pharmacy/home-observations"] = {patient_id: 1, items: [{...seen, ...diff}]};
      const changed = await origin("訪問先の現物記録 7");
      assert.match(changed, /表示後に記録が変わりました/);
      assert.doesNotMatch(changed, /合成別室/);
    }
    h.answers["hc/patient"] = {patient: {patient_id: 1}, clinical_restricted: true};
    await origin("入退居の記録 4");
    assert.match(content(panel), /閲覧権限を確認/);
    assert.doesNotMatch(content(panel), /現在の入居先の記録ではありません|合成ホーム|現物記録 7|合成薬乙/);
    // A row without a full reference has nothing to check. The rest of its record is still shown.
    data.items = [careLine({prescription_version: null, position: null}), careHeader()];
    const legacy = await openDischarge(h, data);
    assert.match(content(legacy), /合成薬乙.*元の処方を見る/s);
    assert.doesNotMatch(content(legacy), /の継続を確認/);
    legacy.remove();
    assert.deepEqual(h.posts, []);
  } finally {panel?.remove(); h.restore();}
}

// The previous prescription read as a whole: three rows are affected, and the fourth is not named.
async function checkContinuationRows() {
  const h = rxWorkspaceHarness({pharmacist: true});
  let panel;
  try {
    const lines = ["甲", "乙", "丙", "丁"].map((name, i) => ({position: i + 1, drug_name: "合成薬" + name}));
    const source = {patient: 1, prescription: 31, version: 4, through: "2027-01-20", current: {prescription_id: 40, version: 2}};
    let sent;
    h.answers[CARE_ROUTE] = params => {
      sent = {...params};
      return {...careReply([]), position: null, drug_name: undefined, through: "2027-01-20", current: {prescription_id: 40, version: 2},
        items: [careItem({positions: [1, 2]}), careItem({positions: [3], timing: "evening", reasons: ["discharged", "future_reason"]})]};
    };
    // An unsaved prescription, a half reference or the same prescription twice is never sent.
    for (const wrong of [{prescription: null}, {version: 0}, {current: {prescription_id: 40}}, {current: {prescription_id: 31, version: 4}}]) {
      assert.equal(run("pharmacyContinuation")({...source, ...wrong}, () => true, {lines}), null);
    }
    panel = run("pharmacyContinuation")(source, () => true, {lines});
    document.body.append(panel);
    panel.open = true;
    await panel.ontoggle();
    assert.deepEqual(sent, {patient: 1, part: "care-transitions", prescription: 31, version: 4, through: "2027-01-20",
      current: 40, current_version: 2});
    const shown = content(panel);
    assert.match(shown, /合成薬甲（1行目）、合成薬乙（2行目）.*朝.*合成薬丙（3行目）.*夕.*原本の確認が必要/s);
    assert.doesNotMatch(shown, /合成薬丁|終了日を指定せず|future_reason/);
    assert.deepEqual(h.posts, []);
  } finally {panel?.remove(); h.restore();}
}

async function checkFirstVisitHandoff() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const nav = run("hcNav"), open = nav.openDayVisit;
  try {
    const first = {transition_id: 1, transition_version: 3, counted_version: 2, status: "minute", visit_id: 7, visit_version: 5,
      unchecked: 1, unassigned: 1, unknown: 0};
    const read = async (extra, header = {}, line = {}) => {
      const data = {patient_id: 1, counts: {pending: 0, unassigned: 0}, handoff_counts: extra ? [{...first, ...extra}] : [],
        items: [careLine({state: "confirmed", ...line}), careHeader(header)]};
      const panel = await openDischarge(h, data);
      panel.remove();
      return panel;
    };
    // The same record with nothing outstanding today reads differently when the first visit could not be judged.
    const [none, two] = [await read({}), await read({unknown: 2})];
    assert.notEqual(content(none), content(two));
    assert.match(content(two), /初回訪問時.*未照合 1件.*担当未定 1件.*当時の状態を確認できない 2件.*現在.*未解決なし/s);
    assert.match(content(two), /第2版の時点.*現在は第3版/s);
    // Counts can overlap: no total. The badge and the outstanding count stay as they were.
    assert.doesNotMatch(content(two), /[34]件|false/);
    assert.equal(two.querySelector("summary").textContent, "退院時の薬の照合");
    assert.match(content(await read({unchecked: 0, unassigned: 0})), /初回訪問時.*未照合・担当未定・確認できない薬なし/s);
    assert.match(content(await read({status: "day"})), /終了時刻の記録なし/);
    // A missing number is never a zero, and a period that cannot be settled gives no number.
    assert.match(content(await read({unassigned: null})), /担当未定 不明/);
    assert.match(content(await read({unknown: -1})), /当時の状態を確認できない 不明/);
    const blank = {counted_version: null, visit_id: null, visit_version: null, unchecked: null, unassigned: null, unknown: null};
    for (const [status, text] of [["before_discharge", /退院前/], ["awaiting_visit", /初回訪問の実施記録なし/], ["readmitted", /再入院/],
      ["superseded", /次の退院/], ["ambiguous_discharge", /同じ日の退院記録/], ["ambiguous_visit", /特定できません/],
      ["not_recorded", /訪問より後に登録/], ["unknown_time", /前後を確認できません/], ["later_status", /確認できません/]]) {
      const shown = content(await read({...blank, status}));
      assert.match(shown, text);
      assert.doesNotMatch(shown, /未照合 0件|担当未定 0件|初回訪問を開く|集計の時点|false/);
    }
    assert.match(content(await read({transition_version: 2})), /初回訪問時.*照合できません/s);
    for (const invalid of [{counted_version: null}, {counted_version: 4}, {counted_version: -1},
      {visit_version: 0}, {visit_version: null}, {visit_id: -1}]) {
      const shown = content(await read(invalid));
      assert.match(shown, /初回訪問時.*確認できません.*現在.*未解決なし/s);
      assert.doesNotMatch(shown, /未照合 1件|担当未定 1件|初回訪問を開く|集計の時点/);
    }
    // Neither a cancelled plan nor a discharge that has not happened has a first visit.
    assert.doesNotMatch(content(await read(null)), /初回訪問/);
    const now = await read({}, {}, {state: "different", owner_active: false});
    assert.match(content(now), /現在.*未解決 1件（担当未定 1件）/s);
    const moves = [];
    nav.openDayVisit = (...args) => moves.push(args);
    const visit = button(now, "初回訪問を開く");
    visit.onclick({currentTarget: visit});
    assert.equal(moves[0][0], visit);
    assert.deepEqual({...moves[0][1]}, {patient: 1, visit: 7, version: 5, label: "退院後の初回訪問"});
    assert.deepEqual(h.posts, []);
  } finally {nav.openDayVisit = open; h.restore();}
}

async function checkDischargeInquiryOwner() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    h.answers["hc/pharmacy/prescriptions"] = {items: []};
    h.answers["hc/pharmacy/inquiries"] = {items: [{patient_id: 1, inquiry_id: 7, version: 3,
      status: "sent", target_drug: "合成薬", answer: "元の退院の回答"}]};
    h.answers["hc/pharmacy/discharge"] = {patient_id: 1, items: [], inquiry_owners: [{inquiry_id: 7, transition_id: 1, root_id: 2}]};
    for (const [header, line, allowed] of [[1, 2, true], [1, 3, false], [4, 5, false]]) {
      const choices = await run("dischargeChoices")(1, {root_id: line, details: {}}, {root_id: header, version: 1});
      const list = choices.spec.find(([key]) => key === "inquiry")[3];
      assert.equal(Object.hasOwn(list, "7:3"), allowed);
    }
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function checkSymptoms() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const timeline = JSON.parse(JSON.stringify(require("../../../fixtures/drug_timeline_reply.json").reply));
    const {from, to} = timeline, patient_id = 1;
    const base = {patient_id, source: "outcome", version: 1, recorded_at: 1798359000, drug_key: timeline.rows[0].key,
      drug_name: "合成薬", route: "経口", day: from, observed_at: from + "T23:55", kind: "use", result: "used",
      source_kind: "direct", outcome_id: 11, inquiry_id: 19, inquiry_version: 2, reference: "current", text: "合成の確認"};
    const items = [base, {...base, source_kind: "quote", day: to, observed_at: to, outcome_id: 12, use_id: 11, excluded: "quote"},
      {...base, day: to, observed_at: to, outcome_id: 13, kind: "assessment", item: "痛み", scale: "NRS", value: "0",
        result: "better"}, {...base, day: to, observed_at: to, outcome_id: 14, kind: "assessment", item: "痛み",
        scale: "合成尺度", value: "3", unit: "点", result: "same", use_id: 11}];
    const data = {patient_id, from, to, items, timeline, uses_available: true,
      coverage: {state: "partial", pending: 1, attachments: 2, as_of: 1798359000}};
    const panel = run("pharmacySymptoms")(1, () => true);
    const route = "hc/pharmacy/symptoms";
    assert.deepEqual(h.reads, []);
    h.answers[route] = p => p.detail ? {patient_id, reference: p.detail, text: "合成の原文"} : data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /未解析の投稿 1件.*未解析の添付 2件/s);
    assert.match(content(panel), /実使用 1回.*引用 1件/s);
    assert.match(content(panel), /NRS 0.*対象の使用回は不明.*合成尺度 3 点.*対象の使用/s);
    assert.match(content(panel), /処方の記録が無い期間/);
    assert.match(content(panel), /この使用回の再評価/);
    const [drug, date] = findAll(panel, n => n.tagName === "select");
    drug.value = base.drug_key; date.value = from; date.onchange();
    assert.doesNotMatch(content(panel), /NRS 0/);
    const origin = find(panel, n => n.tagName === "summary" && n.textContent === "元の記録");
    origin.focus();
    origin.parentNode.open = true; await origin.parentNode.ontoggle();
    assert.match(content(panel), /合成の原文/);
    assert.deepEqual(h.reads.at(-1), [route, {patient: 1, from, to, detail: "current"}]);
    origin.parentNode.open = false; await origin.parentNode.ontoggle();
    assert.doesNotMatch(content(panel), /合成の原文/);
    assert.equal(document.activeElement, origin);
    assert.equal(drug.value, base.drug_key);
    assert.equal(date.value, from);
    h.answers[route] = () => Promise.reject(Object.assign(new Error("拒否"), {code: "project_not_allowed"}));
    origin.parentNode.open = true; await origin.parentNode.ontoggle();
    assert.doesNotMatch(content(panel), /実使用 1回|合成の確認/);
    let finish;
    h.answers[route] = () => new Promise(resolve => {finish = resolve;});
    panel.open = true;
    const pending = panel.ontoggle();
    await settle();
    run("hc.patient = 2");
    finish(data); await pending;
    assert.doesNotMatch(content(panel), /実使用 1回|合成の確認/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

async function checkAcrossMidnight() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const from = "2026-12-26", to = "2026-12-27";
    const base = {patient_id: 1, source: "outcome", drug_name: "合成錠", drug_key: "name:合成錠", day: from,
      outcome_id: 1, observed_at: from + "T23:55", version: 1, precision: "minute", kind: "use", result: "used"};
    const next = {...base, day: to, observed_at: to + "T00:12", use_id: 1, use_version: 1,
      use_observed_at: base.observed_at, use_precision: "minute"};
    const items = [base, {...base, observed_at: from, outcome_id: 2, precision: "day"},
      {...base, observed_at: from + "T16:00", outcome_id: 3},
      {...base, kind: "instruction", excluded: "instruction", source: "prescription", outcome_id: null},
      {...next, outcome_id: 4, kind: "assessment", result: "better", value: "0", scale: "NRS"},
      {...next, outcome_id: 5, excluded: "quote"}, {...next, outcome_id: 6, excluded: "quote", use_id: null, review_needed: true}];
    const data = {patient_id: 1, from, to, items, uses_available: true, coverage: {state: "missing"},
      timeline: {prescriptions: [], rows: [], absences: [], today: to}};
    const panel = run("pharmacySymptoms")(1, () => true);
    h.answers["hc/pharmacy/symptoms"] = p => p.from === to ? {...data, from: to, items: items.slice(4)} : data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /実使用 3回.*時刻まで確認 2回.*日付のみ 1回/s);
    assert.match(content(panel), /指示のみ・実使用未確認 1件.*引用 1件.*要確認 1件.*引用元の使用回を未特定/s);
    const [, day] = findAll(panel, n => n.tagName === "select");
    day.value = to; day.onchange();
    assert.doesNotMatch(content(panel), /実使用 [0-9]+回/);
    assert.match(content(panel), /頓用の実使用は未確認.*NRS 0.*対象の使用 2026-12-26 23:55/s);
    assert.equal(h.reads.length, 1);
    day.value = ""; day.onchange();
    assert.match(content(panel), /実使用 3回/);
    find(panel, n => n.type === "date").value = to;
    find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
    await settle();
    assert.doesNotMatch(content(panel), /実使用 [0-9]+回/);
    assert.match(content(panel), /頓用の実使用は未確認.*対象の使用 2026-12-26 23:55（使用記録 1 ・ 第1版 ・ 期間外・回数外）/s);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}

function checkUseGaps() {
  const render = (rows, available = true) => content(run("symptomSummary")({uses_available: available}, rows, ""));
  const unused = {kind: "use", excluded: "unused", observed_at: "2026-12-26", source_kind: "direct", line_kind: "prn"};
  assert.match(render([], false), /実使用の記録は未取得/);
  const a = {...unused, drug_name: "合成薬A", day: "2026-12-26", observed_at: "2026-12-26T23:55", precision: "minute"};
  const b = {kind: "instruction", excluded: "instruction", drug_name: "合成薬B", day: "2026-12-27"};
  for (const rows of [[unused], [a], [a, b], [a, {...b, day: a.day}], [a, {...b, drug_name: a.drug_name}]]) {
    assert.match(render(rows), /頓用の実使用は未確認.*未使用 1件/s);
    assert.doesNotMatch(render(rows), /実使用 0回/);
  }
  assert.match(render([a, b]), /指示のみ・実使用未確認 1件/);
  const detail = row => content(run("symptomEvents")({items: [row]}, [row], {}));
  assert.match(detail(a), /23:55.*この記録で未使用を確認.*合成薬A/s);
  assert.doesNotMatch(detail({...a, source_kind: "reported"}), /未使用を確認/);
  for (const rows of [[], [{kind: "instruction", excluded: "instruction"}], [{...unused, line_kind: "regular"}],
    [{...unused, observed_at: ""}], [{...unused, source_kind: "unknown"}], [unused, {kind: "mention", review_needed: true}]]) {
    assert.match(render(rows), /実使用は未確認/);
    assert.doesNotMatch(render(rows), /実使用 0回/);
  }
}

async function withTimelines(check) {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const day = "2026-12-21", patient_id = 1, inquiry_id = 3, inquiry_version = 2;
    const use = {patient_id, inquiry_id, inquiry_version, prescription_id: 6, position: 1,
      drug_name: "合成薬", version: 1, outcome_id: 11, day, source: "outcome", kind: "use", result: "used",
      precision: "minute", observed_at: day + "T09:00", source_kind: "direct", informant: "本人", evidence: "合成の確認",
      review_on: "", actor: 1, evaluator: "合成職員", use_id: null, text: "合成の確認"};
    const review = {...use, kind: "assessment", version: 2, outcome_id: 12, result: "better", use_id: 11,
      use_valid: true, observed_at: day + "T10:00", item: "痛み", scale: "NRS", value: "1"};
    const row = {...use, scene: "prn", timing: "prn", prescription_version: 1, events: [], observations: []};
    const timeline = {rows: [], prescriptions: [], absences: [], today: day};
    const entry = {inquiry_id, inquiry_version, patient_id, prescription_id: 6, status: "sent", sent_at: day + "T08:00",
      content: "合成の提案", target_version: 1, lines: [{...use, line_kind: "prn"}], history: [use, review], version: 2};
    const daily = "hc/pharmacy/life-timeline", symptoms = "hc/pharmacy/symptoms";
    h.answers["hc/pharmacy/outcomes"] = () => ({items: [entry], count: 1, plans: []});
    h.answers[daily] = () => ({day, patient_id, outcome_revision: String(entry.version), rules: [], exceptions: [], unmatched: [],
      items: [{...row, uses: entry.history[0].result === "used" ? [use] : [], reports: entry.history.slice(1)}]});
    h.answers[symptoms] = () => ({patient_id, outcome_revision: String(entry.version), from: day, to: day, uses_available: true, timeline,
      coverage: {state: "missing"}, items: entry.history});
    h.writes["pharmacy/outcome.record"] = body => {
      const index = entry.history.findIndex(e => e.outcome_id === body.supersedes);
      const record = {...entry.history[index], ...body.values, outcome_id: 13 + h.posts.length, version: ++entry.version};
      if (record.result === "unused") record.excluded = "unused";
      entry.history[index] = record;
      return {ok: true, data: {record}};
    };
    const left = run("pharmacyLifeTimeline")(patient_id, () => true), right = run("pharmacySymptoms")(patient_id, () => true);
    host.append(left, right);
    for (const panel of [left, right]) {panel.open = true; await panel.ontoggle();}
    assert.match(content(right), /NRS 1/);
    const edit = async (parent, name, label, result, value) => {
      const child = find(parent, n => n.tagName === "summary" && n.textContent === name).parentNode;
      child.open = true; await child.ontoggle();
      find(child, n => n.tagName === "button" && n.textContent === label).click();
      await settle();
      const form = child.querySelector("form");
      form.querySelector('[name="result"]').value = result;
      form.querySelector('[name="reason"]').value = "合成の訂正";
      if (value) form.querySelector('[name="value"]').value = value;
      form.dispatchEvent(new sandbox.Event("input"));
      return form;
    };
    const save = async (...inputs) => {
      const form = await edit(...inputs);
      await form.onsubmit({preventDefault() {}});
      await settle();
      return form;
    };
    await check({h, host, left, right, daily, symptoms, save, edit});
  } finally {host.remove(); h.restore();}
}

async function checkOutcomeRefresh() {
  await withTimelines(async ({h, left, right, daily, symptoms, save}) => {
    await save(right, "この使用回の再評価", "記録12を訂正", "worse", "6");
    for (const panel of [left, right]) {
      assert.match(content(panel), /NRS 6/);
      assert.doesNotMatch(content(panel), /NRS 1/);
    }
    await save(left, "この提案の実施確認・再評価", "記録11を訂正", "unused");
    assert.match(content(left.querySelector(".life-use")), /実際の使用.*未確認/s);
    assert.match(content(right), /頓用の実使用は未確認/);
    assert.equal(h.posts.length, 2);
    for (const route of [daily, symptoms]) assert.equal(h.reads.filter(([r]) => r === route).length, 3);
  });
}

const assessment = ["この使用回の再評価", "記録12を訂正", "worse", "6"];
const accessLost = () => Object.assign(new Error(), {code: "project_not_allowed", status: 403});

async function deniedTimeline(where) {
  await withTimelines(async ({h, host, left, right, symptoms, save}) => {
    const child = panel => find(panel, n => n.tagName === "summary" && n.textContent === "この使用回の再評価").parentNode;
    const basis = find(right, n => n.tagName === "summary" && n.textContent === "元の記録").parentNode;
    h.answers[symptoms] = q => ({patient_id: 1, reference: q.detail, text: "合成の原文候補"});
    basis.open = true;
    await basis.ontoggle();
    assert.match(content(basis), /合成の原文候補/);
    if (where === "save") {
      h.writes["pharmacy/outcome.record"] = () => ({ok: false, status: 403, data: {error: "not_qualified"}});
      await save(right, ...assessment);
    } else if (where === "basis") {
      h.answers[symptoms] = () => {throw accessLost();};
      await basis.ontoggle();
    } else {
      h.answers["hc/pharmacy/outcomes"] = () => {throw accessLost();};
      const node = child(left);
      node.open = true;
      await node.ontoggle();
    }
    assert.doesNotMatch(content(host), /NRS 1|合成薬|合成の確認|使用記録 11|合成の原文候補/);
    assert.match(content(host), /閲覧権限/);
    assert.equal(host.querySelector(".visit-task-form"), null);
    assert.equal(h.posts.length, where === "save" ? 1 : 0);
  });
}

async function lateTimeline() {
  await withTimelines(async ({h, left, right, daily, save}) => {
    const read = h.answers[daily], stale = read();
    let releaseOld, releaseNew;
    h.answers[daily] = () => new Promise(resolve => {releaseOld = () => resolve(stale);});
    const inFlight = left.ontoggle();
    h.answers[daily] = () => new Promise(resolve => {releaseNew = () => resolve(read());});
    const saved = save(right, ...assessment);
    assert.ok(await Promise.race([saved, (async () => {await settle(); await settle(); await settle(); return false;})()]),
      "保存の終了はもう一方の画面の応答を待たない");
    assert.match(content(right), /NRS 6/);
    releaseOld();
    await inFlight;
    assert.doesNotMatch(content(left), /NRS 1/);
    releaseNew();
    await settle();
    assert.match(content(left), /NRS 6/);
    assert.equal(h.posts.length, 1);
  });
}

async function uncertainTimeline() {
  await withTimelines(async ({h, left, right, save}) => {
    const write = h.writes["pharmacy/outcome.record"];
    h.writes["pharmacy/outcome.record"] = body => {write(body); return {unknown: true, data: {}};};
    const form = await save(right, ...assessment);
    assert.match(content(form), /保存結果を確認できません/);
    await find(form, n => n.tagName === "button" && n.textContent === "画面を更新する").onclick();
    await settle();
    for (const panel of [left, right]) {
      assert.match(content(panel), /NRS 6/);
      assert.doesNotMatch(content(panel), /NRS 1/);
    }
    assert.equal(h.posts.length, 1);
  });
}

async function newTimelineOwner() {
  await withTimelines(async ({h, left, right, daily}) => {
    const child = find(right, n => n.tagName === "summary" && n.textContent === assessment[0]).parentNode;
    let refuse;
    h.answers["hc/pharmacy/outcomes"] = () => new Promise((resolve, reject) => {refuse = () => reject(accessLost());});
    child.open = true;
    const pending = child.ontoggle();
    h.model.actor = 2;
    h.model.staff.push({...h.model.staff[0], staff_id: 2, name: "合成の交代職員"});
    for (const parent of [left, right]) parent.refreshActorRead();
    left.open = true;
    await left.ontoggle();
    const count = h.reads.filter(([route]) => route === daily).length;
    refuse();
    await pending;
    assert.ok(left.open);
    assert.match(content(left), /NRS 1/);
    assert.doesNotMatch(content(right), /NRS 1|閲覧権限/);
    assert.equal(h.reads.filter(([route]) => route === daily).length, count);
  });
}

async function closedTimelineDenial() {
  for (const side of ["left", "right"]) await withTimelines(async ({h, left, right, host, edit}) => {
    const parent = side === "left" ? left : right;
    let release;
    h.writes["pharmacy/outcome.record"] = () => new Promise(resolve => {
      release = () => resolve({ok: false, status: 403, data: {error: "project_not_allowed"}});
    });
    const form = await edit(parent, ...assessment);
    const writing = form.onsubmit({preventDefault() {}});
    await settle();
    parent.open = false;
    await parent.ontoggle();
    assert.ok(parent.querySelector("form"));
    release();
    await writing;
    await settle();
    assert.doesNotMatch(content(host), /合成薬|NRS 1/);
    assert.equal(host.querySelector("form"), null);
    assert.match(content(host), /閲覧権限/);
    assert.equal(h.posts.length, 1);
  });
}

async function mixedTimeline() {
  await withTimelines(async ({h, left, right, daily, symptoms, save}) => {
    const old = structuredClone(h.answers[symptoms]()), write = h.writes["pharmacy/outcome.record"];
    h.writes["pharmacy/outcome.record"] = body => {write(body); return {unknown: true, data: {}};};
    const form = await save(right, ...assessment);
    const read = h.answers[symptoms];
    assert.equal(old.items[1].value, "1");
    assert.equal(read().items[1].value, "6");
    h.answers[symptoms] = () => old;
    await find(form, n => n.tagName === "button" && n.textContent === "画面を更新する").onclick();
    await settle();
    h.answers[symptoms] = read;
    for (const panel of [left, right]) {
      assert.match(content(panel), /再評価の記録が変わりました/);
      assert.doesNotMatch(content(panel), /NRS [16]/);
    }
    for (const name of [daily, symptoms]) assert.equal(h.reads.filter(([route]) => name === route).length, 2);
    for (const panel of [left, right]) {
      await find(panel, n => n.tagName === "button" && n.textContent === "もう一度読み込む").onclick();
      await settle();
      assert.match(content(panel), /NRS 6/);
    }
    assert.equal(h.posts.length, 1);
  });
}

async function editingTimeline() {
  await withTimelines(async ({h, left, right, save, edit}) => {
    const form = await edit(left, "この提案の実施確認・再評価", "記録11を訂正", "unused");
    left.open = false;
    await left.ontoggle();
    await save(right, ...assessment);
    left.open = true;
    await left.ontoggle();
    assert.match(content(right), /NRS 6/);
    assert.match(content(left), /再表示を保留/);
    assert.equal(form.querySelector('[name="reason"]').value, "合成の訂正");
    assert.ok(sandbox.hasEditors(left));
    assert.equal(h.posts.length, 1);
    sandbox.trackEditor(form, false);
  });
}

async function checkSymptomsUxAndFocus() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = document.createElement("div");
  document.body.append(host);
  try {
    const from = "2026-12-14", to = "2026-12-27", patient_id = 1;
    const base = {patient_id, source: "outcome", version: 1, recorded_at: 1798359000, drug_key: "k1",
      drug_name: "合成頓用薬", route: "経口", day: from, observed_at: from + "T10:00", precision: "minute",
      kind: "use", result: "used", source_kind: "direct", outcome_id: 11, inquiry_id: 19, inquiry_version: 2,
      prescription_id: 6, position: 1, reference: "ref-1", text: "合成の確認"};
    const review = {...base, kind: "assessment", version: 2, outcome_id: 12, result: "better", use_id: 11,
      use_valid: true, observed_at: from + "T11:00", item: "痛み", scale: "NRS", value: "1"};
    const entry = {patient_id, inquiry_id: 19, inquiry_version: 2, prescription_id: 6, status: "sent",
      sent_at: from + "T08:00", content: "合成提案", target_version: 1, version: 2,
      lines: [{...base, line_kind: "prn"}], history: [base, review]};
    const data = {patient_id, from, to, items: [base], uses_available: true, coverage: {state: "ok"},
      timeline: {from, to, today: to, prescriptions: [], absences: [], rows: [{key: "k1", name: "合成頓用薬", lanes: 1, items: [], gaps: []}]}};
    const route = "hc/pharmacy/symptoms";
    h.answers[route] = p => ({...data, from: p.from || from, to: p.to || to});
    h.answers["hc/pharmacy/outcomes"] = () => ({items: [entry], count: 1, plans: []});
    const panel = run("pharmacySymptoms")(patient_id, () => true);
    host.append(panel);
    panel.open = true; await panel.ontoggle();

    // Filter clear button starts hidden, appears on selection, resets and focuses drug select.
    const [drug, date] = findAll(panel, n => n.tagName === "select");
    const clearBtn = find(panel, n => n.tagName === "button" && n.textContent === "絞り込みを解除");
    assert.ok(clearBtn, "missing clear filter button");
    assert.equal(clearBtn.hidden, true);
    drug.value = "k1"; drug.onchange();
    assert.equal(clearBtn.hidden, false);
    clearBtn.onclick();
    assert.equal(drug.value, "");
    assert.equal(date.value, "");
    assert.equal(clearBtn.hidden, true);
    assert.equal(document.activeElement, drug);
    assert.equal(h.reads.length, 1);

    // Date range validation error clears on input.
    const [startInput, endInput] = findAll(panel, n => n.type === "date");
    const form = find(panel, n => n.tagName === "form");
    startInput.value = "2026-12-27"; endInput.value = "2026-12-14";
    form.onsubmit({preventDefault() {}});
    assert.match(content(panel), /731日以内/);
    endInput.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.doesNotMatch(content(panel), /731日以内/);

    // Period submit restores focus to submit button.
    startInput.value = from; endInput.value = to;
    const submitBtn = find(panel, n => n.tagName === "button" && n.textContent === "この期間を表示");
    submitBtn.focus();
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(document.activeElement?.textContent, "この期間を表示");

    // Do not steal focus when moved outside during async period reload.
    let release;
    const outside = document.createElement("button");
    document.body.append(outside);
    h.answers[route] = p => new Promise(done => {release = () => done({...data, from: p.from || from, to: p.to || to});});
    find(panel, n => n.tagName === "button" && n.textContent === "この期間を表示").focus();
    find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
    outside.focus();
    release();
    await settle();
    assert.equal(document.activeElement, outside);
    outside.remove();

    // Unsaved editor in outcome form blocks filter and period changes with a return button.
    h.answers[route] = p => ({...data, from: p.from || from, to: p.to || to});
    const reeval = find(panel, n => n.tagName === "summary" && n.textContent === "この使用回の再評価").parentNode;
    reeval.open = true; await reeval.ontoggle();
    find(reeval, n => n.tagName === "button" && n.textContent === "記録12を訂正").onclick();
    await settle();
    const reason = reeval.querySelector('[name="reason"]');
    reason.value = "未保存の訂正";
    reason.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    const readsBefore = h.reads.length;
    const [dSel] = findAll(panel, n => n.tagName === "select");
    dSel.value = "k1"; dSel.onchange();
    assert.equal(dSel.value, "");
    assert.match(content(panel), /未保存の入力があります/);
    const returnBtn = find(panel, n => n.tagName === "button" && n.textContent === "未保存の入力に戻る");
    assert.ok(returnBtn, "missing return-to-editor button");
    returnBtn.onclick();
    assert.equal(document.activeElement, reason);
    find(panel, n => n.tagName === "form").onsubmit({preventDefault() {}});
    assert.equal(h.reads.length, readsBefore);
    for (const node of sandbox.editingControls(panel)) sandbox.trackEditor(node, false);

    // Actor switch clears resume state.
    panel.refreshActorRead();
  } finally {host.remove(); h.restore();}
}

module.exports = [
  ...["read", "save", "basis"].map(where =>
    whenPharmacy(collected("930 親と原文から権限外の使用回を外す " + where, () => deniedTimeline(where)))),
  whenPharmacy(collected("930 閉じた時系列の保存拒否を両方へ反映", closedTimelineDenial)),
  whenPharmacy(collected("930 再照会で異なる評価版を混ぜずに保留", mixedTimeline)),
  whenPharmacy(collected("930 更新中の時系列に旧応答を戻さない", lateTimeline)),
  whenPharmacy(collected("930 保存結果の再照会で両方の時系列を更新", uncertainTimeline)),
  whenPharmacy(collected("930 同時編集中の別の入力を残す", editingTimeline)),
  whenPharmacy(collected("930 交代前の拒否で次の職員の時系列を消さない", newTimelineOwner)),
  whenPharmacy(collected("930 refreshes both open timelines after a linked correction", checkOutcomeRefresh)),
  whenPharmacy(collected("930 distinguishes unavailable, unknown and direct nonuse", checkUseGaps)),
  whenPharmacy(collected("930 separates daily counts, ambiguous reposts and earlier use references", checkAcrossMidnight)),
  whenPharmacy(collected("930 symptoms preserve evidence and reject stale responses", checkSymptoms)),
  whenPharmacy(collected("930 symptoms guard unsaved edits, clear filters and restore focus", checkSymptomsUxAndFocus)),
  whenPharmacy(collected("929 discharge inquiry owner", checkDischargeInquiryOwner)),
  whenPharmacy(collected("929 discharge releases old records", checkDischargeRead)),
  whenPharmacy(collected("N02 continuation names the affected row only", checkContinuationOneDrug)),
  whenPharmacy(collected("N02 前回定期の保留行だけを保存行番号で照合し、職員交代で破棄", checkRegularContinuation)),
  whenPharmacy(collected("N02 continuation opens stays and packs", checkContinuationOriginals)),
  whenPharmacy(collected("N02 continuation reads a whole prescription once", checkContinuationRows)),
  whenPharmacy(collected("N03 first visit apart from today", checkFirstVisitHandoff)),
];
