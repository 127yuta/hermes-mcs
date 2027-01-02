"use strict";
// Cooperation and pharmacy office screens, group links, module rules, professionals and the stale-snapshot band.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, button, settle, reply, timers} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {direct, whenPharmacy} = require("../registry");

// Link writes also refresh the navigation counts. Check requests after the UI has handled any read failures.
function linkFixture(run, enabled) {
  const home = run("hc"), clock = run("Date"), now = clock.now;
  const {scope, scopeResolved, navLoaded, navCounts, enabled: wasEnabled, actor, csrf} = home;
  const original = {api: sandbox.api, fetch: sandbox.fetch, reviewAction: sandbox.reviewAction};
  const reads = [], badges = [];
  assert.equal(run("pendingBadges"), null);
  clock.now = () => Date.UTC(2026, 11, 17, 16);
  Object.assign(home, {scope: "all", scopeResolved: null, enabled, navLoaded: true, navCounts: {today: 0, visits: 0}});
  return {
    reads,
    respond(lookup) {
      sandbox.api = async (route, params) => {
        const query = [route, structuredClone(params)];
        if (route === "followups") {badges.push(query); return {counts: {task: 2}};}
        if (route === "hc/days") {badges.push(query); return {days: [{planned: 3, done: 1}]};}
        reads.push(query);
        return lookup(route, params);
      };
    },
    async checkBadges(writes) {
      await run("pendingBadges?.done");
      const refresh = [["followups", {badge: "counts"}]];
      if (enabled) refresh.push(["hc/days", {from: "2026-12-18", view: "badge"}]);
      assert.deepEqual(badges, Array(writes).fill(refresh).flat());
      if (writes) assert.deepEqual([home.navCounts.today, home.navCounts.visits], [2, enabled ? 4 : null]);
    },
    restore() {
      clock.now = now;
      Object.assign(home, {scope, scopeResolved, navLoaded, navCounts, enabled: wasEnabled, actor, csrf});
      Object.assign(sandbox, original);
      run('renderNavBadges("today"); renderNavBadges("visits")');
    }
  };
}

// Individual preferences and a shared end date must survive the form/confirmation boundary.
async function checkCandidateRetry() {
  const run = code => vm.runInContext(code, sandbox), links = linkFixture(run, false);
  const patient = {name: "合成 花子", patient_id: 8, version: 3, destination: "合成 南宅", assigned: 2};
  const sameName = {...patient, patient_id: 9, destination: "合成 北宅", assigned: 1};
  const initial = structuredClone([patient, sameName]);
  const candidates = ["hc/professional-candidates", {patient: 8}];
  try {
    links.respond(route => {
      if (route === "hc/patient-organizations") return {items: [], professionals: []};
      if (route !== candidates[0] || links.reads.length === 2) throw new Error("synthetic");
      return {items: [], projects: [11], patient_version: links.reads.length === 3 ? 2 : 3};
    });
    const section = run("organizationSection")(patient, () => true, {kind: "patient_room", project_id: 11});
    await settle();
    button(section, "MCSの所属から選ぶ").click(); await settle();
    const picker = section.querySelector(".professional-picker");
    assert.match(content(picker), /所属を取得できませんでした/);
    assert.doesNotMatch(content(picker), /0人|担当なし|候補はありません/);
    button(picker, "もう一度読み込む").click(); await settle();
    assert.match(content(picker), /患者情報を更新/);
    assert.doesNotMatch(content(picker), /候補はありません/);
    button(section, "候補を閉じる").click();
    button(section, "MCSの所属から選ぶ").click(); await settle();
    assert.match(content(picker), /新しい候補はありません/);
    assert.deepEqual(links.reads, [["hc/patient-organizations", {patient: 8, professionals: 1}],
      candidates, candidates, candidates]);
    assert.deepEqual([patient, sameName], initial);
  } finally {links.restore();}
}

async function checkMcsProfessionals() {
  const run = code => vm.runInContext(code, sandbox);
  const patient = {name: "合成 患者", patient_id: 7, version: 2};
  const mcs = {kind: "patient_room", project_id: 11, project_ids: [11, 22]};
  const first = {name: "合成 そら", profession: "看護師", organization: "合成 訪問室", sender_id: "51",
    observed_at: 1764900001, revision: "choice-one"};
  const second = {...first, organization: "合成 相談室", sender_id: "52", revision: "choice-two"};
  const data = {projects: [11, 22], patient_version: 2, items: [first, second]};
  let dialog, accept = false, linked = [], source = data;
  const posts = [], links = linkFixture(run, false);
  const organizations = ["hc/patient-organizations", {patient: 7, professionals: 1}];
  const candidates = ["hc/professional-candidates", {patient: 7}];
  try {
    run("hc.actor = 1");
    links.respond(route => {
      if (route === "hc/patient-organizations") return {items: [], professionals: linked};
      if (route === "hc/professional-candidates") return source;
      throw new Error(`unexpected ${route}`);
    });
    sandbox.reviewAction = async review => {dialog = review; return accept;};
    sandbox.fetch = async (route, options) => {
      posts.push([route, JSON.parse(options.body)]);
      if (route.endsWith(".link")) {
        linked = [{...second, revision: null, professional_id: 41, source_revision: "sources"}];
        source = {...data, items: [first]};
        return reply({record: {patient_id: 7, professional_id: 41}});
      }
      linked = []; source = data;
      return reply({done: true});
    };
    const section = run("organizationSection")(patient, () => true, mcs); await settle();
    assert.deepEqual(links.reads, [organizations], "only read posts when the operator opens the choices");
    button(section, "MCSの所属から選ぶ").click(); await settle();
    assert.deepEqual(links.reads, [organizations, candidates]);
    const picker = section.querySelector(".professional-picker");
    assert.match(content(picker), /候補 2件/);
    const field = picker.querySelector("input");
    field.value = "相談"; field.oninput();
    assert.match(content(picker), /候補 1件/); assert.doesNotMatch(content(picker), /合成 訪問室/);
    button(picker, "紐付ける").click(); await settle();
    assert.equal(posts.length, 0);
    assert.match(dialog.fields[0][1], /患者ID 7/);
    assert.deepEqual(Array.from(dialog.fields[3]), ["所属", second.organization]);
    await links.checkBadges(0);
    accept = true; button(picker, "紐付ける").click(); await settle();
    await links.checkBadges(1);
    assert.deepEqual(posts[0], ["api/hc/patient-professional.link", {patient: 7, revision: "choice-two", actor: 1}]);
    assert.match(content(section), /MCS送信者ID 52/);
    const summary = content(run("professionalSummary")([first, second]));
    assert.match(summary, /MCS送信者ID 51/); assert.match(summary, /MCS送信者ID 52/);
    assert.doesNotMatch(content(run("professionalSummary")([first])), /送信者ID/);
    button(section, "候補を閉じる").click();
    button(section, "紐付けを解除").click(); await settle();
    await links.checkBadges(2);
    assert.deepEqual(posts[1], ["api/hc/patient-professional.end", {patient: 7, id: 41, actor: 1, source_revision: "sources"}]);
    source = {...data, patient_version: 3};
    button(section, "MCSの所属から選ぶ").click(); await settle();
    assert.match(content(picker), /患者情報を更新/);
    assert.equal(button(picker, "紐付ける"), null);
    const group = run("organizationSection")(patient, () => true, {project_id: 33, kind: "facility_group"});
    await settle(); assert.equal(group.querySelector(".professional-contacts").hidden, true);
    await links.checkBadges(2);
    assert.deepEqual(links.reads, [organizations, candidates, organizations, candidates, organizations, candidates, organizations]);
    section.updateRoom(null);
    assert.equal(section.querySelector(".professional-contacts"), null);
    section.updateRoom({mcs: {project_id: null}, history: [{kind: "patient_room"}]});
    await settle();
    assert.equal(section.querySelector(".professional-contacts").hidden, true);
    assert.deepEqual(links.reads.at(-1), organizations);
    assert.equal(posts.length, 2);
  } finally {links.restore();}
}
// ---------- MCS links to a facility group room (homecare.js: chip, sheet card, link form) ----------
async function checkGroupLinkScreens() {
  const run = code => vm.runInContext(code, sandbox);
  const links = linkFixture(run, true);
  try {await exerciseGroupLinks(run, links);}
  finally {links.restore(); run("state.project = null");}
}
async function exerciseGroupLinks(run, links) {
  const chips = document.getElementById("patient-chips");
  run('hc.actor = 1; hc.csrf = "synthetic"; state.project = 13');
  // A group room gets one chip with its resident count, never one chip per resident.
  const residents = [1, 2, 3].map(id => ({patient_id: id, name: `合成 入居者${id}`}));
  sandbox.api = async () => ({kind: "facility_group", patient: null, patients: residents});
  await run("showLinkedPharmacyPatient(13)");
  assert.deepEqual(chips.querySelectorAll(".hc-linked").map(node => node.textContent), ["施設グループ（入居者3名）"]);
  const originalScope = run("hc.scope"), resolved = run("hc.scopeResolved");
  run('hc.scope = "person:2"; hc.scopeResolved = {projects: [13], patients: [2]}');
  sandbox.api = async (kind, params) => {
    assert.equal(kind, "hc/linked");
    assert.equal(params.header, 1);
    assert.equal(params.scope, "person:2");
    return {kind: "facility_group", residents: 1};
  };
  await run("showLinkedPharmacyPatient(13)");
  assert.deepEqual(chips.querySelectorAll(".hc-linked").map(node => node.textContent), ["施設グループ（表示範囲内の入居者1名）"]);
  sandbox.api = async () => ({kind: "patient_room", patient: residents[0]});
  await run("showLinkedPharmacyPatient(13)");
  assert.equal(chips.querySelectorAll(".hc-linked").length, 0);
  Object.assign(run("hc"), {scope: originalScope, scopeResolved: resolved});
  sandbox.api = async () => ({kind: "patient_room", patient: residents[0], patients: [residents[0]]});
  await run("showLinkedPharmacyPatient(13)");
  assert.deepEqual(chips.querySelectorAll(".hc-linked").map(node => node.textContent), ["患者情報　合成 入居者1"]);
  sandbox.api = async () => ({kind: "patient_room", patient: null, patients: []});
  await run("showLinkedPharmacyPatient(13)");
  assert.equal(chips.querySelectorAll(".hc-linked").length, 0, "an unresolved room cannot retain its former patient's shortcut");
  const error = document.getElementById("error");
  error.hidden = true;
  let rejectLink;
  sandbox.api = () => new Promise((_, reject) => {rejectLink = reject;});
  const reading = run("showLinkedPharmacyPatient(13)");
  run("state.project = null");
  rejectLink(Error("合成 取得失敗"));
  await reading;
  assert.equal(error.hidden, true, "a late link error must not follow the reader to another screen");
  run("state.project = 13");
  const currentLink = run("showLinkedPharmacyPatient(13)");
  rejectLink(Error("合成 取得失敗"));
  await currentLink;
  assert.equal(error.hidden, false);
  error.hidden = true;
  // A resident's sheet shows a shared room's brief under a notice that other residents' posts are in it.
  sandbox.api = async () => ({sections: []});
  const shared = content(run('mcsCard({project_id: 13, patient_name: "見本ホーム", kind: "facility_group", residents: 3}, () => true)'));
  assert.match(shared, /見本ホーム（施設グループ（入居者3名））/);
  assert.match(shared, /施設グループ（入居者3名）で共有しています。ほかの入居者についての投稿も含まれます。/);
  assert.doesNotMatch(content(run('mcsCard({project_id: 11, patient_name: "合成 花子", kind: "patient_room"}, () => true)')), /共有/);
  // Confirm the room's name, the ledger ID and the room ID before sending a link.
  const posted = [], preview = ["hc/linked", {project: 13, preview: 1}];
  let dialog = null;
  sandbox.fetch = async (route, init) => {posted.push([route, JSON.parse(init.body)]); return reply({ok: true});};
  let room = {kind: "facility_group", patient_name: "見本ホーム", revision: "preview", in_use: true};
  links.respond(route => {
    if (route === "hc/linked") return room;
    throw new Error(`unexpected ${route}`);
  });
  const linkBox = run('el("div")');
  const ledger = {patient: {patient_id: 7, name: "合成 花子", version: 3}, mcs: {project_id: null}, history: [{link_id: 14}], candidates: []};
  run("mcsLink")(linkBox, ledger, async () => {});
  const form = linkBox.querySelector("form");
  for (const id of ["1.3e1", "0x0d", "-1", "1.5", "000", "", "9007199254740993"]) {
    form.querySelector("input").value = id;
    await form.onsubmit({preventDefault() {}});
    assert.match(content(linkBox), /部屋IDを数字で入力/);
    // The same summary and field mark as every other patient form, not a line of its own.
    assert.equal(form.querySelector("input").getAttribute("aria-invalid"), "true");
    assert.equal(form.querySelector(".form-problems").hidden, false);
  }
  assert.deepEqual(links.reads, []);
  await links.checkBadges(0);
  form.querySelector("input").value = "１３";
  sandbox.reviewAction = async review => {dialog = review; return false;};
  await form.onsubmit({preventDefault() {}}); await settle();
  assert.match(dialog.description, /施設グループです。複数の入居者で同じ部屋を共有/);
  assert.match(dialog.fields[0][1], /合成 花子.*患者ID 7/);
  assert.equal(dialog.fields[1][1], "13");
  assert.equal(dialog.fields[2][1], "見本ホーム");
  assert.deepEqual(posted, [], "a refused confirmation links nothing");
  assert.deepEqual(links.reads, [preview]);
  await links.checkBadges(0);
  sandbox.reviewAction = async () => true;
  await form.onsubmit({preventDefault() {}}); await settle();
  assert.deepEqual(posted, [["api/hc/link", {patient: 7, project: 13, expected_history: 14, expected_patient_version: 3, expected_room: "preview", actor: 1}]]);
  assert.deepEqual(links.reads, [preview, preview]);
  await links.checkBadges(1);
  const pair = {project_id: 11, project_ids: [11, 22], patient_name: "合成 花子"};
  room = {...pair, kind: "patient_room", revision: "pair", in_use: false};
  sandbox.reviewAction = async review => {dialog = review; return false;};
  run("mcsLink")(linkBox, {...ledger, candidates: [pair]}, async () => {});
  assert.match(content(linkBox), /合成 花子（MCS ID 11 \/ 22）を確認/);
  linkBox.querySelector(".room-candidate").click(); await settle();
  assert.equal(dialog.fields[1][1], "11 / 22");
  assert.equal(dialog.fields[3][1], "医療者側と患者側の両方");
  assert.equal(posted.length, 1, "cancelling the paired preview writes nothing");
  const previews = [preview, preview, ["hc/linked", {project: 11, preview: 1}]];
  assert.deepEqual(links.reads, previews);
  await links.checkBadges(1);
  const held = {kind: "patient_room", project_id: null, patient_name: null, on_hold: true, decision_projects: [11, 22]};
  assert.equal(run('directoryState({patient_id: 7, mcs_state: "on_hold"})'), "held");
  assert.match(content(run("mcsCard")(held, () => true)), /連携を保留/);
  run("mcsLink")(linkBox, {...ledger, mcs: {...held, decision_projects: undefined, restricted: true}}, async () => {});
  assert.match(content(linkBox), /この閲覧範囲では対応付けを変更できません/);
  assert.doesNotMatch(content(linkBox), /11|22|対応付けを解除|タイムラインを開く|MCSの投稿・背景を開く/);
  run("mcsLink")(linkBox, {...ledger, mcs: held}, async () => {});
  assert.match(content(linkBox), /連携を保留/);
  assert.deepEqual(linkBox.querySelectorAll("button").map(node => node.textContent), ["対応付けを解除"]);
  sandbox.reviewAction = async review => {dialog = review; return true;};
  linkBox.querySelector(".text-button").click(); await settle();
  assert.equal(dialog.fields[1][1], "11 / 22");
  assert.deepEqual(posted[1], ["api/hc/unlink", {patient: 7, project: 11, expected_projects: [11, 22],
    expected_history: 14, expected_patient_version: 3, actor: 1}]);
  await links.checkBadges(2);
  const automatic = {kind: "patient_room", project_id: 11, project_ids: [11, 22], patient_name: "合成 検証", confirm_revision: "pair-rev"};
  run("mcsLink")(linkBox, {...ledger, history: [{link_id: -7}], mcs: automatic}, async () => {});
  const verify = linkBox.querySelectorAll("button").find(node => node.textContent === "対応付けを確認");
  assert.match(content(linkBox), /在宅協力/);
  sandbox.reviewAction = async review => {dialog = review; return false;};
  verify.click(); await settle();
  assert.equal(dialog.fields[1][1], "11 / 22");
  assert.match(dialog.description, /患者未確定/);
  assert.equal(posted.length, 2);
  await links.checkBadges(2);
  sandbox.reviewAction = async () => true;
  verify.click(); await settle();
  assert.deepEqual(posted[2], ["api/hc/link", {patient: 7, project: 11, confirm_current: true, expected_room: "pair-rev",
    expected_history: -7, expected_patient_version: 3, actor: 1}]);
  await links.checkBadges(3);
  // The linked state names the shared room as a group.
  run("mcsLink")(linkBox, {...ledger, mcs: {project_id: 13, patient_name: "見本ホーム", kind: "facility_group", residents: 3}}, async () => {});
  assert.match(content(linkBox), /見本ホーム（MCS ID 13）を施設グループ（入居者3名）として対応付けています。/);
  assert.deepEqual(links.reads, previews);
  assert.equal(posted.length, 3);
}
// #1025 F5-3: a finding kind's label comes from the module's declaration in the meta, its wording from the module script.
async function checkModuleCheckRules() {
  const run = code => vm.runInContext(code, sandbox);
  const saved = run("hc.meta");
  try {
    run('hc.meta = {...(hc.meta || {}), check_rules: {nursing_visit_frequency: "合成の回数の確認", pharmacy_weekly_limit: "週の訪問回数が目安を超過", pharmacy_no_coverage: "保険の別が未登録", pharmacy_spacing_medical_weekly: "訪問の間隔を確認（医療）", pharmacy_spacing_care_six_days: "訪問の間隔を確認（介護）", pharmacy_spacing_six_days: "訪問の間隔を確認", pharmacy_spacing_exception: "例外対象者の訪問を確認"}}');
    assert.equal(run('checkLabel({rule: "nursing_visit_frequency", detail: {}})'), "合成の回数の確認", "a module's finding kind takes the declared label");
    assert.deepEqual([...Object.keys(run("CHECK_RULES"))].filter(rule => rule.startsWith("pharmacy_")), [], "the shared script names no pharmacy finding kind");
    const labels = [...run('["pharmacy_weekly_limit", "pharmacy_no_coverage", "pharmacy_spacing_medical_weekly", "pharmacy_spacing_care_six_days", "pharmacy_spacing_six_days", "pharmacy_spacing_exception"].map(rule => checkLabel({rule, detail: {}}))')];
    assert.deepEqual(labels, ["週の訪問回数が目安を超過", "保険の別が未登録", "訪問の間隔を確認（医療）", "訪問の間隔を確認（介護）", "訪問の間隔を確認", "例外対象者の訪問を確認"]);
    // The filter of the results names a module's kinds the same way, not "その他" (objects from the vm realm compare as JSON).
    const choices = JSON.parse(run('JSON.stringify(checkRuleChoices([{rule: "pharmacy_weekly_limit"}, {rule: "pharmacy_no_coverage"}, {rule: "pharmacy_weekly_limit"}, {rule: "synthetic_unknown_kind"}]))'));
    assert.deepEqual(choices, [["pharmacy_weekly_limit", "週の訪問回数が目安を超過（2）"], ["pharmacy_no_coverage", "保険の別が未登録（1）"], ["synthetic_unknown_kind", "その他（1）"]], "the filter names a module's finding kinds by their declared labels");
    const explain = rule => run(`checkExplanation({rule: ${JSON.stringify(rule)}, detail: {week: "2026-01-12", count: 3, limit: 2}}, {})`);
    assert.equal(explain("no_start_time"), "訪問時間の重なりを判定できません。", "the core's own kinds keep their wording");
    assert.equal(run('checkExplanation({rule:"staff_event_overlap", detail:{times:[["10:15","10:45"],[null,null]]}}, {})'),
      "職員の予定 10:15〜10:45、終日");
    assert.equal(run('checkExplanation({rule:"staff_meeting_overlap", detail:{times:[["11:00","11:15"]],travel:[[10,5]]}}, {})'),
      "会議 11:00〜11:15（移動 前10分・後5分）");
    assert.match(run('checkExplanation({rule:"staff_event_overlap", detail:{times:[[null,null]], dates:["2027-01-01"]}}, {})'),
      /職員の予定 .*1\/1\(金\) 終日/);
    assert.match(run('checkExplanation({rule:"staff_meeting_overlap", detail:{times:[["00:50","01:00"]], dates:["2027-01-01"], travel:[[10,0]]}}, {})'),
      /会議 .*1\/1\(金\) 00:50〜01:00（移動 前10分）/);
    const counted = detail => run(`checkExplanation({rule: "nursing_visit_frequency", detail: ${JSON.stringify(detail)}}, {})`);
    assert.equal(counted({period: "week", from: "2026-01-12", count: 4, limit: 3, unit: "days", label: "訪問日数"}),
      `${run('dayLabel("2026-01-12")')}からの週に期間内で訪問日数 4日 ・ 目安 3日`, "a declared limit is explained without a module script");
    assert.equal(counted({period: "month", from: "2026-01-01", count: 9, limit: 8, unit: "visits", label: "訪問回数"}),
      "2026年1月に期間内で訪問回数 9回 ・ 目安 8回");
    run('var metaBefore = hc.meta; hc.meta = {...hc.meta, qualifications: {"core.clerk": "事務"}, qualification_labels: {"core.clerk": "事務", "core.nurse": "看護師"}}');
    assert.equal(run('qualificationLabel("core.nurse")'), "看護師", "a held qualification keeps its name while no enabled module uses it");
    assert.equal(run('recordCheckOptions("qualifications", []).length'), 1, "a name alone does not make it a choice");
    run("hc.meta = metaBefore");
    assert.equal(explain("nursing_visit_frequency"), "", "an undescribed module kind has no explanation");
    // The suite also runs without the pharmacy scripts: then no pharmacy wording is left in the shared script.
    if (!run("Boolean(hc.modules.pharmacy)")) {
      assert.equal(explain("pharmacy_no_coverage"), "", "the pharmacy wording lives in the pharmacy script");
      return;
    }
    run("hc.meta.modules = []");
    assert.equal(explain("pharmacy_weekly_limit"), "", "disabled modules cannot explain a finding");
    run('hc.meta.modules = [{name: "pharmacy"}]');
    assert.equal(explain("pharmacy_weekly_limit"), `${run('dayLabel("2026-01-12")')}からの週に期間内で3件 ・ 目安 2件`);
    assert.match(run('hc.modules.pharmacy.checkHelp({label: "薬局"})'), /医療保険の患者の週の回数は日曜〜土曜[\s\S]*期間内の訪問だけを数えます/);
    assert.match(run('hc.modules.pharmacy.checkHelp({label: "薬局"})'), /訪問日ごとの保険の別や回数の例外/);
    assert.equal(explain("pharmacy_no_coverage"), "訪問日の保険の別を確認してください。登録がないため、訪問間隔を判定できません。");
    const medical = {unit: "week", value: 1}, care = {unit: "gap", value: 6};
    const missing = options => run(`checkExplanation({rule: "pharmacy_no_coverage",
      detail: {coverage_options: ${JSON.stringify(options)}}}, {})`);
    assert.match(missing([{medical, care}]), /医療保険なら週1回まで、介護保険なら6日以上の間隔/);
    assert.equal(missing([{medical}]), explain("pharmacy_no_coverage"), "never show just one possible insurance");
    assert.equal(missing([{medical, care}, {medical, care}]), explain("pharmacy_no_coverage"), "missing dates are not guessed");
    const dates = missing([{first: "2026-01-04", last: "2026-01-08", medical, care},
      {first: "2026-01-11", last: "2026-01-11", medical, care: medical}]);
    assert.match(dates, /1\/4.*1\/8.*介護保険なら6日以上.*1\/11.*介護保険なら週1回まで/);
    assert.equal(run('checkRuleChoices([{rule: "pharmacy_spacing_exception"}])[0][1]'), "例外対象者の訪問を確認（1）");
    assert.equal(run('checkExplanation({rule:"pharmacy_spacing_exception", detail:{criterion:{unit:"gap", value:8}}}, {})'),
      "8日以上の間隔が目安です。");
    const revised = (unit, value) => run(`checkExplanation({rule: "pharmacy_spacing_care_six_days",
      detail: {criterion: ${JSON.stringify({name: "care_six_days", unit, value, since: "2026-01-11", source: "合成"})}}}, {})`);
    assert.equal(revised("week", 1), "週1回までが目安です。");
    assert.equal(revised("gap", 8), "8日以上の間隔が目安です。");
    assert.equal(revised("week", 0), "訪問の間隔と回数の目安を確認できません。");
    assert.equal(revised("unknown", 1), "訪問の間隔と回数の目安を確認できません。");
    assert.equal(explain("pharmacy_spacing_medical_weekly"), "週1回までが目安です。");
    assert.equal(explain("pharmacy_spacing_exception"), "週2回までが目安です。");
    assert.equal(explain("pharmacy_spacing_care_six_days"), "6日以上の間隔が目安です。");
    assert.equal(explain("pharmacy_spacing_six_days"), "6日以上の間隔が目安です。");
  } finally {
    run("hc").meta = saved;
  }
}
// A5-1: past the hourly republish plus two ticks, the today screen and the patient list both start with
// a band that names the data's age without claiming nothing new arrived; the 30-minute refresh mark alone raises none.
async function checkStaleSnapshotBand() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const saved = {api: sandbox.api, snapshotAt: run("state.snapshotAt"), enabled: run("hc.enabled"), todayKind: run("hc.todayKind"),
    resident: run("hc.resident"), user: run("hc.user")};
  const realNow = run("Date.now"), now = 1_800_000_000;
  const listBands = () => byId("directory-tools").querySelectorAll(".stale-band");
  const todayBands = () => byId("panel-view").querySelectorAll(".stale-band");
  const shown = bands => bands.filter(band => !band.hidden);
  try {
    run(`Date.now = () => ${now} * 1000`);
    run('hc.enabled = false; hc.todayKind = ""; hc.resident = false; hc.user = null');
    sandbox.api = async () => ({items: [], next_cursor: null, not_counted: []});
    run(`state.snapshotAt = ${now} - 31 * 60`);
    await run("showToday()");
    assert.equal(byId("refresh").classList.contains("stale"), true, "the refresh control still marks 30 minutes");
    assert.equal(listBands().length, 1);
    assert.equal(todayBands().length, 1);
    assert.equal(byId("panel-view").querySelector(".hc-today").firstElementChild, todayBands()[0], "the band leads the today screen");
    assert.equal(byId("directory-tools").firstElementChild, listBands()[0], "the band leads the patient list controls");
    assert.deepEqual(shown([...listBands(), ...todayBands()]), [], "31 minutes is normal running: no band");
    run(`state.snapshotAt = ${now} - (3600 + 1200); snapshotNote()`);
    assert.deepEqual(shown([...listBands(), ...todayBands()]), [], "no band at the threshold itself");
    assert.equal(listBands()[0].textContent + todayBands()[0].textContent, "", "a hidden band carries no text");
    run(`state.snapshotAt = ${now} - (3600 + 1201); snapshotNote()`);
    for (const band of [listBands()[0], todayBands()[0]]) {
      assert.equal(band.hidden, false, "past the threshold both screens show the band");
      assert.equal(band.getAttribute("role"), "status");
      assert.equal(band.textContent, "表示は1時間前のものです。新着なしとは限りません。");
    }
    assert.equal(byId("reader-age").hidden, false);
    assert.equal(byId("reader-age").textContent, listBands()[0].textContent);
    await run("showToday()");
    run("snapshotNote(); snapshotNote()");
    assert.equal(listBands().length, 1, "repeated notes keep one band on the list");
    assert.equal(todayBands().length, 1, "a redrawn today screen keeps one band");
    assert.equal(todayBands()[0].hidden, false, "a redrawn today screen shows the band at once");
    run(`state.snapshotAt = ${now} - 600; snapshotNote()`);
    assert.deepEqual(shown([...listBands(), ...todayBands()]), [], "a fresh snapshot clears both bands");
    assert.equal(byId("reader-age").hidden, true);
    assert.equal(byId("reader-age").textContent, "");
    run(`state.snapshotAt = ${now} - 7200; snapshotNote(); state.snapshotAt = null; snapshotNote()`);
    assert.equal(byId("reader-age").hidden, true, "a reader with no snapshot cannot inherit an old age");
    assert.equal(byId("refresh").classList.contains("stale"), false);
  } finally {
    sandbox.api = saved.api;
    sandbox.__realNow = realNow; run("Date.now = __realNow; delete globalThis.__realNow");
    sandbox.__savedSnapshotAt = saved.snapshotAt; run("state.snapshotAt = __savedSnapshotAt; delete globalThis.__savedSnapshotAt");
    sandbox.__savedHc = saved; run("Object.assign(hc, {enabled: __savedHc.enabled, todayKind: __savedHc.todayKind ?? \"\", resident: __savedHc.resident, user: __savedHc.user}); delete globalThis.__savedHc");
    for (const band of listBands()) band.remove();
  }
}
// A case lists its imported posts newest first by posting time, whatever order they were imported in.
async function checkCoopCaseEventOrder() {
  const holder = document.createElement("div");
  document.body.append(holder);
  try {
    const event = (id, at) => ({event_id: id, template_no: 1, event_kind: "report", sender_name: `合成${id}`,
      posted_at: at && new Date(at * 1000).toISOString(), posted_at_ts: at});
    // Imported 10:00, then an older 09:00 post, then one with no time, then another 10:00 post.
    // The last one keeps its time only as text: 09:30, between the two.
    const textual = {...event(5, 1795998200), posted_at_ts: null};
    const events = [event(1, 1796000000), event(2, 1795996400), event(3, null), event(4, 1796000000), textual];
    vm.runInContext("coopEventList", sandbox)(7, holder, async () => ({events}));
    await settle();
    assert.deepEqual([...holder.querySelectorAll("li")].map(item => /合成(\d)/.exec(content(item))[1]), ["4", "1", "5", "2", "3"]);
  } finally {
    holder.remove();
  }
}
async function checkCoopCopySafety() {
  const run = code => vm.runInContext(code, sandbox);
  const hc = run("hc"), saved = {actor: hc.actor, patient: hc.patient, view: hc.view};
  const {navigator, api, reviewAction} = sandbox;
  const copied = [];
  hc.actor = 1; hc.patient = 11;
  sandbox.navigator = {clipboard: {async writeText(text) {copied.push(text);}}};
  const copy = () => run('coopTemplateButton("写す", {kind:"plan_share", patient:11})');
  try {
    for (const cause of ["actor", "patient", "view", "remove", "later"]) {
      const item = copy(), trigger = item.querySelector("button");
      let finish;
      sandbox.api = () => new Promise(resolve => {finish = resolve;});
      const first = trigger.onclick();
      if (cause === "remove") trigger.remove();
      else if (cause === "later") {
        sandbox.api = async () => ({text: "合成の新しい文面"});
        await copy().querySelector("button").onclick();
      } else hc[cause]++;
      finish({text: "合成の古い文面"});
      await first;
      if (["actor", "patient", "view"].includes(cause)) hc[cause]--;
      assert.equal(item.querySelector("textarea"), null);
    }
    assert.deepEqual(copied, ["合成の新しい文面"]);
    const args = {kind: "incident_report", patient: 11, incident: 22, version: 3};
    const doc = {kind: args.kind, patient_id: 11, incident_id: 22, version: 3, text: "合成の事故報告"};
    let accepted = false, reads = 0, reviews = 0;
    sandbox.api = async (_, params) => {assert.deepEqual(params, args); reads++; return doc;};
    sandbox.reviewAction = async options => {
      assert.match(options.description, /個人を特定/);
      assert.equal(options.controls[0].querySelector("textarea").value, doc.text);
      reviews++; return accepted;
    };
    const incident = run("coopTemplateButton")("事故", args);
    const request = () => incident.querySelector("button").onclick();
    await request();
    assert.deepEqual([reads, reviews, copied.length], [1, 1, 1], "dismissal leaves the clipboard alone");
    accepted = true;
    await request();
    assert.deepEqual([reads, reviews, copied.length, copied.at(-1)], [3, 2, 2, doc.text]);
    for (const wrong of [{version: 4}, {patient_id: 12}, {incident_id: 23}, {text: "合成の変更"}]) {
      let count = 0;
      sandbox.api = async () => (++count === 1 ? doc : {...doc, ...wrong});
      await request();
      assert.match(content(incident), /写していません/);
      assert.equal(copied.length, 2);
    }
    sandbox.api = async () => doc;
    sandbox.navigator.clipboard.writeText = async () => {throw new Error("NotAllowedError");};
    await request();
    assert.equal(incident.querySelector("textarea").value, doc.text);
    hc.actor = 2; incident.refreshActor();
    assert.equal(incident.querySelector("textarea"), null);
  } finally {
    Object.assign(hc, saved); Object.assign(sandbox, {api, reviewAction});
    if (navigator) sandbox.navigator = navigator; else delete sandbox.navigator;
  }
}

async function checkCoopEnrollmentDefault() {
  const h = rxWorkspaceHarness(), previousPost = sandbox.hcPost;
  try {
    const open = h.run("coopEnrollmentForm"), key = "pharmacy.cooperation.default_backup_pharmacy_name";
    const field = form => form.querySelector('[name="backup_pharmacy_name"]');
    const settings = (value, version) => ({settings: {[key]: {value, version}}});
    let response = settings("合成旧薬局", 1), reads = 0, sent;
    h.answers["hc/settings"] = params => {assert.equal(params.module, "pharmacy"); reads++; return response;};
    const first = open(1, null, () => {});
    await settle();
    assert.equal(field(first).value, "合成旧薬局");
    response = settings("合成新薬局", 2);
    const next = open(2, null, () => {});
    await settle();
    assert.equal(field(next).value, "合成新薬局", "a later enrollment sees the changed office setting");
    assert.equal(field(first).value, "合成旧薬局", "opening another enrollment leaves existing drafts alone");
    sandbox.hcPost = async (op, body) => {
      sent = {op, body};
      return {record: {...body.values, enrollment_id: 3, version: 1}};
    };
    h.type(next, "preparing", next.querySelector('[name="status"]'));
    await next.onsubmit({preventDefault() {}});
    assert.equal(sent.op, "pharmacy/cooperation/enrollment.save");
    assert.equal(sent.body.expected_version, 0);
    assert.equal(sent.body.values.backup_pharmacy_name, "合成新薬局");
    assert.equal(sent.body.values.patient_id, 2);
    const existing = open(3, {enrollment_id: 1, backup_pharmacy_name: "合成登録済み"}, () => {});
    await settle();
    assert.equal(field(existing).value, "合成登録済み");
    assert.equal(reads, 2, "editing an existing enrollment needs no default");

    let resolve;
    response = new Promise(done => {resolve = done;});
    const pending = open(4, null, () => {});
    h.type(pending, "合成手入力", field(pending));
    resolve(settings("合成既定", 3));
    await settle();
    assert.equal(field(pending).value, "合成手入力");
    response = Promise.reject(new Error("synthetic"));
    const failed = open(5, null, () => {});
    await settle();
    assert.equal(field(failed).value, "");
    assert.match(content(failed), /既定の協力薬局名を取得できません/);
    response = settings("合成再読", 4);
    const retry = open(6, null, () => {});
    await settle();
    assert.equal(field(retry).value, "合成再読");
  } finally {sandbox.hcPost = previousPost; h.restore();}
}

async function checkCoopFourthNotice() {
  const h = rxWorkspaceHarness(), prevApi = sandbox.api;
  const home = h.run("hc"), savedOfficeWide = home.officeWide, savedScope = home.scope, savedResolved = home.scopeResolved;
  const makeEvent = (id, kind, minute, extra = {}) => ({
    event_id: id, patient_id: 1, case_id: null, event_kind: kind,
    posted_at: `2026-12-01T12:${String(minute).padStart(2, "0")}:00+09:00`,
    body_text: `非表示原文-${id}`, ...extra,
  });
  const baseAnswer = (route, overrides = {}) => {
    if (overrides[route]) return overrides[route]();
    if (route.endsWith("/enrollment")) {
      return {record: {enrollment_id: 1, patient_id: 1, version: 1, status: "active", contracted: 1,
        patient_explained: 1, professions_explained: 1, initial_document_delivered: 1, backup_pharmacy_name: "合成協力"}};
    }
    if (route.endsWith("/profile")) {
      return {record: {profile_id: 1, patient_id: 1, version: 1, management_no: "K-1"}, missing: [], patient_proposals: [], patient_version: 1};
    }
    return {items: [], more: false};
  };
  try {
    // 1. 0 and 3 unlinked events (more=false): keep compact top summary without extra disclosure.
    for (const count of [0, 3]) {
      const reads = [];
      const items = Array.from({length: count}, (_, i) => makeEvent(10 + i, "report", 10 - i));
      const section = h.run("coopPatientSection")(1, () => true, async (route, params) => {
        reads.push([route, {...params}]);
        return route.endsWith("/events") ? {items, more: false} : baseAnswer(route);
      });
      await section.registerReady;
      assert.equal(section.querySelector(".coop-events-more"), null, `no overflow disclosure for ${count} events`);
      assert.equal(reads.filter(([r]) => r.endsWith("/events")).length, 1);
      assert.equal(h.posts.length, 0);
    }

    // 2. 4 unlinked events where only the 4th is urgent (more=false): urgent is surfaced before expanding,
    //    expanding reveals the 4th timestamp without exposing body_text or triggering writes/reads.
    {
      const reads = [];
      const items = ["report", "report", "report", "urgent"].map((kind, i) => makeEvent(21 + i, kind, 4 - i));
      const section = h.run("coopPatientSection")(1, () => true, async (route, params) => {
        reads.push([route, {...params}]);
        return route.endsWith("/events") ? {items, more: false} : {record: null, items: []};
      });
      await section.registerReady;
      const text = content(section);
      assert.match(text, /急変連絡(?!文)/);
      assert.doesNotMatch(text, /非表示原文/);
      const more = section.querySelector(".coop-events-more");
      assert.ok(more && !more.open);
      assert.match(content(more.querySelector("summary")), /ほか 1件・急変連絡 1件/);
      assert.match(content(more), /急変連絡・2026-12-01 12:01/);
      assert.equal(more.querySelector(".load-more"), null);
      assert.equal(reads.filter(([r]) => r.endsWith("/events")).length, 1);
      assert.equal(h.posts.length, 0);
    }

    // 3. 20 case-linked events with more=true: never claims 0 unlinked posts; raw offset=20 loads page 2.
    {
      const offsets = [];
      const page1 = Array.from({length: 20}, (_, i) => makeEvent(200 - i, "report", 50 - i, {case_id: 9}));
      const page2 = [makeEvent(180, "urgent", 15)];
      const section = h.run("coopPatientSection")(1, () => true, async (route, params = {}) => {
        if (route.endsWith("/events")) {
          offsets.push(params.offset ?? 0);
          return params.offset ? {items: page2, more: false} : {items: page1, more: true};
        }
        return baseAnswer(route);
      });
      await section.registerReady;
      const more = section.querySelector(".coop-events-more");
      assert.ok(more);
      assert.match(content(more.querySelector("summary")), /取得済みの20件に未紐付けなし・未取得あり/);
      assert.deepEqual(offsets, [0], "never auto-fetches next page");
      await more.querySelector(".load-more").onclick();
      await settle();
      assert.deepEqual(offsets, [0, 20], "offset uses pre-filter read count");
      assert.match(content(more), /急変連絡・2026-12-01 12:15/);
      assert.doesNotMatch(content(more.querySelector("summary")), /未取得あり/);
      assert.equal(more.querySelector(".load-more"), null);
      assert.equal(h.posts.length, 0);
    }

    // A linked-only tail does not make the unlinked posts above the disclosure disappear.
    for (const count of [1, 2, 3]) {
      const offsets = [];
      const section = h.run("coopPatientSection")(1, () => true, async (route, params) => {
        if (!route.endsWith("/events")) return baseAnswer(route);
        offsets.push(params.offset || 0);
        if (params.offset) return {items: [makeEvent(20, "report", 10, {case_id: 9})], more: false};
        return {items: Array.from({length: 20}, (_, i) => makeEvent(40 - i, i ? "report" : "urgent", 50 - i,
          {case_id: i < count ? null : 9})), more: true};
      });
      await section.registerReady;
      const more = section.querySelector(".coop-events-more"), summary = more.querySelector("summary");
      assert.match(content(summary), new RegExp(`${count}件を表示中・未取得あり`));
      assert.doesNotMatch(content(summary), /未紐付け(の投稿)?なし/);
      assert.deepEqual(offsets, [0]);
      await more.querySelector(".load-more").onclick();
      assert.deepEqual(offsets, [0, 20]);
      assert.match(content(summary), new RegExp(`${count}件を表示中`));
      assert.doesNotMatch(content(summary), /未紐付け(の投稿)?なし|未取得あり/);
      assert.equal(section.querySelector(".coop-part-events").querySelectorAll("p").filter(node =>
        /急変連絡・|訪問報告・/.test(content(node))).length, count);
    }

    // 4. 21 mixed events + duplicate event_id on re-read: deduplicates by event_id, surfaces plan_change & urgent.
    {
      const offsets = [];
      const page1 = Array.from({length: 20}, (_, i) => makeEvent(320 - i, i === 19 ? "plan_change" : "report", 59 - i, {
        case_id: i < 16 ? 9 : null,
      }));
      const page2 = [
        makeEvent(301, "plan_change", 40), // duplicate of page1 item 19
        makeEvent(300, "urgent", 30),      // 21st event
      ];
      const section = h.run("coopPatientSection")(1, () => true, async (route, params = {}) => {
        if (route.endsWith("/events")) {
          offsets.push(params.offset ?? 0);
          return params.offset ? {items: page2, more: false} : {items: page1, more: true};
        }
        return baseAnswer(route);
      });
      await section.registerReady;
      const more = section.querySelector(".coop-events-more");
      assert.match(content(more.querySelector("summary")), /ほか 1件・変更共有 1件・未取得あり/);
      await more.querySelector(".load-more").onclick();
      await settle();
      assert.deepEqual(offsets, [0, 20]);
      const moreText = content(more);
      assert.equal((moreText.match(/変更共有・2026-12-01 12:40/g) || []).length, 1, "duplicate event_id is deduplicated");
      assert.match(moreText, /急変連絡・2026-12-01 12:30/);
      assert.match(content(more.querySelector("summary")), /ほか 2件・急変連絡 1件・変更共有 1件/);
      assert.equal(h.posts.length, 0);
    }

    // 5. Moving to another patient while page 2 is in flight discards the stale response.
    {
      let activePatient = true, releasePage2;
      const page1 = Array.from({length: 20}, (_, i) => makeEvent(420 - i, "report", 59 - i, {case_id: 9}));
      const section = h.run("coopPatientSection")(1, () => activePatient, async (route, params = {}) => {
        if (route.endsWith("/events") && params.offset) {
          return new Promise(resolve => {releasePage2 = () => resolve({items: [makeEvent(400, "urgent", 10)], more: false});});
        }
        return route.endsWith("/events") ? {items: page1, more: true} : baseAnswer(route);
      });
      await section.registerReady;
      const loading = section.querySelector(".coop-events-more").querySelector(".load-more").onclick();
      activePatient = false;
      releasePage2();
      await loading;
      await settle();
      assert.doesNotMatch(content(section), /急変連絡・2026-12-01 12:10/);
    }

    {
      let current = true, refuse;
      const section = h.run("coopPatientSection")(1, () => current, async (route, params) => {
        if (!route.endsWith("/events")) return baseAnswer(route);
        if (params.offset) return new Promise((_, reject) => {refuse = reject;});
        return {items: [makeEvent(9, "urgent", 20)], more: true};
      });
      await section.registerReady;
      const loading = section.querySelector(".load-more").onclick();
      current = false;
      refuse(Object.assign(new Error("合成の古い拒否"), {code: "project_not_allowed"}));
      await loading;
      assert.equal(section.querySelector(".read-problem"), null);
      assert.equal(button(section, "＋ 代行案件を登録する").disabled, false);
    }

    // 6. Partial failure (incidents 503 only): keeps independent sections usable, disables new case until recovered,
    //    preserves an unsaved direct contact draft during targeted retry, and performs 0 writes.
    {
      let failIncidents = true;
      const retryCalls = [];
      const section = h.run("coopPatientSection")(1, () => true, async route => {
        retryCalls.push(route);
        if (route.endsWith("/incidents") && failIncidents) throw Object.assign(new Error("合成の一時失敗"), {status: 503});
        return baseAnswer(route);
      });
      await section.registerReady;
      const text = content(section);
      assert.match(text, /開始手続きの記録あり/);
      assert.match(text, /管理番号 K-1/);
      assert.match(text, /直接連絡/);
      assert.match(text, /代行案件はまだありません/);
      assert.match(text, /事故・ヒヤリハット・苦情を読み込めませんでした/);
      const newCaseBtn = button(section, "＋ 代行案件を登録する");
      assert.equal(newCaseBtn.disabled, true, "new case stays disabled while a required read failed");
      // Open an unsaved direct-contact draft in a sibling slot.
      const addContactBtn = button(section, "＋ 直接連絡を記録");
      addContactBtn.onclick();
      const subjectField = section.querySelector('[name="subject"]');
      subjectField.value = "未保存の合成連絡メモ";
      subjectField.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      // Retry only incidents.
      failIncidents = false;
      retryCalls.length = 0;
      await button(section.querySelector(".coop-part-incidents"), "もう一度読み込む").onclick();
      await settle();
      assert.deepEqual(retryCalls, ["hc/pharmacy/cooperation/incidents"]);
      assert.equal(section.querySelector('[name="subject"]').value, "未保存の合成連絡メモ", "unsaved contact draft survives retry");
      assert.match(content(section.querySelector(".coop-part-incidents")), /事故・ヒヤリハット・苦情の記録はまだありません/);
      assert.equal(newCaseBtn.disabled, false, "new case re-enables once all required parts succeed");
      assert.equal(h.posts.length, 0);
    }

    // 7. Ended enrollment keeps new case disabled even after partial retry succeeds.
    {
      let failIncidents = true;
      const section = h.run("coopPatientSection")(1, () => true, async route => {
        if (route.endsWith("/enrollment")) {
          return {record: {enrollment_id: 1, patient_id: 1, version: 2, status: "ended", ended_on: "2026-12-20",
            contracted: 1, patient_explained: 1, professions_explained: 1, initial_document_delivered: 1}};
        }
        if (route.endsWith("/incidents") && failIncidents) throw Object.assign(new Error("合成の一時失敗"), {status: 503});
        return baseAnswer(route);
      });
      await section.registerReady;
      const newCaseBtn = button(section, "＋ 代行案件を登録する");
      assert.equal(newCaseBtn.disabled, true);
      assert.match(content(section), /連携は終了しています（2026-12-20）/);
      failIncidents = false;
      await button(section.querySelector(".coop-part-incidents"), "もう一度読み込む").onclick();
      await settle();
      assert.equal(newCaseBtn.disabled, true, "ended enrollment never re-enables new case registration");
    }

    // 8. Permission/scope denial fails closed on initial read and on partial retry (no partial patient info left visible).
    {
      const denied = h.run("coopPatientSection")(1, () => true, async route => {
        if (route.endsWith("/incidents")) throw Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"});
        return baseAnswer(route);
      });
      await denied.registerReady;
      assert.doesNotMatch(content(denied), /開始手続きの記録あり|管理番号 K-1/);
      assert.equal(button(denied, "＋ 代行案件を登録する").disabled, true);
      assert.ok(denied.querySelector(".read-problem"));
    }

    const deniedPage = Object.assign(new Error("合成の閲覧拒否"), {code: "project_not_allowed"});
    for (const [part, label] of [["events", "以前のMCS投稿を読み込む"], ["cases", "以前の代行案件を表示"],
      ["contacts", "以前の直接連絡を表示"], ["incidents", "以前の記録を表示"]]) {
      const section = h.run("coopPatientSection")(1, () => true, async (route, params) => {
        if (!route.endsWith("/" + part)) return baseAnswer(route);
        if (params.offset) throw deniedPage;
        return {items: [{...makeEvent(10, "urgent", 10), case_id: part === "events" ? null : 5,
          contact_id: 4, incident_id: 3, status: "requested", reason: "合成の代行依頼"}], more: true};
      });
      await section.registerReady;
      const add = button(section, "＋ 代行案件を登録する");
      add.onclick();
      const form = section.querySelector('[name="reason"]').closest("form");
      await button(section, label).onclick();
      assert.ok(section.querySelector(".read-problem"));
      assert.equal(section.querySelector(".coop-part"), null);
      assert.equal(add.disabled, true);
      assert.equal(form.closest(".hc-adder").hidden, true);
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.posts.length, 0);
    }

    // 9. Office cooperation screen partial failure: keeps readable sections, marks failed overview as 取得失敗 (not 0),
    //    retries only the failed part, and fails closed on permission denial.
    {
      home.officeWide = true; home.scope = "all"; home.scopeResolved = null;
      let unlinkedError = Object.assign(new Error("合成の一時失敗"), {status: 503});
      const officeReads = [];
      sandbox.api = async (kind, params = {}) => {
        officeReads.push([kind, {...params}]);
        if (kind === "hc/pharmacy/cooperation/enrollments") {
          return {items: [{patient_id: 1, patient_name: "合成 花子", status: "active", management_no: "K-1",
            contracted: 1, patient_explained: 1, professions_explained: 1, initial_document_delivered: 1, profile_missing: []}]};
        }
        if (kind === "hc/pharmacy/cooperation/cases") {
          return params.status === "requested"
            ? {history_revision: "stable", items: [{case_id: 3, patient_id: 1, patient_name: "合成 花子", status: "requested", requested_at: "", reason: "合成の代行依頼"}], more: false}
            : {history_revision: "stable", items: [], more: false};
        }
        if (kind === "hc/pharmacy/cooperation/events/unlinked") {
          if (unlinkedError) throw unlinkedError;
          return {items: [], more: false};
        }
        if (kind === "hc/pharmacy/cooperation/settlement") {
          return {items: [], case_count: 0, settlement_total: 0, transport_total: 0, unconfirmed: 0};
        }
        if (kind === "hc/pharmacy/cooperation/performance") {
          return {record: {active_patients: 1, medical_patients: 1, care_patients: 0, unknown_insurance_patients: 0,
            request_count: 1, accepted_count: 0, declined_count: 0, direct_contact_count: 0, nonbillable_count: 0,
            same_day_report_rate: null, incident_counts: {}}, text: "合成報告"};
        }
        throw new Error(`unexpected ${kind}`);
      };
      const main = document.getElementById("panel-view");
      await h.run('showCooperationScreen({month: "2026-12"})');
      await settle();
      const pageText = content(main);
      assert.match(pageText, /合成の代行依頼/);
      assert.match(pageText, /取得失敗[\s\S]*患者未確定の投稿/);
      assert.match(pageText, /患者未確定のMCS投稿を読み込めませんでした/);
      unlinkedError = null;
      officeReads.length = 0;
      await button(main, "もう一度読み込む").onclick();
      await settle();
      assert.deepEqual(officeReads, [["hc/pharmacy/cooperation/events/unlinked", {}]]);
      assert.match(content(main), /患者未確定のMCS投稿はありません/);
      assert.doesNotMatch(content(main), /取得失敗/);

      const office = sandbox.api, open = async () => {
        await h.run('showCooperationScreen({month: "2026-12"})');
        await settle();
      };
      const metric = () => main.querySelector(".hc-metric").querySelector("b").textContent;
      const caseRow = (case_id, status) => ({case_id, status, patient_id: 1, patient_name: "合成 花子",
        version: status === "accepted" ? 2 : 1, reason: `合成案件${case_id}`});
      const moving = () => main.querySelectorAll("tr").filter(line => /合成案件3/.test(content(line)));
      for (const failed of ["requested", "accepted", null]) {
        let failure = failed, moved = false;
        const reads = [];
        sandbox.api = async (kind, params = {}) => {
          reads.push(params.status || kind);
          if (!kind.endsWith("/cases")) return office(kind, params);
          const status = params.status;
          if (status === failure) throw new Error("合成の一時失敗");
          const items = [caseRow(status === "requested" ? 1 : 2, status)];
          if (status === (moved ? "accepted" : "requested")) items.push(caseRow(3, status));
          if (!failed && status === "requested") moved = true; // moves between the two initial reads
          return {items, more: false, history_revision: "stable"};
        };
        await open();
        if (failed) {
          assert.equal(metric(), "取得失敗");
          assert.match(content(main.querySelector(".read-problem")), failed === "requested" ? /依頼中/ : /引受け済/);
          assert.match(content(main), failed === "requested" ? /合成案件2/ : /合成案件1/);
          assert.equal(moving().length, failed === "requested" ? 0 : 1);
          moved = true;
          failure = null;
          reads.length = 0;
          await button(main, "もう一度読み込む").onclick();
          assert.deepEqual(reads, ["requested", "accepted"], "only the two linked statuses are refreshed");
        }
        assert.equal(main.querySelector(".read-problem"), null);
        assert.equal(metric(), "3");
        assert.equal(moving().length, 1);
        assert.match(content(moving()[0]), /引受け/);
        assert.match(content(main), /合成案件1[\s\S]*合成案件2/);
      }

      // Accepted was read before the move, requested afterwards. Neither response contains the case.
      // The same split can recur during the retry, so never turn the two empty pages into a zero.
      for (const first of ["accepted", "requested"]) {
        const reads = [];
        let split = true, resume;
        sandbox.api = async (kind, params = {}) => {
          if (!kind.endsWith("/cases")) return office(kind, params);
          const {status} = params;
          if (split && status !== first) await new Promise(done => {resume = done;});
          reads.push(status);
          if (split && status === first) queueMicrotask(() => resume());
          const moved = !split || status !== first;
          const items = status === (moved ? "accepted" : "requested") ? [caseRow(3, status)] : [];
          return {items, more: false, history_revision: moved ? "after" : "before"};
        };
        await open();
        assert.equal(reads[0], first);
        for (const again of [true, false]) {
          assert.match(content(main), /履歴が変わりました/);
          assert.doesNotMatch(content(main), /案件はありません/);
          assert.equal(metric(), "要再確認");
          reads.length = 0;
          split = again;
          await button(main, "もう一度読み込む").onclick(); await settle();
          assert.deepEqual(reads.sort(), ["accepted", "requested"]);
        }
        assert.equal(metric(), "1");
        assert.equal(moving().length, 1);
        assert.match(content(moving()[0]), /引受け/);
      }

      // The first request moves to accepted. Offset 50 now points past the last remaining request.
      {
        let moved = false;
        const reads = [];
        sandbox.api = async (kind, params = {}) => {
          if (!kind.endsWith("/cases")) return office(kind, params);
          const {status, offset = 0} = params;
          reads.push([status, offset]);
          const rows = Array.from({length: 51}, (_, i) => caseRow(51 - i, moved && i === 0 ? "accepted" : "requested"))
            .filter(row => row.status === status);
          return {history_revision: moved ? "after" : "before", items: rows.slice(offset, offset + 50), more: rows.length > offset + 50};
        };
        await open();
        assert.equal(metric(), "50以上");
        moved = true;
        await button(main, "以前の依頼中を表示").onclick(); await settle();
        assert.deepEqual(reads.pop(), ["requested", 50]);
        assert.match(content(main), /履歴が変わりました/);
        assert.equal(metric(), "要再確認");
        reads.length = 0;
        await button(main, "もう一度読み込む").onclick(); await settle();
        assert.deepEqual(reads, [["requested", 0], ["accepted", 0]]);
        assert.equal(metric(), "51");
        const rows = main.querySelectorAll("tr").map(content).filter(text => /合成案件/.test(text));
        assert.equal(rows.filter(text => /合成案件1$/.test(text)).length, 1);
        assert.equal(rows.filter(text => /引受け[\s\S]*合成案件51$/.test(text)).length, 1);
      }

      for (const [key, label] of [["requested", "以前の依頼中を表示"], ["accepted", "以前の引受け済を表示"],
        ["unlinked", "以前の患者未確定の投稿を表示"]]) {
        let rejectPage;
        sandbox.api = async (kind, params = {}) => {
          if ((params.status || kind.split("/").pop()) !== key) return office(kind, params);
          if (params.offset) return new Promise((_, reject) => {rejectPage = reject;});
          return {history_revision: "stable", items: [key === "unlinked" ? makeEvent(8, "urgent", 20, {project_id: 101, template_no: 6})
            : caseRow(7, key)], more: true};
        };
        await open();
        const oldPage = button(main, label).onclick();
        await open();
        rejectPage(deniedPage);
        await oldPage;
        assert.ok(main.querySelector(".hc-overview"), "a late refusal cannot replace the new office screen");
        const page = button(main, label).onclick();
        rejectPage(deniedPage);
        await page;
        assert.equal(main.querySelector(".hc-overview"), null);
        assert.equal(main.querySelector("table"), null);
        assert.match(content(main), /在宅協力薬局の記録を読み込めませんでした/);
      }
      sandbox.api = office;
      assert.equal(h.posts.length, 0);

      // Denied office read fails closed.
      unlinkedError = Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"});
      await h.run('showCooperationScreen({month: "2026-12"})');
      await settle();
      assert.doesNotMatch(content(main), /合成の代行依頼/);
      assert.match(content(main), /在宅協力薬局の記録を読み込めませんでした/);
    }
  } finally {
    sandbox.api = prevApi;
    home.officeWide = savedOfficeWide; home.scope = savedScope; home.scopeResolved = savedResolved;
    h.restore();
  }
}
// The visit sheet's summary: what the limit left out is named by kind, and one press opens the register section.
async function checkCoopSheetSummary() {
  const h = rxWorkspaceHarness(), priorShow = sandbox.showHcPatient, moves = [];
  try {
    sandbox.showHcPatient = async (...args) => {moves.push(args);};
    const sheet = part => h.run("coopSheetNodes")(part);
    const event = (id, kind, posted = "2026-12-01T12:00:00+09:00") =>
      ({event_id: id, patient_id: 1, case_id: null, event_kind: kind, posted_at: posted});
    const text = nodes => nodes.map(content).join("\n");
    const none = {urgent: 0, plan_change: 0}, noCases = {requested: 0, accepted: 0};
    // Nothing to tell: no line and no way to an empty list.
    assert.equal(sheet({cooperation_cases: [], cooperation_cases_more: noCases, cooperation_events: [], cooperation_events_more: none}).length, 0);
    // Everything fits: the posts alone, an unknown time said as such, and no claim that they are unresolved.
    const fits = sheet({cooperation_cases: [], cooperation_cases_more: noCases,
      cooperation_events: [event(9, "urgent"), event(8, "plan_change", "")], cooperation_events_more: none});
    assert.match(text(fits), /急変連絡・2026-12-01 12:00[\s\S]*変更共有・日時不明/);
    assert.doesNotMatch(text(fits), /ほか|未対応|未返信|未解決/);
    assert.equal(fits.some(node => node.tagName === "button"), false);
    // More than the summary holds: an urgent post behind five plan changes is still announced.
    const over = sheet({cooperation_cases: [{case_id: 4, patient_id: 1, status: "requested", reason: "合成の依頼"}],
      cooperation_cases_more: {requested: 2, accepted: 1},
      cooperation_events: [5, 4, 3, 2, 1].map(id => event(id, "plan_change")), cooperation_events_more: {urgent: 1, plan_change: 3}});
    assert.match(text(over), /代行案件はほかに 依頼中 2件・引受け 1件/);
    assert.match(text(over), /MCS投稿はほかに 急変連絡 1件・変更共有 3件/);
    assert.equal(over.find(node => /急変連絡 1件/.test(content(node))).className, "visit-caution");
    const open = over.filter(node => node.tagName === "button");
    assert.equal(open.length, 1);
    assert.equal(open[0].textContent, "在宅協力薬局を開く");
    await open[0].onclick();
    assert.deepEqual(moves, [[1, "edit", "cooperation"]]);
    assert.equal(h.reads.length, 0, "the summary reads nothing of its own");
    assert.equal(h.posts.length, 0);
  } finally {sandbox.showHcPatient = priorShow; h.restore();}
}

async function checkCoopShortcutExpansion() {
  const h = rxWorkspaceHarness(), original = sandbox.patientApi, host = document.createElement("div");
  const keys = ["enrollment", "cases", "events", "profile", "contacts", "incidents"];
  const data = {
    enrollment: {record: {patient_id: 1, enrollment_id: 1, version: 1, status: "active",
      contracted: 1, patient_explained: 1, professions_explained: 1, initial_document_delivered: 1}},
    profile: {record: {patient_id: 1, profile_id: 1, version: 1, management_no: "合成の一括取得"}, missing: []},
  };
  const register = Object.fromEntries(keys.map(key => ["pharmacy/cooperation/" + key,
    {params: {patient: "1"}, data: data[key] || {items: [], more: false}}]));
  document.body.append(host);
  try {
    h.model.resident = false;
    for (const retry of [false, true]) {
      h.model.actor = 1;
      const plan = h.run("registerReads")(1, {patient: h.patient, register_focus: "work", register_entry: "records"}, () => true);
      const section = h.run("coopPatientSection")(1, () => true, plan.read);
      host.replaceChildren(section);
      const add = button(section, "＋ 代行案件を登録する");
      const actors = [];
      let fail;
      sandbox.patientApi = async (route, params) => {
        assert.equal(route, "hc/patient");
        assert.equal(params.register_focus, "rest");
        actors.push(params.actor);
        if (retry && actors.length === 1) await new Promise((_, reject) => {fail = reject;});
        return {patient: h.patient, register};
      };
      const opening = retry && plan.prepare();
      h.model.actor = 2;
      section.refreshActor();
      if (retry) {
        fail(new Error("合成の一括取得失敗"));
        await assert.rejects(opening, /一括取得失敗/);
      }
      await settle();
      assert.equal(add.disabled, true);
      assert.deepEqual(h.reads, []);
      assert.equal(await plan.prepare(), true);
      await section.registerReady;
      await settle();
      assert.deepEqual(actors, retry ? [1, 2] : [2]);
      assert.deepEqual(h.reads, [], "the previous operator cannot consume any of the six bundled pages");
      for (const key of keys) assert.ok(section.querySelector(".coop-part-" + key));
      assert.match(content(section), /管理番号 合成の一括取得/);
      assert.equal(add.disabled, false);
    }
    assert.deepEqual(h.posts, []);
  } finally {host.remove(); sandbox.patientApi = original; h.restore();}
}

// A device without staff sign-in: choosing or changing the operator keeps the page mounted and only calls
// refreshActor on what is marked .actor-restricted. The lists must read again and every button must work afterwards.
async function checkCoopReaderChange() {
  const h = rxWorkspaceHarness(), prevApi = sandbox.api, home = h.run("hc"), savedOfficeWide = home.officeWide;
  const main = document.getElementById("panel-view");
  const restricted = node => /\bactor-restricted\b/.test(node.className);
  // The same walk as the operator select in homecare.js.
  const choose = async (root, actor) => {
    home.actor = actor;
    const marked = [...(restricted(root) ? [root] : []), ...root.querySelectorAll(".actor-restricted")];
    for (const control of marked) control.refreshActor();
    await settle();
  };
  const post = (id, kind = "report") => ({event_id: id, patient_id: 1, case_id: null, event_kind: kind, posted_at: "2026-12-01T12:00:00+09:00"});
  const page = Array.from({length: 20}, (_, i) => post(100 - i));
  // The contact document is looked for on the page itself.
  document.body.append(main);
  try {
    const contactDocument = {patient_id: 1, doc_kind: "pharmacy.emergency_contact_doc", current_version: 2, status: "missing",
      level: "confirm", label: "記録が見つかりません"};
    h.answers["hc/pharmacy/cooperation/enrollment"] = {contact_document: contactDocument};
    let reads = [], hold = null, failIncidents = true;
    const read = async (route, params = {}) => {
      reads.push([route.split("/").pop(), params.offset || 0]);
      const actor = home.actor;
      if (hold && hold.route === route && (hold.offset || 0) === (params.offset || 0)) {
        const gate = hold; hold = null;
        await gate.wait;
        if (gate.error) throw gate.error;
      }
      if (route.endsWith("/incidents") && failIncidents) throw Object.assign(new Error("合成の一時失敗"), {status: 503});
      if (route.endsWith("/enrollment")) return {record: {enrollment_id: 1, patient_id: 1, version: 1, status: "active", contracted: 1,
        patient_explained: 1, professions_explained: 1, initial_document_delivered: 1, backup_pharmacy_name: "合成協力"},
        contact_document: contactDocument};
      if (route === "hc/delivered-documents") return {patient_id: 1, items: [], kinds: {"pharmacy.emergency_contact_doc": {}},
        summary: {"pharmacy.emergency_contact_doc": {current_version: 2, latest: null}}};
      if (route.endsWith("/profile")) return {record: {profile_id: 1, patient_id: 1, version: 1, management_no: `K-${actor}`},
        missing: [], patient_proposals: [], patient_version: 1};
      if (route.endsWith("/events")) return params.offset ? {items: [post(50, "urgent")], more: false} : {items: page, more: true};
      return {items: [], more: false};
    };
    const pending = (route, extra = {}) => {
      let release;
      const wait = new Promise(done => {release = done;});
      hold = {route: "hc/pharmacy/cooperation/" + route, wait, ...extra};
      return release;
    };
    const mount = () => {const section = h.run("coopPatientSection")(1, () => true, read); main.replaceChildren(section); return section;};
    const older = section => button(section, "以前のMCS投稿を読み込む");
    home.actor = null;

    // 1. After the first read: choose an operator, then page and retry. Both read, and nothing is written.
    let section = mount();
    await section.registerReady;
    assert.match(content(section), /管理番号 K-null/);
    for (const actor of [1, 2, null]) {
      reads = [];
      await choose(section, actor);
      assert.deepEqual(reads.map(([name]) => name).sort(), ["cases", "contacts", "enrollment", "events", "incidents", "profile"]);
      assert.match(content(section), new RegExp(`管理番号 K-${actor}`));
      reads = [];
      await older(section).onclick(); await settle();
      assert.deepEqual(reads, [["events", 20]]);
      assert.match(content(section.querySelector(".coop-events-more")), /急変連絡 1件/);
      reads = [];
      await button(section.querySelector(".coop-part-incidents"), "もう一度読み込む").onclick(); await settle();
      assert.deepEqual(reads, [["incidents", 0]]);
    }
    // The same operator again reads nothing.
    reads = [];
    await choose(section, null);
    assert.deepEqual(reads, []);
    failIncidents = false;
    await button(section.querySelector(".coop-part-incidents"), "もう一度読み込む").onclick(); await settle();
    assert.equal(button(section, "＋ 代行案件を登録する").disabled, false);

    // 2. An operator chosen during the first read: the earlier answer, even a refusal, is dropped and the section fills.
    for (const error of [null, Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"})]) {
      home.actor = null;
      const release = pending("profile", {error});
      section = mount();
      await settle();
      await choose(section, 1);
      assert.match(content(section), /管理番号 K-1/);
      release(); await settle();
      assert.match(content(section), /管理番号 K-1/);
      assert.doesNotMatch(content(section), /K-null/);
      assert.equal(section.querySelector(".read-problem"), null);
      assert.equal(button(section, "＋ 代行案件を登録する").disabled, false);
    }

    // 3. Input made before anyone was chosen stays. The mounted buttons read as the new operator; an older answer is dropped.
    home.actor = null;
    section = mount();
    await section.registerReady;
    button(section, "＋ 直接連絡を記録").onclick();
    const subject = section.querySelector('[name="subject"]');
    h.type(subject.closest("form"), "未保存の合成メモ", subject);
    const release = pending("events", {offset: 20, error: Object.assign(new Error("forbidden"), {status: 403})});
    const paging = older(section).onclick();
    reads = [];
    await choose(section, 1);
    assert.deepEqual(reads, [], "a retained draft is never redrawn");
    assert.match(content(section), /再表示を保留しています/);
    release(); await paging; await settle();
    assert.equal(section.querySelector('[name="subject"]').value, "未保存の合成メモ");
    assert.match(content(section.querySelector(".coop-events-more")), /操作者が変わりました/);
    assert.doesNotMatch(content(section.querySelector(".coop-events-more")), /急変連絡 1件/);
    reads = [];
    await older(section).onclick(); await settle();
    assert.deepEqual(reads, [["events", 20]]);
    assert.match(content(section.querySelector(".coop-events-more")), /急変連絡 1件/);
    // The contact document beside the draft is read and recorded by the new operator too.
    const contactDoc = section.querySelector(".coop-contact-delivery"), delivered = contactDoc.querySelector(".contact-doc-history");
    reads = [];
    delivered.open = true; await delivered.ontoggle?.(); delivered.dispatchEvent(new sandbox.Event("toggle")); await settle();
    assert.deepEqual(reads, [["delivered-documents", 0]]);
    assert.match(content(delivered), /未交付/);
    assert.doesNotMatch(content(delivered), /権限がありません/);
    assert.equal(section.querySelectorAll(".coop-contact-delivery").length, 1);
    assert.equal(section.querySelector('[name="subject"]').value, "未保存の合成メモ");
    h.run("trackEditor")(subject.closest("form"), false);
    for (const control of h.run("[...changedEditors.keys()]")) h.run("trackEditor")(control, false);

    // 4. The office screen, during and after the first read: the chosen month and tab stay, and paging and retry work.
    home.officeWide = true; home.scope = "all"; home.scopeResolved = null; home.actor = null;
    let officeHold = null, failUnlinked = true;
    const row = (id, status) => ({case_id: id, patient_id: 1, patient_name: "合成 花子", status, requested_at: "", reason: `合成の依頼${id}`});
    sandbox.api = async (kind, params = {}) => {
      const name = kind.replace("hc/pharmacy/cooperation/", ""), actor = home.actor;
      reads.push([name, params.status || params.month || "", params.offset || 0]);
      if (name === "enrollments") {
        if (officeHold) {const wait = officeHold; officeHold = null; await wait;}
        return {items: [{patient_id: 1, patient_name: `合成 操作者${actor}`, status: "active", management_no: "K-1", profile_missing: []}]};
      }
      if (name === "cases") return {history_revision: "stable", items: [row(params.offset ? 1 : 3, params.status)], more: !params.offset};
      if (name === "events/unlinked") {
        if (failUnlinked) throw Object.assign(new Error("合成の一時失敗"), {status: 503});
        return {items: [], more: false};
      }
      if (name === "settlement") return {items: [], case_count: 0, settlement_total: 0, transport_total: 0, unconfirmed: 0};
      return {record: {active_patients: 0, medical_patients: 0, care_patients: 0, unknown_insurance_patients: 0, request_count: 0,
        accepted_count: 0, declined_count: 0, direct_contact_count: 0, nonbillable_count: 0, same_day_report_rate: null, incident_counts: {}}, text: ""};
    };
    let releaseOffice;
    officeHold = new Promise(done => {releaseOffice = done;});
    const opening = h.run('showCooperationScreen({month: "2026-11"})');
    await settle();
    await choose(main, 1);
    assert.doesNotMatch(content(main), /読込中/);
    assert.match(content(main), /合成 操作者1/);
    releaseOffice(); await opening; await settle();
    assert.doesNotMatch(content(main), /操作者null/);
    const month = find(main, node => node.tagName === "input" && node.type === "month");
    assert.equal(month.value, "2026-11");
    month.value = "2026-10"; month.onchange(); month.dispatchEvent(new sandbox.Event("change")); await settle();
    button(main, "精算・報告").onclick();
    for (const actor of [2, null]) {
      reads = [];
      await choose(main, actor);
      assert.match(content(main), new RegExp(`合成 操作者${actor}`));
      assert.equal(find(main, node => node.tagName === "input" && node.type === "month").value, "2026-10");
      assert.ok(reads.some(([name, value]) => name === "settlement" && value === "2026-10"));
      assert.equal(button(main, "精算・報告").getAttribute("aria-selected"), "true");
      reads = [];
      await button(main, "以前の依頼中を表示").onclick(); await settle();
      await button(main, "以前の引受け済を表示").onclick(); await settle();
      assert.deepEqual(reads, [["cases", "requested", 1], ["cases", "accepted", 1]]);
    }
    failUnlinked = false; reads = [];
    await button(main, "もう一度読み込む").onclick(); await settle();
    assert.deepEqual(reads, [["events/unlinked", "", 0]]);
    assert.match(content(main), /患者未確定のMCS投稿はありません/);
    // A screen that could not be read at all is read again as the operator chosen next.
    sandbox.api = async () => {throw Object.assign(new Error("forbidden"), {status: 403, code: "actor_required"});};
    await h.run("showCooperationScreen()"); await settle();
    const recovered = [];
    sandbox.api = async kind => {recovered.push(kind); throw Object.assign(new Error("合成の一時失敗"), {status: 503});};
    await choose(main, 1);
    assert.equal(recovered.length, 4);
    assert.equal(h.posts.length, 0);
  } finally {
    sandbox.api = prevApi; home.officeWide = savedOfficeWide; main.replaceChildren(); main.remove(); main.isConnected = true; h.restore();
  }
}

// What an earlier operator read about the contact document is never offered to the next one as a record to make:
// the server also accepts an earlier edition and a second delivery, so only this screen can hold the old button back.
async function checkCoopContactDocActor() {
  const h = rxWorkspaceHarness(), home = h.run("hc"), main = document.createElement("div");
  const kind = "pharmacy.emergency_contact_doc", ENROLLMENT = "hc/pharmacy/cooperation/enrollment", RECORD = "連絡先文書の交付を記録";
  const missing = version => ({patient_id: 1, doc_kind: kind, current_version: version, status: "missing", level: "confirm", label: `合成の第${version}版は未交付`});
  const denied = Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"});
  let doc, gate, asked;
  const answer = async (route, params = {}) => {
    if (route === ENROLLMENT) {
      ++asked;
      const now = doc;
      if (gate) await gate;
      if (now instanceof Error) throw now;
      return {record: {enrollment_id: 1, patient_id: 1, version: 1, status: "active"}, contact_document: now};
    }
    if (route === "hc/delivered-documents") return {patient_id: params.patient, items: [], kinds: {[kind]: {}}, summary: {[kind]: {current_version: doc.current_version, latest: null}}};
    return {record: null, items: [], more: false};
  };
  const choose = async actor => {
    home.actor = actor;
    for (const control of [main.children[0], ...main.children[0].querySelectorAll(".actor-restricted")]) control.refreshActor();
    await settle();
  };
  const block = () => main.querySelector(".contact-doc-slot");
  const mount = async actor => {
    home.actor = actor; doc = missing(2); gate = null; h.posts.length = 0;
    const section = h.run("coopPatientSection")(1, () => true, answer);
    main.replaceChildren(section);
    await section.registerReady;
    // As in a browser, a block that was replaced is no longer connected.
    const first = block();
    Object.defineProperty(first, "isConnected", {get: () => block() === first, set() {}});
    asked = 0;
    return {section, old: button(block(), RECORD)};
  };
  const wait = () => {let open; gate = new Promise(done => {open = done;}); return async () => {gate = null; open(); await settle();};};
  const draft = section => {
    button(section, "＋ 直接連絡を記録").onclick();
    const field = section.querySelector('[name="subject"]');
    h.type(field.closest("form"), "未保存の合成メモ", field);
    return field;
  };
  const drop = () => {for (const control of h.run("[...changedEditors.keys()]")) h.run("trackEditor")(control, false);};
  // Until the present operator's answer is here, neither the old state nor a way to record from it is shown.
  const held = async old => {
    assert.doesNotMatch(content(block()), /合成の第2版は未交付/);
    assert.match(content(block()), /交付状況を確認しています|要再確認/);
    assert.equal(button(block(), RECORD), null);
    await old.onclick(); await settle();
    assert.equal(h.posts.length, 0, "the button drawn for the earlier operator records nothing");
  };
  const records = async version => {
    assert.match(content(block()), new RegExp(`合成の第${version}版は未交付`));
    await button(block(), RECORD).onclick(); await settle();
    assert.deepEqual(h.posts.map(([, body]) => body.values.template_version), [version]);
    h.posts.length = 0;
  };
  document.body.append(main);
  try {
    sandbox.api = answer;
    h.review(({collect}) => collect ? collect() : true);
    h.writes["delivered-document.record"] = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 9}}});

    // 1. Nothing is being entered: the section's own read brings the new answer, without a second one.
    let {section, old} = await mount(1), release = wait();
    doc = missing(3);
    await choose(2);
    await held(old);
    await release();
    assert.equal(asked, 1);
    await records(3);

    // 2. A draft keeps the section as it is. Only the contact document is read again, and the draft stays.
    ({section, old} = await mount(null));
    let field = draft(section);
    release = wait(); doc = missing(3);
    await choose(1);
    await held(old);
    await release();
    assert.equal(asked, 1);
    await records(3);
    const history = block().querySelector(".contact-doc-history");
    history.open = true; await history.ontoggle(); await settle();
    assert.match(content(history), /未交付/);
    assert.deepEqual([field.isConnected, field.value], [true, "未保存の合成メモ"]);
    assert.match(content(section), /再表示を保留しています/);
    drop();

    // 3. A transient or mismatched answer leaves the draft in place, with no old delivery to record.
    for (const wrong of [new Error("合成の一時失敗"), {...missing(3), patient_id: 2}]) {
      ({section, old} = await mount(null));
      field = draft(section);
      doc = wrong;
      await choose(1);
      assert.match(content(block()), /要再確認/);
      await held(old);
      doc = missing(4);
      await button(block(), "交付状況を再確認").onclick(); await settle();
      await records(4);
      assert.equal(field.value, "未保存の合成メモ");
      drop();
    }

    // A refusal on the only read still running beside a draft retires the entire section.
    ({section, old} = await mount(null));
    field = draft(section);
    const contact = field.closest("form");
    // replaceChildren in the stub retains parent links. Track attachment as for the delivery slot above.
    Object.defineProperty(contact, "isConnected", {get: () => section.querySelectorAll("form").includes(contact), set() {}});
    h.type(contact, "2026-12-31 09:00", contact.querySelector('[name="received_at"]'));
    doc = denied;
    await choose(1);
    assert.equal(asked, 1);
    assert.match(content(section), /在宅協力薬局の記録を確認できませんでした/);
    assert.equal(section.querySelector(".coop-part-profile"), null);
    assert.equal(section.querySelector("form"), null);
    assert.equal(block(), null);
    assert.equal(button(section, "＋ 代行案件を登録する").disabled, true);
    await contact.onsubmit({preventDefault() {}});
    await old.onclick();
    assert.equal(h.posts.length, 0);
    doc = missing(4);
    await button(section, "もう一度読み込む").onclick(); await settle();
    assert.match(content(block()), /合成の第4版は未交付/);
    await contact.onsubmit({preventDefault() {}});
    await old.onclick();
    assert.equal(h.posts.length, 0, "neither recovery nor a retired control sends the old draft");
    drop();

    // 4. Input begun while the section is being read again holds the section back, not the new answer.
    ({section, old} = await mount(1));
    release = wait(); doc = missing(3);
    await choose(2);
    field = draft(section);
    await release();
    assert.match(content(section), /再表示を保留しています/);
    await records(3);
    assert.equal(field.value, "未保存の合成メモ");
    drop();

    // 5. Chosen again while that answer is on its way: it belongs to the operator before. The last one's is shown, unasked.
    ({section, old} = await mount(null));
    field = draft(section);
    release = wait(); doc = denied;
    await choose(1);
    doc = missing(5);
    await choose(2);
    await held(old);
    await release();
    await records(5);
    drop();

    // 6. While a delivery is still being saved, the next operator cannot record it a second time.
    ({section, old} = await mount(1));
    let finish;
    h.writes["delivered-document.record"] = ({values}) => new Promise(done => {finish = () => done({ok: true, data: {record: {...values, delivery_id: 9}}});});
    const saving = old.onclick(); await settle();
    assert.equal(h.posts.length, 1);
    await choose(2);
    await button(block(), RECORD)?.onclick(); await settle();
    assert.equal(h.posts.length, 1);
    finish(); await saving; await settle();
  } finally {main.remove(); h.restore();}
}

async function checkCoopContactDelivery() {
  const h = rxWorkspaceHarness();
  try {
    const enrolled = {patient_id: 1, enrollment_id: 7, version: 2, status: "active", contracted: 1,
      patient_explained: 1, professions_explained: 1, initial_document_delivered: 0, initial_document_delivered_on: null};
    const doc = {doc_kind: "pharmacy.emergency_contact_doc", current_version: 2, source: "delivered_documents",
      status: "delivered", level: "ok", label: "交付記録あり（2026-06-17・第2版）"};
    const open = async (record, contact) => {
      ++h.run("hc").view;  // 別の画面として開き直す。
      const read = async kind => kind.endsWith("/enrollment") ? {record, contact_document: contact} : {record: null, items: []};
      const section = h.run("coopPatientSection")(1, () => true, read);
      await section.registerReady;
      return section;
    };
    const section = await open(enrolled, doc);
    assert.match(content(section), /記録が見つかりません（初回文書）[\s\S]*連絡先文書: 交付記録あり/);
    assert.doesNotMatch(content(section), /開始手続きの記録あり|未完了/);
    button(section, "制度利用を編集").onclick();
    assert.equal(section.querySelector('[name="initial_document_delivered"]').checked, false);
    assert.equal(section.querySelector('[name="initial_document_delivered_on"]').value, "");
    const edit = section.querySelector('[name="status"]').closest("form");
    h.type(edit, "合成のメモ", edit.querySelector('[name="note"]'));
    h.writes["pharmacy/cooperation/enrollment.save"] = () => ({ok: true, data: {record: {...enrolled, version: 3}}});
    await edit.onsubmit({preventDefault() {}});
    assert.equal(h.posts.length, 1);
    assert.equal(Boolean(h.posts[0][1].values.initial_document_delivered), false);
    assert.equal(Boolean(h.posts[0][1].values.initial_document_delivered_on), false);
    const outdated = await open({...enrolled, patient_explained: 0},
      {...doc, source: "care_plan", status: "redelivery_candidate", level: "confirm", label: "渡し直し候補",
        delivered_on: "2026-06-17", method_label: "手渡し"});
    assert.match(content(outdated), /計画書に交付日の記録あり（2026-06-17）。交付時の版・渡し方は記録なし/);
    assert.doesNotMatch(content(outdated), /手渡し/);
    assert.match(content(outdated), /記録が見つかりません（患者説明・初回文書）[\s\S]*渡し直し候補/);
    assert.ok(button(outdated, "連絡先文書の渡し直しを記録"));
    const legacy = await open({...enrolled, initial_document_delivered: 1, initial_document_delivered_on: "2026-05-04"}, doc);
    button(legacy, "制度利用を編集").onclick();
    assert.equal(legacy.querySelector('[name="initial_document_delivered_on"]').value, "2026-05-04");
    const missing = await open(enrolled, {...doc, source: "", status: "missing", level: "confirm", label: "記録が見つかりません"});
    assert.match(content(missing), /記録が見つかりません（初回文書）[\s\S]*連絡先文書: 記録が見つかりません/);
    const onlyInitial = await open({...enrolled, initial_document_delivered: 1},
      {...doc, source: "", status: "missing", level: "confirm", label: "記録が見つかりません"});
    assert.match(content(onlyInitial), /開始手続きの記録あり[\s\S]*連絡先文書: 記録が見つかりません/);
    assert.doesNotMatch(content(missing), /未交付|未完了/);
    const first = {...doc, source: "", status: "before_first_visit", label: "初回の訪問で渡します"};
    const reminder = h.run("previsitContactDocument")({contact_document: first});
    assert.match(content(reminder), /緊急時の連絡先文書\s+初回の訪問で渡します/);
    assert.equal(h.run("previsitContactDocument")({contact_document: {...first, status: "delivered"}}), null);
    const planned = await open(enrolled, first);
    assert.match(content(planned), /初回の訪問で渡します/);
    assert.match(content(planned), /記録が見つかりません（初回文書）/);
    const unregistered = await open(null, first);
    assert.match(content(unregistered), /交付を記録[\s\S]*制度利用を登録/);
    assert.ok(!button(unregistered, "連絡先文書の交付を記録").disabled);
    assert.equal(unregistered.querySelector('[name="initial_document_delivered"]').checked, false);
    const sheet = record => content(h.run("coopSheetNodes")({cooperation_enrollment: record})[0]);
    assert.match(sheet({...enrolled, contact_document_recorded: 1}), /記録が見つかりません（初回文書）/);
    assert.match(sheet({...enrolled, initial_document_delivered: 1}), /開始手続きの記録あり/);
    assert.match(sheet({...enrolled, contact_document_recorded: 0}), /記録が見つかりません（初回文書）/);
    assert.match(sheet({...enrolled, initial_document_delivered_on: "2026-05-04"}), /開始手続きの記録あり/);
    assert.equal(h.posts.length, 1);
  } finally {h.restore();}
}

// A direct contact is saved while the separate new-case form is being prepared.
async function checkCoopCaseReadiness() {
  const h = rxWorkspaceHarness();
  try {
    const submit = form => form.onsubmit({preventDefault() {}});
    let prepare, finishIncidents, failed = false, holdEnrollment = false;
    const reads = [];
    const read = async route => {
      reads.push(route);
      if (route.endsWith("/enrollment")) {
        if (holdEnrollment) {
          holdEnrollment = false;
          await new Promise(resolve => {prepare = resolve;});
        }
        return {record: {patient_id: 1, version: 1, enrollment_id: 1, status: "active"}};
      }
      if (route.endsWith("/profile")) return {record: null};
      if (route.endsWith("/incidents") && failed) {
        await new Promise(resolve => {finishIncidents = resolve;});
        throw new Error("合成の一時失敗");
      }
      return {items: [], more: false};
    };
    const section = h.run("coopPatientSection")(1, () => true, read);
    await section.registerReady;
    const add = button(section, "＋ 代行案件を登録する");
    add.onclick();
    const reason = section.querySelector('[name="reason"]'), form = reason.closest("form");
    const save = button(form, "代行案件を登録");
    h.type(form, "合成の臨時依頼", reason);
    button(section, "＋ 直接連絡を記録").onclick();
    const subject = section.querySelector('[name="subject"]'), contact = subject.closest("form");
    h.type(contact, "合成の連絡", subject);
    h.type(contact, "2026-12-31 09:00", contact.querySelector('[name="received_at"]'));
    h.writes["pharmacy/cooperation/contact.create"] = ({values}) =>
      ({ok: true, data: {record: {...values, contact_id: 7, version: 1}}});
    h.writes["pharmacy/cooperation/case.create"] = ({values}) =>
      ({ok: true, data: {record: {...values, case_id: 8, version: 1}}});

    holdEnrollment = true;
    const pending = submit(form);
    await settle();
    failed = true;
    const saving = submit(contact);
    await settle();
    assert.equal(add.disabled, true);
    assert.equal(save.getAttribute("aria-disabled"), "true");
    prepare();
    await pending;
    await submit(form);
    assert.equal(h.posts.length, 1, "neither the pending nor a second submit passes a reload in progress");
    finishIncidents();
    await saving;
    assert.match(content(section.querySelector(".coop-part-incidents")), /読み込めませんでした/);
    assert.equal(section.querySelector('[name="reason"]'), reason);
    assert.equal(reason.value, "合成の臨時依頼");
    assert.equal(save.getAttribute("aria-disabled"), "true");
    reads.length = 0;
    await submit(form);
    assert.deepEqual(reads, []);
    assert.equal(h.posts.length, 1);
    failed = false;
    await button(section.querySelector(".coop-part-incidents"), "もう一度読み込む").onclick();
    assert.deepEqual(reads, ["hc/pharmacy/cooperation/incidents"]);
    assert.equal(add.disabled, false);
    assert.equal(save.getAttribute("aria-disabled"), null);
    assert.equal(reason.value, "合成の臨時依頼");
    await submit(form);
    assert.deepEqual(h.posts.map(([path]) => path.split("/").pop()), ["contact.create", "case.create"]);
    assert.equal(h.posts[1][1].values.reason, "合成の臨時依頼");
  } finally {h.restore();}
}

async function checkCoopDraftRaces() {
  const h = rxWorkspaceHarness();
  try {
    const field = (box, key) => box.querySelector(`[name="${key}"]`);
    const submit = form => form.onsubmit({preventDefault() {}});
    let enrollment = {patient_id: 1, enrollment_id: 7, version: 3, status: "ended", ended_on: "2026-12-01", end_reason: "合成終了"};
    let delay = false, release;
    const read = async kind => {
      if (kind.endsWith("/enrollment")) return delay ? new Promise(done => {release = done;}) : {record: enrollment};
      if (kind.endsWith("/profile")) return {record: null, missing: ["管理番号"]};
      return {items: [], more: false};
    };
    const section = h.run("coopPatientSection")(1, () => true, read);
    await settle();
    const add = button(section, "＋ 代行案件を登録する");
    assert.equal(add.disabled, true);
    button(section, "制度利用を編集").onclick();
    const edit = field(section, "ended_on").closest("form");
    h.type(edit, "active", field(edit, "status"));
    await submit(edit);
    assert.equal(h.posts.length, 0);
    assert.match(content(edit), /連携終了日と終了理由/);
    assert.equal(field(edit, "end_reason").value, "合成終了");
    for (const key of ["ended_on", "end_reason"]) h.type(edit, "", field(edit, key));
    h.writes["pharmacy/cooperation/enrollment.save"] = body => {
      enrollment = {...enrollment, ...body.values, version: 4};
      return {ok: true, data: {record: enrollment}};
    };
    delay = true;
    const saving = submit(edit);
    await settle();
    assert.equal(h.posts[0][1].expected_version, 3);
    button(section, "患者情報を登録").onclick();
    const number = field(section, "management_no"), draft = number.closest("form");
    h.type(draft, "合成123", number);
    delay = false;
    release({record: enrollment});
    await saving;
    assert.equal(field(section, "management_no"), number, "a late read must not remove the new draft");
    assert.match(content(section), /再表示を保留/);
    h.writes["pharmacy/cooperation/profile.save"] = () => ({ok: false, status: 409, data: {error: "version_conflict"}});
    await submit(draft);
    assert.equal(h.posts.at(-1)[1].expected_version, 0);
    assert.match(content(draft), /すでに更新/);
    assert.equal(number.value, "合成123");
    assert.equal(add.disabled, false);
    add.onclick();
    const request = field(section, "request_details"), form = request.closest("form");
    h.type(form, "合成の依頼", request);
    enrollment = {...enrollment, status: "ended", version: 5};
    await submit(form);
    assert.match(content(form), /連携が終了/);
    assert.equal(request.value, "合成の依頼");
    assert.equal(h.posts.length, 2, "ending the enrollment elsewhere prevents the new request");
    // Closing an already saved form and starting the next one must outlive the previous refresh.
    const direct = "＋ 直接連絡を記録";
    let finish;
    const addContact = h.run("sectionAdder")(direct, added => h.run("coopContactForm")(1, null, added),
      () => new Promise(done => {finish = done;}));
    addContact.button.onclick();
    const contact = field(addContact.area, "subject").closest("form");
    h.writes["pharmacy/cooperation/contact.create"] = body =>
      ({ok: true, data: {record: {...body.values, contact_id: 23, version: 1}}});
    const storing = submit(contact);
    await settle();
    addContact.close();
    addContact.button.onclick();
    const next = field(addContact.area, "subject");
    h.type(next.closest("form"), "合成後発", next);
    finish();
    await storing;
    assert.equal(field(addContact.area, "subject"), next);
  } finally {h.restore();}
}

async function checkCoopContactDeliveryReviewAndGuards() {
  const h = rxWorkspaceHarness();
  const docKind = "pharmacy.emergency_contact_doc";
  try {
    const enrolled = {patient_id: 1, enrollment_id: 7, version: 2, status: "active", contracted: 1,
      patient_explained: 1, professions_explained: 1, initial_document_delivered: 0, initial_document_delivered_on: null};
    const doc = {doc_kind: docKind, current_version: 2, source: "delivered_documents",
      status: "delivered", level: "ok", label: "交付記録あり（2026-06-17・第2版）"};
    let rows = [{
      delivery_id: 81, patient_id: 1, doc_kind: docKind, template_version: 2,
      delivered_on: "2026-06-17", method: "hand", method_label: "手渡し",
      recipient: "合成 誤記相手", note: "協力薬局から交付", staff_name: "合成 一郎",
      created_at: 1796001111, reversed_at: null, reversed_by: null,
      label: "連絡先と緊急時の注意事項の文書", state: "active", enabled: true,
    }];
    const read = async (kind, params) => {
      if (kind.endsWith("/enrollment")) return {record: enrolled, contact_document: doc};
      if (kind === "hc/delivered-documents") {
        const active = rows.filter(r => r.state === "active");
        return {
          patient_id: 1, items: rows,
          kinds: {[docKind]: {label: "連絡先と緊急時の注意事項の文書", current_version: 2}},
          methods: {hand: "手渡し", bag: "薬袋に記載", mail: "郵送", other: "その他"},
          summary: {[docKind]: {label: "連絡先と緊急時の注意事項の文書", current_version: 2, latest: active[0] || null, redelivery_needed: false}},
        };
      }
      return {record: null, items: [], more: false};
    };
    const section = h.run("coopPatientSection")(1, () => true, read);
    document.body.append(section);
    await section.registerReady;
    h.answers["hc/pharmacy/cooperation/enrollment"] = () => ({record: enrolled, contact_document: {
      ...doc, patient_id: 1, status: "missing", level: "confirm", label: "交付の記録が見つかりません",
    }});
    // Shared history disclosure opens on demand and performs reversal without touching enrollment or document.provided.
    const hist = section.querySelector(".contact-doc-history");
    assert.ok(hist && !hist.open);
    hist.open = true;
    await hist.ontoggle();
    await settle();
    assert.match(content(hist), /現行版を交付[\s\S]*合成 誤記相手/);
    h.writes["delivered-document.reverse"] = ({id}) => {
      rows = rows.map(r => r.delivery_id === id ? {...r, state: "reversed", reversed_at: 1796002222, reversed_by: "合成 一郎"} : r);
      return {ok: true, data: {record: {delivery_id: 82, reverses: id}}};
    };
    h.review(() => true);
    await button(hist, "この記録を打ち消す").onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][0], "api/hc/delivered-document.reverse");
    assert.equal(h.posts[0][1].id, 81);
    const updated = section.querySelector(".contact-doc-history");
    assert.ok(updated.open);
    assert.match(content(updated), /未交付[\s\S]*打ち消し済み/);
    assert.match(content(section), /交付の記録が見つかりません/);
    h.posts.length = 0;

    // Double-click on cooperation delivery record posts only once.
    let releaseRecord;
    h.writes["delivered-document.record"] = () => new Promise(resolve => {
      releaseRecord = () => resolve({ok: true, data: {record: {delivery_id: 83}}});
    });
    h.review(({controls, collect}) => {
      const recipient = controls.map(c => c.querySelector?.('[name="recipient"]')).find(Boolean);
      const note = controls.map(c => c.querySelector?.('[name="note"]')).find(Boolean);
      assert.ok(recipient && note, "cooperation uses shared recipient and note controls");
      recipient.value = "合成 本人";
      note.value = "協力薬局で再交付";
      return collect ? collect() : true;
    });
    const recBtn = button(section, "連絡先文書の交付を記録");
    const p1 = recBtn.onclick();
    await settle();
    await recBtn.onclick();
    releaseRecord();
    await p1;
    await settle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].values.recipient, "合成 本人");
    assert.equal(h.posts[0][1].values.note, "協力薬局で再交付");
    h.posts.length = 0;
    section.remove();

    // Read-only hides delivery record and reverse actions in cooperation section.
    const home = h.run("hc");
    home.readOnly = true;
    const ro = h.run("coopPatientSection")(1, () => true, read);
    document.body.append(ro);
    await ro.registerReady;
    assert.equal([...ro.querySelectorAll("button")].filter(n => /交付を記録|渡し直しを記録/.test(n.textContent)).length, 0);
    home.readOnly = false;
    ro.remove();
  } finally {h.restore();}
}

async function checkCooperationScreens() {
  const run = code => vm.runInContext(code, sandbox), main = document.getElementById("panel-view");
  if (!run("Boolean(hc.modules.pharmacy)")) return;
  const originalApi = sandbox.api, home = run("hc");
  const {enabled, meta, officeWide} = home;
  try {
    await checkCoopEnrollmentDefault();
    await checkCoopContactDelivery();
    await checkCoopContactDeliveryReviewAndGuards();
    await checkCoopDraftRaces();
    await checkCoopCaseReadiness();
    await checkCoopPanels(run, main);
  } finally {
    Object.assign(home, {enabled, meta, officeWide});
    sandbox.api = originalApi;
  }
}
// A register starts its screen turn before its read finishes. Only that turn can offer the return.
async function checkCoopScopeReturn(run, main) {
  const home = run("hc"), {actor, mode, page, patient, patientView, patientIdentity, scope, scopeResolved} = home;
  const room = run("state"), {project, openPatient} = room;
  const host = document.getElementById("view-content");
  const prior = {applyScope: sandbox.applyScope, setScreen: sandbox.setScreen, api: sandbox.api};
  try {
    sandbox.applyScope = async (next, {current}) => {
      if (!current()) return false;
      home.scope = next;
      home.scopeResolved = next === "all" ? null : scopeResolved;
      if (next !== "all") {
        home.patient = null;
        room.project = null;
      }
      return true;
    };
    for (const change of ["patient", "today", "turn", "operator", "unchanged"]) {
      Object.assign(home, {actor, mode: "pharmacy.cooperation", scope, scopeResolved});
      await run('showCooperationScreen({month: "2026-11"})');
      await settle();
      let release, returned = null;
      sandbox.setScreen = async (key, options) => {
        if (key !== "patients") {returned = key; return;}
        assert.equal(options.patient, 1);
        assert.equal(options.section, "cooperation");
        run('hcScreen(); hc.mode = "patients"; hc.patientView = "unified"; hc.patient = 1; hcMain(el("p", "読込中…"))');
        await new Promise(resolve => {release = resolve;});
      };
      const row = find(main, node => node.tagName === "tr" && content(node).includes("合成の代行依頼"));
      const opening = button(row, "全体に切り替えて開く").onclick();
      await settle();
      assert.equal(home.scope, "all");
      if (change === "turn") run("hcScreen()");
      if (change === "patient") home.patient = 2;
      if (change === "today") home.mode = "today";
      if (change === "operator") home.actor = actor === 9 ? 10 : 9;
      home.patientIdentity = {patient_id: home.patient};
      run('hcMain(el("p", "合成の移動先"))');
      release();
      await opening;
      const back = button(main, "範囲を元に戻す");
      if (change !== "unchanged") {
        assert.equal(back, null, change);
        assert.equal(main.querySelector(".coop-scope-return"), null, change);
      } else {
        assert.ok(back);
        await back.onclick();
        assert.equal(home.scope, "mine");
        assert.equal(returned, "pharmacy.cooperation");
      }
    }
    // An unlinked template opens a room through openMcs. No register page or patient identity is mounted.
    for (const change of ["room", "turn", "operator", "today", "unchanged"]) {
      Object.assign(home, {actor, mode: "pharmacy.cooperation", scope, scopeResolved});
      await run('showCooperationScreen({month: "2026-11"})');
      await settle();
      let release, returned = null;
      sandbox.setScreen = async (key, options) => {
        if (key !== "patients") {returned = key; return;}
        assert.equal(options.view, "mcs");
        assert.equal(options.project, 101);
        assert.equal(options.openRoom, true);
        run('hcScreen(); hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = hc.page = null');
        Object.assign(room, {project: options.project, openPatient: null});
        await new Promise(resolve => {release = resolve;});
      };
      const row = find(main, node => node.tagName === "tr" && content(node).includes("テンプレート6"));
      const opening = button(row, "全体に切り替えて開く").onclick();
      await settle();
      assert.equal(home.scope, "all");
      assert.equal(home.page, null);
      if (change === "room") room.project = 102;
      if (change === "turn") run("hcScreen()");
      if (change === "operator") home.actor = actor === 9 ? 10 : 9;
      if (change === "today") home.mode = "today";
      release();
      await opening;
      const banner = host.querySelector(".coop-scope-return");
      if (change !== "unchanged") {
        assert.equal(banner, null, change);
        continue;
      }
      assert.ok(banner, "the MCS reader has a return even without a register page");
      assert.match(content(banner), /範囲を「全体」に切り替えて開きました/);
      await button(banner, "範囲を元に戻す").onclick();
      assert.equal(home.scope, "mine");
      assert.equal(returned, "pharmacy.cooperation");
      assert.equal(host.querySelector(".coop-scope-return"), null);
    }
    // Another template from the same room is not the selected post. Returning must not
    // replay the excerpt we saw before leaving, or fetch every intervening page.
    const rows = Array.from({length: 101}, (_, i) => ({project_id: 101, event_id: 201 - i,
      template_no: 6, event_kind: "urgent", organization: i === 100 ? "合成の元投稿" : "別の投稿"}));
    const reads = [], older = "以前の患者未確定の投稿を表示";
    const origin = () => find(main, node => node.tagName === "tr" && content(node).includes("合成の元投稿"));
    let result = "initial", options, finishOlder;
    sandbox.api = async (path, params = {}) => {
      if (path !== "hc/pharmacy/cooperation/events/unlinked") return prior.api(path, params);
      const offset = params.offset || 0;
      reads.push(offset);
      if (offset === 100 && result === "failed") throw Object.assign(Error("offline"), {status: 503});
      if (offset === 100 && result === "denied") throw Object.assign(Error("forbidden"), {status: 403});
      if (offset === 100 && result === "waiting") await new Promise(resolve => {finishOlder = resolve;});
      const items = rows.slice(offset, offset + 50).map(row => ({...row}));
      if (!offset && result === "recent") items[0] = {...rows.at(-1)};
      if (offset === 100 && result === "moved") items[0].project_id = 102;
      if (offset === 100) items[0].body_excerpt = result === "initial" ? "移動前" : "再読取後";
      return {items, more: offset < 100};
    };
    sandbox.setScreen = async (key, next) => {
      if (key === "pharmacy.cooperation") {
        home.mode = key;
        options = next;
        return run("showCooperationScreen")(next);
      }
      assert.equal(key, "patients");
      run('hcScreen(); hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = hc.page = null');
      Object.assign(room, {project: next.project, openPatient: null});
    };
    Object.assign(home, {actor, mode: "pharmacy.cooperation", scope, scopeResolved});
    await run('showCooperationScreen({month: "2026-11"})');
    await button(main, older).onclick(); await button(main, older).onclick();
    await button(origin(), "全体に切り替えて開く").onclick();
    result = "back";
    await button(host.querySelector(".coop-scope-return"), "範囲を元に戻す").onclick();
    await settle();
    assert.ok(origin(), "the post on page three is visible on return");
    assert.equal(document.activeElement, origin());
    assert.equal(origin().getAttribute("role"), "row");
    assert.deepEqual(Array.from(origin().children, cell => cell.getAttribute("role")), Array(4).fill("cell"));
    assert.match(content(origin()), /元の投稿/);
    assert.match(content(origin()), /再読取後/);
    assert.deepEqual(reads, [0, 50, 100, 0, 100]);
    assert.equal(JSON.stringify(options).includes("移動前"), false);
    await button(main, older).onclick(); await button(main, older).onclick();
    assert.equal(main.querySelectorAll("tr").filter(row => content(row).includes("合成の元投稿")).length, 1);
    result = "moved";
    await run("showCooperationScreen")(options);
    assert.equal(main.querySelector(".register-search-hit"), null);
    assert.match(content(main), /元の投稿.*見つかりません/);
    result = "failed";
    await run("showCooperationScreen")(options);
    assert.match(content(main), /元の投稿.*読み込めません/);
    assert.match(content(main), /別の投稿/);
    await button(main, older).onclick();
    result = "waiting";
    const stale = button(main, older).onclick();
    await settle();
    result = "back";
    await button(main, "もう一度読み込む").onclick(); await settle();
    assert.ok(origin());
    finishOlder(); await stale;
    assert.ok(origin(), "a detached pager must not clear the post found by retry");
    const scopeChange = sandbox.applyScope, other = document.createElement("button");
    document.body.append(other);
    try {
      await button(origin(), "全体に切り替えて開く").onclick();
      sandbox.applyScope = async (...args) => {
        await settle();
        other.focus();
        return scopeChange(...args);
      };
      await button(host.querySelector(".coop-scope-return"), "範囲を元に戻す").onclick();
      assert.ok(origin());
      assert.ok(document.activeElement === other, "moving focus during scope restoration cancels automatic focus");
    } finally {
      other.remove();
      sandbox.applyScope = scopeChange;
    }
    result = "recent";
    reads.length = 0;
    await run("showCooperationScreen")(options);
    assert.deepEqual(reads, [0], "no older read when the returned post is already in the first page");
    assert.ok(origin().classList.contains("register-search-hit"));
    result = "denied";
    await run("showCooperationScreen")(options);
    assert.doesNotMatch(content(main), /別の投稿|合成の元投稿|合成の代行依頼/);
    assert.ok(main.querySelector(".read-problem"));
  } finally {
    run("opsClearScopeReturn()");
    Object.assign(room, {project, openPatient});
    Object.assign(home, {actor, mode, page, patient, patientView, patientIdentity, scope, scopeResolved});
    Object.assign(sandbox, prior);
  }
}
async function checkCoopPanels(run, main) {
  run('hc.enabled = true; hc.meta = {...hc.meta, modules: [{name: "pharmacy"}]}; hc.officeWide = true');
  assert.equal(Boolean(run('hcScreens.items["pharmacy.cooperation"].available()')), true, "the cooperation screen is reachable with the module on");
  const requested = {case_id: 3, patient_id: 1, patient_name: "合成 花子", status: "requested", requested_at: "", reason: "合成の代行依頼"};
  sandbox.api = async (kind, params) => {
    if (kind === "hc/pharmacy/cooperation/enrollments") return {items: [
      {patient_id: 1, patient_name: "合成 花子", status: "preparing", management_no: "", profile_missing: ["管理番号"]},
      {patient_id: 2, patient_name: "合成 太郎", status: "active", management_no: "K-2", profile_missing: [],
        contracted: 1, patient_explained: 1, professions_explained: 1, initial_document_delivered: 0, contact_document_recorded: 1}]};
    if (kind === "hc/pharmacy/cooperation/cases") return {history_revision: "stable", items: params.status === "requested" ? [requested] : [], more: false};
    if (kind === "hc/pharmacy/cooperation/events/unlinked") return {items: [
      {project_id: 101, template_no: 6, event_kind: "urgent", body_excerpt: "合成抜粋\n合成二行目"},
      {project_id: 102, template_no: 1, event_kind: "request", body_excerpt: ""}], more: false};
    if (kind === "hc/pharmacy/cooperation/settlement") {
      assert.equal(params.month, "2026-11");
      return {items: [{case_id: 3, patient_id: 1, patient_name: "合成 花子", status: "reported", management_no: "K-1", base_amount: 5000,
        transport_amount: 300, settlement_amount: 7800, settlement_status: "unconfirmed", version: 1}],
        case_count: 1, settlement_total: 7800, transport_total: 300, unconfirmed: 1};
    }
    if (kind === "hc/pharmacy/cooperation/performance") {
      assert.deepEqual([params.month, params.months], ["2026-11", 3]);
      return {record: {active_patients: 1, medical_patients: 1, care_patients: 0, unknown_insurance_patients: 0, request_count: 1, accepted_count: 0,
        declined_count: 0, direct_contact_count: 0, nonbillable_count: 0, same_day_report_rate: null, incident_counts: {accident: 0}}, text: "合成の実績報告"};
    }
    throw new Error(`unexpected ${kind}`);
  };
  await run('showCooperationScreen({month: "2026-11"})'); await settle();
  const excerpt = main.querySelector(".coop-excerpt");
  assert.equal(excerpt.tagName, "details");
  assert.ok(!excerpt.open);
  assert.equal(excerpt.querySelector("p").textContent, "合成抜粋\n合成二行目");
  assert.match(content(main), /急変連絡[\s\S]*原文の抜粋[\s\S]*抜粋なし/);
  const screen = content(main);
  assert.match(screen, /滞留の案件[\s\S]*患者未確定の投稿[\s\S]*制度利用の患者[\s\S]*手続きの記録を確認/);
  assert.match(screen, /合成の代行依頼/);
  assert.match(screen, /制度利用 2件・手続きの記録を確認 2件/);
  assert.equal(screen.match(/初回文書/g)?.length, 2);
  assert.match(screen, /契約・患者説明・職種説明・初回文書・管理番号/);
  assert.match(screen, /合計 1件・精算額 7,800円（交通費 300円を含む）・未確認 1件/);
  assert.ok(!/範囲内だけの集計/.test(screen), "an unrestricted launch states no partial tally");
  assert.match(screen, /登録患者 1人（医療1・介護0・不明0）[\s\S]*合成の実績報告/);
  assert.equal(main.querySelector("pre")?.textContent, "合成の実績報告");
  assert.deepEqual(main.querySelectorAll(".tab").map(node => node.textContent), ["対応", "利用患者", "精算・報告"]);
  // Each update reads the live actor. Stop the remaining writes on any change of context.
  const stored = {api: sandbox.api, hcPost: sandbox.hcPost}, session = run("hc");
  const originalActor = session.actor;
  try {
    sandbox.api = async (kind, params) => {
      const data = await stored.api(kind, params);
      if (kind.endsWith("/settlement")) {
        data.items.push({...data.items[0], case_id: 4}, {...data.items[0], case_id: 5, status: "settled", settlement_status: "paid"});
        data.unconfirmed = 2;
      }
      return data;
    };
    for (const change of ["actor", "view", "month", "unchanged"]) {
      session.actor = 11;
      await run('showCooperationScreen({month: "2026-11"})'); await settle();
      const submitted = [];
      let release;
      sandbox.hcPost = async (_, body, options) => {
        submitted.push([body.id, session.actor]);
        assert.equal(options.verify({record: {case_id: 999, settlement_status: "confirmed"}}), false);
        if (submitted.length === 1) await new Promise(resolve => {release = resolve;});
      };
      const confirm = button(main, "未確認をすべて確認済にする");
      const first = confirm.onclick();
      await confirm.onclick();
      if (change === "actor") session.actor++;
      if (change === "view") session.view++;
      if (change === "month") main.querySelectorAll("input").find(node => node.type === "month").value = "2026-12";
      release(); await first;
      assert.deepEqual(submitted, change === "unchanged" ? [[3, 11], [4, 11]] : [[3, 11]]);
    }
  } finally {
    session.actor = originalActor;
    Object.assign(sandbox, stored);
  }
  // A patient name opens the register through the same screen change as other patient links.
  const savedSetScreen = sandbox.setScreen, moves = [];
  sandbox.setScreen = (key, options) => {moves.push([key, options]);};
  button(main, "合成 花子").onclick();
  assert.equal(JSON.stringify(moves), JSON.stringify([["patients", {patient: 1, tab: "edit", section: "cooperation"}]]));
  // A row outside the chosen patient range says so instead of offering a link that cannot open.
  assert.ok(button(main, "確認文を写す"), "the whole-office launch offers the settlement copy");
  assert.ok(button(main, "実績報告の下書きを写す"), "the whole-office launch offers the report copy");
  run('hc.scope = "mine"; hc.scopeResolved = {patients: [], projects: []}');
  await run('showCooperationScreen({month: "2026-11"})'); await settle();
  assert.match(content(main), /合成 花子[\s\S]*（選んだ範囲の外）/);
  assert.ok(button(main, "全体に切り替えて開く"));
  assert.equal(button(main, "合成 花子"), null);
  // The display filter is not the launch restriction (#1206): office-wide copies stay offered in an unrestricted launch.
  assert.ok(button(main, "確認文を写す"), "display filtering keeps the working settlement copy");
  assert.ok(button(main, "実績報告の下書きを写す"), "display filtering keeps the working report copy");
  await checkCoopScopeReturn(run, main);
  // A restricted launch never offers the buttons the scope guard would refuse, even with the display on 全体.
  run('hc.scope = "all"; hc.scopeResolved = null; hc.officeWide = false');
  const officeApi = sandbox.api;
  sandbox.api = async (kind, params) => {
    const data = await officeApi(kind, params);
    return kind.endsWith("/performance") ? {...data, text: null} : data;
  };
  await run('showCooperationScreen({month: "2026-11"})'); await settle();
  sandbox.api = officeApi;
  assert.equal(button(main, "確認文を写す"), null);
  assert.equal(button(main, "実績報告の下書きを写す"), null);
  assert.match(content(main), /精算の確認文は事業所全体の文書のため、範囲を限定した起動では写せません/);
  assert.match(content(main), /実績報告の下書きは事業所全体の文書のため、範囲を限定した起動では写せません/);
  assert.match(content(main), /未確認 1件（この起動の範囲内だけの集計です）/, "a restricted launch marks the partial tally");
  assert.match(content(main), /（この起動の範囲内だけの集計です）\s*登録患者 1人/, "the report counts carry the same mark");
  assert.equal(main.querySelector("pre"), null, "no empty draft box without a draft text");
  run('hc.officeWide = true');
  sandbox.setScreen = savedSetScreen;
  await checkCoopCaseEventOrder();
  await checkCoopCopySafety();
  // A refused clipboard write leaves the fetched text selectable by hand.
  const savedNavigator = sandbox.navigator, savedApi = sandbox.api;
  sandbox.navigator = {clipboard: {async writeText() {throw new Error("NotAllowedError");}}};
  sandbox.api = async (kind, params) => {
    assert.equal(kind, "hc/pharmacy/cooperation/template");
    assert.equal(JSON.stringify(params), JSON.stringify({kind: "settlement", month: "2026-11"}));
    return {text: "合成の照合文"};
  };
  const copyBox = run('coopTemplateButton("確認文を写す", {kind: "settlement", month: "2026-11"})');
  await button(copyBox, "確認文を写す").onclick(); await settle();
  const manual = copyBox.querySelector("textarea");
  assert.ok(manual, "a refused copy shows the text to copy by hand");
  assert.equal(manual.value, "合成の照合文");
  assert.match(content(copyBox), /クリップボードに入れられませんでした/);
  sandbox.navigator = {clipboard: {async writeText() {}}};
  await button(copyBox, "確認文を写す").onclick(); await settle();
  assert.equal(copyBox.querySelector("textarea"), null);
  assert.equal(button(copyBox, "写しました")?.textContent, "写しました");
  if (savedNavigator) sandbox.navigator = savedNavigator; else delete sandbox.navigator;
  sandbox.api = savedApi;
  // The patient register section: no enrollment yet offers the registration form; every list says when it is empty.
  const sectionReads = [];
  sandbox.api = async (kind, params) => {
    sectionReads.push([kind, structuredClone(params)]);
    if (kind === "hc/settings") return {settings: {"pharmacy.cooperation.default_backup_pharmacy_name": {version: 1, value: "合成既定"}}};
    if (kind === "hc/pharmacy/cooperation/enrollment") return {record: null};
    if (kind === "hc/pharmacy/cooperation/profile") return {record: null, missing: ["管理番号"], patient_proposals: [], patient_version: 1};
    if (kind === "hc/pharmacy/cooperation/cases" || kind === "hc/pharmacy/cooperation/events" ||
        kind === "hc/pharmacy/cooperation/contacts" || kind === "hc/pharmacy/cooperation/incidents") return {items: [], more: false};
    throw new Error(`unexpected ${kind}`);
  };
  const section = run("coopPatientSection(1, () => true)"); await settle();
  assert.equal(section.dataset.registerSection, "cooperation");
  const register = content(section);
  assert.match(register, /在宅協力薬局[\s\S]*制度利用はまだ登録されていません/);
  assert.match(register, /管理番号 未登録[\s\S]*不足: 管理番号/);
  assert.match(register, /直接連絡の記録はまだありません。[\s\S]*事故・ヒヤリハット・苦情の記録はまだありません。[\s\S]*代行案件はまだありません。/);
  const patientReads = ["cases", "contacts", "enrollment", "events", "incidents", "profile"]
    .map(name => ["hc/pharmacy/cooperation/" + name, {patient: 1}]);
  assert.deepEqual(sectionReads.sort(([a], [b]) => a.localeCompare(b)), [...patientReads, ["hc/settings", {module: "pharmacy"}]]);
  const backup = section.querySelector('[name="backup_pharmacy_name"]');
  assert.ok(backup, "the enrollment form is offered before any enrollment");
  assert.equal(backup.value, "合成既定");
  assert.doesNotMatch(register, /既定の協力薬局名を取得できませんでした/);
  // The visit sheet carries the enrollment state and the shared cautions.
  const go = (key, label) => run("el")("button", label, key);
  const sheet = run("hc.modules.pharmacy.sheet")({label: "最近の処方", coverage: null, prescriptions: [],
    cooperation_enrollment: {status: "active", contracted: 1, patient_explained: 1, professions_explained: 1, initial_document_delivered: 1},
    cooperation_profile: {medical_narcotics: 1, narcotics_note: "合成の注意"}, cooperation_cases: [{status: "accepted", reason: "合成の代行"}],
    cooperation_events: []}, go);
  assert.match(content(sheet), /在宅協力薬局: 利用中（開始手続きの記録あり）[\s\S]*医療用麻薬あり（合成の注意）[\s\S]*代行案件: 引受け・合成の代行/);
}
// The pharmacy office screen: nothing is dropped silently, a cut list says so, and every row names a prescription the
// way the office reads it. Out-of-range rows keep the name hidden and offer the way back after switching to 全体.
async function checkPharmacyOfficeScreen() {
  const run = code => vm.runInContext(code, sandbox), main = document.getElementById("panel-view");
  if (!run("Boolean(hc.modules.pharmacy)")) return;
  const prior = {api: sandbox.api, setScreen: sandbox.setScreen, applyScope: sandbox.applyScope};
  const scope = run("({scope: hc.scope, resolved: hc.scopeResolved, mode: hc.mode, enabled: hc.enabled, modules: hc.meta.modules})");
  const home = run("hc"), {patient, patientView, patientIdentity} = home;
  const reads = [], moves = [], applied = [];
  const section = title => find(main, node => node.tagName === "section" && node.children[0]?.children[0]?.textContent === title);
  let overdue, prep, missing, usage;
  try {
    run('hc.enabled = true; hc.meta.modules = [{name: "pharmacy"}]; hc.mode = "pharmacy.office"; hc.scope = "mine"; hc.scopeResolved = {patients: [1, 2], projects: []}');
    sandbox.api = async (kind, params) => {
      reads.push([kind, {...params}]);
      if (kind === "hc/pharmacy/expected-overdue") return overdue;
      if (kind === "hc/pharmacy/holiday-prep") return {prep: {...prep, start: params.start, end: params.end}};
      if (kind === "hc/pharmacy/missing-starts") return missing;
      if (kind === "hc/pharmacy/usage-review") return usage;
      throw new Error(`unexpected ${kind}`);
    };
    overdue = {overdue: {today: "2026-12-19", patients: [
      {patient_id: 2, name: "合成 古い", expected: "2026-11-15", adjusted: null, label: "遅く来ることが多い", days_past: 34},
      {patient_id: 1, name: "合成 花子", expected: "2026-12-11", adjusted: "2026-12-08", label: "早く来ることが多い", days_past: 11,
        pairs: 3, basis: {prescription_id: 41, issued_on: "2026-11-13", institution: "合成医院", end: "2026-12-10",
          derivation: "issue_day_substituted", days: 28}}],
      uncomputable: [{patient_id: 3, name: null}]}};
    prep = {patients: [], uncomputable: [{patient_id: 3, name: "範囲外 患者"}]};
    missing = {items: [{patient_id: 1, name: "合成 花子", prescription_id: 41, version: 3, issued_on: "2026-11-02", institution: "合成医院"},
      {patient_id: 3, name: "範囲外 患者", prescription_id: 42, issued_on: "2026-11-01", institution: ""}], truncated: false, limit: 200};
    usage = {items: [{patient_id: 1, name: "合成 花子", prescription_id: 43, version: 5, position: 7, line_number: 2,
      issued_on: "2026-11-02", institution: "合成医院",
      drug_name: "合成確認錠", dose: "1回1錠", usage: "朝食後"},
    {patient_id: 3, name: "範囲外 患者", prescription_id: 42, position: 1, issued_on: "2026-11-01",
      drug_name: "範囲外の薬", dose: "範囲外の分量", usage: "範囲外の用法"}], truncated: true, limit: 200};
    run("showPharmacyOfficeScreen")({start: "2026-12-28", end: "2027-01-04"});
    const status = find(section("休日準備"), node => node.role === "status");
    assert.ok(status, "the holiday card has its live region before the read");
    assert.equal(status.textContent, "休日準備を読み込んでいます…");
    await settle();
    assert.equal(find(section("休日準備"), node => node.role === "status"), status, "the same live region carries the result");
    assert.equal(status.textContent, "");
    const screen = content(main);
    assert.match(screen, /次回処方の見込み日を過ぎた患者[\s\S]*休日準備[\s\S]*服用開始の未入力[\s\S]*用法の確認/);
    assert.match(content(section("次回処方の見込み日を過ぎた患者")),
      /合成 古い[\s\S]*服用期間からの計算日[\s\S]*これまでの傾向・遅く来ることが多い[\s\S]*34日[\s\S]*合成 花子[\s\S]*見込み日（傾向で補正）[\s\S]*服用期間からの計算日[\s\S]*早く来ることが多い[\s\S]*11日/);
    // The days past count from the trend-adjusted day, and the patients without a computable day are listed apart.
    assert.match(content(section("次回処方の見込み日を過ぎた患者")), /過ぎた日数は、薬剤師が直した日、傾向で補正した日、服用期間からの計算日/);
    const expectationText = first => run("expectedNextNodes")({
      expected: "2026-12-15", human_adjustment: {calculated: "2026-12-13"}, first_runout: first
    }).map(content).join(" ");
    const short = expectationText({date: "2026-12-05", drug_name: "合成短期錠"});
    assert.match(short, /薬剤師が直した見込み日.*12月15日.*計算日.*12月13日.*先に切れる可能性.*12月5日.*合成短期錠/s);
    assert.doesNotMatch(short, /直した理由|undefined/);
    const corrected = expectationText({date: "2026-12-07", human_adjustment: {calculated: {drug_name: "合成短期錠"}}});
    assert.match(corrected, /薬が切れる見込み（薬剤師が補正）.*12月7日/);
    assert.doesNotMatch(corrected, /合成短期錠/);
    const outlook = (first, basis = {}) => run("expectedNextNodes")({
      expected: "2027-01-12", first_runout: first, basis: {prescription_id: 41, institution: "合成A院",
        issued_on: "2026-12-01", end: "2027-01-11", derivation: "entered_end", ...basis}
    }).map(content).join(" ");
    const early = {date: "2026-12-04", drug_name: "合成同名錠", position: 2, prescription_id: 42,
      institution: "合成B院", derivation: "issue_day_substituted"};
    const split = outlook(early, {counted_without_days: 1, interval_without_end: 2});
    assert.match(split, /先に切れる可能性.*12月4日.*合成B院・2行目・合成同名錠（開始日の入力がないため交付日から計算）/s);
    assert.match(split, /合成A院の処方・服用は.*まで（入力された服用終了日）/);
    assert.match(split, /日数・終了日が未入力の1件.*間隔指定のある2件.*終了日未入力/s);
    assert.match(outlook({...early, institution: "合成A院", derivation: "started_days"}),
      /別の処方・2行目・合成同名錠（服用開始日と日数から計算）/);
    const same = outlook({...early, prescription_id: 41, institution: "合成A院", derivation: "entered_end"});
    assert.match(same, /2行目・合成同名錠（入力された服用終了日）/);
    assert.doesNotMatch(same, /別の処方|合成A院・2行目/);
    assert.doesNotMatch(outlook({...early, date: "2027-01-12"}), /先に切れる可能性/);
    assert.doesNotMatch(outlook({date: "2026-12-09", human_adjustment: {calculated: early}}), /合成B院|合成同名錠|2行目/);
    const outside = run("expectedNextNodes")({patient_id: 3, expected: "2027-01-12", first_runout: early,
      basis: {prescription_id: 41, institution: "合成A院", end: "2027-01-11"}}).map(content).join(" ");
    assert.match(outside, /先に切れる可能性.*12月4日/);
    assert.doesNotMatch(outside, /合成A院|合成B院|合成同名錠/);
    assert.doesNotMatch(run("pharmacyRxLabel")({patient_id: 3, institution: "合成A院"}), /合成A院|登録なし/);
    assert.match(content(section("休日準備")), /間隔指定のある内服は終了日が必要です/);
    assert.doesNotMatch(content(section("休日準備")), /日数か終了日の入った定期の薬がありません/);
    // #624: the day is never bare — the prescription it comes from and the derivation are named next to it.
    assert.match(content(section("次回処方の見込み日を過ぎた患者")),
      /計算のもと（交付日を代用）\s*(?:2026\/)?11\/13\(.+\) 合成医院の処方・服用は(?:2026\/)?12\/10\(.+\)まで（開始日の入力がないため交付日から計算）/);
    const basis = section("次回処方の見込み日を過ぎた患者").querySelectorAll(".rx-estimate-source")
      .find(item => item.parentNode.className === "rx-estimate-date");
    assert.ok(basis && !basis.open, "the substituted date remains labelled with the full explanation folded");
    assert.match(content(basis.querySelector("summary")), /交付日を代用/);
    assert.match(content(section("次回処方の見込み日を過ぎた患者")), /傾向の補正は、過去3回分の見込みと処方日のずれの中央値です/);
    assert.ok(!content(section("休日準備")).includes("計算のもと"), "a row without a basis stays bare of provenance");
    assert.match(content(section("次回処方の見込み日を過ぎた患者")),
      /見込み日を計算できない患者が 1 人います（下の「見込み日を計算できない患者」を確認）。[\s\S]*見込み日を計算できない患者（1人）[\s\S]*患者ID 3/);
    assert.match(content(section("休日準備")), /この期間に見込み日が来る患者はいません。ただし見込み日を計算できない患者が 1 人います/);
    assert.match(content(section("休日準備")), /見込み日を計算できない患者（1人）/);
    assert.doesNotMatch(screen, /処方ID/);
    assert.match(content(section("服用開始の未入力")), /11\/2[\s\S]*合成医院[\s\S]*11\/1/);
    assert.doesNotMatch(content(section("服用開始の未入力")), /医療機関の登録なし/);
    assert.match(run("pharmacyRxLabel")({patient_id: 1, institution: ""}), /医療機関の登録なし/);
    assert.doesNotMatch(run("pharmacyRxLabel")({patient_id: 1, institution: null}), /医療機関の登録なし/);
    const ledger = run("ledgerPatient");
    try {
      sandbox.ledgerPatient = () => ({patient_id: 1, name: "合成 台帳名"});
      assert.match(content(run("pharmacyPatientCell")({patient_id: 1})), /合成 台帳名/);
      const hidden = content(run("pharmacyPatientCell")({patient_id: 1, name: null}));
      assert.match(hidden, /患者ID 1/);
      assert.doesNotMatch(hidden, /合成 台帳名/);
    } finally {
      sandbox.ledgerPatient = ledger;
    }
    assert.match(content(section("用法の確認")), /合成医院・2行目/);
    const destinations = [];
    const originalNavigate = sandbox.setScreen;
    try {
      sandbox.setScreen = (name, {patient, section, workTarget, onShown}) => {
        destinations.push([name, patient, section, workTarget?.prescription, workTarget?.prescriptionVersion, !!onShown]);
      };
      const required = section("服用開始の未入力");
      await button(required, "合成 花子").onclick();
      await required.querySelector("tbody").children[0].children[1].querySelector("button").onclick();
      await section("用法の確認").querySelector("tbody").children[0].children[1].querySelector("button").onclick();
      assert.deepEqual(destinations, [
        ["patients", 1, "prescriptions", undefined, undefined, false],
        ["patients", 1, "prescriptions", 41, 3, true],
        ["patients", 1, "prescriptions", 43, 5, true],
      ]);
    } finally {
      sandbox.setScreen = originalNavigate;
    }
    const redelivery = section("連絡先文書の渡し直し候補");
    assert.ok(redelivery?.querySelector(".contact-doc-redelivery"));
    assert.ok(!reads.some(([key]) => key === "hc/delivered-documents.redelivery"));
    assert.doesNotMatch(screen, /範囲外 患者/, "a row outside the chosen range keeps the name hidden");
    assert.match(content(section("服用開始の未入力")), /患者ID 3[\s\S]*（選んだ範囲の外）/);
    assert.ok(button(section("用法の確認"), "合成 花子"), "a row inside the range is named");
    assert.match(content(section("用法の確認")), /新しい順に200件を表示中。ほかにもあります。/);
    assert.doesNotMatch(content(section("服用開始の未入力")), /ほかにもあります/);
    const review = section("用法の確認");
    assert.match(content(review), /剤形未入力の薬剤[\s\S]*合成確認錠/);
    assert.doesNotMatch(content(review), /用法から読み取った|範囲外の(薬|分量|用法)/);
    const original = review.querySelector(".rx-recorded-text");
    assert.equal(original.tagName, "details");
    assert.ok(!original.open);
    assert.match(content(original), /原文[\s\S]*1回1錠　朝食後/);
    // The period stays when the screen opens again without one.
    run("showPharmacyOfficeScreen")({}); await settle();
    const periods = reads.filter(([kind]) => kind === "hc/pharmacy/holiday-prep").map(([, params]) => `${params.start}~${params.end}`);
    assert.deepEqual(periods, ["2026-12-28~2027-01-04", "2026-12-28~2027-01-04"]);
    // Editing either date invalidates visible results and both outcomes of an earlier read.
    const holiday = section("休日準備"), period = holiday.querySelector("form");
    const [start, end] = period.querySelectorAll("input");
    const submit = () => period.onsubmit({preventDefault() {}});
    const officeApi = sandbox.api, pending = [];
    sandbox.api = (_, params) => new Promise((resolve, reject) => pending.push({params, resolve, reject}));
    start.value = "2026-12-29"; start.oninput();
    assert.equal(holiday.querySelector("table"), null);
    assert.match(find(holiday, node => node.role === "status").textContent, /期間を表示/);
    assert.equal(pending.length, 0);
    submit();
    end.value = "2027-01-05"; end.oninput();
    pending[0].reject(new Error("古い期間のエラー")); await settle();
    assert.doesNotMatch(content(holiday), /古い期間のエラー|読み込めませんでした|読み込んでいます/);
    submit();
    end.value = ""; end.oninput(); submit();
    pending[1].resolve({prep: {...prep, ...pending[1].params}}); await settle();
    assert.equal(pending.length, 2);
    assert.match(content(holiday), /開始日と終了日を確かめて/);
    assert.equal(holiday.querySelector("table"), null);
    start.value = "2026-12-28"; end.value = "2027-01-04"; end.oninput(); submit();
    pending[2].resolve({prep: {...prep, ...pending[2].params}}); await settle();
    assert.ok(holiday.querySelector("table"));
    sandbox.api = officeApi;
    // A reply that does not say whether it was cut is a failed read, not an empty list.
    missing = {items: []}; prep = {patients: []};
    const listed = overdue;
    overdue = {overdue: {today: "2026-12-19", patients: []}};
    run("showPharmacyOfficeScreen")({}); await settle();
    assert.match(content(section("次回処方の見込み日を過ぎた患者")), /次回処方の見込み日を過ぎた患者を読み込めませんでした/);
    // With no row past its day but some patients not computable, the card does not say there are none.
    overdue = {overdue: {today: "2026-12-19", patients: [], uncomputable: [{patient_id: 3, name: null}]}};
    run("showPharmacyOfficeScreen")({}); await settle();
    assert.match(content(section("次回処方の見込み日を過ぎた患者")),
      /見込み日を計算できた患者の中には、見込み日を過ぎた患者はいません。見込み日を計算できない患者が 1 人います/);
    assert.doesNotMatch(content(section("次回処方の見込み日を過ぎた患者")), /(?<!中には、)見込み日を過ぎた患者はいません/);
    overdue = listed;
    assert.match(content(section("服用開始の未入力")), /服用開始の未入力を読み込めませんでした/);
    assert.doesNotMatch(content(section("服用開始の未入力")), /未入力はありません/);
    assert.match(content(section("休日準備")), /休日準備を読み込めませんでした/);
    // Switching to 全体 to open an out-of-range row offers the way back to the earlier range and list.
    missing = {items: [{patient_id: 3, name: "範囲外 患者", prescription_id: 42, issued_on: "2026-11-01", institution: ""}], truncated: false, limit: 200};
    run("showPharmacyOfficeScreen")({}); await settle();
    sandbox.applyScope = async next => {applied.push(next); run(`hc.scope = ${JSON.stringify(next)}`); return true;};
    sandbox.setScreen = async (key, options) => {
      moves.push([key, options]);
      run("hcScreen()");
      home.mode = key;
      if (key === "patients") {
        Object.assign(home, {patient: options.patient, patientView: "unified", patientIdentity: {patient_id: options.patient}});
        run('hcMain(el("p", "合成の登録内容"))');
      }
    };
    await button(section("服用開始の未入力"), "全体に切り替えて開く").onclick();
    const page = run("hc.page");
    assert.match(content(page), /範囲を「全体」に切り替えて開きました[\s\S]*合成の登録内容/);
    await button(page, "範囲を元に戻す").onclick();
    assert.deepEqual(applied, ["all", "mine"]);
    assert.equal(JSON.stringify(moves), JSON.stringify([["patients", {patient: 3, tab: "edit", section: "prescriptions"}], ["pharmacy.office", null]]));
  } finally {
    Object.assign(sandbox, prior);
    Object.assign(home, {patient, patientView, patientIdentity});
    sandbox.__scope = scope;
    run("hc.scope = __scope.scope; hc.scopeResolved = __scope.resolved; hc.mode = __scope.mode; hc.enabled = __scope.enabled; hc.meta.modules = __scope.modules");
    delete sandbox.__scope;
  }
}
async function checkPrevisitRecordEvidence() {
  const run = code => vm.runInContext(code, sandbox);
  if (!run("Boolean(hc.modules.pharmacy)")) return;
  const api = sandbox.api, requests = [];
  const source = {record_id: 4, visit_id: 9, visit_date: "2026-12-01", visit_status: "done", version: 2, visit_version: 3};
  const sheet = {patient_id: 7, prescription_diff: {state: "none", evidence: [], items: []},
    carryover: {items: [], evidence: [source]}};
  const record = {...source, patient_id: 7, visit_kind: "core.other", status: "confirmed", guidance: "合成の指導内容"};
  let records = [record];
  try {
    sandbox.api = async (route, params) => {
      requests.push([route, structuredClone(params)]);
      return {records};
    };
    const reads = [];
    let release;
    const review = run("previsitReview")(7, () => true, async route => {
      reads.push(route);
      if (route === "hc/pharmacy/previsit-sheet") return {sheet};
      return new Promise(resolve => {release = resolve;});
    });
    await settle();
    assert.match(content(review.node), /次回処方の見込みを読み込んでいます[\s\S]*直近の確定記録から/);
    assert.deepEqual(reads, ["hc/pharmacy/previsit-sheet", "hc/pharmacy/expected-next"]);
    const opened = review.node.querySelector(".review-evidence");
    release({patient_id: 7, expected: null, correctable: []});
    await settle();
    assert.equal(review.node.querySelector(".review-evidence"), opened, "the late trend leaves the evidence row in place");
    const detail = review.node.querySelector(".review-evidence");
    assert.deepEqual(requests, []);
    const toggle = async open => {detail.open = open; await detail.ontoggle();};
    await toggle(true);
    assert.deepEqual(requests, [["hc/pharmacy/visit-records", {patient_id: 7, record_id: 4}]]);
    assert.match(content(detail), /合成の指導内容/);
    for (const change of [{patient_id: 8}, {record_id: 5}, {visit_id: 10}, {version: 3}, {visit_version: 4}, {status: "draft"}]) {
      await toggle(false);
      records = [{...record, ...change}];
      await toggle(true);
      assert.doesNotMatch(content(detail), /合成の指導内容/);
      assert.match(content(detail), /表示後に記録が変わりました/);
    }
    const count = requests.length;
    source.record_id = null;
    await toggle(false);
    await toggle(true);
    assert.equal(requests.length, count, "a missing selector must not read the whole history");
    const revoked = run("previsitReview")(7, () => true, async route => {
      if (route === "hc/pharmacy/previsit-sheet") return {sheet};
      throw Object.assign(new Error(), {status: 403});
    });
    await settle();
    assert.match(content(revoked.node), /閲覧範囲が変わりました/);
    assert.doesNotMatch(content(revoked.node), /直近の確定記録から|前回の処方との違い/);
  } finally {sandbox.api = api;}
}

// The one-page review and the visit candidates: a failed trend read says so and can be read again; a candidate only
// opens that day's schedule.
async function checkPharmacyExpectationAndCandidates() {
  const run = code => vm.runInContext(code, sandbox);
  if (!run("Boolean(hc.modules.pharmacy)")) return;
  const prior = {api: sandbox.api, setScreen: sandbox.setScreen};
  const sheet = {patient_id: 1, prescription_diff: {state: "none", evidence: [], items: []}, carryover: {state: "none", evidence: [], items: []},
    expected_next: "2026-12-29"};
  let width = null;
  const readPart = async kind => {
    if (kind === "hc/pharmacy/previsit-sheet") return {sheet};
    if (kind === "hc/pharmacy/expected-next") {if (width instanceof Error) throw width; return {patient_id: 1, expected: width};}
    throw new Error(`unexpected ${kind}`);
  };
  const moves = [];
  try {
    width = new Error("合成の失敗");
    let review = run("previsitReview")(1, () => true, readPart); await settle();
    assert.match(content(review.node), /服用期間からの計算日[\s\S]*傾向による目安を読み込めませんでした。薬剤師の補正の有無も確かめられません/);
    assert.ok(button(review.node, "もう一度読み込む"), "the failed trend read can be read again");
    width = {expected: "2026-12-29", adjusted: "2026-12-27", label: "早く来ることが多い",
      basis: {issued_on: "2026-12-01", end: "2026-12-28", interval_without_end: 2, derivation: "started_days"}};
    review = run("previsitReview")(1, () => true, readPart); await settle();
    assert.match(content(review.node), /見込み日（傾向で補正）[\s\S]*服用期間からの計算日[\s\S]*早く来ることが多い/);
    assert.doesNotMatch(content(review.node), /読み込めませんでした|訪問前に準備内容を確認/);
    assert.match(content(review.node), /間隔指定のある2件は終了日未入力のため計算外/);
    const good = {width, expected: sheet.expected_next};
    width = null;
    sheet.expected_next = null;
    sheet.prescription_diff = {state: "unreadable_direction", items: [], evidence: []};
    review = run("previsitReview")(1, () => true, readPart); await settle();
    assert.match(content(review.node), /用法を読み取れない処方[\s\S]*見込み日を計算できません[\s\S]*直近の確定記録から/);
    assert.doesNotMatch(content(review.node), /比較できる処方の記録がありません|計算できる服用期間なし/);
    assert.ok(button(review.node.querySelector(".previsit-change"), "もう一度読み込む"));
    width = good.width;
    sheet.expected_next = good.expected;
    const current = rxPreviousRecord(), previous = rxPreviousRecord({prescription_id: 6});
    sheet.prescription_diff = {state: "no_change", items: [], evidence: [current, previous]};
    review = run("previsitReview")(1, () => true, readPart); await settle();
    const change = content(review.node.querySelector(".previsit-change"));
    assert.match(change, /比較した項目に違いはありません/);
    assert.match(change, /薬剤コード.*頓用回数.*包外/);
    assert.match(change, /調剤グループ（種類・組み合わせ・服用時点・指示・名前）/);
    assert.match(change, /旧形式の一包化や混合の印・服用開始日と終了日・コメントは比較していません/);
    const h = rxWorkspaceHarness();
    try {
      h.answers["hc/pharmacy/prescription-copy"] = {...current, patient: h.patient, previous, digest: "synthetic"};
      h.review(() => false);
      const copy = run("rxCopyButtons")(current, () => {});
      await button(copy, "前回との違いを写す").onclick();
      const fields = Object.fromEntries(h.reviews.at(-1).fields);
      assert.match(fields["比較項目"], /薬剤コード.*頓用回数.*包外/);
      assert.match(fields["比較項目"], /調剤グループ（種類・組み合わせ・服用時点・指示・名前）/);
      assert.match(fields["比較対象外"], /旧形式の一包化や混合の印・服用開始日と終了日・コメント/);
      const prepared = rxHistoricalRecord();
      Object.assign(prepared.lines[0], {drug_name: "合成錠", usage: "", daily_quantity: 1, quantity_unit: "錠", interval_days: 2,
        comment: "合成コメント"});
      Object.assign(prepared.lines[1], {drug_name: "合成錠", rp_no: 2, usage: "", timings: ["evening"], one_pack: null,
        pack_exclusion: "other", pack_exclusion_note: "合成理由"});
      prepared.lines[2].rp_no = prepared.lines[3].rp_no = prepared.mixes[0].rp_no = 3;
      prepared.rp_numbers = [1, 2, 3, 3];
      prepared.prep_groups[0].positions = [1];
      prepared.prep_groups[0].note = "合成調剤メモ";
      prepared.mixes[0].note = "合成混合メモ";
      h.answers["hc/pharmacy/prescription-copy"] = {...prepared, patient: h.patient, digest: "synthetic"};
      const panel = run("rxCopyButtons")(prepared, () => {});
      const choices = panel.querySelector(".rx-copy-lines").querySelectorAll("button");
      assert.match(content(panel), /どの書式にも患者名が入ります/);
      assert.match(choices[0].textContent, /1行目.*合成錠.*朝.*1日1回.*1日量 1錠.*間隔 2日.*一包化1\(朝\)/);
      assert.match(choices[1].textContent, /2行目.*合成錠.*夕.*包外/);
      assert.doesNotMatch(choices[1].textContent, /朝|一包化|合成理由/);
      assert.match(choices[2].textContent, /見本軟膏L.*混合1/);
      assert.equal(choices[2].textContent.match(/1日2回/g).length, 1);
      assert.doesNotMatch(choices[2].textContent, /見本クリームM|1:1|合成混合メモ/);
      const manual = run("rxLineLabel")({...prepared.lines[1], usage: "朝食後", mixing: true}, 1);
      assert.match(manual, /朝食後.*夕.*混合/);
      assert.doesNotMatch(content(panel), /合成コメント|合成調剤メモ|合成混合メモ|包A/);
      for (const choice of choices) {
        await choice.onclick();
        const review = h.reviews.at(-1);
        assert.equal(Object.fromEntries(review.fields)["対象"], choice.textContent);
        assert.match(review.title, /患者名を含めて/);
        assert.equal(review.controls.length, 0);
      }
      await button(panel, "全体を写す").onclick();
      const all = content(h.reviews.at(-1).controls[0]);
      assert.match(all, /合成調剤メモ[\s\S]*1日量 1錠[\s\S]*間隔 2日[\s\S]*合成理由[\s\S]*混合1　1:1　合成混合メモ/);
      assert.doesNotMatch(all, /合成コメント/);
      assert.match(content(run("rxTable")(prepared.lines, prepared)), /合成コメント/);
      assert.equal(h.posts.length, 0);
    } finally {h.restore();}
    sandbox.setScreen = (key, options) => {moves.push([key, options]);};
    const rx = {prescription_id: 5, patient_id: 1, version: 3};
    let reloads = 0, failure, override = {};
    const show = () => run("rxVisitCandidates")(rx, () => {reloads++;});
    let candidates = [{date: "2026-12-22", start: "10:00", staff_id: 1}];
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/pharmacy/visit-candidates");
      assert.deepEqual({...params}, {prescription_id: 5, expected_version: 3});
      if (failure) throw {code: failure};
      return {candidates: {...rx, first_dosing_day: "2099-01-05", candidates, ...override}};
    };
    let box = show(); await settle();
    assert.doesNotMatch(content(box), /交付翌日/);
    button(box, "この日で予定表を開く").onclick();
    candidates = [];
    override = {derived_from_issue: true, patient_absent: true};
    box = show(); await settle();
    assert.match(content(box), /未入力.*交付翌日.*不在日は除外/);
    assert.match(content(box), /空きの候補はありませんでした/);
    button(box, "予定表で別の日を探す").onclick();
    assert.equal(JSON.stringify(moves), JSON.stringify([["visits", {date: "2026-12-22"}], ["visits", {date: "2099-01-05"}]]));
    for (override of [{patient_id: 2}, {prescription_id: 6}, {version: 4}, {version: undefined}]) {
      box = show(); await settle();
      assert.doesNotMatch(content(box), /空きの候補はありませんでした/);
      await button(box, "もう一度読み込む").onclick();
    }
    for (failure of ["version_conflict", "prescription_voided", "not_found"]) {
      box = show(); await settle();
      await button(box, "もう一度読み込む").onclick();
    }
    assert.equal(reloads, 7);
    failure = "network";
    override = {candidates: [{date: "2026-02-31", start: "25:00", staff_id: 1}]};
    box = show(); await settle();
    failure = null;
    await button(box, "もう一度読み込む").onclick();
    assert.match(content(box), /訪問候補を読み込めませんでした/);
    override = {};
    await button(box, "もう一度読み込む").onclick();
    assert.match(content(box), /空きの候補はありませんでした/);
    assert.equal(reloads, 7);
    for (override of [{candidates: null}, {candidates: [null]}, {first_dosing_day: "不明"}]) {
      box = show(); await settle();
      assert.match(content(box), /訪問候補を読み込めませんでした/);
    }
    override = {first_dosing_day: "2001-01-01"};
    box = show(); await settle();
    assert.match(content(box), /対象期間は過ぎています/);
  } finally {Object.assign(sandbox, prior);}
}

// A previous prescription of two rps, a one-pack group over rp 1 and a mix in rp 2 (all synthetic).
// A pre-migration record remains available for history and transcriptions.
function rxHistoricalRecord(extra = {}) {
  const shared = {usage: "1日1回 朝食後", line_kind: "regular", kind_source: "master", timings: ["morning"], per_day: 1, interval_days: null,
    days: 28, times: null, started_on: "2026-11-20", ended_on: "2026-12-17", route: "", administration: ""};
  const topical = {usage: "1日2回 患部に塗る", line_kind: "topical", kind_source: "usage", timings: [], per_day: 2, interval_days: null,
    days: null, times: null, started_on: "2026-11-20", ended_on: null, route: "", administration: ""};
  const line = (rp, fields) => ({code_system: null, drug_code: null, dose: "", daily_quantity: null, quantity_unit: "", usage_read: "manual",
    one_pack: null, mixing: null, comment: "", total_quantity: null, total_unit: "", mix_no: null, pack_exclusion: "", pack_exclusion_note: "",
    rp_no: rp, ...fields});
  return {prescription_id: 7, patient_id: 1, version: 3, issued_on: "2026-11-19", received_at: "2026-11-19T10:00", prescription_kind: "regular",
    institution: "合成クリニック", department: "内科", prescriber: "合成 四郎", note: "合成のメモ", entry_method: "manual",
    period_confirmed_at: 1796000000, period_confirmed_by: 4, voided_at: null,
    lines: [line(1, {...shared, drug_name: "見本錠A 5mg", dose: "1錠", one_pack: true, comment: "血圧が低いときは連絡"}),
      line(1, {...shared, drug_name: "見本錠B 10mg", dose: "1錠", one_pack: true}),
      line(2, {...topical, drug_name: "見本軟膏L 0.1%", total_quantity: 50, total_unit: "g", mix_no: 1, mixing: true}),
      line(2, {...topical, drug_name: "見本クリームM", total_quantity: 50, total_unit: "g", mix_no: 1, mixing: true})],
    rp_numbers: [1, 1, 2, 2],
    prep_groups: [{group_no: 1, kind: "one_pack", label: "包A", timings: ["morning"], note: "", positions: [1, 2]}],
    mixes: [{mix_no: 1, rp_no: 2, ratio_text: "1:1", note: ""}], ...extra};
}

module.exports = [
  whenPharmacy(direct(checkCoopFourthNotice)),
  whenPharmacy(direct(checkCoopSheetSummary)),
  whenPharmacy(direct(checkCoopShortcutExpansion)),
  whenPharmacy(direct(checkCoopReaderChange)),
  whenPharmacy(direct(checkCoopContactDocActor)),
  direct(checkCooperationScreens),
  whenPharmacy(direct(checkPharmacyOfficeScreen)),
  whenPharmacy(direct(checkPrevisitRecordEvidence)),
  whenPharmacy(direct(checkPharmacyExpectationAndCandidates)),
  direct(checkGroupLinkScreens),
  direct(checkModuleCheckRules),
  direct(checkMcsProfessionals),
  direct(checkCandidateRetry),
  direct(checkProfessionalDirectory),
  direct(checkTeamDirectory),
  direct(checkStaleSnapshotBand),
];

async function checkProfessionalDirectory() {
  const run = code => vm.runInContext(code, sandbox);
  const fixture = linkFixture(run, true), home = run("hc");
  const {mode, officeSection, readOnly} = home;
  const main = document.getElementById("panel-view");
  // Only advance this directory's search and expiry timers. A previous screen may still have a reconnect queued.
  const offset = timers.length;
  const runTimers = async () => {
    for (const step of timers.splice(offset)) step();
    await settle();
  };
  try {
    Object.assign(home, {mode: "office", readOnly: false, scope: "mine", actor: 1});
    const row = {name: "合成 あお", profession: "看護師", sender_id: "2305843009213693953",
      sender_type: "staff", organization: "合成事業所Ａ", observed_at: 1764900001};
    const items = [row, {...row, organization: "合成訪問室"}, {...row, sender_id: "88", profession: "", observed_at: null}];
    fixture.respond(() => ({items}));
    await run('showOffice({section:"professionals"})');
    assert.deepEqual(fixture.reads, [["hc/professional-directory", {scope: "mine", actor: 1}]]);
    assert.match(content(main), /2人 ・ 所属 3 \/ 3件/);
    assert.match(content(main), /職種未取得/);
    assert.match(content(main), /投稿日時未取得/);
    assert.match(content(main), /2305843009213693953/);
    const postGroups = [...main.querySelectorAll(".professional-list")];
    assert.deepEqual(postGroups.map(group => group.getAttribute("aria-label")), ["合成事業所Ａ", "合成訪問室"]);
    const sameNameRows = postGroups.flatMap(group => [...group.querySelectorAll(".professional-entry")])
      .filter(entry => content(entry).includes("合成 あお"));
    assert.equal(sameNameRows.length, 3);
    assert.equal(new Set(sameNameRows.map(entry => entry.closest(".professional-list").getAttribute("aria-label"))).size, 2);
    assert.ok(sameNameRows.every(entry => /MCS送信者ID/.test(content(entry))), "each same-name row keeps its evidence");
    const search = main.querySelector(".professional-directory").querySelector("input");
    search.dispatchEvent({type: "compositionstart"});
    search.value = "かん"; search.dispatchEvent({type: "input"}); await runTimers();
    assert.equal(main.querySelectorAll(".professional-entry").length, 3);
    search.value = "看護師"; search.dispatchEvent({type: "compositionend"}); await runTimers();
    assert.equal(main.querySelectorAll(".professional-entry").length, 2);
    for (const [value, size] of [["訪問室", 1], ["事業所a", 2], ["看護師", 2], ["あお", 3], ["該当なし", 0]]) {
      search.value = value; search.dispatchEvent({type: "input"}); await runTimers();
      assert.equal(main.querySelectorAll(".professional-entry").length, size);
    }
    assert.match(content(main), /条件に一致/);
    assert.equal(fixture.reads.length, 1);
    search.value = ""; search.dispatchEvent({type: "input"}); await runTimers();
    const toggle = button(main, "参加メンバーの職種");
    fixture.respond(() => {throw new Error("synthetic");});
    await toggle.onclick();
    assert.match(content(main), /参加メンバーの職種を取得できません/);
    assert.match(content(main), /合成 あお/);
    fixture.respond(() => ({items: [{organization: "合成診療所", profession: "医師"}],
      latest_date: "2026-12-22", valid_for_seconds: 60, rooms: {complete: 1, empty: 2, unknown: 3, stale: 4, failed: 5},
      identity_uncertain: true}));
    await button(main, "もう一度読み込む").onclick(); await settle();
    assert.match(content(main), /取得失敗 5室/);
    assert.match(content(main), /同じID/);
    assert.match(content(main), /合成診療所/);
    assert.deepEqual(fixture.reads.slice(1), Array(2).fill(["hc/professional-roles", {scope: "mine", actor: 1}]));
    const job = main.querySelector(".professional-directory").querySelector("select");
    job.value = "医師"; job.onchange();
    assert.doesNotMatch(content(main), /合成 あお/);
    assert.match(content(main), /合成診療所/);
    await toggle.onclick(); await toggle.onclick();
    assert.equal(fixture.reads.length, 3);
    await toggle.onclick();
    const clock = run("Date"), now = clock.now();
    clock.now = () => now + 61000;
    fixture.respond(() => ({items: [], rooms: {stale: 1}, valid_for_seconds: null}));
    await toggle.onclick();
    assert.equal(fixture.reads.length, 4);
    assert.match(content(main), /期限切れ 1室/);
    assert.doesNotMatch(content(main), /合成診療所/);
    assert.equal(job.value, "");
    assert.ok(!content(job).includes("医師"));

    const many = Array.from({length: 81}, (_, i) => ({...row, sender_id: String(i + 1)}));
    fixture.respond(() => ({items: many}));
    await run("showProfessionalDirectory()");
    await button(main, "続きを表示").onclick();
    const posts = main.querySelector(".professional-directory").querySelector(".staff-rows");
    const expanded = document.activeElement;
    assert.ok(posts.contains(expanded));
    fixture.respond(() => ({items: many, rooms: {complete: 1}, valid_for_seconds: 10}));
    await button(main, "参加メンバーの職種").onclick();
    assert.ok(posts.contains(expanded));
    await button(main, "職種の続きを表示").onclick();
    assert.ok(main.querySelector(".member-roles").contains(document.activeElement));
    clock.now = () => now + 80000;
    await runTimers();
    assert.equal(document.activeElement, button(main, "もう一度読み込む"));
    assert.ok(posts.contains(expanded));
    assert.equal(posts.querySelectorAll(".professional-entry").length, 80);
    fixture.respond(() => {throw new Error("synthetic");});
    await run("showProfessionalDirectory()");
    assert.match(content(main), /取得できません/);
    fixture.respond(() => ({items: []}));
    await button(main, "もう一度読み込む").onclick(); await settle();
    assert.match(content(main), /所属を確認できたスタッフはいません/);
    let finish;
    fixture.respond(() => new Promise(resolve => {finish = resolve;}));
    const pending = run("showProfessionalDirectory()");
    home.actor = 2;
    finish({items}); await pending;
    assert.doesNotMatch(content(main), /合成事業所/);
  } finally {
    timers.splice(offset);
    Object.assign(home, {mode, officeSection, readOnly});
    fixture.restore();
  }
}

async function checkTeamDirectory() {
  const run = code => vm.runInContext(code, sandbox);
  const fixture = linkFixture(run, true), home = run("hc");
  const {mode, officeSection, readOnly, resident, tenantAdmin} = home;
  const main = document.getElementById("panel-view"), open = sandbox.openPatient;
  const now = run("Date").now(), moves = [];
  const org = "合成 訪問看護", name = "合成 あお";
  const item = {patient_id: 7, project_id: 11, patient_name: name, professional_id: 3,
    next_visit: "2026-12-19", registered: {organization: org, profession: "看護師"}, source: "roster",
    kind: "missing", pending: true, observed_at: now / 1000, gap: true};
  const oldest = {patient_id: 8, patient_name: "合成 ひかり", project_id: 11, last_complete_at: null};
  const metrics = {oldest, sweep_seconds: 3782, rooms: 4, patients: 2, complete_24h: 2, complete_48h: 3, pending: 1, unknown: 1, stale: 0,
    failed: 1, held: 0, compared: 1, baseline: 1, waiting: 2, carryover: null, carryover_known: 1, carryover_unknown: 2};
  const data = {items: [item, {...item, patient_id: 8, historical: true, pending: false}], organizations: [org], metrics,
    valid_until: now / 1000 + 60, valid_for_seconds: 60, limit: 100, offset: 0, more: false, total: 2};
  const team = () => document.getElementById("team-directory");
  try {
    Object.assign(home, {mode: "office", readOnly: false, scope: "mine", actor: 1, resident: true,
      tenantAdmin: false, scopeResolved: {patients: [7, 8], projects: [11]}});
    sandbox.openPatient = (id, options) => moves.push([id, structuredClone(options)]);
    fixture.respond(() => ({items: []}));
    await run('showOffice({section:"professionals"})');
    assert.equal(fixture.reads.length, 1);
    const toggle = button(main, "事業所別の連携先");
    fixture.respond(() => data);
    await toggle.onclick();
    assert.deepEqual(fixture.reads[1], ["hc/team", {scope: "mine", actor: 1, organization: "", limit: 100, offset: 0}]);
    assert.match(content(team()), /合成 あお（患者ID 7）.*未確認.*次回訪問 2026年12月19日.*今回は.*確認できず.*患者ID 8.*過去の記録/s);
    assert.doesNotMatch(content(team()), /取得率|確認済み|全室一巡|合成 ひかり/);
    assert.equal(run('teamDirectoryStatus({professional_id:3,pending:false,deferred:true})'), "未確認");
    assert.equal(run('teamDirectoryStatus({professional_id:3,review:{action:"hold"}})'), "チームで保留");
    assert.equal(run('teamDirectoryStatus({professional_id:3,review:{action:"keep"}})'), "確認済み");
    const link = button(team(), "関係機関を開く");
    link.onclick();
    assert.deepEqual(moves, [[7, {tab: "edit", section: "organizations"}]]);
    const select = team().querySelector("select");
    select.value = org;
    fixture.respond(() => ({...data, items: [{...item, patient_id: 9}], total: 1}));
    await select.onchange();
    assert.equal(fixture.reads.at(-1)[1].organization, org);
    assert.doesNotMatch(content(team()), /合成 あお/);
    assert.match(content(team()), /取得できません/);
    link.onclick();
    assert.equal(moves.length, 1);
    home.tenantAdmin = true;
    fixture.respond(() => data);
    await button(team(), "もう一度読み込む").onclick();
    assert.match(content(team()), /24時間未満の取得率.*50\.0%.*48時間未満の取得率.*75\.0%.*判定できず 2室/s);
    assert.match(content(team()), /取得失敗率.*25\.0%（1 \/ 4室）.*未取得の部屋.*合成 ひかり（患者ID 8）.*MCS ID 11.*前回の全室一巡.*63分2秒/s);
    const coverage = run("teamCoverage");
    const uncertain = coverage({...metrics, waiting: null, waiting_known: 0, waiting_unknown: 1});
    assert.match(content(uncertain), /取得待ち.*確認分 0室 ・ 判定できず 1室/s);
    const latest = coverage({...metrics, sweep_seconds: null, oldest: {...oldest, last_complete_at: now / 1000}});
    assert.match(content(latest), /最終取得が最も古い部屋.*最終取得 12\/18.*時間を確認できません/s);
    for (const room of [null, {...oldest, patient_id: 9}, {...oldest, project_id: 12}]) {
      assert.doesNotMatch(content(coverage({...metrics, oldest: room})), /合成 ひかり|MCS ID/);
    }
    assert.doesNotMatch(content(coverage({...metrics, oldest: null, rooms: 0})), /NaN|Infinity|0%/);
    run("Date").now = () => now + 61000;
    button(team(), "関係機関を開く").onclick();
    assert.equal(moves.length, 1);
    assert.match(content(team()), /表示期限が切れました/);
    assert.doesNotMatch(content(team()), /合成 あお|取得率/);
    await toggle.onclick();
    run("Date").now = () => now;
    const first = {...data, items: Array(100).fill(item), total: 101, more: true, page_revision: "one"};
    const second = {...data, items: [item], offset: 100, total: 101, page_revision: "two"};
    fixture.respond(() => first);
    await toggle.onclick();
    const filter = team().querySelector("select");
    filter.value = org;
    await filter.onchange();
    fixture.respond(() => second);
    await button(team(), "次のページ").onclick();
    assert.match(content(team()), /一覧が変わりました。先頭から/);
    assert.doesNotMatch(content(team()), /合成 あお|合成 ひかり/);
    fixture.respond(() => ({...first, page_revision: second.page_revision}));
    await button(team(), "もう一度読み込む").onclick();
    assert.equal(fixture.reads.at(-1)[1].offset, 0);
    assert.equal(fixture.reads.at(-1)[1].organization, org);
    fixture.respond(() => second);
    await button(team(), "次のページ").onclick();
    assert.equal(fixture.reads.at(-1)[1].offset, 100);
    assert.match(content(team()), /101〜101 \/ 101件/);
    let finish;
    fixture.respond(() => new Promise(resolve => {finish = resolve;}));
    const stale = button(team(), "前のページ").onclick();
    home.actor = 2;
    finish(data); await stale;
    assert.doesNotMatch(content(team()), /合成 あお|取得率/);
  } finally {
    sandbox.openPatient = open;
    Object.assign(home, {mode, officeSection, readOnly, resident, tenantAdmin});
    fixture.restore();
  }
}
