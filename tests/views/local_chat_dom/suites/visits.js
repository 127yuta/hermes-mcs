"use strict";
// Routes, the day schedule and its output, patient visits and actual visit times.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, document, sandbox, realApi, content, find, button, pharmacyLoaded, settle, reply, withoutTags
} = require("../runtime");
const {direct, collected, whenPharmacy} = require("../registry");
const {visitParts} = require("./visit_parts");

async function checkBulkLinkReview() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.mode = "patients"; hc.patientView = "unified"; hc.patientSection = "links"; hc.patients = []');
  {
    const row = (patient_id, project_id) => ({patient_id, name: "合成 同名", candidates: [{project_id, patient_name: "合成 同名"}]});
    const draw = rows => run("linkReviewForm")(rows, () => true, 0), prior = document.activeElement;
    const [table, summary, , form, , first] = draw([row(1, 11), row(2, 12), row(3, 11), row(4, 12), row(5, 11)]);
    const choices = table.querySelectorAll(".hc-link-choice");
    const confirm = form.querySelector("button"), jump = i => choices[i].closest("tr").querySelector(".hc-link-jump");
    assert.ok(first.hidden && confirm.disabled);
    for (const choice of choices) button(choice, "結ぶ").onclick();
    assert.ok(!first.hidden && confirm.disabled);
    first.onclick();
    assert.equal(document.activeElement, choices[0].closest("tr"));
    for (const [from, to] of [[0, 2], [2, 4], [4, 0], [1, 3], [3, 1]]) {
      jump(from).onclick();
      assert.equal(document.activeElement, choices[to].closest("tr"), "follow just this MCS ID, including wraparound");
    }
    assert.match(content(summary), /結ぶ 5 件/);
    button(choices[2], "後で").onclick();
    button(choices[4], "結ばない").onclick();
    assert.ok(!jump(0) && confirm.disabled, "the second room is still duplicated");
    button(choices[1], "後で").onclick();
    assert.ok(!jump(3) && first.hidden && !confirm.disabled);
    assert.match(content(summary), /結ぶ 2 件・結ばない 1 件・後で 2 件/);
    document.activeElement = prior;
    const [many, , , batch] = draw(Array.from({length: 201}, (_, i) => row(i + 1, i + 1)));
    const all = many.querySelectorAll(".hc-link-choice");
    for (const choice of all.slice(0, 200)) button(choice, "結ぶ").onclick();
    assert.equal(batch.querySelector("button").disabled, false);
    button(all[200], "結ぶ").onclick();
    assert.equal(batch.querySelector("button").disabled, true, "the 200-person limit also applies to unique IDs");
  }
  sandbox.api = async kind => {
    if (kind === "hc/link-candidates") return {
      patients: [{patient_id: 7, name: "合成 花子", kana: "ゴウセイ ハナコ", candidates: [
        {project_id: 11, patient_name: "合成 花子"}, {project_id: 12, patient_name: "合成　花子"}]}],
      rooms: [{project_id: 11, patient_name: "合成 花子"}, {project_id: 12, patient_name: "合成　花子"}, {project_id: 13, patient_name: "合成 太郎"}]};
    if (kind === "hc/patients") return {items: []};
    return {items: [], next_cursor: null};
  };
  await run("showLinkReview()");
  const panel = byId("panel-view");
  assert.match(content(panel), /氏名が一致する候補だけを並べています。自動では対応付けません/);
  assert.match(content(panel), /結ぶ 0 件・結ばない 0 件・後で 1 件/);
  const table = panel.querySelector("table");
  const linkButton = find(table, node => node.textContent === "結ぶ");
  const confirm = find(panel, node => node.textContent === "選んだ内容を確認");
  assert.equal(confirm.disabled, true);
  const select = table.querySelector("select");
  assert.equal(linkButton.disabled, true, "no implicit choice for two rooms with the same name");
  select.value = "12"; select.onchange();
  assert.equal(linkButton.disabled, false);
  linkButton.onclick();
  select.value = "11"; select.onchange();
  assert.equal(confirm.disabled, true, "changing the room discards a decision made for another ID");
  linkButton.onclick();
  assert.match(content(panel), /結ぶ 1 件・結ばない 0 件・後で 0 件/);
  assert.equal(confirm.disabled, false);
  const previous = sandbox.reviewAction;
  let posted, review;
  sandbox.reviewAction = async options => {review = options; return false;};
  sandbox.fetch = async (_route, options) => {
    posted = JSON.parse(options.body);
    return {ok: true, json: async () => ({results: [{patient: 7, project: 11, ok: true}], linked: 1})};
  };
  await confirm.onclick();
  assert.equal(posted, undefined, "cancelling the review sends no link");
  assert.match(JSON.stringify(review.fields), /職員ID 1.*患者ID 7.*MCS ID 11/);
  sandbox.reviewAction = async () => {run("hc.actor = 2"); return true;};
  await confirm.onclick();
  assert.equal(posted, undefined, "the operator must still match the review");
  run("hc.actor = 1");
  sandbox.reviewAction = async () => true;
  await confirm.onclick();
  sandbox.reviewAction = previous;
  assert.equal(posted.actor, 1);
  assert.deepEqual(posted.rows, [{patient: 7, project: 11}]);
  assert.match(content(panel), /対応付けました/);
  sandbox.api = () => {throw new Error("must not read all candidates in a narrower scope");};
  run('hc.scope = "home"'); await run("showLinkReview()");
  assert.match(content(panel), /全体に切り替えて候補を見る/);
  assert.equal(panel.querySelector("table"), null);
  run('hc.scope = "all"');
}
async function checkRoomIntake() {
  const run = code => vm.runInContext(code, sandbox), view = document.getElementById("panel-view");
  const {api, fetch, reviewAction, opsPost} = sandbox, posted = [], reviews = [];
  sandbox.__intakeMeta = run("hc.meta"); sandbox.__intakeStaff = run("hc.staff");
  run('hc.enabled = true; hc.scope = "all"; hc.actor = 1; hc.csrf = "synthetic"; hc.patients = []; hc.staff = [{staff_id: 1, name: "合成 一", active: true, qualifications: ["synthetic.role"]}]; hc.meta = {roles: {"synthetic.lead": {label: "合成担当", requires: ["synthetic.role"], single: true}}}');
  const choices = [8, 9].map(patient_id => ({patient_id, name: "合成 花子", kana: "ゴウセイ ハナコ",
    birth_date: `196${patient_id}-01-02`, expected_history: 2, expected_patient_version: 3, candidates: [],
    team: patient_id === 8 ? [{assignment_id: 33, role: "synthetic.lead", staff_id: 4, staff_name: "合成 先任"}] : []}));
  sandbox.api = async (kind, params) => kind === "hc/link-candidates" ? {patients: choices,
    rooms: [{project_id: 11, patient_name: "合成 花子", revision: "seen", intake_revision: "cohort", reason: "no_chart", first_seen_at: 1000, notify_levels: {}}],
    waiting: [{project_ids: [21, 22, 23], patient_name: "合成 太郎", reason: "duplicate_rooms", first_seen_at: null, notify_levels: {21: "reduced"}}],
    quiet: null} : kind === "hc/patient" ? {patient: {patient_id: params.patient, version: 3}, team: []} : {items: [], next_cursor: null};
  sandbox.reviewAction = async review => {reviews.push(review); return true;};
  const answers = {"patient.create": {linked_project: 11, record: {patient_id: 10, name: "合成 花子", version: 1}},
    "link.bulk": {results: [{patient: 9, project: 11, ok: true}], linked: 1}, "team.assign": null};
  sandbox.fetch = async (path, init) => {
    const op = path.split("/hc/").at(-1);
    posted.push([op, JSON.parse(init.body)]);
    return answers[op] ? reply(answers[op]) : {ok: false, status: 409, json: async () => ({error: "version_conflict"})};
  };
  try {
    await run("showLinkReview()");
    assert.match(content(view), /患者が決まっていないMCSの部屋　2室/);
    assert.match(content(view), /MCS ID 21 \/ 22 \/ 23[\s\S]*同じ種類の部屋が複数/);
    const accept = view.querySelectorAll("button").filter(node => node.textContent === "受け入れる");
    assert.equal(accept.length, 1, "a room that must be put right elsewhere offers no write");
    accept[0].onclick();
    const form = view.querySelector(".notify-level-form"), input = name => form.querySelector(`[name="${name}"]`);
    await form.onsubmit({preventDefault() {}});
    assert.equal(reviews.length, 0, "the phone number is required before the review");
    // A name from MCS may be longer than what the register takes; the form says so before the review.
    input("name").value = "合".repeat(61); input("phone").value = "000";
    await form.onsubmit({preventDefault() {}});
    assert.equal(reviews.length, 0);
    assert.match(content(form), /氏名は60文字以内で入力してください/);
    input("name").value = "合成 花子"; input("phone").value = "";
    input("phone").value = "000";
    input("role").value = "synthetic.lead"; input("role").dispatchEvent(new StubEvent("change"));
    input("staff").value = "1";
    await form.onsubmit({preventDefault() {}});
    assert.equal(reviews.length, 1);
    assert.deepEqual(posted.map(([op]) => op), ["patient.create", "team.assign"]);
    assert.deepEqual(posted[0][1].values.intake_room, {project: 11, expected_room: "seen", expected_intake: "cohort", reason: ""});
    assert.equal(posted[1][1].patient, 10);
    assert.match(content(form), /患者の登録：[\s\S]*対応付け：対応付けました[\s\S]*担当：できませんでした/);
    assert.match(content(form), /登録した内容は残っています/);
    // Reading again draws the page anew: the focus continues at its first heading, or at the retry.
    const answered = sandbox.api;
    sandbox.api = async (...args) => {document.activeElement = document.body; return answered(...args);};
    await button(form, "候補を更新する").onclick(); await settle();
    assert.equal(document.activeElement.tagName, "h3");
    assert.match(content(document.activeElement), /対応付けの候補/);
    sandbox.api = async () => {document.activeElement = document.body; throw new Error("合成の失敗");};
    await run("reloadLinkReview()");
    assert.equal(document.activeElement, button(view, "もう一度読み込む"));
    sandbox.api = async (...args) => {document.activeElement = document.body; return answered(...args);};
    await button(view, "もう一度読み込む").onclick(); await settle();
    assert.equal(document.activeElement.tagName, "h3");
    // The account menu stays available between writes. Keep settled items, but never
    // continue the reviewed sequence in the name of the new operator.
    const send = sandbox.fetch;
    for (const after of ["patient.create", "link.bulk", "scope"]) {
      run("hc.actor = 1");
      posted.length = 0;
      sandbox.fetch = async (...args) => {
        const response = await send(...args);
        if (after === "scope") await run('hc.scope = "home"; showLinkReview()');
        else if (posted.at(-1)[0] === after) run("hc.actor = 2");
        return response;
      };
      button(view, "受け入れる").onclick();
      const intake = view.querySelector(".notify-level-form");
      if (after === "link.bulk") {
        const target = intake.querySelector('[name="target"]'), patient = intake.querySelector('[name="patient"]');
        const choose = (node, value) => {node.value = value; node.dispatchEvent(new StubEvent("change"));};
        choose(target, "existing");
        assert.equal(patient.value, "");
        choose(patient, "8");
        const evidence = intake.querySelector(".difference-choices");
        assert.match(content(evidence), /MCS ID 11[\s\S]*患者ID 8[\s\S]*1968-01-02/);
        assert.match(content(evidence), /合成担当.*合成 先任/);
        choose(target, "create");
        assert.equal(content(evidence), "");
        choose(target, "existing");
        await intake.onsubmit({preventDefault() {}});
        assert.deepEqual(posted, [], "switching back requires a new selection");
        choose(patient, "9");
        assert.doesNotMatch(content(evidence), /1968-01-02|合成 先任/);
        assert.match(content(evidence), /担当の登録なし/);
      } else intake.querySelector('[name="phone"]').value = "000";
      const role = intake.querySelector('[name="role"]');
      role.value = "synthetic.lead"; role.dispatchEvent(new StubEvent("change"));
      intake.querySelector('[name="staff"]').value = "1";
      await intake.onsubmit({preventDefault() {}});
      if (after === "scope") {
        assert.deepEqual(posted.map(([op]) => op), ["patient.create"]);
        assert.match(content(view), /全体に切り替えて候補を見る/);
        assert.doesNotMatch(content(view), /合成 花子|患者ID 9|患者ID 10/);
        run('hc.scope = "all"');
        break;
      }
      const expected = [after];
      assert.deepEqual(posted.map(([op, body]) => [op, body.actor]), expected.map(op => [op, 1]));
      assert.match(content(intake), /対応付けました[\s\S]*操作者/);
      if (after === "patient.create") assert.match(content(intake), /登録しました/);
      else assert.deepEqual(posted[0][1].rows, [{patient: 9, project: 11, expected_room: "seen", expected_intake: "cohort",
        expected_history: 2, expected_patient_version: 3}]);
      run("hc.actor = 1");
      await intake.onsubmit({preventDefault() {}});
      await button(intake, "候補を更新する").onclick();
      assert.equal(posted.length, expected.length, "returning and refreshing never replays settled writes");
    }
    sandbox.fetch = send;
    for (const mismatch of ["patient", "version", "assignment", "actor", "restricted", "failure"]) {
      run("hc.actor = 1");
      posted.length = 0;
      const before = reviews.length;
      sandbox.api = async (kind, values) => {
        if (kind !== "hc/patient") return answered(kind, values);
        if (mismatch === "actor") run("hc.actor = 2");
        if (mismatch === "failure") throw new Error("合成の失敗");
        return {patient: {patient_id: mismatch === "patient" ? 9 : 8, version: mismatch === "version" ? 4 : 3},
          team: mismatch === "assignment" ? [] : choices[0].team, clinical_restricted: mismatch === "restricted"};
      };
      await run("showLinkReview()");
      button(view, "受け入れる").onclick();
      const intake = view.querySelector(".notify-level-form");
      for (const [key, value] of [["target", "existing"], ["patient", "8"], ["role", "synthetic.lead"], ["staff", "1"]]) {
        const field = intake.querySelector(`[name="${key}"]`);
        field.value = value; field.dispatchEvent(new StubEvent("change"));
      }
      await intake.onsubmit({preventDefault() {}});
      assert.equal(reviews.length, before, mismatch);
      assert.deepEqual(posted, []);
      assert.equal(content(intake.querySelector(".difference-choices")), "");
      assert.ok(button(intake, "候補を更新する"));
    }
    run("hc.actor = 1");
    // Another operator resolved this room while the confirmation was open.
    posted.length = 0;
    sandbox.api = async (kind, values) => kind === "hc/linked" ? {kind: "patient_room",
      patient: {patient_id: 12, name: "合成 確定"}} : answered(kind, values);
    answers["patient.create"] = null;
    await run("showLinkReview()");
    button(view, "受け入れる").onclick();
    const stale = view.querySelector(".notify-level-form");
    stale.querySelector('[name="phone"]').value = "000";
    await stale.onsubmit({preventDefault() {}});
    assert.match(content(stale), /現在の対応付けは合成 確定.*患者ID 12/);
    await stale.onsubmit({preventDefault() {}});
    assert.deepEqual(posted.map(([op]) => op), ["patient.create"]);
    // Unlocking gives the focus back only to a person who is still in the form.
    const lock = run("lockIntake"), held = view.querySelector("form") || document.createElement("form"), submit = document.createElement("button");
    const elsewhere = document.createElement("input");
    held.append(submit);
    document.activeElement = elsewhere;
    lock(held, submit, true); lock(held, submit, false);
    assert.equal(document.activeElement, elsewhere);
    document.activeElement = document.body;
    lock(held, submit, true); lock(held, submit, false);
    assert.equal(document.activeElement, submit);
    // More rooms than one page: the focus goes to the first room that was added.
    const rooms = Array.from({length: 21}, (_, i) => ({project_id: 100 + i, patient_name: `合成 ${i}`, reason: "no_chart", first_seen_at: 1000 - i, notify_levels: {}}));
    const card = run("intakeCard")({patients: [], rooms, waiting: []}, () => true), rows = card.querySelector("ul");
    assert.equal(rows.children.length, 20);
    const more = button(card, "さらに表示（残り 1室）");
    more.onclick();
    assert.deepEqual([rows.children.length, more.hidden, document.activeElement], [21, true, rows.children[20]]);
  } finally {
    run("hc.meta = __intakeMeta; hc.staff = __intakeStaff; delete globalThis.__intakeMeta; delete globalThis.__intakeStaff");
    Object.assign(sandbox, {api, fetch, reviewAction, opsPost});
  }
}
async function checkQuietRooms() {
  const run = code => vm.runInContext(code, sandbox), view = document.getElementById("panel-view");
  const {api, opsPost, reviewAction} = sandbox, calls = [], receipt = {command_id: "synthetic-batch", payload_hash: "synthetic-hash"};
  sandbox.__quietUser = run("hc.user"); sandbox.__quietResident = run("hc.resident"); sandbox.__quietReadOnly = run("hc.readOnly");
  run('hc.enabled = true; hc.scope = "all"; hc.actor = 1; hc.user = {staff_id: 1}; hc.resident = true; hc.readOnly = false');
  const quiet = {days: 60, unfetched: 3, undated: 1, unpaired: 2, rooms: [
    {project_id: 11, project_ids: [11, 12], change_ids: [11, 12], patient_name: "合成 花子", patient_ids: [7], quiet_check: "a".repeat(64), latest_at: 1000, notify_levels: {}},
    {project_id: 13, change_ids: [13], patient_name: "合成 太郎", patient_ids: [8], quiet_check: "b".repeat(64), latest_at: 1000, notify_levels: {13: "reduced"}}]};
  let refuse = false;
  sandbox.api = async kind => kind === "hc/link-candidates" ? {patients: [], rooms: [], waiting: [], quiet}
    : kind === "ops/receipt" ? {receipt: {...receipt, ...(refuse ? {outcome: "rejected", error: "quiet_room_changed"} : {outcome: "applied"})}} : {items: [], next_cursor: null};
  sandbox.opsPost = async (path, body) => {
    calls.push([path, body]);
    if (path.endsWith(".confirm")) return {receipt: {...receipt, outcome: "queued"}};
    const {project_ids, quiet_checks, ...rest} = body;
    return {payload_hash: receipt.payload_hash, payload: {...rest, command_id: receipt.command_id,
      ...(quiet_checks ? {quiet_guard: "c".repeat(64)} : {}),
      entries: project_ids.map(project_id => ({project_id, expected_change_id: 0}))},
      rooms: project_ids.map(project_id => ({project_id, patient_name: project_id === 13 ? "合成 太郎" : "合成 花子", notify_level: null}))};
  };
  let review;
  sandbox.reviewAction = async options => {review = options; return true;};
  try {
    await run("showLinkReview()");
    assert.match(content(view), /60日以上、投稿の記録がありません　2室/);
    assert.match(content(view), /対応が終わったとは限りません/);
    assert.match(content(view), /未取得 3室・投稿日時を確認できない部屋 1室・組の部屋を確認できない部屋 2室は、この一覧に含みません/);
    const old = run("quietCard")({...quiet, rooms: [
      {...quiet.rooms[0], quiet_check: undefined}, {...quiet.rooms[1], patient_ids: []}]}, () => true);
    assert.match(content(old), /訪問予定を確認できない部屋 2室/);
    assert.match(content(old), /一覧を更新して/);
    assert.doesNotMatch(content(old), /合成 太郎|合成 花子/);
    assert.equal(old.querySelector("form"), null);
    const apart = run("quietCard")({...quiet, unverified: 2, rooms: []}, () => true);
    assert.match(content(apart), /訪問予定を確認できない部屋 2室/);
    assert.match(content(view), /緊急または未判定の投稿、自事業所宛ての依頼、宛先が不明な依頼は、どのレベルでもすぐに通知/);
    const form = view.querySelector("form"), submit = button(form, "変更する部屋を確認");
    assert.equal(submit.disabled, true, "nothing is chosen for the reader");
    button(form, "すべて選ぶ").onclick();
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(calls, [], "a reason is required");
    form.querySelector('[name="reason"]').value = "合成の理由";
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(calls.map(([path]) => path), ["api/ops/notify-level-batch.preview", "api/ops/notify-level-batch.confirm"]);
    assert.deepEqual(calls[0][1].project_ids, [11, 12, 13]);
    assert.deepEqual(calls[0][1].quiet_checks, ["a".repeat(64), "a".repeat(64), "b".repeat(64)]);
    assert.equal(calls[1][1].payload.quiet_guard, "c".repeat(64));
    const shown = JSON.stringify(review.fields);
    for (const id of [11, 12, 13]) assert.match(shown, new RegExp(`MCS ID ${id}`), "every room is in the review");
    assert.match(content(form), /3室の通知レベルを変更しました。一覧の表示は、次にMCSの情報を取得したあとに変わります/);
    // A new planned visit removes the room between the initial list and approval.
    calls.length = 0;
    await run("showLinkReview()");
    const stale = view.querySelector("form");
    button(stale, "すべて選ぶ").onclick();
    stale.querySelector('[name="reason"]').value = "合成の理由";
    const original = sandbox.api;
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/link-candidates"); assert.equal(params.quiet_only, "1"); assert.equal(params.guarded, "1");
      return {quiet: {...quiet, rooms: quiet.rooms.slice(1)}};
    };
    await stale.onsubmit({preventDefault() {}});
    sandbox.api = original;
    assert.deepEqual(calls.map(([path]) => path), ["api/ops/notify-level-batch.preview"]);
    assert.match(content(stale), /通知レベルは変更していません/);
    // A new plan after the final read is a terminal refusal. Never fall back to the ordinary batch.
    calls.length = 0;
    refuse = true;
    await run("showLinkReview()");
    const late = view.querySelector("form");
    button(late, "すべて選ぶ").onclick();
    late.querySelector('[name="reason"]').value = "合成の理由";
    await late.onsubmit({preventDefault() {}});
    assert.match(content(late), /通知レベルは変更していません。.*一覧を更新/);
    assert.deepEqual(calls.map(([path]) => path), ["api/ops/notify-level-batch.preview", "api/ops/notify-level-batch.confirm"]);
    refuse = false;
    // Intake checks the reviewed operator again after the extra notification confirmation.
    const approved = run("careScopeGuard()");
    sandbox.reviewAction = async () => {run("hc.actor = 2"); return true;};
    calls.length = 0;
    const result = await run("changeRoomLevels")({project_ids: [11], reason: "合成の理由", level: "all"},
      document.createElement("p"), () => true, approved);
    run("hc.actor = 1");
    assert.equal(result.state, "unsent");
    assert.deepEqual(calls.map(([path]) => path), ["api/ops/notify-level-batch.preview"]);
    // Each half of a pair counts. The rooms of one change are taken from the top, and the count says so.
    const many = Array.from({length: 101}, (_, i) => ({project_id: 200 + i, change_ids: i ? [200 + i] : [200, 999], patient_name: `合成 ${i}`,
      patient_ids: [7], quiet_check: "a".repeat(64), latest_at: 1000, notify_levels: {}}));
    const large = run("quietCard")({...quiet, rooms: many}, () => true), boxes = large.querySelectorAll("input").filter(box => box.type === "checkbox").slice(0, 101);
    button(large, "すべて選ぶ").onclick();
    assert.match(content(large), /先頭の100室を選びました（全102室）/);
    assert.deepEqual([boxes[98].checked, boxes[99].checked, button(large, "変更する部屋を確認").disabled], [true, false, false]);
    button(large, "選択をすべて外す").onclick();
    assert.ok(boxes.every(box => !box.checked));
    assert.match(content(run("quietCard")({...quiet, rooms: []}, () => true)), /該当する部屋はありません/);
  } finally {
    run("hc.user = __quietUser; hc.resident = __quietResident; hc.readOnly = __quietReadOnly; delete globalThis.__quietUser; delete globalThis.__quietResident; delete globalThis.__quietReadOnly");
    Object.assign(sandbox, {api, opsPost, reviewAction});
  }
}
async function checkRouteStaffRace() {
  const run = code => vm.runInContext(code, sandbox);
  assert.equal(run("typeof pharmacyVisitWork"), pharmacyLoaded ? "object" : "undefined");
  assert.equal(run("typeof routeNeedText"), pharmacyLoaded ? "function" : "undefined");
  if (pharmacyLoaded) {
    const tasks = {collection:"pending", method:"transfer", prescription:"pending", paperwork:"done",
      amount_yen:1234, claim:"pending", billing:{state:"changing", reason:"changing", no_claim:true, collection_hold:true}};
    const marks = run("visitTaskMarks"), task = run("taskText");
    const row = {visit_id:12, patient_id:3, patient_name:"合成 患者", status:"planned", visit_tasks:tasks};
    assert.match(task(tasks), /集金保留 ・ 振込 ・ 1,234円/);
    assert.match(content(marks(row)), /区分変更中.*処方せん 未回収.*書類 回収済み/s);
    assert.doesNotMatch(content(marks(row)), /未集金|未請求|1,234/);
    assert.equal(marks({...row, status:"cancelled"}), null);
    const summary = run("dayWorkSummary")([row, {...row,status:"cancelled",visit_id:13}]);
    assert.match(content(summary.querySelector("summary")), /用件・集金 1件.*保留 1.*処方せん未回収 1/);
    assert.doesNotMatch(content(summary), /未集金|未請求/);
    assert.match(task({...tasks,billing:{}}), /未集金.*未請求/);
    assert.match(task({...tasks,method:"cashless",collection:"collected",billing:{}}), /回収済み ・ キャッシュレス決済/);
    assert.match(run('careHoldReason({reason:"document_withdrawn"})'), /取り下げ/);
    assert.match(run('careHoldReason({reason:"outside_period"})'), /対象日/);
  }
  if (pharmacyLoaded) {
    assert.doesNotMatch(run('routeNeedText({runout: "2026-11-27", preferred_weekdays: ""})'), /曜/);
    assert.match(run('routeNeedText({runout: "2026-11-27", preferred_weekdays: "0,3"})'), /月木曜/);
    const checks = [
      {patient_id: 12}, {patient_id: 12, visit_id: 9, can_prioritize: true},
      {patient_id: 12, visit_id: 10, can_prioritize: false}, {patient_id: 13, visit_id: 11, can_prioritize: true}
    ].map(row => ({row, input: {checked: !row.visit_id}}));
    const choose = run("prioritizeRouteVisit");
    choose(checks, 12, 0);
    assert.deepEqual(checks.map(item => item.input.checked), [false, true, false, false],
      "an urgent visit must not also assign errands for the same patient");
    assert.equal(checks[0].input.disabled, true);
    choose(checks, 13, 12);
    assert.deepEqual(checks.map(item => item.input.checked), [false, false, false, true]);
    assert.equal(checks[0].input.disabled, false);
    choose(checks, 0, 13);
    assert.ok(checks.every(item => !item.input.checked));
    assert.equal(run('meetingTravelText({travel_before:15, travel_after:10})'), "会議前 15分・会議後 10分");
  }
  run('hc.enabled = true; hc.routes = true; hc.actor = 1; hc.csrf = "synthetic"; hc.staff = [{staff_id:1,name:"合成 一",active:true},{staff_id:2,name:"合成 二",active:true}]; hc.meta = {qualifications:{},roles:{},visit_kinds:{}}', sandbox);
  const route = run('routeCard("2026-11-27")', sandbox), form = route.card.querySelector("form"), select = route.card.querySelector("select"), result = route.card.querySelector(".route-result");
  assert.ok(form && select && result);
  assert.match(content(form), /住所や位置は外部に送りません/);
  assert.doesNotMatch(content(form), /国土地理院|位置を送って/);
  assert.equal(form.querySelector("button").disabled, true, "a route requires one staff member");
  let answer1, answer2;
  sandbox.fetch = (_url, options) => {
    const body = JSON.parse(options.body);
    return new Promise(resolve => {if (body.staff === 1) answer1 = resolve; else answer2 = resolve;})
      .then(plan => ({ok: true, json: async () => plan}));
  };
  select.value = "1";
  select.listeners.change();
  const first = form.onsubmit({preventDefault() {}});
  for (let i = 0; i < 20 && !answer1; i++) await Promise.resolve();
  select.value = "2";
  select.listeners.change();
  answer1({stops: [{patient_name: "合成一の患者", start_time: "10:00", arrival: "09:50"}], unscheduled: [], unlocated: []});
  await first;
  assert.doesNotMatch(content(result), /合成一の患者/);
  const second = form.onsubmit({preventDefault() {}});
  for (let i = 0; i < 20 && !answer2; i++) await Promise.resolve();
  answer2({stops: [
    {patient_name: "合成二の患者", patient_id: 12, visits: 1, start_time: "11:00", arrival: "10:50"},
    {patient_name: "合成二の患者", patient_id: 13, facility_id: 5, round_id: null, visits: 2, arrival: "11:30"},
    {patient_name: "合成施設", patient_id: null, facility_id: 5, round_id: null, visits: 3, arrival: "12:30"},
    {patient_name: "合成巡回先", patient_id: null, facility_id: 6, round_id: 4, visits: 2, arrival: "14:00"}
  ], unscheduled: [], unlocated: []});
  await second;
  assert.deepEqual(result.querySelectorAll(".route-stop").map(stop => stop.querySelector("b").textContent),
    ["合成二の患者（患者ID 12）", "合成二の患者（患者ID 13）（2件）", "合成施設（3件）", "合成巡回先（2件）"]);
  assert.match(content(result), /予定 11:00/);
  assert.doesNotMatch(content(result), /合成一の患者/);
  answer2 = null;
  const switched = form.onsubmit({preventDefault() {}});
  for (let i = 0; i < 20 && !answer2; i++) await Promise.resolve();
  run("hc.actor = 2");
  answer2({stops: [{patient_name:"合成変更前の患者"}], unscheduled:[], unlocated:[]});
  await switched;
  assert.doesNotMatch(content(result), /合成変更前の患者|確認しています/);
  assert.equal(form.querySelector("button").disabled, false, "the old actor's request cannot leave planning locked");
  run("hc.actor = null");
  const noActor = run(`visitPlanner({day:{value:"2026-11-27"}, time:{value:"09:00"}, kind:{value:""},
    minutes:{value:"30",validity:{valid:true}}, current:()=>true, form:el("form"), save:{}, reload:()=>{}}).box`);
  assert.equal(noActor.querySelector(".button-primary").disabled, true);
  assert.match(content(noActor), /予定案を作成するには画面上部で操作者を選んでください/);
  run("hc.actor = 1");
  route.pick("none");
  assert.equal(select.selectedIndex, -1, "the previous staff member can be picked again without an intermediate selection");
  assert.equal(form.querySelector("button").disabled, true);
  assert.doesNotMatch(content(result), /合成二の患者/);
  // No carer chosen is a reason not to calculate. A carer without visits is an answer.
  assert.match(content(form), /職員を1人選ぶと/);
  assert.doesNotMatch(content(result), /予定の訪問がありません/);
  route.pick(1, "合成 一");
  assert.doesNotMatch(content(form), /職員を1人選ぶと/);
  sandbox.fetch = async () => ({ok: true, json: async () => ({targets: 0, placed: 0, stops: [], excluded: [], choices: []})});
  await form.onsubmit({preventDefault() {}});
  assert.match(content(result), /ルートに入れられる予定の訪問がありません/);
  run('hc.scope = "facility:5"');
  let sent;
  sandbox.fetch = async (url, options) => {
    sent = JSON.parse(options.body);
    return {ok: true, json: async () => ({stops: [], excluded: [
      {visit_id: 31, key: null, reason: "missing", patient_id: 31, patient_name: "合成 31", start_time: null},
      {visit_id: 32, key: null, reason: "stale", patient_id: 32, patient_name: "合成 32", start_time: null},
      {visit_id: 41, key: null, reason: "invalid_round", patient_id: 41, patient_name: "合成 41", start_time: null}]})};
  };
  await form.onsubmit({preventDefault() {}});
  assert.match(content(result), /試算に含めていない訪問　3件/);
  assert.match(content(result), /合成 31[\s\S]*位置が未確認[\s\S]*合成 32[\s\S]*住所が変わり[\s\S]*合成 41[\s\S]*巡回と入居先が一致しない/);
  assert.doesNotMatch(content(result), /前後15分/);
  assert.deepEqual(sent, {date: "2026-11-27", staff: 1, patient_scope: "facility:5", actor: 1, options: {mode: "roads"}});
  sandbox.fetch = async () => ({ok: true, json: async () => ({stops: [], excluded: [
    {visit_id: 13, key: null, reason: "window", patient_id: 13, patient_name: "合成 13", start_time: null}]})});
  await form.onsubmit({preventDefault() {}});
  assert.match(content(result), /試算に含めていない訪問　1件[\s\S]*合成 13[\s\S]*予約の時刻に間に合いません/);
  assert.match(content(form), /連絡済みの時刻は固定し、ほかの時刻は前後15分以内/);
  assert.doesNotMatch(content(result), /着けない/);
  // Editing the departure keeps travel estimates for the same legs. A new pair needs new input.
  const mode = form.querySelector("select"), depart = form.querySelector("input");
  mode.value = "manual";
  mode.onchange();
  const choices = [21, 22, 23].map(id => ({id, patient_id: id, patient_name: "合成候補" + id, service_seconds: 1200}));
  sandbox.fetch = async () => ({ok: true, json: async () => ({
    stops: [], mode: "manual", choices, version: "synthetic", unscheduled: [], unlocated: []
  })});
  await form.onsubmit({preventDefault() {}});
  const fields = () => route.card.querySelector(".route-order").querySelectorAll("input");
  fields().forEach((input, i) => {input.value = String(10 + i); input.oninput();});
  depart.value = "09:20";
  depart.oninput();
  assert.deepEqual(fields().map(f => f.value), ["10", "11", "12", "13"]);
  const editor = route.card.querySelector(".route-order-box");
  const firstPosition = editor.querySelector(".route-position");
  firstPosition.value = "2"; firstPosition.onchange();
  assert.deepEqual(fields().map(f => f.value), ["", "12", "", ""], "only the same ordered pair keeps its time");
  button(editor, "1つ戻す").onclick();
  assert.deepEqual(fields().map(f => f.value), ["10", "11", "12", "13"]);
  editor.querySelector(".map-order-row").querySelectorAll("button")[1].onclick();
  assert.deepEqual(fields().map(f => f.value), ["", "", "", "13"]);
  editor.querySelectorAll("button").find(b => content(b) === "1つ戻す").onclick();
  assert.deepEqual(fields().map(f => f.value), ["10", "11", "12", "13"]);
  fields().forEach(input => {input.valueAsNumber = Number(input.value);});
  sandbox.fetch = async (url, options) => {
    sent = JSON.parse(options.body);
    return {ok: false, status: 400, json: async () => ({error: "bad_request"})};
  };
  await editor.querySelector("form").onsubmit({preventDefault() {}});
  assert.deepEqual(sent.options.travel_minutes, [10, 11, 12, 13]);
  assert.equal(sent.options.depart_time, "09:20");
  assert.deepEqual(fields().map(f => f.value), ["10", "11", "12", "13"]);
  sandbox.fetch = async () => ({ok: false, status: 403, json: async () => ({error: "project_not_allowed"})});
  await editor.querySelector("form").onsubmit({preventDefault() {}});
  assert.equal(route.card.querySelector(".route-order-box"), null);
  assert.match(content(result), /閲覧範囲が変わりました。訪問一覧を更新して/);
  assert.doesNotMatch(content(result), /合成二の患者|含めていない/);
  assert.equal(form.querySelector("button").disabled, false);
  run('hc.scope = "all"');
  if (pharmacyLoaded) await checkSuggestedLocation();
}

async function checkSuggestedLocation() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {hcPost: sandbox.hcPost, visitDrawing: sandbox.visitDrawing, visitPlaceEditor: sandbox.visitPlaceEditor,
    changeScheduleDay: sandbox.changeScheduleDay};
  const requests = [], target = {key: "f-12", facility: true, name: "合成施設", status: "missing", position: null};
  const date = "2099-04-02";
  let editor, switched = false, placeKey = target.key;
  try {
    Element.prototype.reportValidity = () => true;
    home.meta = {...home.meta, modules: [{name: "pharmacy"}], visit_kinds: {"pharmacy.home_visit": "訪問"}, meeting_kinds: {"core.care_team": "会議"}};
    home.staff = [{staff_id: 2, name: "合成 担当", qualifications: ["pharmacy.pharmacist"], active: true}];
    sandbox.changeScheduleDay = () => {switched = true;};
    sandbox.visitDrawing = () => ({draw() {}, edit() {}, clear() {}});
    sandbox.visitPlaceEditor = (place, actions) => {
      assert.equal(place.key, target.key);
      editor = actions;
      return new Element("section");
    };
    sandbox.hcPost = async (op, params) => {
      requests.push([op, JSON.parse(JSON.stringify(params))]);
      if (op === "route.map") return {state: "manual", items: [{...target, visits: 1, people: 1}]};
      if (op === "route.candidates") return {date: params.date, staff_id: 2, activities: ["pharmacy.task.collection"],
        history: [], commitments: [], items: [], missing: [],
        unassigned: [{patient_id: 5, patient_name: "合成患者", visit_id: 12, kind: "pharmacy.home_visit"}]};
      if (op === "route.suggest") return {date: params.date, staff_id: 2, mode: "estimate", placed: 0, stops: [], choices: [],
        changes: [], unscheduled: [12], unlocated: [12], excluded: [{visit_id: 12, key: target.key, reason: "missing"}],
        map: {items: [target]}};
      if (op === "route.location") return {...target, key: placeKey, version: "seen"};
      if (op === "route.location.save") return {ok: true};
      throw new Error(op);
    };
    const {panel} = run("routeCard")("2099-04-01");
    panel.open = true;
    await panel.ontoggle();
    await panel.querySelector(".map-target").onclick();
    assert.equal(editor.date, "2099-04-01");
    assert.deepEqual(requests.map(([op, p]) => [op, p.date, p.population]), [
      ["route.map", "2099-04-01", "visits"], ["route.location", "2099-04-01", "visits"]]);
    editor.close();
    requests.length = 0;
    panel.querySelector(".route-tabs").querySelectorAll("button")[1].onclick();
    const criteria = panel.querySelector(".suggest-criteria");
    criteria.querySelectorAll("input").find(i => i.type === "date").value = date;
    for (const i of criteria.querySelectorAll("input").filter(i => i.type === "number")) i.valueAsNumber = Number(i.value);
    await criteria.onchange();
    const form = panel.querySelector(".suggest-form");
    form.querySelector(".suggest-candidates").querySelector("input").checked = true;
    form.querySelectorAll("input").find(i => i.name === "depart_time").value = "08:10";
    const propose = () => form.onsubmit({preventDefault() {}});
    const locate = () => panel.querySelector(".map-unplaced").querySelector("button").onclick();
    await propose();
    await locate();
    assert.equal(switched, false, "the selected proposal and other drafts must stay on the same page");
    assert.equal(typeof editor?.save, "function");
    assert.equal(editor.date, date);
    const closed = editor;
    editor.close();
    assert.ok(panel.querySelector(".map-unplaced"));
    await locate();
    const point = {target: target.key, expected_version: "seen", confirmed: true, purpose: "entrance", position: [135, 34]};
    await closed.save(point);
    assert.ok(!requests.some(([op]) => op === "route.location.save"), "a closed editor cannot write to a reopened point");
    await editor.save(point);
    const places = requests.filter(([op]) => op.startsWith("route.location"));
    assert.deepEqual(places.map(([op, p]) => [op, p.date, p.population, p.target, p.staff]), [
      ["route.location", date, "patients", target.key, null], ["route.location", date, "patients", target.key, null],
      ["route.location.save", date, "patients", target.key, null]]);
    assert.equal(places[2][1].expected_version, "seen");
    assert.equal(panel.querySelector(".map-unplaced"), null, "the old plan cannot be applied after saving a point");
    assert.equal(panel.querySelector(".suggest-form"), form);
    await propose();
    const drafts = requests.filter(([op]) => op === "route.suggest").map(([, p]) => p);
    assert.equal(drafts.length, 2);
    assert.deepEqual(drafts[1], drafts[0]);
    assert.deepEqual(drafts[1].unassigned_ids, [12]);
    assert.equal(drafts[1].options.depart_time, "08:10");
    placeKey = "f-13";
    await locate();
    assert.equal(panel.querySelector(".map-unplaced"), null);
    assert.match(content(panel), /訪問先の情報が変わりました/);
    const recalculate = form.querySelectorAll("button").find(b => content(b) === "ルートを提案");
    assert.equal(recalculate.disabled, false);
    assert.equal(document.activeElement, recalculate);
    placeKey = target.key;
    await propose();
    await locate();
    home.scope = "person:7";
    await editor.save(point);
    home.scope = before.scope;
    home.actor = 99;
    await editor.save(point);
    assert.equal(requests.filter(([op]) => op === "route.location.save").length, 1);
  } finally {
    delete Element.prototype.reportValidity;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
  }
}

// ---------- Day screen: staff events, failed rounds, saved warnings and the print list (schedule.js and homecare.js) ----------
async function checkHistoryPages() {
  const run = code => vm.runInContext(code, sandbox);
  const body = new Element("tbody"), previous = document.activeElement, offsets = [];
  const render = id => run("expandRow")([String(id)], () => new Element("form"), 1);
  const fetch = async offset => {
    offsets.push(offset);
    if (offsets.length === 1) throw new Error("合成の失敗");
    return {items: [offset + 1], more: offset < 3};
  };
  const footer = run("historyPages")(body, {items: [1, 2], more: true}, render, fetch, "以前の訪問を表示", () => true);
  const more = button(footer, "以前の訪問を表示");
  await more.onclick();
  assert.match(content(footer), /以前の記録を読み込めませんでした/);
  assert.equal(document.activeElement, more);
  await more.onclick();
  assert.equal(body.children.length, 6, "each visit has a row and an editor");
  assert.ok(body.children[4].contains(document.activeElement), "the first new row receives focus after its fragment is consumed");
  assert.doesNotMatch(content(footer), /以前の記録を読み込めませんでした/);
  const older = more.onclick();
  body.children[0].querySelector("button").focus();
  await older;
  assert.ok(body.children[0].contains(document.activeElement));
  assert.equal(body.children.length, 8);
  assert.deepEqual(offsets, [2, 2, 3], "the offset counts records, not table rows");
  assert.equal(button(footer, "以前の訪問を表示"), null);
  document.activeElement = previous;
}
async function checkPatientVisitReview() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {reviewAction: sandbox.reviewAction, api: sandbox.api};
  const hc = run("hc"), before = hc.actor;
  hc.actor = 2;
  const person = {patient_id: 4, name: "合成 太郎"};
  const current = {patient_id: 4, visit_id: 17, visit_date: "2026-12-17", start_time: null, staff_id: 2,
    status: "planned", kind: "home", version: 1, round_id: 2};
  const form = run('el("form")');
  let shown = 0, checks = 0;
  sandbox.api = async (path, params) => {
    assert.equal(path, "hc/visit-move-preview");
    assert.equal(params.id, current.visit_id);
    assert.equal(params.note, undefined);
    assert.equal(params.start_time, "none");
    checks++;
    return {preview: {...current, visit_date: params.visit_date}, absence_kind: "hospital", warnings: [],
      day_token: "day", warning_token: "available",
      same_day: [{visit_id: 20, staff_id: 2, kind: "home", status: "planned"}]};
  };
  sandbox.reviewAction = async ({fields, controls}) => {
    shown++;
    assert.match(fields[0][1], /患者ID 4/);
    const text = controls.map(content).join("");
    assert.match(text, /入院中/); assert.match(text, /巡回から外れ/); assert.match(text, /同じ日のほかの訪問 1件/);
    return null;
  };
  try {
    const review = run("reviewPatientVisit");
    assert.equal(await review(person, {...current, start_time: "", note: "申し送り"}, current, form), true);
    assert.equal(checks, 0); assert.equal(shown, 0);
    await assert.rejects(review(person, {...current, staff_id: null, status: "done"}, current, form), {code: "invalid_fields"});
    const planned = {};
    assert.equal(await review(person, {...current, visit_date: "2026-12-18", note: "合成"}, current, form, planned), null);
    assert.equal(planned.expected_day_token, "day");
    assert.equal(planned.expected_warning_token, "available");
    assert.equal(checks, 1); assert.equal(shown, 1);
    const reviewed = {};
    sandbox.api = async (_, params) => {
      assert.equal(params.as_planned, "1");
      return {preview: current, absence_kind: "hospital", warnings: [], leaves_round: true, warning_token: "not-a-booking",
        same_day: [{visit_id: 20, staff_id: 2, kind: "home", status: "planned"}]};
    };
    assert.equal(await review(person, {...current, status: "done"}, {...current, status: "cancelled"}, form, reviewed), null);
    assert.equal(reviewed.expected_leaves_round, true);
    assert.equal(Object.hasOwn(reviewed, "expected_warning_token"), false);
  } finally {
    hc.actor = before; Object.assign(sandbox, previous);
  }
}
function checkPatientLabels() {
  const people = [3, 7].map(id => ({patient_name: "合成 ひかり", patient_id: id, visit_id: id + 10,
    start_time: "13:00", staff_id: 2, kind: "visit", status: "planned"}));
  const output = sandbox.dayOutputForm("2026-12-04"), warning = output.box.querySelector(".output-warning");
  output.pick("all", "全員", [people[0], {...people[1], patient_name: "合成　ひかり"}]);
  assert.equal(warning.hidden, false);
  assert.match(content(warning), /同じ氏名.*患者IDは入りません/);
  output.pick(2, "合成 二", [people[0], {...people[0], visit_id: 21}]);
  assert.equal(warning.hidden, true);
  output.pick("none", "未定", people);
  assert.equal(warning.hidden, true);
  const notes = sandbox.roundNotes({warnings: [...people, people[0]].map(row => ({...row, code: "patient_has_visit"}))});
  assert.match(notes, /患者ID 3.*患者ID 7/);
  assert.equal(notes.split("患者ID 3").length, 2);
  const grid = sandbox.timeGrid("2026-12-04", people, [], []);
  const links = grid.querySelectorAll(".time-grid-visit");
  assert.equal(links.length, 2);
  for (const [i, person] of people.entries()) {
    const id = "患者ID " + person.patient_id;
    assert.ok(content(links[i]).includes(id));
    assert.ok(content(sandbox.visitCard(person)).includes(id));
    const notice = sandbox.noticeRow(new Element("section"), {...person, patient: person.patient_name, detail: "予定"}, false);
    assert.ok(content(notice.querySelector(".notice-patient")).includes(id));
    assert.ok(notice.querySelector(".notice-action").getAttribute("aria-label").includes(id));
    const project = person.patient_id + 100;
    const who = sandbox.patientIdentity(project, {project_id: project, patient_name: person.patient_name});
    assert.equal(who, person.patient_name + "　MCS ID " + project);
  }
  assert.equal(sandbox.patientIdentity(101, {project_id: 102, patient_name: "別の人"}), "MCS ID 101");
  assert.equal(sandbox.patientIdentity(101, {project_id: 101}), "MCS ID 101");
}

// A module's own report is chosen beside the visit list. Without one the form is the visit list's alone.
async function checkContributedReports() {
  const home = vm.runInContext("hc", sandbox);
  const saved = {meta: home.meta, scope: home.scope, hcPost: sandbox.hcPost, hcOutput: sandbox.hcOutput,
    printSheet: sandbox.printSheet, downloadBlob: sandbox.downloadBlob};
  const sent = [], sheets = [], files = [];
  const labels = output => output.box.querySelectorAll("label").map(node => content(node));
  try {
    home.scope = "all";
    const {reports, known_reports, ...plain} = home.meta;
    home.meta = plain;
    const before = sandbox.dayOutputForm("2026-12-04");
    assert.ok(!labels(before).some(label => label.startsWith("帳票")), "no choice without a contributed report");
    assert.match(content(before.box.querySelector("summary")), /^訪問一覧の印刷・CSV$/);

    home.meta = {...plain, reports: {"nursing.notes": {label: "合成の一覧", formats: ["csv"],
      fieldsets: {standard: ["患者", "メモ"], nursing_detail: ["患者", "電話"]}, expects_visits: false},
      "nursing.visits": {label: "合成の訪問", formats: ["csv"], fieldsets: {standard: ["患者"]}, expects_visits: true}}};
    sandbox.hcPost = async (op, body) => {sent.push(JSON.parse(JSON.stringify(body))); return {};};
    sandbox.hcOutput = async body => {sent.push(JSON.parse(JSON.stringify(body))); return {blob: "csv", disposition: ""};};
    sandbox.printSheet = (...args) => sheets.push(args);
    sandbox.downloadBlob = (...args) => files.push(args);
    const output = sandbox.dayOutputForm("2026-12-04");
    document.body.append(output.box);
    output.pick(2, "合成 二", [{visit_id: 12, version: 4, patient_id: 3, patient_name: "合成 花子"}]);
    const [choice, fieldset] = output.box.querySelectorAll("select");
    const print = button(output.box, "印刷する"), csv = button(output.box, "CSVを出力");
    await print.onclick();
    assert.equal(sent[0].report, "daily-visits", "the visit list stays the first choice");
    assert.deepEqual(sent[0].expected_visits, [{visit_id: 12, version: 4}]);
    assert.equal(sheets.length, 1);

    choice.value = "nursing.notes";
    choice.onchange();
    assert.equal(print.hidden, true, "a format the report does not declare is not offered");
    assert.equal(csv.hidden, false);
    assert.deepEqual(fieldset.children.map(option => option.textContent), ["基本", "患者・電話"]);
    fieldset.value = "nursing_detail";
    await csv.onclick();
    const {encoding, ...body} = sent[1];
    assert.deepEqual(body, {report: "nursing.notes", format: "csv", fieldset: "nursing_detail",
      scope: {date: "2026-12-04", staff_id: 2}});
    assert.equal(files[0][1], "nursing.notes-2026-12-04.csv");

    choice.value = "nursing.visits";
    choice.onchange();
    await csv.onclick();
    assert.equal(sent[2].report, "nursing.visits");
    assert.deepEqual(sent[2].expected_visits, [{visit_id: 12, version: 4}], "a report over the shown visits checks them");
    output.box.remove();
  } finally {
    const {meta, scope, ...functions} = saved;
    Object.assign(home, {meta, scope});
    Object.assign(sandbox, functions);
  }
}

// A visit without its own minutes shows where the assumed time comes from, and follows the server's answer for the day.
async function checkVisitSlotMinutes() {
  const home = vm.runInContext("hc", sandbox), previous = {staff: home.staff, meta: home.meta, api: sandbox.api};
  const clock = vm.runInContext("Date", sandbox), realNow = clock.now;
  const visit = {visit_id: 8, patient_id: 3, patient_name: "合成 三", visit_date: "2026-12-04",
    staff_id: 1, staff_name: "合成 一", start_time: "13:00", planned_minutes: null, status: "planned", kind: "visit", version: 3};
  const window = {date: visit.visit_date, start: "09:00", end: "10:00", minutes: 60};
  try {
    clock.now = () => Date.parse("2026-12-04T07:50:00+09:00");
    home.staff = [{staff_id: 1, name: visit.staff_name, active: true}];
    home.meta = {...previous.meta, visit_default: undefined};
    assert.match(content(sandbox.moveEditor(visit).box), /1件60分（目安）で探します/);
    home.meta = {...previous.meta, visit_default: {minutes: 35, source: "office", facility: true}};
    const facilityNote = /施設の設定の時間で探します/, unknownNote = /所要時間は検索すると表示します/;
    const resident = {...visit, current_residency: {label: "合成施設"}};
    const own = content(sandbox.moveEditor({...resident, planned_minutes: 20}).box);
    assert.match(own, /1件20分で探します/);
    assert.doesNotMatch(own, facilityNote);
    // The server hides the residency when the destination is agreed each time.
    const manual = content(sandbox.moveEditor({...visit, current_residency: null, manual_destination: true}).box);
    assert.match(manual, unknownNote);
    assert.doesNotMatch(manual, /35分/);
    let queried;
    sandbox.api = async (path, query) => {
      queried = query.day;
      return {visit_id: 8, version: 3, days: 1, visit_minutes: {minutes: 15, source: "facility"},
        slots: {day: query.day, minutes: 15, staff: {1: [{...window, date: query.day}]}}};
    };
    for (const [row, before] of [[visit, /1件35分（事業所の既定）で探します/], [resident, facilityNote]]) {
      const editor = sandbox.moveEditor(row).box, date = editor.querySelector('[name="visit_date"]');
      date.reportValidity = () => true;
      assert.match(content(editor), before);
      // Another day may have another residency: name neither the minutes nor their source until the reply.
      for (const day of ["2026-12-05", visit.visit_date]) {
        date.value = day; date.oninput();
        const same = day === visit.visit_date;
        assert.match(content(editor), same ? before : unknownNote);
        assert.doesNotMatch(content(editor), same ? unknownNote : before);
        await button(editor, "空き時間を探す").onclick();
        assert.equal(queried, day);
        assert.match(content(editor), /1件15分（施設の設定）で探します/);
        assert.doesNotMatch(content(editor), before);
        assert.doesNotMatch(content(editor), unknownNote);
        assert.match(content(editor.querySelector(".visit-move-slots").firstChild), /09:00〜09:15/);
      }
    }
    home.meta = {...previous.meta, visit_default: {minutes: 35, source: "office", facility: false}};
    const unset = sandbox.moveEditor(resident).box, day = unset.querySelector('[name="visit_date"]');
    for (const value of [visit.visit_date, "2026-12-05"]) {
      day.value = value; day.oninput();
      assert.match(content(unset), /1件35分（事業所の既定）で探します/);
      assert.doesNotMatch(content(unset), facilityNote);
    }
  } finally {
    clock.now = realNow; Object.assign(home, {staff: previous.staff, meta: previous.meta}); sandbox.api = previous.api;
  }
}

async function checkVisitSlots() {
  const home = vm.runInContext("hc", sandbox), previous = {staff: home.staff, api: sandbox.api};
  const clock = vm.runInContext("Date", sandbox), realNow = clock.now;
  const visit = {visit_id: 8, patient_id: 3, patient_name: "合成 三", visit_date: "2026-12-04",
    staff_id: 1, staff_name: "合成 一", start_time: "13:00", planned_minutes: 3, time_confirmed: true, status: "planned", kind: "visit", version: 3};
  const window = {date: visit.visit_date, start: "08:00", end: "09:00", minutes: 60,
    original_start: "08:00", original_end: "09:00", time_only: false, travel_before: 5, travel_after: 6,
    travel_before_seconds: 300, travel_after_seconds: 360, distance_before_m: 450, distance_after_m: 500,
    headroom_minutes: 10, provisional: []};
  const timeOnly = {...window, time_only: true, travel_before: null, travel_after: null, reasons: ["時間のみ空き"]};
  const reply = {visit_id: 8, version: 3, days: 1, slots: {day: visit.visit_date, minutes: 5,
    travel: {note: "移動の目安は直線の距離に係数を掛けたもので、道路の経路計算ではありません。",
      coefficient_seconds_per_meter: 0.12},
    patient: {days: {[visit.visit_date]: {reasons: ["患者の希望の時間帯ではありません"], unknown: []}}},
    excluded: {1: [{date: visit.visit_date, start: "08:00", end: "08:00", minutes: 0,
      original_start: "07:30", original_end: "08:00", reasons: ["前後の移動と帰着が入りません"]}]},
    staff: {1: [window], 2: [timeOnly]}}};
  try {
    clock.now = () => Date.parse("2026-12-04T07:50:00+09:00");
    home.staff = [1, 2].map(staff_id => ({staff_id, name: visit.staff_name, active: true}));
    const {box, collect} = sandbox.moveEditor(visit);
    const date = box.querySelector('[name="visit_date"]'), time = box.querySelector('[name="start_time"]');
    const search = button(box, "空き時間を探す"), choices = box.querySelector(".visit-move-slots");
    date.reportValidity = () => true;
    assert.match(content(box), /5分以上/);
    assert.match(content(sandbox.visitCard(visit)), /合成 一（職員ID 1）/);
    assert.match(content(sandbox.timeGrid(visit.visit_date, [visit], [], [])), /合成 一（職員ID 1）/);
    let finish, reads = 0;
    sandbox.api = (path, query) => {
      assert.equal(path, "hc/visit-move-slots"); assert.equal(query.id, 8);
      assert.equal(query.day, visit.visit_date); assert.equal(query.days, 1); reads++;
      return new Promise(resolve => {finish = resolve;});
    };
    search.focus();
    const pending = search.onclick();
    assert.equal(search.getAttribute("aria-disabled"), "true");
    await search.onclick();
    assert.equal(reads, 1);
    finish(reply); await pending;
    assert.equal(document.activeElement, choices.firstChild);
    assert.match(content(choices.firstChild), /職員ID 1/);
    assert.match(content(choices.firstChild), /前後の移動を入れて置けます/);
    assert.match(content(choices.firstChild), /移動目安 前5分（450m・300秒）・後6分（500m・360秒）/);
    assert.match(content(choices.firstChild), /次の固定予定まで余裕10分/);
    assert.match(choices.firstChild.getAttribute("aria-label"), /前後の移動を入れて置けます/);
    assert.match(choices.firstChild.getAttribute("aria-label"), /450m・300秒/);
    assert.match(choices.firstChild.getAttribute("aria-label"), /次の固定予定まで余裕10分/);
    assert.match(content(choices.lastChild), /職員ID 2/);
    assert.match(content(choices.lastChild), /患者の位置が未確定のため時間のみ空き/);
    assert.match(choices.lastChild.getAttribute("aria-label"), /時間のみ空き/);
    assert.match(content(box), /道路の経路計算ではありません/);
    assert.match(content(box), /係数は直線1mあたり0.12秒です/);
    assert.match(content(box), /患者側: 患者の希望の時間帯ではありません/);
    assert.match(content(box.querySelector(".visit-slot-excluded")), /移動が入らない時間帯と理由（1件）/);
    assert.match(content(box.querySelector(".visit-slot-excluded")), /07:30〜08:00[\s\S]*前後の移動と帰着が入りません/);
    const fromNow = box.querySelector(".slot-from-now");
    assert.equal(fromNow.checked, true);
    assert.equal(fromNow.parentNode.hidden, false);
    clock.now = () => Date.parse("2026-12-04T08:17:00+09:00");
    choices.lastChild.onclick();
    assert.equal(time.value, "13:00");
    assert.equal(box.querySelector('[name="time_confirmed"]').checked, true);
    assert.match(content(box), /開始時刻を過ぎたため候補を更新/);
    assert.match(content(choices.firstChild), /08:17〜08:20/);
    fromNow.checked = false;
    fromNow.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(reads, 1);
    choices.lastChild.onclick();
    assert.equal(document.activeElement, time);
    assert.equal(time.value, "08:00");
    assert.equal(box.querySelector("select").value, "2");
    assert.equal(box.querySelector('[name="time_confirmed"]').checked, false);
    assert.match(content(box), /職員ID 2.*開始時刻を08:00/);
    time.value = "10:00"; box.listeners.input({target: time});
    assert.doesNotMatch(content(box), /開始時刻を08:00/);
    const delayed = search.onclick();
    time.focus(); finish(reply); await delayed;
    assert.equal(document.activeElement, time, "a late lookup does not interrupt typing");
    const unknown = search.onclick();
    finish({...reply, slots: {...reply.slots, staff: {7: [window]}}}); await unknown;
    assert.match(content(box), /職員情報を確認できない/);
    assert.doesNotMatch(content(box), /空きは見つかりません/);
    assert.equal(choices.children.length, 0);
    const changed = search.onclick();
    finish({...reply, version: 4}); await changed;
    assert.match(content(box), /訪問予定が変わりました/);
    assert.equal(choices.children.length, 0);
    const stale = search.onclick();
    date.value = "2026-12-05"; date.oninput(); finish(reply); await stale;
    assert.equal(choices.children.length, 0);
    assert.equal(search.getAttribute("aria-disabled"), null);
    assert.equal(collect().staff_id, 2);
    // A time that takes someone who goes along stays on offer and says so.
    const joint = sandbox.moveEditor({...visit, start_time: null, companions: [{staff_id: 2, name: "合成 二", role: ""}]}).box;
    joint.querySelector('[name="visit_date"]').reportValidity = () => true;
    let companion_busy = [[visit.visit_date, 480, 482]];
    sandbox.api = async () => ({...reply, companion_busy});
    clock.now = () => Date.parse("2026-12-04T07:50:00+09:00");
    const offered = async () => {
      await button(joint, "空き時間を探す").onclick();
      return joint.querySelector(".visit-move-slots").children;
    };
    const [clash, ...others] = await offered();
    assert.equal(others.length, 0, "the companion is not offered as the one who makes the visit");
    assert.match(content(clash), /08:00〜08:03[^]*同行の職員と重なります/);
    assert.match(clash.getAttribute("aria-label"), /同行の職員と重なります/);
    companion_busy = [[visit.visit_date, 483, 540], ["2026-12-05", 480, 540]];
    assert.doesNotMatch(content((await offered())[0]), /重なります/, "the next work and another day do not overlap");
    companion_busy = undefined;
    assert.equal((await offered()).length, 0, "an answer without the companions' work offers nothing");
    assert.match(content(joint), /空き時間を取得できませんでした/);
    clock.now = () => Date.parse("2026-12-04T08:17:00+09:00");
    const week = sandbox.moveEditor({...visit, planned_minutes: 60}).box;
    const days = week.querySelector(".day-slot-week"), results = week.querySelector(".visit-move-slots");
    const day = week.querySelector('[name="visit_date"]'), start = week.querySelector('[name="start_time"]');
    day.reportValidity = () => true;
    let weeklyReads = 0;
    sandbox.api = async (path, query) => {
      assert.equal(path, "hc/visit-move-slots"); assert.equal(query.days, 7); assert.equal(query.id, 8);
      weeklyReads++;
      return {...reply, days: 7, slots: {day: visit.visit_date, minutes: 60, staff: {
        1: [{date: visit.visit_date, start: "13:00", end: "14:00", minutes: 60},
          {date: "2026-12-07", start: "11:30", end: "13:30", minutes: 120}],
        2: [{...window, date: "2026-12-07"}, {...window, date: "2026-12-08"}]}}};
    };
    await button(week, "7日間で探す").onclick();
    assert.equal(days.children.length, 7);
    assert.match(content(days.firstChild), /候補なし/, "an unchanged visit is not an alternative");
    assert.equal(days.children[3].getAttribute("aria-current"), "date");
    assert.equal(document.activeElement, days.children[3], "Enter must open the day whose times are shown");
    const stops = strip => Array.from(strip.children).filter(item => item.tabIndex === 0);
    assert.deepEqual(stops(days), [days.children[3]]);
    days.children[3].onkeydown({key: "ArrowRight", ctrlKey: true, preventDefault: assert.fail});
    assert.equal(document.activeElement, days.children[3]);
    days.children[3].onkeydown({key: "End", preventDefault() {}});
    assert.equal(document.activeElement, days.lastChild);
    days.lastChild.onkeydown({key: "Home", preventDefault() {}});
    assert.equal(document.activeElement, days.firstChild);
    days.firstChild.onkeydown({key: "ArrowRight", preventDefault() {}});
    assert.equal(document.activeElement, days.children[1]);
    assert.equal(days.children[3].getAttribute("aria-current"), "date", "arrows only browse dates");
    assert.deepEqual(stops(days), [days.children[1]]);
    assert.equal(results.children.length, 1);
    const other = week.querySelector(".visit-slot-other");
    days.children[1].onclick();
    assert.equal(other.hidden, false);
    assert.match(content(other), /12\/7.*候補を見る/);
    other.onclick();
    assert.equal(days.children[3].getAttribute("aria-current"), "date");
    assert.equal(other.hidden, true);
    days.lastChild.onclick();
    assert.match(content(other), /12\/8.*候補を見る/);
    other.onclick();
    assert.equal(days.children[4].getAttribute("aria-current"), "date");
    assert.equal(weeklyReads, 1);
    days.children[4].onclick();
    assert.equal(days.children[4].getAttribute("aria-current"), "date");
    assert.deepEqual(stops(days), [days.children[4]], "a tap also sets the Tab stop");
    assert.equal(day.value, visit.visit_date);
    assert.equal(start.value, "13:00");
    assert.equal(week.querySelector('[name="time_confirmed"]').checked, true);
    days.children[3].onclick();
    const [assigned, fixed, lunch] = week.querySelector(".day-slot-params").querySelectorAll("input");
    assigned.checked = true;
    assigned.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(results.children.length, 0);
    assert.match(content(week), /この7日間に条件に合う変更先がありません/);
    assert.equal(other.hidden, true);
    assert.equal(other.onclick, null);
    lunch.checked = false;
    lunch.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(weeklyReads, 1);
    assert.equal(results.children.length, 1);
    assert.match(content(results.firstChild), /11:30〜12:30.*13:30まで空き/s);
    start.value = "12:00";
    fixed.checked = true;
    fixed.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.match(content(results.firstChild), /12:00〜13:00/);
    start.value = "12:45";
    start.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.equal(results.children.length, 0, "the whole visit must fit at the chosen time");
    start.value = "11:30";
    start.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.equal(weeklyReads, 1);
    results.firstChild.onclick();
    assert.equal(day.value, "2026-12-07"); assert.equal(start.value, "11:30");
    assert.equal(week.querySelector("select").value, "1");
    assert.equal(week.querySelector('[name="time_confirmed"]').checked, false);
    assert.equal(results.children.length, 0); assert.equal(days.children.length, 0);
    // A patient was told a date and time. A different staff member at that exact
    // appointment must behave like changing just the staff dropdown.
    for (const [offset, checked, expected] of [[0, true, true], [0, false, false], [1, true, false]]) {
      const editor = sandbox.moveEditor({...visit, planned_minutes: 60});
      const marker = editor.box.querySelector('[name="time_confirmed"]');
      editor.box.querySelector('[name="visit_date"]').reportValidity = () => true;
      marker.checked = checked;
      const appointment = offset ? "2026-12-05" : visit.visit_date;
      sandbox.api = async () => ({...reply, days: 7, slots: {day: visit.visit_date, minutes: 60, staff: {
        2: [{date: appointment, start: "13:00", end: "14:00", minutes: 60}]}}});
      const keepTime = editor.box.querySelector(".day-slot-params").querySelectorAll("input")[1];
      keepTime.checked = true;
      await button(editor.box, "7日間で探す").onclick();
      editor.box.querySelector(".visit-move-slots").firstChild.onclick();
      assert.equal(marker.checked, expected, "only a different appointment clears confirmation");
      if (!offset) assert.match(content(editor.box.querySelector(".visit-move-feedback")), /日時は変えずに.*職員ID 2/);
      const change = editor.collect();
      assert.equal(change.visit_date, appointment);
      assert.equal(change.start_time, "13:00");
      assert.equal(change.staff_id, 2);
      assert.equal(change.time_confirmed, expected);
    }
    assert.equal(vm.runInContext("assignedName(2)", sandbox), "合成 一（職員ID 2）");
  } finally {
    clock.now = realNow;
    home.staff = previous.staff; sandbox.api = previous.api;
  }
}

async function checkVisitMove() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  run('hc.actor = 1; hc.staff = [{staff_id: 1, name: "合成 一", active: true}]');
  const visit = {visit_id: 11, patient_id: 3, patient_name: "合成 三", visit_date: "2026-12-04",
    staff_id: 9, staff_name: "合成 旧担当", start_time: "13:00", version: 2, status: "planned", kind: "visit"};
  let reloads = 0;
  const wrap = () => run("visitMoveWrap")(visit, () => {reloads++;});
  assert.match(wrap().querySelector(".visit-move-toggle").getAttribute("aria-label"), /合成 三.*患者ID 3.*13:00/);
  const checks = [], writes = [];
  let stale = false, back = true, unknown = false;
  sandbox.api = async (path, query) => {
    assert.equal(path, "hc/visit-move-preview");
    checks.push(query);
    return {warning_token: "warning-" + checks.length, day_token: "day",
      preview: {...visit, version: stale ? 3 : 2, start_time: query.start_time === "none" ? null : query.start_time,
      staff_id: query.staff_id === "none" ? null : query.staff_id}, warnings: [
      {code: "outside_working_hours", label: "稼働の時間帯の外です"},
      {code: "staff_visit_overlap", label: "担当職員の別の訪問と重なります"}]};
  };
  sandbox.reviewAction = async ({collect, controls}) => {
    if (!collect) {
      assert.match(content(controls[0]), /稼働の時間帯の外です/);
      assert.match(content(controls[0]), /担当職員の別の訪問と重なります/);
      assert.match(content(controls[1]), /「戻る」/);
      if (back) {back = false; return null;}
      return true;
    }
    const box = controls[0], staff = box.querySelector("select"), time = box.querySelector('[name="start_time"]');
    if (back) {
      assert.equal(staff.value, "9", "the current assignee remains selected even if absent from the active list");
      assert.equal(collect(), null, "an unchanged visit cannot be saved");
      time.value = ""; staff.value = "";
    } else {
      if (checks.length === 1) assert.equal(time.value, "", "returning from the review retains the edit");
      time.value = "08:00"; staff.value = "1";
    }
    return collect();
  };
  let verify, response;
  sandbox.hcPost = async (op, body, options) => {
    writes.push({op, body});
    if (unknown) throw Object.assign(new Error("結果不明"), {code: "outcome_unknown"});
    verify = options.verify;
    response = {record: {...visit, ...body.values, time_confirmed: 0, version: 3}, warnings: []};
    return response;
  };
  try {
    await button(wrap(), "変更").onclick();
    assert.equal(checks[0].staff_id, "none"); assert.equal(checks[0].start_time, "none");
    assert.equal(checks.length, 2, "the corrected appointment needs a fresh preview");
    assert.equal(writes.length, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(writes[0])), {op: "visit.update", body: {id: 11, expected_version: 2,
      expected_day_token: "day", expected_warning_token: "warning-2",
      values: {visit_date: "2026-12-04", staff_id: 1, start_time: "08:00"}}});
    // changeVisit catches errors from hcPost, so check the response after the click.
    assert.equal(typeof verify, "function");
    assert.equal(verify(response), true);
    assert.equal(verify({ok: true}), false, "a generic acknowledgment cannot confirm a move");
    assert.equal(verify({...response, warnings: "?"}), false);
    // Check the verifier independently of the preview and save stubs.
    const warned = {...response, warnings: [{code: "outside_working_hours", label: "稼働の時間帯の外です"}]};
    assert.equal(verify(warned), true, "a matching move may include a warning");
    for (const change of [{version: 2}, {version: 4}, {patient_id: 1}, {visit_id: 4}, {staff_id: 9},
      {status: "done"}, {visit_date: "2026-12-05"}, {start_time: "09:30"}, {time_confirmed: 1}]) {
      const record = {...response.record, ...change};
      assert.equal(verify({record}), false, "only the approved visit and time count");
      assert.equal(verify({...response, record}), false, "a valid warnings array must not hide a mismatch");
      assert.equal(verify({...warned, record}), false, "a nonempty warnings array must not hide a mismatch");
    }
    assert.equal(reloads, 1, "a saved move reloads the schedule once");
    stale = true;
    const conflict = wrap();
    await button(conflict, "変更").onclick();
    assert.equal(writes.length, 1);
    assert.ok(button(conflict, "変更").disabled && button(conflict, "予定を更新する"));
    stale = false; unknown = true;
    const lost = wrap();
    await button(lost, "変更").onclick(); await button(lost, "変更").onclick();
    assert.equal(writes.length, 2, "no automatic retry after an unknown write");
    assert.ok(button(lost, "予定を更新する"));
    unknown = false;
    const attempts = [], dialog = sandbox.reviewAction;
    let reopened = false;
    sandbox.hcPost = async (op, body) => {
      attempts.push(body.expected_warning_token);
      if (attempts.length === 1) throw Object.assign(new Error(), {code: "visit_warnings_changed"});
      return {record: body.values, warnings: []};
    };
    sandbox.reviewAction = async options => {
      if (options.collect && attempts.length) {
        assert.equal(attempts.length, 1, "the user must review before another write");
        const box = options.controls[0];
        assert.match(content(box.querySelector(".state-note")), /注意事項が変わったため、保存していません/);
        assert.equal(box.querySelector('[name="start_time"]').value, "08:00");
        assert.equal(box.querySelector("select").value, "1");
        reopened = true;
      }
      return dialog(options);
    };
    const offset = checks.length;
    await button(wrap(), "変更").onclick();
    assert.ok(reopened);
    assert.deepEqual(attempts, ["warning-" + (offset + 1), "warning-" + (offset + 2)]);
  } finally {
    Object.assign(sandbox, previous);
    run("hc.notice = null");
  }
}
// ---------- Visit actual times (V-3・V-4): the done-visit form, the pharmacy visit record and the shown times ----------
const actualField = (root, name) => root.querySelector(`[name="${name}"]`);
const actualSent = values => [values.actual_start_time, values.actual_end_time, values.actual_end_next_day];
function visitTimesSetup(run) {
  const hc = run("hc"), before = {actor: hc.actor, staff: hc.staff, meta: hc.meta, notice: hc.notice};
  run('hc.enabled = true; hc.actor = 2; hc.csrf = "synthetic"; hc.notice = null; hc.staff = [{staff_id: 2, name: "合成 二", active: true}]');
  hc.meta = {qualifications: {}, roles: {}, event_kinds: {}, visit_kinds: {"core.other": "合成の訪問", "pharmacy.home_visit": "合成の薬局訪問"}};
  return () => Object.assign(hc, before);
}
function checkVisitProgressLabels() {
  const run = code => vm.runInContext(code, sandbox), restore = visitTimesSetup(run);
  const today = run("siteToday()"), later = run("shiftDay")(today, 1);
  const row = {visit_id: 5, patient_id: 3, patient_name: "合成 三", visit_date: today, kind: "core.other", status: "planned",
    staff_id: 2, start_time: "10:00", version: 1};
  const words = /移動中|訪問中|中断|進み不明|進行の記録なし/g;
  const card = values => content(sandbox.visitCard({...row, ...values})).match(words);
  try {
    for (const [phase, label] of [["departed", "移動中"], ["onsite", "訪問中"], ["blocked", "中断"],
      ["cancelled", "進み不明"], ["visit_finished", "進み不明"], ["constructor", "進み不明"], ["planned", "進行の記録なし"]]) {
      assert.deepEqual([...card({progress: {phase, version: 2}})], [label]);
    }
    assert.deepEqual([...card({progress: null})], ["進行の記録なし"]);
    assert.equal(card({progress: null, visit_date: later}), null, "a later day has nothing to record yet");
    assert.equal(card({}), null, "a visit whose module records no progress says nothing");
    assert.equal(card({progress: {phase: "onsite"}, status: "done"}), null);
    const grid = rows => content(sandbox.timeGrid(today, rows, [], [])).match(words);
    assert.deepEqual([...grid([{...row, progress: {phase: "departed"}}, {...row, visit_id: 6, progress: null},
      {...row, visit_id: 7, progress: {phase: "planned"}}])], ["移動中"]);
    const people = ["onsite", "planned", null].map((phase, index) => ({...row, visit_id: 10 + index, patient_id: 10 + index,
      progress: phase && {phase}}));
    const round = {round_id: 1, facility_id: 1, facility_name: "合成施設", round_date: today, start_time: "10:00", staff_id: 2,
      status: "planned", version: 1, partial: true, visits: people};
    assert.deepEqual([...content(sandbox.roundCard(round)).match(words)], ["訪問中"], "a round's row shows only what was recorded");
  } finally {restore();}
}
// Closing a visit after its progress changed reads the day once and returns to the same row.
async function checkDayAfterVisitRun() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home}, focused = document.activeElement;
  const previous = {api: sandbox.api, visitVoiceBorrow: sandbox.visitVoiceBorrow}, date = "2026-06-16";
  const page = () => document.getElementById("panel-view");
  const visit = {visit_id: 5, patient_id: 3, patient_name: "合成 三", visit_date: date, kind: "core.other", status: "planned",
    staff_id: 1, staff_name: "合成 一", start_time: "10:00", version: 1, created_at: 123, round_id: null};
  const other = {...visit, visit_id: 6, patient_id: 4, patient_name: "合成 四", staff_id: 2, staff_name: "合成 二"};
  const flow = {steps: [["prepare", "準備"]], initial: "prepare", stage: () => null, after: () => null, next: () => null,
    shown() {}, depart: () => false, saving: () => false, sending: () => null, progressed: () => true};
  let rows, reads;
  const closeAfter = async (answer, unread = false) => {
    rows = [visit, other];
    await run("showDay")(date);
    const start = page().querySelector(".visit-run-start");
    await start.onclick();
    rows = answer; reads = 0;
    await button(page().querySelector(".visit-run"), "閉じる").onclick();
    await settle();
    assert.equal(reads, 1);
    if (!unread) assert.equal(page().querySelector(".day-visits").selectedStaff(), 1, "the staff filter stays as the reader left it");
    return document.activeElement;
  };
  try {
    Object.assign(home, {enabled: true, routes: false, readOnly: false, actor: 1, scope: "all", mode: "visits", notice: null,
      csrf: "synthetic", dayStaff: {actor: 1, key: 1}, modules: {sample: {visitRun: {open: async () => flow}}},
      staff: [{staff_id: 1, name: "合成 一", active: true}, {staff_id: 2, name: "合成 二", active: true}],
      meta: {modules: [{name: "sample"}], qualifications: {}, roles: {}, visit_kinds: {"core.other": "合成の訪問"}, event_kinds: {}}});
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.api = withoutTags(async kind => {
      if (kind === "hc/schedule") {
        reads++;
        // Replacing the rows removes the focused button, and a browser then puts the focus on the page.
        document.activeElement = document.body;
        return {visits: rows, events: []};
      }
      if (kind === "hc/rounds" || kind === "hc/meetings-on") return {items: []};
      return {days: Array.from({length: 7}, (_, i) => ({date: `2026-06-${16 + i}`, planned: 2, done: 0, cancelled: 0}))};
    });
    const row = await closeAfter([visit, other]);
    assert.equal(row, page().querySelector(".day-planned-target"));
    assert.equal(row.dataset.visitId, "5");
    const note = content(await closeAfter([{...visit, version: 2}, other]));
    assert.match(note, /閉じた訪問を現在の一覧で確認できません/);
    assert.doesNotMatch(note, /変更した訪問/, "nothing on this visit was changed by closing it");
    // The day could not be read: that alone is said, not that the visit is missing from it.
    const retry = await closeAfter(null, true);
    assert.equal(retry, button(page().querySelector(".read-problem"), "もう一度読み込む"));
    assert.match(content(page()), /この日の訪問を読み込めませんでした/);
    assert.doesNotMatch(content(page()), /現在の一覧で確認できません/);
  } finally {
    Object.assign(sandbox, previous); Object.assign(home, before); document.activeElement = focused;
  }
}
// A contact saved from a visit's card draws the day again and goes back to that visit, on any date.
async function checkDayAfterVisitContact() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home}, focused = document.activeElement;
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, changeScheduleDay: sandbox.changeScheduleDay}, date = "2026-06-16";
  const page = () => document.getElementById("panel-view");
  const visit = {visit_id: 5, patient_id: 3, patient_name: "合成 三", visit_date: date, kind: "core.other", status: "planned", staff_id: 1,
    staff_name: "合成 一", start_time: "10:00", version: 1, created_at: 123, round_id: null, contact: {state: "none", recorded: false}};
  const called = {...visit, version: 2, contact: {state: "in_progress", recorded: true}};
  let rows;
  const missed = async after => {
    rows = [visit];
    await run("showDay")(date);
    const wrap = page().querySelector(".visit-wrap");
    await button(wrap, "連絡を記録").onclick();
    await settle();
    rows = after;
    await button(wrap.querySelector("form"), "不在").onclick();
    await settle();
    return document.activeElement;
  };
  try {
    Object.assign(home, {enabled: true, routes: false, readOnly: false, actor: 1, scope: "all", mode: "visits", notice: null,
      csrf: "synthetic", dayStaff: {actor: 1, key: 1}, modules: {}, staff: [{staff_id: 1, name: "合成 一", active: true}],
      meta: {modules: [], qualifications: {}, roles: {}, visit_kinds: {"core.other": "合成の訪問"}, event_kinds: {}, contact_purposes: {},
        write_level: "nonclinical_write"}});
    sandbox.api = withoutTags(async kind => {
      if (kind === "hc/schedule") {
        // Replacing the rows removes the focused button, and a browser then puts the focus on the page.
        document.activeElement = document.body;
        return {visits: rows, events: []};
      }
      if (kind === "hc/visits") return {items: [visit]};
      if (kind === "hc/patient-contacts") return {items: [], omitted: 0,
        recipients: [{kind: "patient", id: 3, name: "合成 三", phone: "", hours: "", group: "general"}],
        choices: {channels: {phone: "電話"}, directions: {out: "こちらから", in: "相手から"}, open_results: ["absent", "voicemail", "callback"],
          results: {reached: "伝えた", absent: "不在", voicemail: "留守電", callback: "折り返し待ち"}, decisions: {}}};
      if (kind === "hc/rounds" || kind === "hc/meetings-on") return {items: []};
      return {days: Array.from({length: 7}, (_, i) => ({date: `2026-06-${16 + i}`, planned: 1, done: 0, cancelled: 0}))};
    });
    sandbox.hcPost = async (op, body, {verify}) => {
      assert.deepEqual([op, body.values.result], ["visit-contact.record", "absent"]);
      const answer = {record: {call_id: 1, visits: [called]}};
      assert.ok(verify(answer));
      return answer;
    };
    const row = await missed([called]);
    assert.equal(row, page().querySelector(".day-planned-target"));
    assert.equal(row.dataset.visitId, "5");
    assert.match(content(await missed([{...called, version: 3}])), /連絡を記録した訪問を現在の一覧で確認できません/,
      "a visit changed meanwhile is not called the one this contact changed");
    // A visit called off or moved to another day is no longer on this day: nothing is looked for.
    const asked = [];
    sandbox.changeScheduleDay = (day, options) => {asked.push([day, options.savedTarget?.source, options.savedTarget?.visit.version]);};
    for (const answer of [called, {...called, status: "cancelled"}, {...called, visit_date: "2026-06-18"}]) run("visitContactSaved")(visit, answer);
    assert.deepEqual(asked, [[date, "contact", 2], [date, undefined, undefined], [date, undefined, undefined]]);
  } finally {
    Object.assign(sandbox, previous); Object.assign(home, before); document.activeElement = focused;
  }
}
async function checkVisitCompletionPending() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc");
  const before = {...home}, original = {api: sandbox.api, visitReceipts: sandbox.visitReceipts, visitProposals: sandbox.visitProposals,
    visitVoiceBorrow: sandbox.visitVoiceBorrow, visitWork: sandbox.visitWork,
    reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const host = document.createElement("div");
  document.body.append(host);
  const base = {visit_id: 71, patient_id: 7, visit_date: "2099-04-02", staff_id: 2, version: 3, status: "planned", kind: "core.other"};
  try {
    visitTimesSetup(run);
    home.readOnly = false;
    home.modules = {pharmacy: {visitRun: {open: sandbox.pharmacyVisitRun}}};
    sandbox.visitReceipts = sandbox.visitProposals = () => document.createElement("div");
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.visitWork = () => null;
    const cases = [{closeEarly: true}, {closeEarly: false}, {closeEarly: false, lost: true}, {closeEarly: true, switchActor: true}];
    if (pharmacyLoaded) cases.push({closeEarly: true, pharmacy: true});
    for (const {closeEarly, lost, switchActor, pharmacy} of cases) {
      const sample = pharmacy && require("../../../fixtures/visit_run_reply.json");
      const visit = pharmacy ? {...base, kind: sample.visit.kind, patient_version: sample.visit.patient_version} : base;
      const operation = pharmacy ? "pharmacy/visit-run.finish" : "visit.update";
      home.meta.modules = pharmacy ? [{name: "pharmacy"}] : [];
      sandbox.api = withoutTags(async () => ({...sample, visit, missing: []}));
      const checks = [], posts = [];
      let respond, reads = 0, done = false;
      sandbox.reviewAction = async review => {
        if (review.title === "訪問を実施として記録しますか？") return true;
        checks.push(review.title);
        return closeEarly;
      };
      sandbox.hcPost = async (op, body, {verify}) => {
        posts.push(op);
        await new Promise(resolve => {respond = resolve;});
        const saved = {record: {...visit, ...body.values, version: visit.version + 1}};
        if (pharmacy) saved.record.status = "done";
        if (pharmacy) saved.run = {...sample, visit: saved.record, episode: {version: 5, phase: "visit_finished"}};
        assert.ok(verify(saved));
        done = true;
        if (lost) throw Object.assign(new Error("合成の応答なし"), {code: "outcome_unknown"});
        return saved;
      };
      const start = run("visitRunButton")(visit, () => {
        reads++;
        if (done && (!lost || reads > 1)) host.replaceChildren(document.createElement("div"));
      }, {name: "合成 太郎"});
      host.replaceChildren(start);
      await start.onclick();
      if (!pharmacy) button(host, "訪問中へ").onclick();
      button(host, "訪問を終える").onclick();
      const form = button(host, "実施として記録").closest("form");
      assert.equal(actualField(form, "staff_id").value, "2");
      assert.equal(actualField(form, "actual_start_time").value, "");
      assert.equal(run("hasEditors")(host), false);
      const submit = () => form.onsubmit({preventDefault() {}});
      const pending = submit();
      await settle();
      assert.deepEqual(posts, [operation]);
      await button(host, "閉じる").onclick();
      assert.deepEqual(checks, ["保存結果を確認しています"], "a sent write is protected even with untouched defaults");
      assert.equal(Boolean(host.querySelector(".visit-run")), !closeEarly);
      if (closeEarly) {
        assert.ok(start.disabled || start.hidden, "the same visit cannot be started again while saving");
        await start.onclick();
        assert.equal(host.querySelector(".visit-run"), null);
      } else await submit();
      assert.equal(reads, 0, "a read before the reply can still return a planned visit");
      if (switchActor) home.actor = 3;
      respond();
      await pending;
      await settle();
      if (switchActor) {
        assert.equal(reads, 0, "a late reply must not reopen a different operator's visits");
        assert.doesNotMatch(content(start), /確認中/);
        home.actor = 2;
        continue;
      }
      if (lost) {
        assert.ok(button(host, "画面を更新する"));
        await submit();
        await button(host, "閉じる").onclick();
        assert.equal(reads, 1);
        // Even if a first refresh leaves the old row on screen, the next click can only read.
        await button(host, "訪問予定を更新する").onclick();
      }
      assert.equal(reads, lost ? 2 : 1);
      assert.deepEqual(posts, [operation]);
      assert.equal(host.querySelector(".visit-run-start"), null);
      assert.equal(checks.length, 1, "the saved form must not prompt on its own refresh");
    }
  } finally {
    for (const control of sandbox.editingControls(host)) sandbox.trackEditor(control, false);
    host.remove(); Object.assign(home, before); Object.assign(sandbox, original);
  }
}

// 録音の確認の続き：済んだ訪問の欄を開き、その訪問の会話の文字へ位置を渡す。
async function checkAudioResumeOpensTheStatementOfADoneVisit() {
  const run = code => vm.runInContext(code, sandbox), saved = {visitVoice: sandbox.visitVoice, api: sandbox.api};
  const box = document.createElement("div"), opened = [];
  document.body.append(box);
  const visit = {visit_id: 71, patient_id: 7, visit_date: "2099-04-02", start_time: "10:00", staff_id: 2, staff_name: "合成 二",
    version: 3, status: "done", kind: "core.other", created_at: 123};
  try {
    sandbox.api = withoutTags(async () => ({items: []}));
    sandbox.visitVoice = row => {
      const node = document.createElement("div"), list = document.createElement("section");
      list.className = "visit-transcript";
      list.visitTranscript = {open: async (ref, current) => {opened.push([row.visit_id, ref, current()]); return true;}};
      node.append(list);
      return node;
    };
    const ref = {audio_id: 5, version: 2, segment: 14};
    const draw = target => run("patientVisits")(box, {patient_id: 7, name: "合成 太郎"}, async () => {}, () => true, true, visit.visit_date,
      async () => {}, async () => ({items: [visit], more: false}), target);
    await draw({visit: 71, date: visit.visit_date, audioResume: ref});
    assert.deepEqual(opened, [[71, ref, true]]);
    for (const control of sandbox.editingControls(box)) sandbox.trackEditor(control, false);
    await draw({visit: 71, date: visit.visit_date});
    assert.equal(opened.length, 1, "a visit opened for another reason moves to no statement");
  } finally {
    for (const control of sandbox.editingControls(box)) sandbox.trackEditor(control, false);
    box.remove(); Object.assign(sandbox, saved);
  }
}

// The editor stays open after the save: the row behind it already says 実施, and nothing typed beside it is lost.
async function checkRowAfterVisitDone() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const original = Object.fromEntries(["api", "visitVoiceBorrow", "visitWork", "reviewAction", "hcPost", "visitRunButton"]
    .map(key => [key, sandbox[key]]));
  const host = document.createElement("div"), typing = document.createElement("input"), parts = visitParts();
  document.body.append(host);
  const visit = {visit_id: 71, patient_id: 7, patient_name: "合成 太郎", visit_date: "2099-04-02", start_time: "10:00", staff_id: 2,
    staff_name: "合成 二", version: 3, status: "planned", kind: "core.other", created_at: 123, round_id: null, time_confirmed: 1,
    contact: {state: "confirmed", recorded: true}};
  const flow = {steps: [["followup", "後工程"]], initial: "followup", stage: () => null, after: () => null, next: () => null,
    shown() {}, depart: () => false, saving: () => false, sending: () => null, progressed: () => true, incomplete: () => false,
    bindFinish() {}, completed: () => document.createElement("div"),
    finish: values => ({op: "visit.update", body: {id: 71, expected_version: 3, values}, verify: () => true})};
  try {
    visitTimesSetup(run);
    Object.assign(home, {readOnly: false, scope: "all", modules: {sample: {visitRun: {open: async () => flow}}}});
    home.meta.modules = [{name: "sample"}];
    sandbox.visitWork = () => null;
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    sandbox.api = withoutTags(async () => ({items: []}));
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => ({record: {...visit, ...body.values, contact: undefined, version: 4}});
    let reads = 0;
    const wrap = run("visitMoveWrap")(visit, () => {reads++;}), card = wrap.querySelector(".visit-card");
    host.append(wrap, typing);
    sandbox.trackEditor(typing, true, "合成の入力");
    assert.match(content(card), /予定[\s\S]*連絡済み/);
    await wrap.querySelector(".visit-run-start").onclick();
    const form = button(wrap, "実施として記録").closest("form");
    actualField(form, "actual_start_time").value = "10:05";
    actualField(form, "actual_end_time").value = "10:40";
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.ok(wrap.querySelector(".visit-run"), "what follows the visit stays open");
    assert.equal(wrap.querySelector(".visit-card"), card, "the card itself stays, with the links to it");
    assert.match(content(card), /実施[\s\S]*実際 10:05〜10:40/);
    assert.match(content(card.querySelector(".visit-time")), /予定\s*10:00/);
    assert.doesNotMatch(content(card.querySelector(".visit-body")), /予定|連絡済み/);
    assert.match(card.className, /visit-done/);
    assert.equal(wrap.querySelector(".visit-move-toggle"), null, "a visit that is done is not moved from here");
    assert.ok(sandbox.hasEditors(host) && typing.isConnected);
    assert.equal(reads, 0, "the day is not read under an open editor");
    // Choosing another member of staff draws the rows again from the same visit.
    assert.equal(run("visitMoveWrap")(visit, () => {}).querySelector(".visit-run-start"), null);
    await button(wrap.querySelector(".visit-run"), "閉じる").onclick();
    assert.equal(reads, 1, "closing still reads the day");
    // A row still on screen after closing offers to read again, never to start the visit again.
    assert.doesNotMatch(content(wrap), /訪問を始める/);
    await button(wrap, "訪問予定を更新する").onclick();
    assert.equal(reads, 2);
    // The same in the patient's own list of visits.
    let recorded;
    sandbox.visitRunButton = (row, reload, patient, done) => {recorded = done; return null;};
    const planned = {...visit, status: "planned", version: 3, actual_start_time: null, actual_end_time: null,
      contact: {state: "confirmed", recorded: true}}, box = document.createElement("div");
    await run("patientVisits")(box, {patient_id: 7, name: "合成 太郎"}, async () => {}, () => true, true, planned.visit_date,
      async () => {}, async () => ({items: [planned], more: false, next_visit: {visit_date: planned.visit_date, start_time: "10:00"}}),
      {visit: 71, date: planned.visit_date});
    parts.keep(box);
    const row = box.querySelector(".hc-open"), edit = box.querySelector(".visit-edit");
    assert.match(content(row), /連絡済み[\s\S]*予定/);
    assert.match(content(box.querySelector(".visit-next")), /10:00/);
    const done = {...planned, status: "done", version: 4, actual_start_time: "10:05", actual_end_time: "10:40"};
    sandbox.api = withoutTags(async (route, params) => {
      assert.deepEqual([route, params.patient, params.on], ["hc/visits", 7, planned.visit_date]);
      return {items: [done], more: false, next_visit: {visit_date: "2099-04-09", start_time: "14:30"}};
    });
    await recorded(done);
    assert.match(content(box.querySelector(".visit-next")), /14:30/, "the visit just done is no longer the next one");
    assert.match(content(row), /実際 10:05〜10:40[\s\S]*実施[\s\S]*結果は未記入/);
    assert.doesNotMatch(content(row.children[0]) + content(row.children[1]), /予定|連絡済み/);
    sandbox.api = withoutTags(async () => {throw new Error("synthetic");});
    await recorded(done);
    assert.match(content(box.querySelector(".visit-next")), /確認できませんでした/, "a failed read never keeps the visit just done as the next");
    assert.equal(box.querySelector(".visit-edit"), edit, "the open editor stays");
    assert.deepEqual([planned.status, planned.version], ["planned", 3], "the edit form still refuses to overwrite the later version");
  } finally {
    sandbox.trackEditor(typing, false);
    for (const control of sandbox.editingControls(host)) sandbox.trackEditor(control, false);
    // The patient's list opened the visit with its real recording controls. Release them with the row.
    parts.close();
    host.remove(); Object.assign(home, before); Object.assign(sandbox, original);
  }
}

async function checkVisitActualTimesForm() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const restore = visitTimesSetup(run);
  const person = {patient_id: 4, name: "合成 太郎"};
  const done = {patient_id: 4, visit_id: 17, visit_date: "2026-12-17", start_time: "23:30", staff_id: 2, status: "done",
    kind: "core.other", note: "", version: 3, round_id: null, series_id: null,
    actual_start_time: null, actual_end_time: null, actual_end_next_day: null};
  const posts = [];
  let question = null;
  sandbox.hcPost = async (op, body) => {
    posts.push({op, body: JSON.parse(JSON.stringify(body))});
    return {record: {...done, ...body.values, version: body.expected_version + 1}, warnings: []};
  };
  sandbox.reviewAction = async options => {question = options; return true;};
  try {
    const form = run("patientVisitForm")(person, done, async () => {});
    const start = actualField(form, "actual_start_time"), end = actualField(form, "actual_end_time"), mark = actualField(form, "actual_end_next_day");
    assert.ok(start && end && mark, "a done visit's form has 実際の開始・実際の終了・終了は翌日");
    assert.deepEqual([start.type, end.type, mark.type], ["time", "time", "checkbox"]);
    const group = start.closest(".visit-actual");
    assert.ok(group && !group.hidden, "the actual times show for a done visit");
    assert.match(content(group), /実際の開始[\s\S]*実際の終了[\s\S]*終了は翌日/);
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 1, "a done visit saves with its actual times left empty");
    assert.equal(posts[0].op, "visit.update");
    assert.deepEqual(actualSent(posts[0].body.values), [null, null, null], "empty times are sent as not recorded");
    start.value = "23:40"; end.value = "00:25"; mark.checked = false;
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 1, "an end at or before the start without the next-day mark is not sent");
    const problem = end.closest(".hc-field").querySelector(".field-problem");
    assert.ok(problem, "the reason sits beside 実際の終了");
    assert.match(content(problem), /終了は翌日/);
    assert.equal(end.getAttribute("aria-invalid"), "true");
    start.value = "";
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 1, "an end without its start is not sent");
    assert.match(content(end.closest(".hc-field").querySelector(".field-problem")), /実際の開始/);
    start.value = "23:40"; mark.checked = true;
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 2);
    assert.deepEqual(actualSent(posts[1].body.values), ["23:40", "00:25", 1], "the three fields are sent");
    assert.equal(posts[1].body.expected_version, 4, "the edit carries the version of the first save");
    end.value = "";
    end.listeners.change();
    assert.equal(mark.checked, false, "removing the end also clears the next-day mark");
    end.value = "00:25";
    mark.checked = true;
    const cancel = actualField(form, "status");
    cancel.value = "cancelled";
    cancel.listeners.change({target: cancel});
    assert.equal(group.disabled, true);
    await form.onsubmit({preventDefault() {}});
    cancel.value = "done";
    cancel.listeners.change({target: cancel});
    assert.deepEqual([start.value, end.value, mark.checked], ["", "", false], "a saved cancellation clears the editor");
    // A kind of a module that is switched off has no name here: the visit keeps its code, the screen does not show it.
    const off = {...done, kind: "synthetic.switched_off"}, kinds = actualField(run("patientVisitForm")(person, off, async () => {}), "kind");
    assert.equal(run("kindLabel")(off.kind), "訪問");
    assert.equal(run("kindLabel")(""), "", "no kind is not called a visit");
    assert.equal(kinds.value, off.kind);
    assert.equal(kinds.querySelectorAll("option").find(option => option.value === off.kind).textContent, "訪問（現在の種類）");
    assert.doesNotMatch(content(kinds), /synthetic/);
    // A planned visit takes no actual times until 実施 is chosen.
    const planned = {...done, visit_id: 18, status: "planned", version: 1};
    const other = run("patientVisitForm")(person, planned, async () => {});
    const hidden = actualField(other, "actual_start_time").closest(".visit-actual");
    assert.equal(hidden.hidden, true, "a planned visit's form hides the actual times");
    const status = actualField(other, "status");
    const overnight = actualField(other, "actual_end_next_day"), kind = actualField(other, "kind");
    assert.notEqual(overnight.getAttribute("data-draft-choice"), null);
    const changes = new Map([[status, "done"], [kind, "pharmacy.home_visit"], [overnight, true]]);
    for (const name of ["actual_start_time", "actual_end_time", "actual_end_next_day"]) {
      const rule = actualField(other, name).draftEnabledBy;
      assert.equal(rule.select, status);
      assert.equal(rule.container, hidden);
      assert.equal(rule.allows(changes), true);
    }
    const hc = run("hc");
    hc.meta.done_requires = {"pharmacy.home_visit": ["pharmacist"]};
    hc.meta.write_level = "clinical_confirm";
    assert.equal(other.draftAccept(changes), false, "the restored kind needs its own qualification");
    hc.staff[0].qualifications = ["pharmacist"];
    assert.equal(other.draftAccept(changes), true);
    assert.equal(other.draftAccept(new Map([[overnight, true]])), false, "no actual times on a planned visit");
    assert.equal(hidden.disabled, true, "preflight does not enable the fields");
    status.value = "done"; status.listeners.change({target: status});
    assert.equal(hidden.hidden, false, "choosing 実施 shows them");
    const review = run("reviewPatientVisit");
    question = null;
    await review(person, {...planned, status: "done", actual_start_time: "", actual_end_time: "", actual_end_next_day: false}, planned, other);
    assert.ok(question?.fields.some(([label, value]) => label === "実際の時刻" && value === "未入力"), "the review says 未入力 for empty times");
    question = null;
    await review(person, {...planned, status: "done", actual_start_time: "09:05", actual_end_time: "", actual_end_next_day: false}, planned, other);
    assert.ok(question?.fields.some(([label, value]) => label === "実際の時刻" && value === "実際 09:05〜（終了は未入力）"));
    // The review names the staff's mark in the words the schedule uses for it.
    for (const [mark, words] of [[true, "連絡済み・時刻を固定"], [false, "連絡済みの印を外します"]]) {
      question = null;
      await review(person, {...planned, time_confirmed: mark, status: "done"}, {...planned, time_confirmed: 1}, other);
      assert.equal(question.fields.find(([label]) => label === "時刻の連絡")?.[1], words);
      assert.doesNotMatch(JSON.stringify(question.fields), /時刻連絡済み/);
    }
    const back = {...planned, status: "planned", actual_start_time: "09:05", actual_end_time: "09:40", actual_end_next_day: true};
    assert.equal(await review(person, back, planned, other), true);
    assert.deepEqual(actualSent(back), [null, null, null], "a visit that is not done sends no actual times");
    question = null;
    const withTimes = {...done, actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1};
    await review(person, {...withTimes, status: "cancelled"}, withTimes, other);
    assert.ok(question?.controls.some(node => /実際の時刻（実際 23:40〜翌 00:25）も消えます/.test(content(node))), "leaving 実施 says the times go");
    // Changing only the actual times of a done visit still goes through the review; a note-only edit does not.
    question = null;
    await review(person, {...withTimes, actual_end_time: "00:40"}, withTimes, other);
    assert.ok(question.fields.some(([label, value]) => label === "変更前の実際の時刻" && value === "実際 23:40〜翌 00:25"));
    assert.ok(question?.fields.some(([label, value]) => label === "実際の時刻" && value === "実際 23:40〜翌 00:40"), "a times-only correction is reviewed");
    question = null;
    assert.equal(await review(person, {...withTimes, note: "申し送りだけ"}, withTimes, other), true);
    assert.equal(question, null, "a note-only edit of a done visit skips the review");
    const oldApi = sandbox.api;
    try {
      for (const leaves of [false, true, undefined]) {
        sandbox.api = async (path, params) => {
          assert.equal(path, "hc/visit-move-preview");
          assert.equal(params.as_planned, "1");
          return {preview: withTimes, leaves_round: leaves, warnings: [], warning_token: "reviewed"};
        };
        const member = run("patientVisitForm")(person, {...withTimes, round_id: 4}, async () => {});
        const plannedStatus = actualField(member, "status");
        plannedStatus.value = "planned"; plannedStatus.listeners.change({target: plannedStatus});
        const beforeSend = posts.length;
        await member.onsubmit({preventDefault() {}});
        assert.equal(posts.length, beforeSend + 1);
        assert.equal(posts.at(-1).body.expected_leaves_round, leaves);
        assert.equal(posts.at(-1).body.expected_warning_token, "reviewed");
        assert.equal(Object.hasOwn(posts.at(-1).body.values, "expected_leaves_round"), false);
        assert.equal(question.controls.some(node => content(node).includes("巡回から外れます")), leaves === true);
      }
    } finally {sandbox.api = oldApi;}
  } finally {
    restore(); Object.assign(sandbox, previous);
  }
}
// A control appears only for a change the server's table lists; without tables (an older server) all of them stay.
async function checkVisitStateControls() {
  const run = code => vm.runInContext(code, sandbox), restore = visitTimesSetup(run), home = run("hc"), scope = home.scope;
  const labels = node => node.querySelectorAll("button").map(item => item.textContent);
  const visit = {visit_id: 17, patient_id: 4, patient_name: "合成 太郎", visit_date: "2026-12-17", start_time: "10:00", staff_id: 2,
    status: "planned", kind: "core.other", note: "", version: 3, round_id: null, series_id: null};
  const round = {round_id: 7, version: 3, visits_digest: "a".repeat(64), status: "planned", facility_id: 2, unit_id: 5,
    round_date: "2026-12-17", staff_id: 2, start_time: "10:00", facility_name: "見本ホーム", unit_name: "北棟", note: "", visits: [visit]};
  const item = {suggestion_id: 5, kind: "core.visit_done_from_post", status: "pending", version: 1, patient_version: 1, patient_id: 4,
    patient_name: "合成 太郎", source_current: true, evidence: {post_id: 9, project_id: 3, visit_id: 17, post_date: "2026-12-17"}, visit,
    payload: {op: "visit.update", body: {id: 17, expected_version: 3, values: {status: "done"}}}};
  const draw = (visits, suggestions) => {
    if (visits) home.meta.transitions = {"core.visit": visits, "core.suggestion": suggestions};
    else delete home.meta.transitions;
    const form = run("patientVisitForm")({patient_id: 4, name: "合成 太郎"}, visit, async () => {});
    return {round: labels(run("roundCard")(round)).filter(label => /^巡回を(実施済み|取り消)/.test(label)),
      suggestion: run("suggestionRow")(item, {}, () => true, () => {}, () => {}),
      states: actualField(form, "status").querySelectorAll("option").map(option => option.value)};
  };
  const accept = "変更内容を確認", reject = "不採用の理由を選ぶ", open = {pending: ["adopted", "rejected"], adopted: [], rejected: []};
  try {
    home.scope = "all";
    for (const all of [draw(null), draw({planned: ["done", "cancelled"], done: [], cancelled: []}, open)]) {
      assert.deepEqual([...all.round], ["巡回を実施済みにする", "巡回を取り消す"]);
      assert.ok(button(all.suggestion, accept) && button(all.suggestion, reject));
      assert.deepEqual([...all.states], ["planned", "done", "cancelled"]);
    }
    const stop = draw({planned: ["cancelled"], done: [], cancelled: []}, open);
    assert.deepEqual([...stop.round], ["巡回を取り消す"]);
    assert.deepEqual([...stop.states], ["planned", "cancelled"], "the visit's own state stays selectable");
    assert.equal(button(stop.suggestion, accept), null, "adopting would make a change the visit's table refuses");
    assert.ok(button(stop.suggestion, reject));
    assert.match(content(stop.suggestion), /候補の状態へ変更できません/);
    const closed = draw({planned: ["done"], done: [], cancelled: []}, {pending: [], adopted: [], rejected: []});
    assert.deepEqual([...closed.round], ["巡回を実施済みにする"]);
    assert.equal(button(closed.suggestion, accept), null);
    assert.equal(button(closed.suggestion, reject), null);
  } finally {home.scope = scope; restore();}
}
async function checkVisitSplitHistory() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), before = {...hc}, restore = visitTimesSetup(run);
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, newRequestKey: sandbox.newRequestKey,
    csrfPost: sandbox.csrfPost, navBadgesStale: sandbox.navBadgesStale, visitVoice: sandbox.visitVoice};
  const patient = {patient_id: 4, name: "合成 花子"};
  const visit = {visit_id: 17, patient_id: 4, visit_date: "2026-12-17", kind: "pharmacy.home_visit", status: "done",
    staff_id: 2, version: 3, actual_start_time: "14:00", actual_end_time: "14:30"};
  const carry = {patient_id: 4, from_visit_id: 1, from_visit_date: visit.visit_date, from_visit_version: 2, target_id: 17,
    target_version: 3, order: "earlier", state: "open", body: "使い方を確認", separate_checks: true, carryover_id: 9, carried: 0};
  const rows = ["31", "32"].map(key => ({title: carry.body, source: "carryover", id: "9", key, revision: key,
    scope: {use_id: Number(key)}, multiple: true, order: "earlier", methods: ["self"], reason: "", version: 1}));
  const host = document.createElement("div"), writes = [], reads = [];
  document.body.append(host);
  try {
    Object.assign(hc, {user: {staff_id: 2}, resident: true, readOnly: false, scope: "all", patient: 4, patients: [patient]});
    Object.assign(hc.meta, {modules: [{name: "pharmacy"}], visit_purposes: {a: "合成甲"}, write_level: "clinical_confirm"});
    hc.staff[0].qualifications = ["pharmacy.pharmacist"];
    sandbox.visitVoice = () => document.createElement("div");
    sandbox.navBadgesStale = () => {};
    sandbox.reviewAction = async () => true;
    sandbox.newRequestKey = () => "synthetic-only";
    sandbox.api = async (path, query) => {
      reads.push(path);
      if (path === "hc/visits") return {items: [visit, {...visit, visit_id: 1, carryovers: [{...carry}]}]};
      if (path === "hc/visit-carryovers") return {items: [{...carry}]};
      assert.equal(path, "hc/pharmacy/onsite-checks");
      assert.deepEqual([query.patient, query.visit, query.actor, query.version], [4, 17, 2, 3]);
      return {visit, items: carry.state === "open" ? rows.map(row => ({...row})) : [], missing: []};
    };
    sandbox.csrfPost = async (path, body) => {
      writes.push([path, body.key, body.expected_visit_version, body.values.action]);
      rows.find(r => r.key === body.key).action = "checked";
      if (rows.every(r => r.action === "checked")) carry.state = "checked";
      return {ok: true, data: {record: {patient_id: 4, visit_id: 17, action: "checked", version: 2, carryover_id: 9}}};
    };
    await sandbox.patientVisits(host, patient, () => {}, () => true, true, visit.visit_date, () => {});
    const row = host.querySelector(".hc-open");
    row.onclick({target: row});
    await settle();
    const form = find(host, n => n.classList?.contains("patient-visit-form")), open = "範囲ごとに確認する";
    assert.equal(button(form, "確かめた"), null);
    assert.deepEqual(reads, ["hc/visits", "hc/visit-carryovers"]);
    const entry = button(form, open);
    hc.actor = 3;
    entry.onclick();
    hc.actor = 2;
    visit.version++;
    entry.onclick();
    visit.version--;
    assert.equal(host.querySelector(".onsite-checks"), null);
    entry.onclick();
    await settle();
    const checks = host.querySelector(".onsite-checks");
    assert.equal(checks.closest("form"), null);
    assert.equal(document.activeElement, checks);
    for (const key of ["31", "32"]) {
      const detail = find(checks, n => n.tagName === "summary" && content(n).includes("使用回" + key)).parentNode;
      detail.open = true;
      detail.ontoggle();
      const mode = detail.querySelector('[name="action"]');
      mode.value = "checked";
      mode.onchange();
      detail.querySelector('[name="note"]').value = "本人に確認 " + key;
      await detail.querySelector("form").onsubmit({preventDefault() {}});
      await settle();
      assert.equal(!!button(form, open), key === "31");
      assert.equal(host.querySelectorAll(".onsite-checks").length, 1);
      if (key === "31") {
        const count = reads.length;
        row.onclick({target: row});
        row.onclick({target: row});
        await settle();
        assert.deepEqual(reads.slice(count), ["hc/pharmacy/onsite-checks"]);
        assert.match(content(checks), /使用回32/);
      }
    }
    assert.deepEqual(writes, ["31", "32"].map(key => ["api/hc/pharmacy/onsite.save", key, 3, "checked"]));
    assert.match(content(host.querySelectorAll(".hc-open")[1]), /使い方を確認（確認済み）/);
  } finally {host.remove(); restore(); Object.assign(hc, before); Object.assign(sandbox, saved);}
}

async function checkVisitPurposeHistory() {
  const run = code => vm.runInContext(code, sandbox), restore = visitTimesSetup(run);
  const previous = sandbox.api, home = run("hc"), parts = visitParts();
  const visit = {visit_id: 17, patient_id: 4, visit_date: "2026-12-17", kind: "pharmacy.home_visit", status: "done",
    staff_id: 2, version: 1, note: "合成の旧メモ", carryovers: [{body: "合成の次回", state: "open", carried: 1}]};
  try {
    Object.assign(home.meta, {modules: [{name: "pharmacy"}], visit_purposes: {a: "合成甲", b: "合成乙", c: "合成丙", d: "合成丁"},
      urgent_kinds: [visit.kind], done_requires: {[visit.kind]: ["pharmacy.pharmacist"]}});
    sandbox.api = async () => ({items: [{patient_id: 4, from_visit_id: 1, from_visit_date: "2026-12-16",
      from_visit_version: 2, target_id: 17, target_version: 1, order: "earlier", state: "open", body: "合成候補",
      carried: 0, carryover_id: 71, version: 3, recheck: true,
      marks: [{action: "carried", visit_id: 17, recheck: "corrected"}, {action: "checked", visit_id: 17, recheck: "corrected"}]}]});
    const form = run("patientVisitForm")({patient_id: 4, name: "合成 花子"}, visit, async () => {});
    await settle();
    const boxes = form.querySelectorAll('[name="visit_purpose"]');
    const toggle = i => {
      boxes[i].checked = !boxes[i].checked;
      boxes[i].dispatchEvent(new StubEvent("change", {bubbles: true}));
    };
    toggle(2); toggle(0); toggle(1);
    assert.equal(boxes[3].disabled, true);
    assert.equal(actualField(form, "purposes").value, '["c","a","b"]');
    toggle(2);
    assert.equal(boxes[3].disabled, false);
    assert.match(content(form), /主な目的 合成甲/);
    button(form, "目的の一言に追加").onclick();
    assert.equal(actualField(form, "purpose_note").value, "合成候補");
    const savedScope = home.scope, savedApi = sandbox.api;
    try {
      home.scope = "all";
      sandbox.api = async route => {
        assert.equal(route, "hc/sheet-timeline");
        return {patient: {patient_id: 4}, mcs: {kind: "patient_room", project_id: 21},
          timeline: {project_id: 21, items: [{project_id: 21, message_id: 77, body_text: "合成のきっかけ", posted_at_ts: 1}]}};
      };
      const cause = actualField(form, "cause");
      cause.value = "core.cause.mcs_post";
      cause.dispatchEvent(new StubEvent("change", {bubbles: true}));
      await button(form, "投稿を選ぶ").onclick();
      form.querySelector(".sheet-post").onclick();
      assert.equal(actualField(form, "cause_ref").value, "mcs:21:77");
      assert.doesNotMatch(content(form), /合成のきっかけ/);
      button(form, "投稿を外す").onclick();
      assert.equal(actualField(form, "cause_ref").value, "");
    } finally {home.scope = savedScope; sandbox.api = savedApi;}
    actualField(form, "cause_ref").value = "visit:1";
    actualField(form, "cause").value = "";
    actualField(form, "cause").dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(actualField(form, "cause_ref").value, "");
    const handlers = {hcPost: sandbox.hcPost, fail: sandbox.fail, newRequestKey: sandbox.newRequestKey};
    try {
      sandbox.hcPost = async (op, body, options) => {
        assert.equal(op, "visit_carryover.mark");
        assert.deepEqual({...body}, {carryover: 71, action: "carried", expected_version: 3, expected_source_version: 2,
          visit: 17, expected_visit_version: 1});
        const mark = {action: body.action, visit_id: body.visit, mark_id: 3, actor: home.actor, carryover_id: 71,
          source_version: 2, visit_version: 1};
        assert.ok(options.verify({mark}));
        assert.ok(!options.verify({mark: {...mark, source_version: 1}}));
        return {mark};
      };
      assert.match(content(form), /実績を再確認/);
      await button(form, "持ち越す").onclick();
      assert.equal(button(form, "持ち越す"), null);
      assert.match(content(form), /持ち越し1回/);
      assert.doesNotMatch(content(form), /実績を再確認/);
      const sends = [], saved = [];
      home.meta.request_key_ops = ["visit_carryover.add"];
      sandbox.newRequestKey = () => "synthetic-request-" + sends.length;
      sandbox.fail = error => assert.equal(error.code, "outcome_unknown");
      sandbox.hcPost = async (_, body) => {
        sends.push({...body});
        if (sends.length === 1) throw Object.assign(new Error("synthetic"), {code: "outcome_unknown"});
        return {carryover: {from_visit_id: visit.visit_id, body: body.body}};
      };
      const add = run("nextCarryoverForm")(visit, item => saved.push(item));
      add.querySelector("input").value = "合成の再送";
      await add.onsubmit({preventDefault() {}});
      assert.ok(button(add, "同じ申し送りを再送"));
      await add.onsubmit({preventDefault() {}});
      assert.equal(sends[0].request_key, "synthetic-request-0");
      assert.deepEqual(sends[0], sends[1]);
      assert.equal(saved.length, 1);
      const actor = home.actor;
      try {
        sends.length = 0;
        add.querySelector("input").value = "合成の再送を停止";
        await add.onsubmit({preventDefault() {}});
        home.actor = actor === 1 ? 2 : 1;
        await add.onsubmit({preventDefault() {}});
        assert.equal(sends.length, 1);
        assert.equal(saved.length, 1);
        assert.equal(add.querySelector("input").value, "");
        assert.match(content(add), /画面を更新して/);
      } finally {home.actor = actor;}
    } finally {Object.assign(sandbox, handlers);}
    assert.ok(button(form, "確かめた"));
    const box = run('el("div")');
    let missing, requested;
    await run("patientVisits")(box, {patient_id: 4}, async () => {}, () => true, true, "",
      async (_box, _date, selected) => {missing = selected;}, async (route, params) => {
        if (route.endsWith("visit-marks")) {requested = params.visits; throw new Error("synthetic");}
        return {items: [visit, {...visit, visit_id: 18, purposes: ["b"], outcome: "合成の結果"},
          {...visit, visit_id: 19, kind: "core.other"},
          {...visit, visit_id: 20, status: "cancelled", carryovers: [
            {from_visit_id: 20, body: "合成の取消", state: "open", carried: 0}]}], next_visit: null};
      });
    assert.equal(requested, "17,18");
    assert.equal(content(box).match(/印を確認できませんでした/g).length, 2);
    assert.match(content(box), /要請日は未記入/);
    assert.match(content(box), /目的は未記入/);
    assert.match(content(box), /要請の内容は未記入/);
    assert.match(content(box), /合成乙.*合成の結果.*合成の次回/s);
    assert.match(content(box), /印を確認できませんでした/);
    const cancelled = box.querySelectorAll(".hc-open").at(-1);
    cancelled.onclick({target: cancelled});
    parts.keep(box);
    assert.ok(button(box, "取り下げる"));
    assert.equal(button(box, "申し送りを追加"), null);
    const filter = button(box, "印が欠けている訪問だけ");
    assert.equal(filter.getAttribute("aria-pressed"), "false");
    await filter.onclick();
    assert.equal(missing, true);
    assert.match(content(run("visitHistoryMarks")({record: "confirmed", report: "draft", provided: "none"})),
      /記録 確定.*報告 下書き.*提供 記録が見つからない/s);
  } finally {
    run("changedEditors.clear(); syncUnloadGuard()"); // the edited visit form was never saved
    sandbox.api = previous;
    restore();
    parts.close();
  }
}

async function checkVisitActualTimesDisplay() {
  const run = code => vm.runInContext(code, sandbox);
  const restore = visitTimesSetup(run);
  const base = {patient_id: 3, patient_name: "合成 三", visit_id: 11, visit_date: "2026-12-17", kind: "core.other",
    status: "done", staff_id: 2, staff_name: "合成 二", start_time: "23:30", version: 2, note: ""};
  const card = values => content(sandbox.visitCard({...base, ...values}));
  try {
    assert.match(card({actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1}), /実際 23:40〜翌 00:25/);
    const sameDay = card({actual_start_time: "09:05", actual_end_time: "09:40", actual_end_next_day: 0});
    assert.match(sameDay, /実際 09:05〜09:40/); assert.doesNotMatch(sameDay, /翌/);
    assert.match(card({actual_start_time: "09:05", actual_end_time: null, actual_end_next_day: null}), /実際 09:05〜（終了は未入力）/);
    assert.doesNotMatch(card({actual_start_time: null, actual_end_time: null, actual_end_next_day: null}), /実際/, "nothing is shown without input");
    assert.doesNotMatch(card({}), /実際/, "an older server without the fields shows nothing");
    const box = run('el("div")');
    const items = [{...base, visit_id: 21, actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1},
      {...base, visit_id: 22, actual_start_time: null, actual_end_time: null, actual_end_next_day: null}];
    assert.match(card(items[0]), /予定\s*23:30[\s\S]*実際 23:40〜翌 00:25/);
    const grid = sandbox.timeGrid(base.visit_date, items, [], []);
    const slots = grid.querySelectorAll(".time-grid-visit");
    assert.match(content(slots[0]), /予定 23:30[\s\S]*実際 23:40〜翌 00:25/);
    assert.doesNotMatch(content(slots[1]), /実際|予定 23:30/);
    assert.match(content(sandbox.visitItem(items[0])), /予定 23:30[\s\S]*実際 23:40〜翌 00:25/);
    assert.doesNotMatch(content(sandbox.visitItem(items[1])), /実際|予定 23:30/);
    const withoutPlan = content(sandbox.visitItem({...items[0], start_time: null}));
    assert.match(withoutPlan, /実際 23:40〜翌 00:25/);
    assert.doesNotMatch(withoutPlan, /予定/);
    await run("patientVisits")(box, {patient_id: 3, name: "合成 三"}, async () => {}, () => true, true, "", async () => {},
      async () => ({items, more: false, next_visit: null}));
    const toggles = box.querySelectorAll(".hc-toggle");
    assert.equal(toggles.length, 2);
    assert.match(content(toggles[0]), /実際 23:40〜翌 00:25/, "the patient's visit list shows the actual times");
    assert.doesNotMatch(content(toggles[1]), /実際/);
    // The flag is per appointment, even when two rows belong to the same person on the same day.
    const planned = {...base, status: "planned", time_confirmed: 1};
    const rows = [planned, {...planned, time_confirmed: 0}, {...planned, start_time: null},
      {...planned, status: "done"}, {...planned, status: "cancelled"}].map((row, i) => ({...row, visit_id: 31 + i}));
    await run("patientVisits")(box, {patient_id: 3, name: "合成 三"}, async () => {}, () => true, true, "", async () => {},
      async () => ({items: rows, more: false, next_visit: null}));
    const listed = box.querySelectorAll(".hc-toggle");
    assert.equal(listed.length, rows.length);
    rows.forEach((row, i) => {
      for (const node of [listed[i], sandbox.visitItem(row), sandbox.visitCard(row)]) {
        assert.equal(content(node).match(/時刻連絡済み/g)?.length || 0, i === 0 ? 1 : 0);
      }
    });
  } finally {restore();}
}
async function checkVisitTargetReads() {
  const run = code => vm.runInContext(code, sandbox);
  const hc = run("hc"), before = {...hc}, api = sandbox.api, focus = document.activeElement;
  const patient = {patient_id: 4, name: "合成 太郎", status: "active"};
  const date = "2026-12-17", reads = [], parts = visitParts();
  const visit = {visit_id: 30, patient_id: 4, visit_date: date, start_time: "09:00", kind: "core.other",
    status: "planned", staff_id: 2, version: 1, note: ""};
  const page = {items: [visit], more: false, next_visit: null};
  const open = async target => {
    await run("showHcPatient")(4, "visits", target);
    await hc.page.querySelector(".card").registerReady;
    parts.keep(hc.page.querySelector(".card"));
    return hc.page.querySelector(".hc-toggle");
  };
  try {
    visitTimesSetup(run);
    Object.assign(hc, {mode: "patients", patientView: "unified", scope: "mine", scopeResolved: {patients: [4], projects: []}});
    sandbox.api = async (route, params) => {
      if (route === "hc/patient" || route === "hc/visits") reads.push([route, {...params}]);
      if (route === "hc/patient") return params.visits === "1"
        ? {patient, register: {visits: {params: {patient: "4", actor: "2"}, data: page}}} : {patient};
      return route === "hc/visits" ? page : {items: []};
    };
    for (const target of [undefined, {date}]) {
      assert.equal((await open(target)).getAttribute("aria-expanded"), "false");
      assert.deepEqual(reads.splice(0), [["hc/patient", {patient: 4, visits: "1", actor: 2}]], "reuse the ordinary history page");
    }
    assert.equal((await open({visit: 30, date})).getAttribute("aria-expanded"), "true");
    assert.deepEqual(reads.splice(0), [["hc/patient", {patient: 4}], ["hc/visits", {patient: 4, on: date, actor: 2}]]);
    await button(hc.page.querySelector(".visit-history-filter"), "すべて").onclick();
    assert.deepEqual(reads.splice(0), [["hc/visits", {patient: 4, on: "", actor: 2}]], "clearing the day reads the complete list");
    hc.meta.modules = [{name: "synthetic"}];
    hc.modules = {synthetic: {patientTab: {key: "synthetic", label: "合成", render: () => sandbox.el("div")}}};
    const work = {patient: 4, visit: 30, back: {date, created: 123}, prescription: 23, current: sandbox.careScopeGuard()};
    for (const created of [123, 124]) {
      visit.created_at = created;
      await sandbox.showHcPatient(4, "synthetic", "", null, null, work);
      await button(run('$("heading-actions")'), "訪問・業務").onclick();
      await hc.page.querySelector(".card").registerReady;
      parts.keep(hc.page.querySelector(".card"));
      assert.equal(hc.page.querySelector(".hc-toggle").getAttribute("aria-expanded"), String(created === 123));
      assert.deepEqual(reads.splice(0).at(-1), ["hc/visits", {patient: 4, on: date, actor: 2}]);
    }
    await run("showHcPatient")(5, "visits", {visit: 30, date});
    assert.deepEqual(reads, [], "a shortcut cannot read a patient outside the chosen scope");
  } finally {
    run("stopPatientReads()");
    sandbox.api = api;
    Object.assign(hc, before);
    document.activeElement = focus;
    parts.close();
  }
}

// Two rows that carry the same visit ID (never expected) land on the first, not the last.
async function checkVisitTargetFirstRow() {
  const run = code => vm.runInContext(code, sandbox);
  const restore = visitTimesSetup(run), parts = visitParts();
  const row = time => ({visit_id: 30, patient_id: 4, visit_date: "2026-12-17", start_time: time, kind: "core.other",
    status: "planned", staff_id: 2, version: 1, note: ""});
  try {
    const box = run('el("div")');
    await run("patientVisits")(box, {patient_id: 4, name: "合成 太郎"}, async () => {}, () => true, true, "2026-12-17",
      async () => {}, async () => ({items: [row("09:00"), row("15:00")], more: false, next_visit: null}),
      {visit: 30, date: "2026-12-17"});
    parts.keep(box);
    const toggles = box.querySelectorAll(".hc-toggle");
    assert.equal(toggles.length, 2);
    assert.equal(toggles[0].getAttribute("aria-expanded"), "true", "the first row with the visit's ID opens");
    assert.equal(toggles[1].getAttribute("aria-expanded"), "false", "a repeated row stays closed");
    assert.equal(document.activeElement, toggles[0]);
  } finally {restore(); parts.close();}
}
async function checkScheduleFromOrder() {
  const run = code => vm.runInContext(code, sandbox), model = run("hc"), prior = {...model};
  const previous = {patientVisitForm: sandbox.patientVisitForm, loadHcPatients: sandbox.loadHcPatients,
    setScreen: sandbox.setScreen};
  const host = document.createElement("div"), parts = visitParts();
  document.body.append(host);
  try {
    visitTimesSetup(run);
    Object.assign(model, {scope: "all", readOnly: false, patient: 4});
    model.meta = {...model.meta, visit_cause_targets: {
      "pharmacy/prescription": {label: "処方", causes: ["core.cause.rx_change"]}}};
    let save, update, destination, saveOptions;
    const updates = [];
    model.meta.modules = [{name: "pharmacy"}];
    model.modules = {pharmacy: {visitWork: {patientFlow: sandbox.pharmacyPatientFlow, supportsFlow: sandbox.pharmacyWorkVisit,
      visitFlow: sandbox.pharmacyVisitFlow, marks: () => null, control: () => null,
      updatedVisit: (...args) => {updates.push("pharmacy"); return sandbox.pharmacyVisitUpdated(...args);}},
      causeTargets: {prescription: {fromWorkTarget: (patient, target) => target?.patient === patient &&
        Number.isSafeInteger(target.prescriptionVersion) ?
        {id: target.prescription, version: target.prescriptionVersion, cause: "core.cause.rx_change"} : null}}},
      nursing: {visitWork: {updatedVisit: () => {updates.push("nursing"); return false;}}}};
    sandbox.loadHcPatients = async () => {};
    sandbox.setScreen = (screen, options) => {destination = {screen, ...options};};
    sandbox.patientVisitForm = (patient, record, saved, date, options) => {
      if (!record) {
        save = saved;
        saveOptions = options;
      } else update = saved;
      return document.createElement("form");
    };
    const created = {patient_id: 4, visit_id: 19, visit_date: "2026-12-17", kind: "pharmacy.home_visit",
      start_time: "13:00", status: "planned", version: 1, created_at: 125};
    const moved = {...created, visit_date: "2026-12-18", start_time: "15:45", version: 2, staff_id: 2};
    for (const [standalone, transfer] of [[false, false], [true, false], [false, true], [true, true]]) {
      model.meta.modules = transfer ? [{name: "pharmacy"}, {name: "nursing"}] : [{name: "pharmacy"}];
      const turn = sandbox.careScopeGuard();
      const back = {screen: "visits", patientId: 4, visitId: 19, date: created.visit_date, staff: 2, created: 125, current: turn};
      turn.workTarget = {patient: 4, visit: 19, prescription: 23, order: 9, time: created.start_time, back, current: turn};
      let latest = created;
      const read = async (route, params) => ({items: !params.on || params.on === latest.visit_date ? [latest] : []});
      const section = sandbox.patientVisitSection({patient_id: 4, name: "合成 四"}, turn, "訪問", read,
        {visit: 19, date: created.visit_date, created: 125}, standalone);
      host.replaceChildren(section.card);
      if (!standalone) {
        const card = sandbox.el("section", null, "card", sandbox.el("h3", "処方"));
        host.prepend(card);
        sandbox.pharmacyRegisterFlow(card, 4, turn, "prescriptions");
      }
      await section.card.registerReady;
      parts.keep(section.card);
      const menu = () => host.querySelector(".pharmacy-flow");
      assert.match(content(menu()), /13:00/);
      for (const mismatch of [{created_at: 126}, {patient_id: 7}, {visit_id: 18}]) {
        await update({...moved, ...mismatch});
        assert.match(content(menu()), /13:00/);
      }
      latest = moved;
      updates.length = 0;
      await update(moved);
      assert.deepEqual(updates, ["pharmacy"], "a change within the same profession runs its handler once");
      parts.keep(section.card);
      assert.match(content(menu()), /12\/18.*15:45/);
      assert.equal(section.card.querySelector(".visit-history-date").querySelector("input").value, moved.visit_date);
      button(menu(), "調剤").click();
      assert.equal(destination.workTarget.back.date, moved.visit_date);
      assert.equal(destination.workTarget.back.staff, 2);
      assert.equal(destination.workTarget.order, 9);
      latest = {...moved, staff_id: 3, version: 3};
      await update(latest);
      parts.keep(section.card);
      assert.equal(turn.workTarget.back.staff, "all");
      latest = {...latest, version: 4, ...transfer ?
        {kind: "nursing.home_visit", visit_date: "2026-12-19", start_time: "16:30"} : {status: "cancelled"}};
      updates.length = 0;
      await update(latest);
      parts.keep(section.card);
      assert.deepEqual(updates, transfer ? ["pharmacy", "nursing"] : ["pharmacy"]);
      assert.equal(section.card.querySelector(".visit-history-date").querySelector("input").value, latest.visit_date);
      assert.equal(turn.workTarget.visit, undefined);
      assert.equal(turn.workTarget.order, undefined);
      assert.doesNotMatch(content(menu()), /訪問ID 19|指図 9/);
      assert.match(content(menu()), /処方ID 23/);
    }
    model.meta.modules = [{name: "pharmacy"}];
    for (const variation of [{created_at: 126}, {patient_id: 5}, {status: "cancelled"}, {}]) {
      const current = sandbox.careScopeGuard();
      current.workTarget = {patient: 4, prescription: 23, prescriptionVersion: 7, order: 9, current};
      const read = async (route, params) => ({items: params.on ? [{...created, ...variation}] : []});
      const {card} = sandbox.patientVisitSection({patient_id: 4, name: "合成 四"}, current, "訪問・業務", read, "", true);
      host.replaceChildren(card);
      await card.registerReady;
      button(card, "＋ 訪問を予定する").click();
      assert.equal(saveOptions?.defaults?.cause, "core.cause.rx_change");
      assert.equal(saveOptions?.defaults?.cause_ref, "record:pharmacy/prescription/23/7");
      await save(created);
      parts.keep(card);
      const flow = card.querySelector(".pharmacy-flow");
      button(flow, "調剤").click();
      assert.equal(destination.screen, "pharmacy.dispensing");
      assert.equal(destination.workTarget.order, 9);
      assert.equal(destination.prescription, 23);
      if (Object.keys(variation).length) {
        assert.equal(destination.workTarget.visit, undefined);
      } else {
        assert.equal(destination.workTarget.visit, 19);
        assert.equal(destination.workTarget.sourceOnly, true);
        assert.match(content(flow), /移動元の訪問ID 19/);
      }
    }
    const current = sandbox.careScopeGuard();
    current.workTarget = {patient: 4, prescription: 23, order: 9, current};
    const items = [created, {...created, visit_id: 20, start_time: "14:00"}];
    const {card} = sandbox.patientVisitSection({patient_id: 4, name: "合成 四"}, current, "訪問", async () => ({items}));
    host.replaceChildren(card);
    await card.registerReady;
    const rows = card.querySelectorAll(".hc-open");
    rows[0].onclick({target: rows[0]});
    parts.keep(card);
    const editor = card.querySelector(".visit-edit");
    assert.match(content(editor.querySelector(".pharmacy-flow")), /処方ID 23/);
    sandbox.pharmacySelectWork(current, {patient: 4, prescription: 24, current});
    rows[1].onclick({target: rows[1]});
    parts.keep(card);
    assert.equal(card.querySelector(".visit-edit"), editor, "selection changes preserve open visit editors");
    const menus = card.querySelectorAll(".pharmacy-flow");
    assert.equal(menus.length, 2);
    for (const [index, menu] of menus.entries()) {
      assert.match(content(menu), /処方ID 24/);
      button(menu, "調剤").click();
      assert.equal(destination.prescription, 24);
      assert.equal(destination.workTarget.visit, items[index].visit_id);
      assert.equal(destination.workTarget.order, undefined);
    }
    sandbox.pharmacySelectWork(current, {patient: 4, current});
    for (const menu of card.querySelectorAll(".pharmacy-flow")) assert.doesNotMatch(content(menu), /処方ID|指図/);
  } finally {
    host.remove();
    Object.assign(sandbox, previous);
    Object.assign(model, prior);
    parts.close();
  }
}

async function checkRecordFromSchedule() {
  const run = code => vm.runInContext(code, sandbox), model = run("hc"), prior = {...model}, api = sandbox.api;
  const {hcPost, reviewAction} = sandbox;
  const visit = {patient_id: 4, visit_id: 41, visit_date: "2026-12-17", kind: "pharmacy.home_visit",
    status: "done", created_at: 123, version: 2, start_time: "11:00"};
  const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 1000]));
  const host = document.createElement("div"), parts = visitParts();
  document.body.append(host);
  try {
    visitTimesSetup(run);
    Object.assign(model, {readOnly: false, scope: "all", patient: 4});
    model.meta.write_level = "clinical_draft";
    let current = sandbox.careScopeGuard();
    current.workTarget = {patient: 4, visit: 41, section: "records", back: {date: visit.visit_date, created: 123}, current};
    const open = async () => {
      const card = sandbox.pharmacyVisitRecords(4, current, async () => ({records: [], limits}), () => {});
      host.replaceChildren(card);
      await card.registerReady;
      await settle();
      return button(card, "この訪問の記録を書く");
    };
    for (const changed of [{patient_id: 5}, {visit_id: 42}, {visit_date: "2026-12-18"}, {created_at: 124}, {status: "cancelled"}]) {
      sandbox.api = async () => ({items: [{...visit, ...changed}]});
      assert.equal((await open()).disabled, true);
      assert.match(content(host), /選んだ訪問を確認できません/);
    }
    // The picker, actual times and saved memo read visits. The conversation has a separate request.
    const reads = [];
    const visitRead = id => ["hc/visits", {patient: 4, visit: id}];
    const transcriptRead = id => ["hc/transcript", {patient: 4, visit: id}];
    const dayRead = ["hc/visits", {patient: 4, on: visit.visit_date, offset: 0}];
    const board = (selected, day) => async (route, params) => {
      reads.push([route, {...params}]);
      if (route === "hc/transcript") return {patient_id: 4, visit_id: selected.visit_id, recordings: []};
      if (route !== "hc/visits") throw new Error(`unexpected ${route}`);
      return {items: params.visit ? day.filter(row => row.visit_id === params.visit) : day};
    };
    sandbox.api = board(visit, [visit, {...visit, visit_id: 42}, {...visit, visit_id: 43, status: "cancelled"}]);
    const start = await open();
    assert.equal(start.disabled, false);
    assert.deepEqual(reads.splice(0), [visitRead(41)]);
    const filter = host.querySelector(".visit-choice-filter");
    assert.equal(filter.hidden, true);
    start.click();
    parts.keep(host.querySelector(".pharmacy-note-form"));
    assert.ok(host.querySelector('[name="patient_specific"]'));
    const index = host.querySelector(".visit-record-index");
    for (const [title, items] of run("PHARMACY_RECORD_GROUPS")) {
      button(index, title).click();
      assert.equal(document.activeElement.name, items[0][0]);
    }
    button(index, "確認ボタンへ").click();
    assert.equal(document.activeElement, button(host, "下書きを確認"));
    await button(host, "訪問を選び直す").onclick();
    await settle();
    assert.equal(filter.hidden, false);
    assert.equal(host.querySelector('[name="visit_id"]').children.length, 3);
    assert.deepEqual(reads.splice(0), [visitRead(41), visitRead(41), transcriptRead(41), dayRead]);
    const second = {...visit, visit_id: 42, created_at: 127, actual_start_time: null};
    sandbox.api = board(second, [visit, second]);
    sandbox.reviewAction = async () => true;
    for (const [created, interrupt, mismatch] of [[126, false], [127, false], [127, true], [127, "changed"],
      [127, false, {record_id: 15}], [127, true, {version: 2}], [127, true, {visit_status: "cancelled"}]]) {
      const turn = sandbox.careScopeGuard();
      turn.workTarget = {...current.workTarget, prescription: 7, order: 9, current: turn};
      const records = [], writes = [];
      let offline = false;
      const read = async path => {
        if (path === "hc/pharmacy/visit-records") {
          if (offline) throw new Error("合成の読込失敗");
          return {records, limits};
        }
        return {reports: [{patient_id: 4, visit_id: 42, visit_created_at: 127, visit_date: second.visit_date,
          report_id: 81, record_id: 13, status: "draft", recipient_kind: "physician"}], kinds: {physician: "医師"}};
      };
      const [notes, reports] = sandbox.pharmacyFollowup(4, turn, null, read);
      const history = sandbox.rxHistory(4, turn, null, async () => ({items: []}));
      host.replaceChildren(notes, reports, history);
      await Promise.all([notes.registerReady, reports.registerReady]);
      await settle();
      await button(notes, "別の訪問を選ぶ").onclick();
      const picker = notes.querySelector('[name="visit_id"]');
      picker.value = "42";
      picker.onchange();
      button(notes, "この訪問の記録を書く").click();
      const form = parts.keep(notes.querySelector("form"));
      assert.equal(turn.workTarget.visit, 41);
      assert.deepEqual(reads.splice(0), [visitRead(41), dayRead, visitRead(42), transcriptRead(42)]);
      sandbox.hcPost = async (op, body) => {
        writes.push([op, body.values.patient_id, body.values.visit_id, body.expected_visit_version]);
        const record = {...second, status: "draft", visit_kind: second.kind, visit_status: "done",
          record_id: 13, version: 1, visit_created_at: created};
        records.push({...record, start_time: "16:45", ...mismatch});
        offline = Boolean(interrupt);
        return {record, warnings: []};
      };
      form.querySelector('[name="patient_specific"]').value = "合成の記録";
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.deepEqual(writes, [["pharmacy/visit-record.create", 4, 42, 2]]);
      assert.equal(records.length, 1);
      assert.match(content(form), /この訪問に保存済みのメモは見つかりません/);
      if (interrupt) {
        assert.equal(turn.workTarget.visit, 41);
        offline = false;
        if (interrupt === "changed") sandbox.pharmacySelectWork(turn, {...turn.workTarget, prescription: 8, order: null});
        await button(notes, "もう一度読み込む").onclick();
        await settle();
        assert.equal(records.length, 1);
        if (interrupt === "changed") {
          assert.deepEqual(reads.splice(0), [visitRead(41)]);
          assert.equal(turn.workTarget.prescription, 8);
          assert.equal(turn.workTarget.visit, 41);
          assert.ok(!notes.querySelector(".pharmacy-entry").open);
          continue;
        }
      }
      if (mismatch || created !== second.created_at) {
        assert.equal(turn.workTarget.visit, 41);
        assert.match(content(notes), mismatch?.visit_status ? /記録を保存しました。この訪問は取消済みです/ : /記録を照合できませんでした/);
        assert.ok(!notes.querySelector(".pharmacy-entry").open);
        continue;
      }
      assert.equal(turn.workTarget.visit, 42);
      assert.equal(turn.workTarget.time, "16:45", "use the latest visit time after re-reading the saved record");
      assert.equal(turn.workTarget.prescription, undefined);
      assert.equal(turn.workTarget.order, undefined);
      assert.equal(notes.querySelector(".pharmacy-selected").querySelector(".pharmacy-entry").open, true);
      assert.ok(document.activeElement === notes.querySelector(".pharmacy-selected").querySelector("summary"),
        "saving a record leaves the heading focused until the operator opens reports");
      for (const card of [notes, reports, history]) {
        assert.match(content(card.querySelector(".pharmacy-flow")), /訪問ID 42/);
        assert.doesNotMatch(content(card.querySelector(".pharmacy-flow")), /訪問ID 41|処方ID 7|指図 9/);
      }
      // The shortcut must resolve the new visit at click time, not the visit used to render the card.
      const {setScreen} = sandbox;
      const calls = [];
      try {
        sandbox.setScreen = (screen, options) => calls.push({screen, ...options});
        button(reports, "報告書を開く").click();
      } finally {sandbox.setScreen = setScreen;}
      assert.equal(calls.length, 1);
      assert.equal(calls[0].section, "reports");
      assert.equal(calls[0].workTarget.visit, 42);
      assert.equal(calls[0].workTarget.created, second.created_at);
      const reportTurn = Object.assign(sandbox.careScopeGuard(), {workTarget: calls[0].workTarget});
      const [, page] = sandbox.pharmacyFollowup(4, reportTurn, null, read);
      host.replaceChildren(page);
      await page.registerReady;
      assert.match(content(page.querySelector(".pharmacy-selected")), /報告 81/);
    }
    assert.deepEqual(reads, []);
    // Opening an existing entry, then editing or confirming it, also changes the working visit.
    model.meta.write_level = "clinical_confirm";
    model.staff[0].qualifications = ["pharmacy.pharmacist"];
    const selectedTarget = current.workTarget;
    current = sandbox.careScopeGuard();
    current.workTarget = {...selectedTarget, current};
    for (const confirm of [false, true]) {
      const turn = sandbox.careScopeGuard();
      turn.workTarget = {...current.workTarget, order: 9, prescription: 7, current: turn};
      const draft = row => ({patient_id: 4, visit_id: row.visit_id, visit_date: row.visit_date,
        visit_created_at: row.created_at, visit_version: row.version, visit_kind: row.kind, visit_status: row.status,
        record_id: row.visit_id + 100, created_at: 999, version: 1, status: "draft", patient_specific: "合成"});
      const records = [draft(visit), draft(second)], writes = [];
      sandbox.api = board(second, [second]);
      sandbox.hcPost = async (op, body) => {
        writes.push([op, body.id]);
        records[1] = {...records[1], ...body.values, status: confirm ? "confirmed" : "draft", version: 2};
        return {record: records[1]};
      };
      const notes = sandbox.pharmacyVisitRecords(4, turn, async () => ({records, limits}), () => {});
      host.replaceChildren(notes);
      await notes.registerReady;
      const other = notes.querySelector(".pharmacy-notes").querySelector(".pharmacy-entry");
      other.open = true;
      other.ontoggle();
      if (confirm) await button(other, "記録を確定する").onclick();
      else {
        button(other, "下書きを編集").click();
        const form = parts.keep(other.querySelector("form"));
        await settle();
        form.querySelector('[name="patient_specific"]').value = "合成の追記";
        await form.onsubmit({preventDefault() {}});
      }
      await settle();
      assert.deepEqual(writes, [[confirm ? "pharmacy/visit-record.confirm" : "pharmacy/visit-record.update", 142]]);
      assert.deepEqual(reads.splice(0), confirm ? [] : [visitRead(42), transcriptRead(42)]);
      assert.equal(records[1].version, 2);
      assert.equal(turn.workTarget.visit, 42);
      assert.equal(turn.workTarget.created, second.created_at);
      assert.equal(turn.workTarget.order, undefined);
      assert.match(content(notes.querySelector(".pharmacy-selected")), /記録ID 142/);
    }
    let finish;
    sandbox.api = () => new Promise(resolve => {finish = resolve;});
    const chosen = await open();
    model.actor++;
    finish({items: [visit]});
    await settle();
    assert.equal(chosen.disabled, false, "choosing an operator keeps the visit choices of the same range");
    // The card belongs to the operator who opened it, so open the next one as that operator.
    model.actor--;
    const pending = await open();
    model.scope = "mine";
    finish({items: [visit]});
    await settle();
    assert.equal(pending.disabled, true);
    assert.doesNotMatch(content(host), /訪問番号 41/);
  } finally {
    host.remove();
    Object.assign(sandbox, {api, hcPost, reviewAction});
    Object.assign(model, prior);
    parts.close();
  }
}

async function checkPharmacyVisitActualTimes() {
  assert.equal(typeof sandbox.visitRecordForm === "function", pharmacyLoaded, "the pharmacy record form is loaded exactly when its script is");
  if (!pharmacyLoaded) return;
  const run = code => vm.runInContext(code, sandbox);
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const restore = visitTimesSetup(run), parts = visitParts();
  const recordForm = (...args) => parts.keep(sandbox.visitRecordForm(...args));
  const keys = run("PHARMACY_RECORD_FIELDS").map(([key]) => key);
  const limits = Object.fromEntries(keys.map(key => [key, 1000]));
  const visit = {visit_id: 41, patient_id: 4, kind: "pharmacy.home_visit", status: "done", staff_id: 2, staff_name: "合成 二",
    visit_date: "2026-12-17", start_time: "23:30", created_at: 123, version: 5, actual_start_time: null, actual_end_time: null, actual_end_next_day: null};
  const writes = [], reads = [];
  let expectedVisitVersion = visit.version + 1;
  let recordError = null, question = null;
  sandbox.reviewAction = async options => {question = options; return true;};
  sandbox.hcPost = async (op, body, options = {}) => {
    writes.push({op, body: JSON.parse(JSON.stringify(body))});
    if (op === "visit.update") {
      if (body.expected_version !== visit.version) throw Object.assign(new Error("合成の版違い"), {code: "version_conflict"});
      const answer = {record: {...visit, ...body.values, version: visit.version + 1}, warnings: []};
      // The screen checks the answer is this visit at a newer version before using it.
      assert.equal(typeof options.verify, "function", "the visit update checks its answer");
      assert.equal(options.verify(answer), true);
      assert.equal(options.verify({record: {...answer.record, visit_id: 99}}), false, "another visit's answer is refused");
      assert.equal(options.verify({record: {...answer.record, created_at: 124}}), false);
      assert.equal(options.verify({record: {...answer.record, patient_id: 5}}), false);
      assert.equal(options.verify({record: {...answer.record, actual_end_time: "13:57"}}), false);
      assert.equal(options.verify({record: {...answer.record, version: visit.version}}), false, "an answer without a newer version is refused");
      return answer;
    }
    // A record-only retry still uses the version saved by the earlier time update.
    if (body.expected_visit_version !== expectedVisitVersion) throw Object.assign(new Error("合成の版違い"), {code: "version_conflict"});
    if (recordError) throw recordError;
    return {record: {record_id: 8, version: 1}, warnings: []};
  };
  const fill = form => {
    form.querySelector('[name="patient_specific"]').value = "合成の確認結果";
    actualField(form, "actual_start_time").value = "23:40";
    actualField(form, "actual_end_time").value = "00:25";
    actualField(form, "actual_end_next_day").checked = true;
  };
  try {
    // An edited day retires a selected visit, the previous page and any outstanding read.
    const answers = [];
    sandbox.api = async (kind, params) => new Promise(resolve => answers.push({kind, params, resolve}));
    const encounter = run("chooseRecordVisit")(4, {records: [], limits}, async () => {});
    const date = encounter.querySelector('[name="visit_date"]'), picker = encounter.querySelector('[name="visit_id"]');
    const control = label => encounter.querySelectorAll("button").find(node => node.textContent === label);
    const write = control("この訪問の記録を書く"), filter = control("日付で絞る"), more = control("以前の訪問を表示");
    answers[0].resolve({items: [visit], more: true}); await settle();
    picker.value = "41"; picker.onchange();
    assert.equal(write.disabled, false);
    date.checkValidity = () => true;
    date.value = "2026-12-18"; date.oninput();
    assert.ok(write.disabled && picker.disabled && more.hidden);
    assert.doesNotMatch(content(encounter), /訪問番号 41/);
    filter.click();
    date.value = "2026-12-19"; date.oninput();
    const latest = {...visit, visit_id: 43, visit_date: date.value};
    answers[1].resolve({items: [{...visit, visit_id: 42, visit_date: "2026-12-18"}], more: true});
    await settle();
    assert.ok(write.disabled && picker.disabled && more.hidden);
    assert.doesNotMatch(content(encounter), /訪問番号 42/);
    filter.click();
    assert.equal(answers[2].params.on, latest.visit_date);
    assert.equal(answers[2].params.offset, 0);
    answers[2].resolve({items: [latest], more: false}); await settle();
    picker.value = "43"; picker.onchange();
    assert.equal(write.disabled, false);
    assert.match(content(encounter), /訪問番号 43/);
    filter.click();
    answers[3].resolve({items: [{...latest, patient_id: 5}], more: false}); await settle();
    assert.ok(write.disabled && picker.disabled);
    assert.match(content(encounter), /候補を読み込めませんでした/);
    sandbox.api = previous.api;

    const form = recordForm(4, {...visit}, null, limits, async () => {});
    assert.ok(actualField(form, "actual_start_time")?.closest(".visit-actual"), "the pharmacy record uses the same actual-time fields");
    const adverse = actualField(form, "adverse_event"), adjustment = actualField(form, "leftover_adjustment");
    for (const select of [adverse, adjustment]) {
      assert.equal(select.tagName, "select");
      assert.equal(select.value, "");
      assert.equal(select.options[0].textContent, "未記入");
      select.focus();
      const arrow = Object.assign(new StubEvent("keydown", {bubbles: true, cancelable: true}), {key: "ArrowDown"});
      assert.ok(select.dispatchEvent(arrow), "the native select keeps keyboard navigation");
      assert.equal(document.activeElement, select);
    }
    assert.ok(adjustment.closest(".note-leftover"));
    adverse.value = "unknown";
    adjustment.value = "needed";
    actualField(form, "contact_physician").value = "合成の提案";
    actualField(form, "contact_team").value = "合成の連絡";
    fill(form);
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(writes.map(write => write.op), ["visit.update", "pharmacy/visit-record.create"], "the times are saved to the visit first");
    assert.deepEqual(actualSent(writes[0].body.values), ["23:40", "00:25", 1]);
    assert.equal(writes[0].body.id, 41); assert.equal(writes[0].body.expected_version, 5);
    assert.equal(writes[1].body.values.adverse_event, "unknown");
    assert.equal(writes[1].body.values.leftover_adjustment, "needed");
    assert.match(content(question.controls.at(-1)), /確かめられなかった.*要る.*合成の提案.*合成の連絡/s);
    assert.equal(writes[1].body.expected_visit_version, 6, "the record carries the visit's new version");
    assert.ok(question?.fields.some(([label, value]) => label === "実際の時刻" && value === "実際 23:40〜翌 00:25"));
    assert.doesNotMatch(content(form), /版違い|更新されています/);
    const draftSaved = "訪問記録の下書きを保存しました。";
    assert.equal(form.querySelector(".record-result").textContent, "実際の時刻を保存しました。" + draftSaved);
    // The visit saved, the record did not: the screen says the times are kept.
    writes.length = 0; recordError = Object.assign(new Error("合成の保存失敗"), {code: "storage_unavailable"});
    const second = recordForm(4, {...visit}, null, limits, async () => {});
    fill(second);
    await second.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(writes.map(write => write.op), ["visit.update", "pharmacy/visit-record.create"]);
    assert.match(content(second), /実際の時刻は保存しました/);
    // Saving again after that sends the record alone, against the visit's new version.
    recordError = null; writes.length = 0;
    await second.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(writes.map(write => write.op), ["pharmacy/visit-record.create"], "a second save sends the record alone");
    assert.equal(writes[0].body.expected_visit_version, 6);
    assert.equal(second.querySelector(".record-result").textContent, draftSaved);
    assert.match(second.querySelector(".visit-context").textContent, /実際 23:40〜翌 00:25/);
    assert.match(question.fields.find(([name]) => name === "訪問")[1], /実際 23:40〜翌 00:25/);
    // A lost answer or a changed record may mean the record is stored or stale: no resend, only a re-read.
    for (const [code, text] of [["outcome_unknown", /実際の時刻は保存しました。記録は保存できたか確認できません/],
      ["version_conflict", /実際の時刻は保存しました。記録は、確認中に内容が変わったため保存していません/]]) {
      writes.length = 0; recordError = Object.assign(new Error("合成の失敗"), {code});
      const lost = recordForm(4, {...visit}, null, limits, async () => {});
      fill(lost);
      await lost.onsubmit({preventDefault() {}}); await settle();
      assert.deepEqual(writes.map(write => write.op), ["visit.update", "pharmacy/visit-record.create"]);
      assert.match(content(lost), text);
      assert.doesNotMatch(content(lost), /もう一度保存すると/, `${code}: no resend is offered`);
      assert.ok(button(lost, "画面を更新する"), `${code}: the re-read is offered`);
      assert.equal(lost.querySelector(".record-actions").disabled, true, `${code}: the controls stay off`);
      await lost.onsubmit({preventDefault() {}}); await settle();
      assert.equal(writes.length, 2, `${code}: nothing more is sent`);
      assert.ok(sandbox.hasEditors(lost), "the unconfirmed body remains protected");
      await button(lost, "画面を更新する").onclick();
      assert.equal(sandbox.hasEditors(lost), false, "explicitly leaving releases the protected form");
    }
    // A record lists its visit without the times: its form reads the visit and edits only what changed.
    recordError = null; writes.length = 0;
    sandbox.api = async (path, params) => {
      if (path !== "hc/visits") return {recordings: []};
      reads.push({...params});
      return {items: [{...visit, actual_start_time: "08:00", actual_end_time: "08:30", actual_end_next_day: 0,
        memo: {latest: {memo_id: reads.length, body: "合成メモ" + reads.length}}}], more: false};
    };
    const record = {record_id: 8, visit_id: 41, patient_id: 4, version: 2, visit_version: 5, visit_status: "done",
      visit_kind: "pharmacy.home_visit", status: "draft", visit_date: "2026-12-17", start_time: "23:30", staff_name: "合成 二",
      leftover_none: 0, ...Object.fromEntries(keys.map(key => [key, ""])), patient_specific: "合成の確認結果"};
    const meta = run("hc.meta");
    meta.ready_inferences = ["pharmacy.visit_memo"];
    const edit = recordForm(4, record, record, limits, async () => {});
    delete meta.ready_inferences;
    await settle();
    assert.deepEqual(reads, [{patient: 4, visit: 41}]);
    assert.match(content(edit), /合成メモ1/);
    const post = sandbox.hcPost;
    let inference;
    try {
      sandbox.hcPost = async (op, body) => {inference = [op, body.id]; return {state: "stale"};};
      await button(edit, "メモを項目に分ける").onclick();
      assert.deepEqual(inference, ["inference.start", 2], "the memo is rechecked before inference");
      assert.match(content(edit), /合成メモ2/);
    } finally {sandbox.hcPost = post;}
    assert.equal(actualField(edit, "actual_start_time").value, "08:00", "the stored times are shown");
    // In a noValidate form, the browser exposes a half-entered time as an empty string plus badInput.
    for (const key of ["actual_start_time", "actual_end_time"]) {
      const input = actualField(edit, key), held = input.value;
      question = null;
      input.value = ""; input.validity = {badInput: true};
      await edit.onsubmit({preventDefault() {}});
      assert.equal(question, null);
      assert.equal(writes.length, 0, "a partial time is not a deletion");
      assert.equal(input.getAttribute("aria-invalid"), "true");
      assert.match(content(input.closest(".hc-field").querySelector(".field-problem")), /時と分/);
      input.value = held; input.validity = {badInput: false};
    }
    actualField(edit, "actual_end_time").value = "08:45";
    await edit.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(writes.map(write => write.op), ["visit.update"], "only the times changed: the record is not rewritten");
    assert.deepEqual(actualSent(writes[0].body.values), ["08:00", "08:45", 0]);
    // A confirmed record whose times alone change: no reason is asked for, and the record is not rewritten.
    for (const typed of ["", "合成の理由"]) {
      writes.length = 0; question = null;
      const confirmed = {...record, status: "confirmed", version: 3};
      const before = reads.length;
      const fix = recordForm(4, confirmed, confirmed, limits, async () => {});
      await settle();
      assert.deepEqual(reads.slice(before), [{patient: 4, visit: 41}]);
      assert.ok(content(fix).includes("合成メモ" + (before + 1)));
      fix.querySelector('[name="reason"]').value = typed;
      actualField(fix, "actual_end_time").value = "08:50";
      await fix.onsubmit({preventDefault() {}}); await settle();
      assert.deepEqual(writes.map(write => write.op), ["visit.update"], "a confirmed record's times change without a correction");
      // The form's standing hint names the reason; what must not appear is the problem on the reason field.
      assert.notEqual(fix.querySelector('[name="reason"]').getAttribute("aria-invalid"), "true", "no reason is asked for");
      if (typed) assert.match(question?.description || "", /時刻だけの変更では.*理由は使いません/, "a typed reason is said to be unused");
    }
    const original = {...record, status: "confirmed", version: 3, adverse_event: "yes", leftover_adjustment: "not_needed"};
    const correction = recordForm(4, original, original, limits, async () => {});
    await settle();
    assert.equal(actualField(correction, "adverse_event").value, "yes");
    assert.equal(actualField(correction, "leftover_adjustment").value, "not_needed");
    actualField(correction, "adverse_event").value = "";
    actualField(correction, "leftover_adjustment").value = "";
    actualField(correction, "reason").value = "合成の理由";
    const saveReview = sandbox.reviewAction;
    try {
      sandbox.reviewAction = async review => {question = review; return false;};
      await correction.onsubmit({preventDefault() {}});
      assert.match(content(question.controls[0]), /薬物有害事象の有無\s*あり.*残薬の調整の要否\s*要らない/s);
      assert.match(content(question.controls.at(-1)), /薬物有害事象の有無\s*未記入.*残薬の調整の要否\s*未記入/s);
    } finally {sandbox.reviewAction = saveReview;}
    // A deliberate clear is still allowed, with the existing review.
    writes.length = 0; question = null;
    const clear = recordForm(4, record, record, limits, async () => {});
    await settle();
    actualField(clear, "actual_end_time").value = "";
    await clear.onsubmit({preventDefault() {}});
    assert.match(question.title, /実際の時刻/);
    assert.equal(writes.length, 1);
    assert.deepEqual(actualSent(writes[0].body.values), ["08:00", null, null]);
    // Never mix an older record header with the times of a different patient or newer appointment.
    const readVisit = sandbox.api, saveVisit = sandbox.hcPost, acceptVisit = sandbox.reviewAction;
    const type = (form, name, value) => {
      const input = actualField(form, name);
      input.value = value;
      input.dispatchEvent(new StubEvent("input", {bubbles: true}));
    };
    const retryTimes = form => button(form.querySelector(".record-visit-times"), "もう一度読み込む").onclick();
    const failedForm = async status => {
      sandbox.api = async (path, params) => {
        if (path === "hc/visits") throw new Error("合成の失敗");
        return readVisit(path, params);
      };
      const row = {...record, status, visit_created_at: 123};
      meta.ready_inferences = ["pharmacy.visit_memo"];
      const form = recordForm(4, row, row, limits, async () => {});
      delete meta.ready_inferences;
      await settle();
      assert.match(content(form), /保存済みのメモを読み込めませんでした/);
      return form;
    };
    const retry = await failedForm("confirmed");
    await retryTimes(retry);
    assert.match(content(retry), /保存済みのメモを読み込めませんでした/);
    sandbox.api = readVisit;
    const beforeRetry = reads.length;
    type(retry, "reason", "合成の訂正理由");
    await retryTimes(retry);
    assert.deepEqual(reads.slice(beforeRetry), [{patient: 4, visit: 41}]);
    assert.equal(actualField(retry, "actual_start_time").value, "08:00");
    assert.equal(actualField(retry, "reason").value, "合成の訂正理由");
    assert.ok(content(retry).includes("合成メモ" + reads.length));
    assert.doesNotMatch(content(retry), /保存済みのメモを読み込めませんでした/);
    for (const change of [{patient_id: 5}, {visit_id: 42}, {created_at: 124}, {version: 6}]) {
      const mismatch = await failedForm("confirmed");
      sandbox.api = async () => ({items: [{...visit, ...change, memo: {latest: {memo_id: 99, body: "別のメモ"}}}]});
      await retryTimes(mismatch);
      assert.match(content(mismatch), /記録との一致を確認できません/);
      assert.doesNotMatch(content(mismatch), /別のメモ/);
    }
    const racing = await failedForm("draft");
    let resolveTimes;
    sandbox.api = () => new Promise(resolve => {resolveTimes = resolve;});
    const pendingTimes = retryTimes(racing);
    type(racing, "patient_specific", "合成の追記");
    sandbox.api = readVisit;
    sandbox.hcPost = async () => ({state: "stale"});
    await button(racing, "メモを項目に分ける").onclick();
    sandbox.hcPost = saveVisit;
    resolveTimes({items: [{...visit, memo: {latest: {memo_id: 99, body: "遅れて届いたメモ"}}}]});
    await pendingTimes;
    assert.doesNotMatch(content(racing), /遅れて届いたメモ/);
    assert.ok(content(racing).includes("合成メモ" + reads.length));
    assert.equal(actualField(racing, "patient_specific").value, "合成の追記");
    for (const change of [{patient_id: 5}, {visit_id: 42}, {created_at: 124}, {version: 6, visit_date: "2026-12-18", staff_id: 3}]) {
      const answers = [];
      let reloads = 0;
      sandbox.api = path => path === "hc/visits"
        ? new Promise(resolve => answers.push(resolve)) : Promise.resolve({recordings: []});
      const source = {...record, visit_created_at: 123};
      const stale = recordForm(4, source, source, limits, async () => {reloads++;});
      const check = button(stale, "下書きを確認");
      type(stale, "patient_specific", "読み込み前の合成入力");
      assert.equal(check.disabled, true);
      answers.forEach(resolve => resolve({items: [{...visit, created_at: 123, actual_start_time: "15:40", ...change}]}));
      await settle();
      assert.equal(actualField(stale, "actual_start_time"), null);
      assert.equal(check.disabled, true);
      assert.match(content(stale), /記録との一致を確認できません/);
      question = null;
      await stale.onsubmit({preventDefault() {}});
      assert.equal(question, null);
      sandbox.reviewAction = async options => {question = options; return false;};
      await button(stale, "画面を更新する").onclick();
      assert.match(question.title, /未保存/);
      assert.equal(actualField(stale, "patient_specific").value, "読み込み前の合成入力");
      assert.equal(reloads, 0);
      sandbox.reviewAction = acceptVisit;
      await button(stale, "画面を更新する").onclick();
      assert.equal(reloads, 1);
    }
    // Saving the visit alone moves only the actual-time baseline. A later input is not acknowledged.
    const overnight = {...visit, actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1};
    sandbox.api = async () => ({items: [overnight]});
    const partial = recordForm(4, record, record, limits, async () => {});
    await settle();
    type(partial, "patient_specific", "合成の変更");
    type(partial, "actual_end_time", "00:45");
    let release;
    sandbox.hcPost = async (...args) => {
      if (args[0] === "visit.update") await new Promise(resolve => {release = resolve;});
      return saveVisit(...args);
    };
    recordError = Object.assign(new Error("合成の保存失敗"), {code: "storage_unavailable"});
    const saving = partial.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(question.fields.find(([key]) => key === "変更前の実際の時刻")[1], "実際 23:40〜翌 00:25");
    type(partial, "actual_end_time", "00:55");
    release(); await saving;
    assert.match(content(partial), /実際の時刻は保存しました/);
    type(partial, "patient_specific", record.patient_specific);
    assert.ok(sandbox.hasEditors(partial), "typing while the visit was saving is still dirty");
    type(partial, "actual_end_time", "00:25");
    assert.ok(sandbox.hasEditors(partial), "reverting the saved visit to the original time is an edit");
    type(partial, "actual_end_time", "00:45");
    assert.equal(sandbox.hasEditors(partial), false, "only the confirmed time is now clean");
    type(partial, "patient_specific", "合成の変更");
    assert.ok(sandbox.hasEditors(partial), "the failed record write is not clean");
    writes.length = 0; recordError = null;
    sandbox.hcPost = saveVisit; sandbox.api = readVisit;
    await partial.onsubmit({preventDefault() {}});
    assert.deepEqual(writes.map(write => write.op), ["pharmacy/visit-record.update"]);
    assert.equal(sandbox.hasEditors(partial), false);
    // Clearing a done visit's times: the review says they go.
    question = null;
    const doneVisit = {...visit, kind: "core.other", note: "", round_id: null, series_id: null,
      actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1};
    await run("reviewPatientVisit")({patient_id: 4, name: "合成 太郎"}, {...doneVisit, status: "cancelled"}, doneVisit, run('el("form")'));
    assert.ok(question?.controls.some(node => /実際の時刻.*も消えます/.test(content(node))), "leaving 実施 says the actual times are cleared");
    // Staff without the kind's qualification cannot change a done visit: the times are not offered and not sent.
    const hc = run("hc");
    hc.meta.write_level = "clinical_confirm";
    hc.meta.done_requires = {"pharmacy.home_visit": ["pharmacy.pharmacist"]};
    hc.staff = [
      {staff_id: 2, name: "合成 二", active: true, qualifications: ["pharmacy.pharmacist"]},
      {staff_id: 3, name: "合成 三", active: true, qualifications: []},
    ];
    hc.actor = 3;
    assert.ok(run("canConfirmClinical() && canDraftClinical()"), "the clerk is signed in and can draft");
    expectedVisitVersion = visit.version;
    // Assignment alone does not confer the qualification, even on a past visit.
    for (const staff of hc.staff) {
      writes.length = 0;
      const clerkReloads = [];
      const assigned = {...visit, staff_id: staff.staff_id, staff_name: staff.name};
      const clerk = recordForm(4, assigned, null, limits, async (source, saved) => {
        clerkReloads.push([source?.visit_id, saved?.record_id]);
      });
      const clerkTimes = actualField(clerk, "actual_start_time").closest(".visit-actual");
      assert.equal(clerkTimes.hidden, true, "the times are hidden from staff who cannot record the visit");
      assert.match(content(clerk), /資格/);
      type(clerk, "patient_specific", "合成の確認結果");
      assert.ok(sandbox.hasEditors(clerk));
      // Add hidden times only after checking that the note alone is an unsaved edit.
      fill(clerk);
      await clerk.onsubmit({preventDefault() {}}); await settle();
      assert.deepEqual(writes.map(write => write.op), ["pharmacy/visit-record.create"], "the draft still saves, without the times");
      assert.equal(writes[0].body.expected_visit_version, 5, "with the visit's version unchanged");
      assert.deepEqual(Object.keys(writes[0].body.values).filter(key => key.startsWith("actual_")), []);
      assert.equal(clerk.querySelector(".record-result").textContent, draftSaved);
      assert.deepEqual(clerkReloads, [[41, 8]], "the saved draft is read back once for this visit");
      const {patient_id, visit_id, patient_specific} = writes[0].body.values;
      assert.deepEqual([patient_id, visit_id, patient_specific], [4, 41, "合成の確認結果"]);
      assert.equal(sandbox.hasEditors(clerk), false);
      // A planned visit offers no times, even when the person entering the note is assigned.
      const plannedForm = recordForm(4, {...assigned, status: "planned"}, null, limits, async () => {});
      assert.equal(actualField(plannedForm, "actual_start_time"), null);
      assert.match(content(plannedForm), /実施済みにすると/);
    }
  } finally {
    restore(); Object.assign(sandbox, previous);
    parts.close();
  }
}
async function checkDayAvailability() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), saved = {...home};
  const clock = run("Date"), realNow = clock.now;
  const before = {api: sandbox.api, AbortController: sandbox.AbortController}, focus = document.activeElement;
  const date = "2026-12-24";
  const windows = {1: [["09:00", "12:45", 225], ["13:00", "15:00", 120]], 2: [["10:50", "14:15", 205]], 3: []};
  const reply = {compare: true, slots: {day: date, minutes: 5, staff: Object.fromEntries(
    Object.entries(windows).map(([key, rows]) => [key, rows.map(([start, end, minutes]) => ({date, start, end, minutes}))]))}};
  const cases = [];
  const show = staff => {
    home.dayStaff = {actor: home.actor, key: staff};
    const board = run("dayBoard")(date, {items: [], events: []}, {items: []});
    const panel = board.querySelector(".day-openings");
    cases.push(board);
    return {board, panel, toggle: board.querySelector(".day-openings-toggle"),
      inputs: panel.querySelector(".day-slot-people").querySelectorAll("input"),
      duration: panel.querySelector("select"), results: () => panel.querySelectorAll(".day-slot").map(content)};
  };
  const change = (input, value) => {
    if (typeof value === "boolean") input.checked = value;
    else input.value = value;
    input.dispatchEvent(new StubEvent("change", {bubbles: true}));
  };
  try {
    clock.now = () => Date.parse("2026-12-24T08:00:00+09:00");
    Object.assign(home, {enabled: true, routes: false, scope: "all", actor: 1, readOnly: false,
      staff: [1, 2, 3, 4].map(id => ({staff_id: id, active: id !== 4, name: "合成職員" + id})),
      meta: {qualifications: {}, roles: {}, visit_kinds: {}, event_kinds: {"core.leave": "休み"},
        meeting_kinds: {"core.care_team_meeting": "担当者会議"}}});
    sandbox.AbortController = AbortController;
    let reads = 0;
    sandbox.api = async (key, query) => {
      assert.equal(key, "hc/free-slots");
      assert.equal(query.day, date); assert.equal(query.compare, "1"); assert.equal(query.minutes, 5);
      reads++; return reply;
    };
    const first = show(2);
    assert.equal(reads, 0);
    await first.toggle.onclick();
    assert.deepEqual(first.inputs.map(input => Boolean(input.checked)), [false, true, false]);
    change(first.inputs[0], true);
    assert.equal(first.results().length, 2);
    assert.match(first.results()[0], /10:50〜11:20.*12:00まで空き/s);
    assert.match(first.results()[1], /13:00〜13:30.*14:15まで空き/s);
    change(first.duration, "90");
    assert.equal(first.results().length, 0);
    change(first.panel.querySelector(".hc-check").querySelector("input"), false);
    assert.match(first.results()[0], /10:50〜12:20/);
    assert.equal(reads, 1);
    change(first.inputs[2], true);
    assert.equal(first.results().length, 0);
    assert.match(content(first.panel), /この条件では見つかりません/);
    change(first.inputs[2], false);
    button(first.panel, "患者の会議に入力").onclick();
    const meeting = first.board.querySelector(".day-conference");
    assert.equal(meeting.open, true);
    assert.deepEqual(meeting.querySelectorAll("input").filter(input => input.type === "time").map(input => input.value), ["10:50", "12:20"]);
    assert.deepEqual(meeting.querySelectorAll("input").filter(input => input.name === "attendee" && input.checked)
      .map(input => input.value), ["1", "2"]);
    assert.equal(meeting.dataset.unsaved, "true");
    assert.equal(home.actor, 1);
    await first.toggle.onclick();
    button(first.panel, "職員の予定に入力").onclick();
    assert.match(content(first.panel), /入力中の予定/);
    assert.equal(first.board.querySelector(".day-staff-event").querySelector('[name="start_time"]').value, "");
    const single = show(2);
    await single.toggle.onclick();
    button(single.panel, "職員の予定に入力").onclick();
    const own = single.board.querySelector(".day-staff-event");
    assert.equal(own.open, true);
    assert.equal(own.querySelector('[name="staff_id"]').value, "2");
    assert.equal(own.querySelector('[name="start_time"]').value, "10:50");
    assert.equal(own.querySelector('[name="end_time"]').value, "11:20");
    assert.equal(own.querySelector("form").dataset.unsaved, "true");
    assert.equal(home.actor, 1);
    // An accepted tab change updates the candidates, including during the initial read.
    const follow = show(1), tabs = follow.board.querySelector(".day-staff").querySelectorAll("button");
    let respond, pendingReads = 0;
    sandbox.api = () => new Promise(resolve => {respond = resolve; pendingReads++;});
    const opening = follow.toggle.onclick();
    await tabs[2].onclick();
    respond(reply); await opening;
    assert.deepEqual(follow.inputs.map(input => input.checked), [false, true, false]);
    assert.match(follow.results()[0], /10:50〜11:20/);
    await tabs[3].onclick();
    assert.equal(follow.results().length, 0);
    await tabs[2].onclick();
    change(follow.inputs[0], true);
    await tabs[1].onclick();
    assert.deepEqual(follow.inputs.map(input => input.checked), [true, true, false], "keep a meeting's attendees");
    assert.match(content(follow.panel.querySelector(".day-slot-chosen")), /合成職員1、合成職員2/);
    button(follow.panel, "合成職員1だけにする").onclick();
    assert.equal(document.activeElement, follow.inputs[0]);
    assert.deepEqual(follow.inputs.map(input => input.checked), [true, false, false]);
    await tabs[2].onclick();
    button(follow.panel, "職員の予定に入力").onclick();
    assert.equal(follow.board.querySelector(".day-staff-event").querySelector('[name="staff_id"]').value, "2");
    assert.equal(pendingReads, 1);
    assert.equal(home.actor, 1);
    // Name filtering never unchecks people who move out of view.
    const roster = Array.from({length: 10}, (_, i) => ({staff_id: i + 1, active: true, name: "職員" + (i + 1)}));
    roster[9].kana = "あおい";
    const chooser = run("slotStaffPicker")(roster, () => 1, () => {});
    chooser.follow();
    const lookup = chooser.box.querySelector(".day-slot-search");
    const shown = () => chooser.box.querySelectorAll("label").filter(label => !label.hidden)
      .map(label => label.querySelector("span").textContent);
    lookup.value = "ｱｵｲ"; lookup.oninput();
    assert.deepEqual(shown(), ["職員10"]);
    change(chooser.box.querySelector(".day-slot-people").querySelectorAll("input")[9], true);
    lookup.value = "該当しない名前"; lookup.oninput();
    assert.deepEqual(shown(), []);
    assert.deepEqual([...chooser.ids()], [1, 10]);
    assert.match(content(chooser.box.querySelector(".day-slot-chosen")), /職員1、職員10/);
    button(chooser.box, "検索条件をリセット").onclick();
    assert.equal(shown().length, 10);
    assert.deepEqual([...chooser.ids()], [1, 10]);
    // Opt-in week comparison reuses its reply for filtering. Only filters travel to another day.
    const week = show(2), next = "2026-12-25";
    const weekDays = week.panel.querySelector(".day-slot-week");
    const range = week.panel.querySelector(".day-slot-range");
    const requests = [];
    sandbox.api = async (key, query) => {
      assert.equal(key, "hc/free-slots");
      requests.push([query.day, query.days]);
      if (query.days === 1) return reply;
      const staff = {...reply.slots.staff, 2: [...reply.slots.staff[2],
        {date: next, start: "13:30", end: "15:00", minutes: 90}]};
      return {...reply, days: 7, slots: {...reply.slots, staff}};
    };
    await week.toggle.onclick();
    range.focus();
    const comparing = range.onclick();
    assert.equal(range.getAttribute("aria-disabled"), "true");
    assert.ok(!range.disabled, "native disable would blur the control before a slow reply");
    range.onclick();
    button(week.panel, "再取得").onclick();
    await comparing;
    assert.equal(document.activeElement, range);
    assert.equal(range.getAttribute("aria-disabled"), null);
    assert.deepEqual(requests, [[date, 1], [date, 7]], "ignore repeated activation while reading");
    assert.equal(weekDays.children.length, 7);
    weekDays.firstChild.onkeydown({key: "ArrowRight", preventDefault() {}});
    assert.equal(document.activeElement, weekDays.children[1]);
    assert.equal(weekDays.firstChild.tabIndex, -1);
    assert.equal(weekDays.children[1].tabIndex, 0);
    assert.equal(weekDays.firstChild.getAttribute("aria-current"), "date");
    assert.match(content(weekDays.children[1]), /13:30/);
    assert.match(content(weekDays.children[2]), /候補なし/);
    const fromNow = week.panel.querySelector(".slot-from-now");
    assert.equal(fromNow.checked, true);
    assert.equal(fromNow.parentNode.hidden, false);
    clock.now = () => Date.parse("2026-12-24T13:38:00+09:00");
    button(week.panel, "職員の予定に入力").onclick();
    assert.match(content(week.panel), /開始時刻を過ぎたため候補を更新/);
    assert.equal(week.board.querySelector(".day-staff-event").querySelector('[name="start_time"]').value, "");
    assert.match(week.results()[0], /13:38〜14:08/);
    assert.match(content(weekDays.children[0]), /13:38/);
    assert.match(content(weekDays.children[1]), /13:30/, "today's clock never clips tomorrow's choices");
    change(week.duration, "45");
    assert.equal(week.results().length, 0, "the full duration must still fit");
    change(fromNow, false);
    assert.match(week.results()[0], /10:50〜11:35/);
    change(week.duration, "30");
    change(week.inputs[0], true);
    assert.match(content(weekDays.children[1]), /候補なし/);
    change(week.inputs[0], false);
    change(week.duration, "60");
    change(week.panel.querySelector(".hc-check").querySelector("input"), false);
    await range.onclick(); await range.onclick();
    assert.deepEqual(requests, [[date, 1], [date, 7]]);
    const original = sandbox.changeScheduleDay;
    let opened;
    try {
      sandbox.changeScheduleDay = (day, options) => {opened = [day, options];};
      const link = weekDays.children[1];
      link.onclick();
      assert.equal(opened[0], next);
      const {availability} = opened[1];
      assert.deepEqual([...availability.ids], [2]);
      assert.equal(availability.minutes, 60);
      assert.equal(availability.lunch, false);
      assert.equal(availability.fromNow, false);
      assert.equal(availability.slots, undefined);
      const target = run("dayBoard")(next, {items: [], events: []}, {items: []});
      cases.push(target);
      sandbox.api = async (key, query) => {
        assert.equal(query.day, next); assert.equal(query.days, 1);
        return {compare: true, days: 1, slots: {day: next, minutes: 5, staff:
          {1: [], 2: [{date: next, start: "16:00", end: "17:45", minutes: 105}], 3: []}}};
      };
      await target.showAvailability(availability);
      assert.equal(target.querySelector(".slot-from-now").parentNode.hidden, true);
      assert.match(content(target.querySelector(".day-slot")), /16:00〜17:00/);
      assert.doesNotMatch(content(target.querySelector(".day-openings")), /13:30/);
      const tomorrow = target.querySelector(".day-openings");
      await target.showAvailability({...availability, fromNow: true});
      clock.now = () => Date.parse("2026-12-25T16:10:00+09:00");
      button(tomorrow, "職員の予定に入力").onclick();
      assert.match(content(tomorrow), /開始時刻を過ぎたため候補を更新/);
      assert.match(content(tomorrow.querySelector(".day-slot")), /16:10〜17:10/);
      assert.equal(tomorrow.querySelector(".slot-from-now").parentNode.hidden, false);
      clock.now = () => Date.parse("2026-12-24T13:38:00+09:00");
      opened = null;
      week.toggle.onclick();
      link.onclick();
      assert.equal(opened, null, "closed comparisons cannot move to another day");
    } finally {sandbox.changeScheduleDay = original;}
    sandbox.api = async () => reply;
    await week.toggle.onclick();
    await range.onclick();
    assert.match(content(week.panel), /確認できません/, "a one-day response cannot stand for a week");
    assert.equal(weekDays.children.length, 0);
    assert.equal(week.results().length, 0);
    const failure = show("all");
    sandbox.api = async () => ({...reply, slots: {...reply.slots, staff: {1: [], 2: []}}});
    await failure.toggle.onclick();
    assert.match(content(failure.panel), /確認できません/);
    assert.doesNotMatch(content(failure.panel), /見つかりません/);
    let complete, signal;
    sandbox.api = (key, params, opts) => new Promise(resolve => {complete = resolve; signal = opts.signal;});
    const waiting = button(failure.panel, "再取得").onclick();
    failure.toggle.onclick();
    assert.equal(signal.aborted, true);
    assert.equal(button(failure.panel, "再取得").getAttribute("aria-disabled"), null);
    complete(reply); await waiting;
    assert.equal(failure.results().length, 0);
    clock.now = () => Date.parse("2026-12-24T08:00:00+09:00");
    home.readOnly = true;
    sandbox.api = async () => reply;
    await failure.toggle.onclick();
    assert.ok(failure.results().length);
    assert.equal(failure.panel.querySelector(".day-slot").querySelector("button"), null);
    clock.now = () => Date.parse("2026-12-25T00:00:00+09:00");
    change(failure.duration, "15");
    assert.equal(failure.results().length, 0, "midnight cannot bring back earlier slots in an open panel");
  } finally {
    clock.now = realNow;
    for (const board of cases) {
      for (const control of run("editingControls")(board)) run("trackEditor")(control, false);
    }
    Object.assign(home, saved); Object.assign(sandbox, before); document.activeElement = focus;
  }
}

async function checkVisitFromChecks(visit, scheduleApi) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), day = visit.visit_date;
  const before = {api: sandbox.api, setScreen: sandbox.setScreen, AbortController: sandbox.AbortController};
  const original = {checkPeriod: hc.checkPeriod, actor: hc.actor, officeSection: hc.officeSection};
  try {
    sandbox.AbortController = AbortController;
    const pending = [];
    let target, row = visit;
    sandbox.setScreen = (screen, options) => {target = {screen, ...options};};
    sandbox.api = async (key, params, options) => {
      if (key === "hc/schedule-checks") return new Promise(resolve => pending.push({resolve, signal: options.signal, params}));
      if (key === "hc/schedule") return {visits: [row], events: []};
      if (key === "hc/rounds" || key === "hc/meetings-on") return {items: []};
      return scheduleApi(key);
    };
    const finding = {rule: "staff_event_overlap", detail: {events: [1], times: [["10:45", "11:45"]]}, visits: [visit.visit_id]};
    const info = {start: day, end: day, visits: {[visit.visit_id]: visit}, findings: [finding],
      dismissed: [], undecidable: {visits: []}, max_days: 93, overlap_minutes: 60};
    hc.checkPeriod = {start: day, end: day};
    const first = run("showScheduleChecks")();
    pending[0].resolve({check: info});
    await first;
    const field = hc.page.querySelector(".check-filter").querySelector("input");
    field.value = visit.patient_name; field.oninput();
    button(hc.page, "この日の訪問を見る").onclick();
    assert.equal(target.screen, "visits");
    assert.equal(target.checkReturn.filters.query, field.value);
    assert.equal(Object.hasOwn(target.checkTarget.next, "patient_name"), false);
    const viewing = target;
    document.body.focus();
    await run("hcScreens").definition("visits").show(viewing);
    assert.equal(document.activeElement.dataset.visitId, String(visit.visit_id));
    assert.equal(hc.dayStaff.key, 1, "show the checked visit without replacing the usual staff filter");
    button(hc.page, "予定チェックに戻る").onclick();
    assert.deepEqual([target.screen, target.section], ["office", "checks"]);
    const returning = run("showOffice")(target);
    pending[1].resolve({check: info});
    await returning;
    assert.equal(hc.page.querySelector(".check-filter").querySelector("input").value, field.value);
    assert.equal(document.activeElement, hc.page.querySelector(".check-item"));
    // Open the 31st finding. Its position, and even its presence, can change before the return.
    const rows = Array.from({length: 62}, (_, i) => ({...finding, target_key: "check-" + i, review_version: "version-" + i}));
    const showChecks = async (findings, back) => {
      const showing = run("showScheduleChecks")(back);
      pending.pop().resolve({check: {...info, findings}});
      await showing;
    };
    await showChecks(rows);
    button(hc.page, "さらに30件を表示").onclick();
    const items = () => hc.page.querySelectorAll(".check-item");
    button(items()[30], "この日の訪問を見る").onclick();
    const back = target.checkReturn;
    assert.equal(back.filters.limit, 60);
    const remaining = rows.filter(item => item !== rows[30]);
    await showChecks([...remaining, rows[30]], back);
    assert.equal(items().length, 62);
    assert.equal(document.activeElement, items()[61]);
    for (const replacements of [[], [{...rows[30], review_version: "changed"}], [rows[30], rows[30]]]) {
      await showChecks([...remaining, ...replacements], back);
      assert.match(content(document.activeElement), /元の項目を現在の一覧で確認できません/);
    }
    info.visits[visit.visit_id] = {...visit, created_at: visit.created_at + 1};
    await showChecks(rows, back);
    assert.match(content(document.activeElement), /元の項目を現在の一覧で確認できません/);
    const thisMonth = button(hc.page, "今月").onclick();
    button(hc.page, "今月").onclick();
    assert.equal(pending.length, 3, "one read for repeated taps while the same period is still loading");
    assert.equal(button(hc.page, "今月").getAttribute("aria-disabled"), "true");
    const nextMonth = button(hc.page, "来月").onclick();
    assert.ok(pending[2].signal.aborted && !pending[3].signal.aborted);
    assert.equal(button(hc.page, "今月").getAttribute("aria-disabled"), "false");
    row = {...visit, created_at: visit.created_at + 1};
    document.body.focus();
    await run("hcScreens").definition("visits").show(viewing);
    assert.ok(pending[3].signal.aborted);
    pending[2].resolve({check: info}); pending[3].resolve({check: info});
    await Promise.all([thisMonth, nextMonth]);
    assert.match(content(document.activeElement), /予定チェック.*現在の一覧で確認できません/);
    target = null; hc.actor = 2;
    button(hc.page, "予定チェックに戻る").onclick();
    assert.equal(target, null, "another operator cannot restore a previous search");
  } finally {
    Object.assign(hc, original);
    Object.assign(sandbox, before);
  }
}

async function checkIncompleteDay(visit, staffEvent, scheduleApi) {
  const run = code => vm.runInContext(code, sandbox), page = () => run("hc.page");
  const date = visit.visit_date, previous = run("hc.dayStaff");
  const other = "2026-06-17", none = {visits: [], events: []};
  const meeting = {meeting_id: 1, meeting_date: date, patient_id: 1, staff_ids: [1], start_time: "09:00"};
  const show = (schedule, rounds = {items: []}, meetings = {items: []}) => {
    sandbox.api = async (key, params) => key === "hc/schedule" ? schedule : key === "hc/rounds" ? rounds :
      key === "hc/meetings-on" ? meetings : scheduleApi(key, params);
    return run("showDay")(date);
  };
  try {
    run('hc.dayStaff = {actor: hc.actor, key: "all"}');
    for (const [schedule, rounds, meetings] of [
      [{visits: []}], [{visits: [], events: [{...staffEvent, event_date: other}]}],
      [none, {}], [none, {items: {}}], [none, {items: [{round_id: 1, status: "planned", round_date: date, visits: [null]}]}],
      [none, undefined, {}], [none, undefined, {items: [{...meeting, meeting_date: other}]}],
      [none, undefined, {items: [{...meeting, staff_ids: "1"}]}], [none, undefined, {items: [meeting, meeting]}]
    ]) {
      await show(schedule, rounds, meetings);
      assert.ok(page().querySelector(".read-problem"), JSON.stringify({schedule, rounds, meetings}));
      assert.equal(page().querySelector(".visit-card"), null);
      assert.doesNotMatch(content(page()), /予定がありません|予定は登録されていません/);
    }
    await show({visits: [visit], events: {}});
    assert.ok(page().querySelector(".day-planned-target"));
    assert.match(content(page()), /職員の予定を読み込めません/);
    for (const bad of [null, {...visit, visit_date: other}, {...visit, start_time: []}]) {
      await show({visits: [bad], events: [staffEvent]}, undefined, {items: [meeting]});
      assert.ok(page().querySelector(".event-card") && page().querySelector(".meeting-card"));
      assert.equal(page().querySelector(".day-planned-target"), null);
      assert.equal(page().querySelector(".output-form"), null);
    }
    let release;
    const loading = show(none, undefined, new Promise(resolve => {release = resolve;}));
    await settle();
    assert.doesNotMatch(content(page()), /予定がありません|予定は登録されていません/);
    release({items: []}); await loading;
    assert.match(content(page()), /表示中の範囲には予定がありません/);
    assert.match(content(page()), /予定は登録されていません/);
  } finally {sandbox.api = scheduleApi; run("hc").dayStaff = previous;}
}

// The server decides who is in the scope on the visit day. Today's residents, which the shell holds, must not filter it again.
async function checkDayFollowsServerScope(visit, scheduleApi) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), page = () => hc.page, date = visit.visit_date;
  const before = {mode: hc.mode, scope: hc.scope, scopeResolved: hc.scopeResolved, dayStaff: hc.dayStaff};
  const asked = {}, member = {...visit, round_id: 5}, {setScreen} = sandbox, moves = [];
  try {
    Object.assign(hc, {mode: "visits", scope: "facility:5", scopeResolved: {patients: [99], projects: []}, dayStaff: {actor: hc.actor, key: "all"}});
    sandbox.api = async (kind, params) => {
      asked[kind] = {...params};
      if (kind === "hc/schedule") return {visits: [member], events: []};
      if (kind === "hc/rounds") return {items: [{round_id: 5, round_date: date, facility_id: 5, status: "planned",
        visits: [member], partial: true, split: true, visits_digest: null}]};
      if (kind === "hc/meetings-on") return {items: [{meeting_id: 1, meeting_date: date, patient_id: 1, staff_ids: [1], start_time: "09:00"}]};
      return scheduleApi(kind, params);
    };
    await run("showDay")(date);
    const scope = {scope: "facility:5", actor: hc.actor};
    assert.deepEqual(asked["hc/schedule"], {date, ...scope});
    assert.deepEqual(asked["hc/rounds"], {date, ...scope});
    assert.deepEqual(asked["hc/meetings-on"], {day: date, ...scope});
    assert.equal(page().querySelectorAll(".day-planned-target").length, 1, "a resident who arrives before the visit day stays listed");
    assert.equal(page().querySelectorAll(".meeting-card").length, 1);
    assert.equal(page().querySelector(".round-card"), null);
    assert.match(content(page()), /一部の患者だけが該当する巡回は、訪問ごとに表示します/);
    // Whether the patient opens is still today's scope. The day stays on screen and the pressed row says why.
    sandbox.setScreen = (key, options) => moves.push([key, options.patient]);
    const card = () => page().querySelector(".day-planned-target"), meeting = () => page().querySelector(".meeting-card").querySelector("button");
    const cell = () => page().querySelector(".time-grid-visit");
    const reason = /いまの範囲に入らない患者です。「患者の範囲」を「全体」にすると開けます。/;
    for (const link of [card(), meeting(), cell()]) {
      link.onclick();
      link.onclick();
      const notes = link.parentElement.querySelectorAll(".chat-open-note").filter(node => reason.test(node.textContent));
      assert.equal(notes.length, 1);
    }
    assert.equal(cell().nextElementSibling.className, "chat-open-note", "the reason follows the pressed visit in its cell");
    // A round listed whole can hold the same patient.
    const round = run("roundCard")({round_id: 6, round_date: date, facility_id: 5, status: "done", visits: [{...member, round_id: 6}]});
    page().querySelector(".day-entries").append(round);
    round.querySelector(".round-patient").onclick();
    assert.match(content(round.querySelector(".round-visits")), reason);
    assert.deepEqual(moves, []);
    hc.scopeResolved = {patients: [visit.patient_id, 1], projects: []};
    await run("showDay")(date);
    card().onclick();
    meeting().onclick();
    assert.deepEqual(moves, [["patients", visit.patient_id], ["patients", 1]], "a patient inside today's scope opens as before");
    assert.doesNotMatch(content(page()), reason);
  } finally {sandbox.api = scheduleApi; sandbox.setScreen = setScreen; Object.assign(hc, before);}
}

// A staff tab repaints the visit cards, but a save that has already been submitted still belongs to this day.
async function checkMoveWhileSwitchingStaff(visit) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const keep = {dayStaff: hc.dayStaff, notice: hc.notice, actor: hc.actor, assignmentRevision: hc.assignmentRevision};
  try {
    for (const move of ["staff", "page", "operator", "range", "lost"]) {
      hc.actor = 1; hc.dayStaff = {actor: 1, key: 1}; hc.notice = null;
      let latest = {...visit, version: 1, created_at: 10}, finish, reads = 0;
      sandbox.api = async (kind, query) => {
        if (kind === "hc/visit-move-preview") return {preview: {...latest, start_time: query.start_time,
          staff_id: query.staff_id}, warnings: [], day_token: "day"};
        if (kind === "hc/days") return {days: Array.from({length: 7}, (_, i) => ({date: "2026-06-" + (16 + i),
          planned: i ? 0 : 1, done: 0, cancelled: 0, by_staff: i ? {} : {[latest.staff_id]: {planned: 1}}}))};
        if (kind === "hc/schedule") {
          assert.equal(query.actor, hc.actor);
          reads++;
          return {visits: [latest], events: []};
        }
        if (kind === "hc/rounds" || kind === "hc/meetings-on") return {items: []};
        return previous.api(kind, query);
      };
      sandbox.reviewAction = async ({controls, collect}) => {
        if (!collect) return true;
        controls[0].querySelector("select").value = "2";
        controls[0].querySelector('[name="start_time"]').value = "13:00";
        return collect();
      };
      sandbox.hcPost = (op, body) => new Promise((resolve, reject) => {
        assert.equal(op, "visit.update");
        finish = () => {
          if (move === "lost") return reject(Object.assign(new Error("保存結果は不明です"), {code: "outcome_unknown"}));
          latest = {...latest, ...body.values, staff_name: "合成 二", time_confirmed: 0, version: 2};
          resolve({record: latest, warnings: []});
        };
      });
      await run("showDay")(visit.visit_date);
      const trigger = hc.page.querySelector(".visit-move-toggle");
      const moving = trigger.onclick();
      await settle();
      assert.equal(typeof finish, "function");
      const tab = name => hc.page.querySelector(".day-staff").querySelectorAll("button").find(b => b.textContent === name);
      await tab("合成 二").onclick();
      assert.equal(hc.page.querySelector(".visit-card"), null);
      assert.equal(hc.page.querySelector(".visit-move-toggle"), null);
      trigger.isConnected = false;  // the test DOM does not detach descendants on replaceChildren
      if (move === "operator") hc.actor = 2;
      if (move === "range") hc.assignmentRevision = "changed";
      if (move === "page") run("hcScreen()");   // a different page is still loading
      finish();
      await moving;
      if (move === "lost") {
        assert.equal(reads, 1);
        assert.match(content(hc.page.querySelector(".hc-notice")), /保存結果は不明です/);
        await button(hc.page, "予定を更新する").onclick();
        assert.equal(reads, 2);
        continue;
      }
      if (move !== "staff") {
        assert.equal(reads, 1, move);
        assert.equal(hc.notice, null);
        continue;
      }
      assert.equal(reads, 2, "save after a staff switch must refresh the day");
      assert.equal(hc.dayStaff.key, 2);
      assert.match(content(hc.page.querySelector(".visit-card")), /13:00/);
      assert.match(content(hc.page.querySelector(".week-summary")), /合成 二の7日間.*予定 1件/s);
      await tab("合成 一").onclick();
      assert.equal(hc.page.querySelector(".visit-card"), null);
      assert.match(content(hc.page.querySelector(".week-summary")), /合成 一の7日間.*予定 0件/s);
    }
  } finally {
    Object.assign(sandbox, previous);
    Object.assign(hc, keep);
  }
}

// Month reads have counts only. Details follow a day click, with no names or numeric staff IDs in the address.
function checkScheduleRotation() {
  const hc = vm.runInContext("hc", sandbox), page = hc.page, active = document.activeElement;
  const area = new Element("div"), target = new Element("summary"), handlers = {}, controller = new AbortController();
  area.className = "visit-wrap";
  area.append(target);
  hc.page = area;
  const stubs = {innerWidth: 390, innerHeight: 844, scroller: () => area,
    postStart: () => target.top - 48, getComputedStyle: () => ({scrollPaddingBottom: "10px"}),
    addEventListener: (name, run, {signal}) => {
      assert.equal(signal, controller.signal);
      handlers[name] = run;
      signal.addEventListener("abort", () => delete handlers[name]);
    }};
  const saved = Object.fromEntries(Object.keys(stubs).map(name => [name, sandbox[name]]));
  Object.assign(sandbox, stubs);
  const resize = (width, height) => {
    sandbox.innerWidth = width;
    area.clientHeight = sandbox.innerHeight = height;
    handlers.resize();
  };
  const focus = () => {
    target.focus();
    handlers.focusin({target});
  };
  try {
    const matches = target.matches.bind(target);
    target.matches = selector => selector.includes(":focus-visible") || matches(selector);
    target.getBoundingClientRect = () => ({height: 44, top: target.top, bottom: target.top + 44});
    sandbox.watchScheduleRotation(controller.signal);
    target.top = 400;
    focus();
    resize(390, 250);
    assert.equal(area.scrollTop, 0, "a keyboard or address bar changing only height leaves the reader alone");
    resize(640, 320);
    assert.equal(area.scrollTop, 134);
    assert.equal(document.activeElement, target);
    target.top = 20;
    resize(390, 844);
    assert.equal(area.scrollTop, 106, "keep focus below the fixed heading");
    target.top = 100;
    resize(640, 320);
    assert.equal(area.scrollTop, 106);
    target.top = 940;
    for (const name of ["wheel", "pointerdown", "touchstart", "compositionstart", "keydown"]) {
      focus();
      handlers[name]({key: "PageDown"});
      resize(390, 844);
      resize(640, 320);
      assert.equal(area.scrollTop, 106, name);
    }
    focus();
    new Element("input").focus();
    resize(390, 844);
    assert.equal(area.scrollTop, 106);
    focus();
    target.remove();
    resize(640, 320);
    assert.equal(area.scrollTop, 106);
    controller.abort();
    assert.deepEqual(Object.keys(handlers), []);
  } finally {
    controller.abort();
    hc.page = page;
    document.activeElement = active;
    for (const [key, value] of Object.entries(saved)) if (value === undefined) delete sandbox[key]; else sandbox[key] = value;
  }
}

async function checkVisitPeriods(visit) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), page = () => home.page;
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, writeHashParams: sandbox.writeHashParams};
  const restore = {dayStaff: home.dayStaff, visitPeriod: home.visitPeriod, day: home.day, meta: home.meta, staff: home.staff};
  const requests = [], hashes = [], day = "2028-02-29", kind = "pharmacy.home_visit";
  const cell = () => page().querySelectorAll(".calendar-day").find(node => node.dataset.date === day);
  const last = () => hashes.at(-1);
  const days = Array.from({length: 29}, (_, i) => ({date: run("shiftDay")("2028-02-01", i),
    planned: 0, done: 0, cancelled: 0, by_staff: {}}));
  Object.assign(days[28], {planned: 3, cancelled: 1, by_staff: {1: {planned: 2}, 2: {planned: 1}, none: {cancelled: 1}}});
  try {
    home.meta = {...home.meta, visit_kinds: {[kind]: "合成 訪問"}};
    sandbox.writeHashParams = params => hashes.push(params);
    const period = run("readVisitPeriod")(new URLSearchParams("period=month&owner=mine&cancelled=hide&kind=" + kind));
    sandbox.api = async (path, params) => {
      requests.push([path, params]);
      if (path === "hc/days") {
        if (params.view === "month") return {days};
        return {days: Array.from({length: 7}, (_, i) => ({...days[0], date: run("shiftDay")(params.from, i)}))};
      }
      if (path === "hc/schedule") return {events: [], visits: [
        {...visit(1, "09:00", null, day), staff_id: 2, time_confirmed: true},
        {...visit(2, "11:00", null, day), staff_id: 2, kind: "core.other"},
        {...visit(3, "15:00", null, day), staff_id: 2, status: "cancelled"}]};
      return {items: []};
    };
    await run("showDay")(day, {period});
    assert.equal(requests.length, 1);
    assert.equal(requests[0][0], "hc/days");
    assert.equal(requests[0][1].from, "2028-02-01");
    assert.equal(requests[0][1].kind, kind);
    assert.equal(last().get("owner"), "mine");
    assert.match(content(page().querySelector(".week-summary")), /合成 一の月計[\s\S]*予定 2件/);
    assert.match(cell().getAttribute("aria-label"), /予定 2件/);
    assert.doesNotMatch(content(page()), /中止 1件/);
    const owner = page().querySelector(".day-staff").querySelector("select");
    owner.value = "2"; owner.onchange();
    assert.equal(last().has("owner"), false);
    assert.match(cell().getAttribute("aria-label"), /予定 1件/);
    assert.equal(requests.length, 1);
    await cell().onclick();
    assert.equal(home.day, day);
    assert.equal(last().get("cancelled"), "hide");
    assert.equal(last().get("kind"), kind);
    assert.equal(last().has("period"), false);
    assert.equal(page().querySelectorAll(".visit-card").length, 1);
    assert.equal(requests.filter(([path]) => path === "hc/schedule").length, 1);
    assert.equal(requests.filter(([path, params]) => path === "hc/days" && params.view === "staff" && params.kind === kind).length, 1);
    for (const source of ["contact", "progress"]) {
      const savedTarget = {source, date: day, current: () => true, visit: sandbox.dayVisitRef(visit(1, "09:00", null, day))};
      await sandbox.changeScheduleDay(day, {savedTarget});
      assert.equal(last().get("cancelled"), "hide");
      assert.equal(last().get("kind"), kind);
      assert.equal(page().querySelectorAll(".visit-card").length, 1);
    }
    const dates = page().querySelectorAll(".week-day"), handle = page().querySelector(".visit-move-toggle");
    const payload = [], drag = {dataTransfer: {setData: (...args) => payload.push(args)}, preventDefault() {}};
    let suggested;
    sandbox.reviewAction = async ({controls}) => {
      suggested = controls[0].querySelector('[name="visit_date"]').value;
      assert.equal(controls[0].querySelector('[name="time_confirmed"]').checked, false);
      return false;
    };
    handle.ondragstart(drag);
    assert.deepEqual(payload, [["application/x-visit-day", "move"]]);
    await dates[1].ondrop(drag);
    assert.equal(suggested, "2028-03-01");
    assert.equal(home.day, day);
    const before = requests.length;
    handle.ondragstart(drag);
    home.actor = 2;
    suggested = null;
    await dates[1].ondrop(drag);
    home.actor = 1;
    assert.equal(suggested, null);
    assert.equal(requests.length, before);
    await dates[1].onclick();
    assert.equal(last().get("from"), day);
    assert.equal(last().get("period"), "week");
    const back = run("dayChartTarget")({dayRecord: {visitId: 1}}, {selectedStaff: () => 2});
    assert.equal(back.period.from, day);
    assert.equal(back.period.kind, kind);
    home.staff = [...home.staff, {staff_id: 3, active: false, name: "合成 旧担当"}];
    Object.assign(days[26], {planned: 1, by_staff: {3: {planned: 1}}});
    await run("showDay")(day, {period});
    const former = page().querySelector(".day-staff").querySelector("select");
    former.value = "3"; former.onchange();
    assert.doesNotMatch(cell().getAttribute("aria-label"), /予定 1件/);
    await cell().onclick();
    assert.equal(page().querySelector(".day-visits").selectedStaff(), 3);
    assert.equal(page().querySelectorAll(".visit-card").length, 0);
    assert.match(content(page().querySelector(".day-staff")), /合成 旧担当（非稼働）/);
    assert.equal(last().has("owner"), false);
    assert.equal(hashes.some(params => [...params.values()].some(value => value.includes("旧担当"))), false);
    home.actor = 2;
    assert.equal(run("heldVisitStaff")(), undefined);
    home.actor = 1;
    home.staff = restore.staff;
    Object.assign(days[26], {planned: 0, by_staff: {}});
    await run("showDay")(day, {period: {mode: "month", kind, hideCancelled: true}});
    assert.equal(page().querySelector(".day-staff").querySelector("select").value, "all");
    await cell().onclick();
    assert.equal(page().querySelector(".day-visits").selectedStaff(), "all");
    assert.equal(page().querySelectorAll(".visit-card").length, 1);
    // On desktop the default month includes staff other than the operator. A day must keep that selection.
    home.dayStaff = null;
    const regular = sandbox.api;
    sandbox.api = async (path, params) => path === "hc/schedule" ? {events: [], visits: [
      visit(1, "09:00", null, day), {...visit(2, "09:00", null, day), staff_id: 2, staff_name: "合成 二"}]} : regular(path, params);
    await run("showDay")(day, {period: {mode: "month", kind, hideCancelled: true}});
    assert.equal(page().querySelector(".day-staff").querySelector("select").value, "all");
    await cell().onclick();
    assert.equal(page().querySelector(".day-visits").selectedStaff(), "all");
    assert.equal(page().querySelectorAll(".visit-card").length, 2);
    assert.equal(last().get("kind"), kind);
    assert.equal(last().get("cancelled"), "hide");
    sandbox.api = async () => ({days: days.slice(0, 28)});
    await run("showDay")(day, {period});
    assert.match(content(page()), /この月の訪問件数を取得できませんでした/);
    assert.equal(cell(), undefined);
  } finally {
    Object.assign(sandbox, saved);
    Object.assign(home, restore, {actor: 1});
  }
}

async function checkDayScheduleAndOutput() {
  const run = code => vm.runInContext(code, sandbox), page = () => document.getElementById("panel-view");
  run('hc.enabled = true; hc.routes = false; hc.actor = 1; hc.csrf = "synthetic"; hc.notice = null; hc.mode = "visits"; hc.staff = [{staff_id:1,name:"合成 一",active:true},{staff_id:2,name:"合成 二",active:true}]; hc.meta = {qualifications:{},roles:{},visit_kinds:{},event_kinds:{"core.meeting":"会議","core.leave":"休み"}}');
  const visit = (id, time, round, date = "2026-06-16") => ({visit_id: id, patient_id: id, patient_name: `合成 患者${id}`,
    kind: "pharmacy.home_visit", status: "planned", staff_id: 1, staff_name: "合成 一", visit_date: date, start_time: time, round_id: round});
  const events = [{event_id: 9, staff_id: 2, staff_name: "合成 二", kind: "core.leave", all_day: 1, start_time: null,
    end_time: null, event_date: "2026-06-16", title: "合成の休み", note: "", version: 1}];
  sandbox.api = async (kind, {date = run("hc.day")} = {}) => {
    if (kind === "hc/schedule") return {visits: [visit(1, "10:00", 5, date), visit(2, null, null, date)],
      events: events.map(row => ({...row, event_date: date}))};
    if (kind === "hc/rounds") throw new Error("rounds unavailable");
    return {days: Array.from({length: 7}, (_, i) => ({date: `2026-06-${16 + i}`, planned: 2, done: 0, cancelled: i === 3 ? 1 : 0}))};
  };
  // A disabled retry loses focus in browsers. Keep the day open, ignore a
  // second activation and restore the selected day only if the user waited.
  const scheduleApi = sandbox.api;
  await checkVisitPeriods(visit);
  await checkIncompleteDay(visit(1, "10:00", null), events[0], scheduleApi);
  await checkDayFollowsServerScope(visit(1, "10:00", null), scheduleApi);
  await checkMoveWhileSwitchingStaff(visit(1, "09:00", null));
  // Follow the exact staff event without overwriting the filter for the next day.
  // The same number may be issued again after a deletion, even on the same date.
  const originalStaff = run("hc.dayStaff"), originalFocus = document.activeElement;
  try {
    run("hc.dayStaff = {actor: 1, key: 1}");
    const date = "2026-06-16";
    const selected = {...events[0], event_date: date, created_at: 123};
    const open = async (rows, move = false) => {
      sandbox.api = async kind => kind === "hc/schedule" ?
        {visits: [visit(1, "10:00", null)], events: rows} : scheduleApi(kind);
      document.body.focus();
      const searchTarget = run("searchListTarget")("events", 9, 123);
      const reading = run("showDay")(date, {searchTarget});
      if (move) page().querySelector(".day-today").focus();
      await reading;
      const hits = page().querySelectorAll(".event-card").filter(card => card.classList.contains("register-search-hit"));
      assert.ok(hits.length <= 1);
      return hits[0] || null;
    };
    const match = await open([{...selected, event_id: 8}, selected]);
    assert.ok(match && document.activeElement === match);
    assert.match(content(match), /検索した職員の予定/);
    assert.equal(match.querySelector(".event-editor").id, "event-form-9");
    assert.equal(match.querySelector(".event-editor").hidden, true);
    assert.equal(run("hc.dayStaff.key"), 1);
    for (const rows of [[{...selected, created_at: 124}], [selected, selected], [{...selected, event_date: "2026-06-15"}]]) {
      assert.equal(await open(rows), null);
      assert.match(content(page()), /検索した職員の予定を現在の一覧で確認できませんでした/);
    }
    assert.equal(await open([selected], true), null);
    assert.equal(document.activeElement, page().querySelector(".day-today"));
    // The 今日 shortcut names one visit in the current patient scope, not necessarily the operator's.
    const today = run("siteToday()");
    const planned = {...visit(21, "11:30", null), staff_id: 2, staff_name: "合成 二", visit_date: today,
      version: 1, created_at: 555};
    const todayTarget = {date: today, next: run("visitsLeft")([planned], "11:00").next, current: run("careScopeGuard")()};
    const follow = async (rows, {move = false, round = null, target = todayTarget} = {}) => {
      sandbox.api = async kind => {
        if (kind === "hc/schedule") return {visits: [visit(1, "09:00", null, today), ...rows], events: [{...events[0], event_date: today}]};
        if (kind === "hc/rounds") return {items: round ? [round] : []};
        if (kind === "hc/meetings-on") return {items: [{meeting_id: 1, meeting_date: today, patient_id: 1, staff_ids: [7], start_time: "10:00"}]};
        return scheduleApi(kind);
      };
      document.body.focus();
      const reading = run("hcScreens").definition("visits").show({date: today, todayTarget: target});
      if (move) page().querySelector(".day-today").focus();
      await reading;
      assert.equal(run("hc.dayStaff.key"), 1);
      return document.activeElement;
    };
    const hit = await follow([planned]);
    assert.equal(hit, page().querySelector(".day-planned-target"));
    assert.equal(hit.dataset.visitId, "21");
    assert.equal(page().querySelectorAll(".day-planned-target").length, 1);
    const member = {...planned, round_id: 5}, other = {...member, visit_id: 22, patient_id: 22};
    const round = {round_id: 5, round_date: today, staff_id: 2, staff_name: "合成 二",
      facility_name: "合成施設", start_time: "11:30", status: "planned", visits: [other, member]};
    assert.equal(await follow([member, other], {round}), page().querySelectorAll(".round-patient")[1]);
    for (const rows of [[], [planned, planned], ...[{version: 2}, {created_at: 556}, {patient_id: 22},
      {start_time: "12:00"}, {status: "cancelled"}, {status: "done"}, {visit_date: "2001-01-01"}].map(change => [{...planned, ...change}])]) {
      assert.match(content(await follow(rows)), /選んだ訪問予定を現在の一覧で確認できません/);
    }
    await follow([planned], {target: {...todayTarget, next: undefined}});
    assert.equal(page().querySelectorAll(".day-planned-target").length, 2, "the remaining count covers all staff");
    assert.equal(await follow([planned], {move: true}), page().querySelector(".day-today"));
    assert.equal(await follow([planned], {target: {...todayTarget, current: () => false}}), document.body);
    assert.equal(page().querySelector(".day-planned-target").dataset.visitId, "1");
    // The saved card may be on another day, under another staff tab. A deleted event's ID can be reused.
    const tomorrow = run("shiftDay")(today, 1), savedVisit = {...planned, visit_date: tomorrow};
    await checkVisitFromChecks(savedVisit, scheduleApi);
    const savedEvent = {...selected, event_date: tomorrow};
    const noticeButton = label => page().querySelector(".hc-notice").querySelectorAll("button").find(b => b.textContent === label);
    const jump = async (saved, row, move = false) => {
      const action = run("savedScheduleAction")(saved);
      let reads = 0;
      sandbox.api = async (kind, query) => {
        if (kind === "hc/schedule") {
          assert.equal(query.date, tomorrow);
          reads++;
          return {visits: row.visit_id ? [row] : [], events: row.event_id ? [row] : []};
        }
        if (kind === "hc/rounds" || kind === "hc/meetings-on") return {items: []};
        return scheduleApi(kind);
      };
      run("showNotice")("合成の重なりを確認", "warn", action);
      const target = noticeButton(action.label);
      document.body.focus();
      const viewing = target.onclick();
      if (move) page().querySelector(".day-today").focus();
      await viewing;
      assert.equal(reads, 1);
      assert.equal(run("hc.day"), tomorrow);
      assert.equal(run("hc.dayStaff.key"), 1);
      assert.match(content(page().querySelector(".hc-notice")), /合成の重なり/);
      assert.equal(page().querySelector(".hc-notice").querySelectorAll("button").length, 1);
      return document.activeElement;
    };
    assert.equal((await jump(savedVisit, savedVisit)).dataset.visitId, "21");
    assert.equal((await jump(savedEvent, savedEvent)).querySelector(".event-editor").id, "event-form-9");
    assert.match(content(await jump(savedVisit, {...savedVisit, version: 2})), /変更した訪問を現在の一覧で確認できません/);
    assert.match(content(await jump(savedEvent, {...savedEvent, version: 2})), /保存した職員の予定を現在の一覧で確認できません/);
    assert.match(content(await jump(savedEvent, {...savedEvent, created_at: 124})), /保存した職員の予定を現在の一覧で確認できません/);
    assert.equal(await jump(savedVisit, savedVisit, true), page().querySelector(".day-today"));
    const action = run("savedScheduleAction")(savedVisit);
    run("showNotice")("保存しました。", "done", action);
    const jumpButton = noticeButton(action.label);
    const before = run("hc.actor"), previousDay = run("hc.view");
    try {
      run("hc.actor = 2");
      await jumpButton.onclick();
      assert.equal(run("hc.view"), previousDay, "the next operator cannot follow a previous receipt");
    } finally {run("hc").actor = before;}
  } finally {
    run("hc.notice = null");
    sandbox.api = scheduleApi;
    document.activeElement = originalFocus;
    run("hc").dayStaff = originalStaff;
  }
  // Crossing midnight must leave an open schedule alone, but 今日 follows the clock at activation.
  // Switching in the seven-day strip must guard the same unsaved forms as 前日 and 翌日.
  const realNow = run("Date.now"), review = sandbox.reviewAction, scope = run("hc.scope");
  try {
    run('hc.meta.meeting_kinds = {"core.discharge_conference":"退院前カンファレンス"}');
    run('hc.scope = "all"; Date.now = () => Date.UTC(2026, 5, 16, 14, 59)');
    // A second operator can complete, cancel or detach a visit between the two reads.
    const day = "2026-06-16";
    const one = {...visit(1, "23:30", 5), visit_date: day, version: 1};
    const two = {...one, ...visit(2, "23:30", 5)};
    const moved = {...one, round_id: null, start_time: "23:50", version: 2};
    const done = {...one, status: "done", actual_start_time: "23:40", actual_end_time: "00:25",
      actual_end_next_day: 1, version: 2};
    const cancelled = {...two, status: "cancelled", version: 2};
    const rounds = visits => ({items: [{round_id: 5, round_date: day, staff_id: 1, staff_name: "合成 一",
      facility_name: "合成施設", start_time: "23:30", status: "planned", visits}]});
    const board = (items, members) => run("dayBoard")(day, {items}, rounds(members));
    {
      const roundBoard = board([one], [one]);
      const jump = roundBoard.querySelector(".time-grid-jump");
      assert.match(jump.getAttribute("aria-label"), /巡回 合成施設.*合成 一.*一覧で詳細を見る/);
      jump.click();
      assert.equal(document.activeElement, roundBoard.querySelector(".round-card"));
      roundBoard.showMeetings([]);
      roundBoard.querySelector(".time-grid-back").click();
      assert.equal(roundBoard.querySelector(".day-grid").hidden, false);
      assert.equal(document.activeElement, roundBoard.querySelector(".time-grid-jump"));
      assert.notEqual(document.activeElement, jump, "return to the current table after a late meeting read");
    }
    for (const [items, members] of [
      [[one, two], [two]], [[moved, two], [one, two]], [[one, two], [one, cancelled]],
      [[done, two], [{...done, actual_end_time: "00:30", version: 3}, two]],
    ]) {
      const stale = board(items, members);
      assert.match(content(stale), /訪問と巡回の内容が一致しません/);
      assert.equal(stale.querySelector(".visit-card"), null);
      assert.equal(stale.querySelector(".output-form"), null);
    }
    assert.equal(board([moved, two], [two]).querySelectorAll(".visit-card").length, 2);
    assert.ok(board([done, cancelled], [cancelled, done]).querySelector(".round-card"));
    assert.ok(board([one], [one, {...cancelled, visit_date: "2026-06-15"}]).querySelector(".round-card"));
    const priorDay = {...visit(3, "23:00", 5), visit_date: "2026-06-15"};
    const mixed = board([done, two], [priorDay, done, two]);
    const jump = mixed.querySelector(".day-planned-jump");
    assert.match(jump.getAttribute("aria-label"), /^予定 1件/);
    jump.onclick();
    assert.equal(document.activeElement, mixed.querySelectorAll(".round-patient")[2],
      "a different day's member and a visit already made are never the first planned visit");
    const sameName = {...two, patient_name: done.patient_name};
    const people = board([done, sameName], [done, sameName]).querySelectorAll(".round-patient");
    assert.deepEqual(people.map(button => content(button).match(/患者ID \d+/g)), [["患者ID 1"], ["患者ID 2"]]);
    const confirmed = {...sameName, time_confirmed: true};
    const members = board([one, confirmed], [confirmed, one]).querySelectorAll(".round-patient");
    assert.match(content(members[0]), /時刻連絡済み/);
    assert.doesNotMatch(content(members[1]), /時刻連絡済み/);
    const taskFor = link => link.closest("li").querySelector(".visit-shortcuts").querySelector(".visit-task-open");
    assert.match(taskFor(members[0]).getAttribute("aria-label"), /患者ID 2.*23:30/);
    assert.match(taskFor(members[1]).getAttribute("aria-label"), /患者ID 1.*23:30/);
    const closed = {...done, time_confirmed: true};
    assert.doesNotMatch(content(board([closed], [closed]).querySelector(".round-patient")), /時刻連絡済み/);
    assert.equal(board([done, cancelled], [cancelled, done]).querySelector(".day-planned-jump"), null);
    let refreshed = false, finishBadge;
    const countStarts = [];
    run("Date.now = () => Date.UTC(2026, 5, 14, 3)");
    sandbox.api = async (kind, params) => {
      if (kind === "hc/schedule") return {visits: [refreshed ? done : one, two], events: []};
      if (kind === "hc/rounds") return rounds([done, two]);
      if (kind === "hc/days") {
        countStarts.push(params.from);
        const planned = refreshed ? 2 : 1;
        if (!refreshed) await new Promise(resolve => {finishBadge = resolve;});
        return {days: Array.from({length: 7}, (_, i) => ({
          date: run("shiftDay")(params.from, i), planned, done: 0, cancelled: 0}))};
      }
      return scheduleApi(kind, params);
    };
    const badge = run("refreshNavBadges({force: true, followups: false})");
    const opening = run("showDay")(day, {from: "2026-06-14", weekOpen: true});
    await settle();
    assert.deepEqual(countStarts, ["2026-06-14"], "share the initial navigation read");
    const retry = page().querySelector(".day-board").querySelector(".read-problem").querySelector("button");
    refreshed = true;
    const retrying = retry.onclick();
    await settle();
    finishBadge();
    await Promise.all([opening, badge, retrying]);
    run("Date.now = () => Date.UTC(2026, 5, 16, 14, 59)");
    assert.deepEqual(countStarts, ["2026-06-14", "2026-06-14"], "retry takes fresh counts for the same week");
    assert.equal(run("hc.day"), day);
    assert.equal(page().querySelectorAll(".week-day")[2].getAttribute("aria-current"), "date");
    assert.match(page().querySelectorAll(".week-day")[2].getAttribute("aria-label"), /予定2件/);
    assert.equal(page().querySelector(".day-week").getAttribute("aria-expanded"), "true");
    assert.match(content(page().querySelector(".day-filters")), /実施 1/);
    assert.match(content(page().querySelector(".round-card")), /実際 23:40〜翌 00:25/);
    assert.ok(page().querySelector(".output-form"));
    sandbox.api = async (kind, params) => kind === "hc/rounds" ? {items: [{round_id: 5, round_date: params.date,
      staff_id: 1, staff_name: "合成 一", facility_name: "合成施設", start_time: "10:00", status: "planned",
      visits: [visit(1, "10:00", 5, params.date)]}]} : scheduleApi(kind, params);
    await run('showDay("2026-06-16")');
    run("Date.now = () => Date.UTC(2026, 5, 16, 15, 1)");
    assert.equal(run("hc.day"), "2026-06-16");
    await page().querySelector(".day-today").onclick();
    assert.equal(run("hc.day"), "2026-06-17");
    assert.equal(page().querySelectorAll(".round-card").length, 1);
    assert.equal(page().querySelectorAll(".visit-card").length, 2);
    const draft = page().querySelector(".event-add").querySelector("form"), input = draft.querySelector('[name="title"]');
    const edit = text => {input.value = text; draft.listeners.input({target: input});};
    edit("合成入力"); edit("");
    assert.equal(run("hasEditors")(page()), false, "the prefilled date is not a change");
    edit("合成入力");
    let prompts = 0;
    sandbox.reviewAction = async () => {prompts++; return false;};
    await page().querySelectorAll(".week-day")[2].onclick();
    assert.equal(prompts, 1);
    assert.equal(run("hc.day"), "2026-06-17");
    assert.equal(page().querySelector(".event-add").querySelector("form"), draft);
    assert.equal(input.value, "合成入力");
    sandbox.reviewAction = async () => true;
    await page().querySelectorAll(".week-day")[2].onclick();
    assert.equal(run("hc.day"), "2026-06-18");
    assert.notEqual(page().querySelector(".event-add").querySelector("form"), draft);
    const conference = page().querySelector(".day-conference");
    const travel = conference.querySelector('[name="travel_before"]');
    travel.value = "15"; conference.listeners.input({target: travel});
    let warning;
    sandbox.reviewAction = async options => {warning = options; return false;};
    await page().querySelector(".day-next").onclick();
    assert.match(JSON.stringify(warning.fields), /会議の予定/);
    assert.equal(run("hc.day"), "2026-06-18");
    assert.equal(page().querySelector(".day-conference"), conference);
    assert.equal(travel.value, "15");
    sandbox.reviewAction = async () => true;
    await page().querySelector(".day-next").onclick();
    assert.equal(run("hc.day"), "2026-06-19");
  } finally {
    run("delete hc.meta.meeting_kinds");
    sandbox.__realNow = realNow;
    run("Date.now = __realNow; delete globalThis.__realNow");
    run("hc").scope = scope;
    sandbox.reviewAction = review;
    sandbox.api = scheduleApi;
  }
  // Meetings are independent of the safety check joining visits and rounds.
  for (const fail of [false, true]) {
    let release;
    sandbox.api = async kind => {
      if (kind !== "hc/meetings-on") return scheduleApi(kind);
      await new Promise(done => {release = done;});
      if (fail) throw new Error("合成の会議取得失敗");
      return {items: []};
    };
    const opening = run('showDay("2026-06-16")');
    await new Promise(setImmediate);
    const day = page().querySelector(".visit-card"), meetings = page().querySelector(".day-meetings");
    assert.ok(day, "show verified visits before meetings have arrived");
    assert.equal(meetings.querySelector(".is-loading").getAttribute("role"), "status");
    const prev = page().querySelector(".day-prev");
    prev.focus();
    release(); await opening;
    assert.equal(page().querySelector(".visit-card"), day);
    assert.equal(document.activeElement, prev);
    assert.equal(meetings.hidden, !fail);
    assert.equal(Boolean(meetings.querySelector(".read-problem")), fail);
    const meetingsJump = page().querySelector(".day-meeting-jump");
    assert.equal(meetingsJump.hidden, !fail);
    if (fail) {
      const title = page().querySelector(".event-add").querySelector('[name="title"]');
      title.value = "合成の入力中";
      const loaded = [];
      sandbox.api = async kind => {
        loaded.push(kind);
        return {items: [{meeting_id: 1, meeting_date: "2026-06-16", patient_id: 1, patient_name: "合成の会議",
          kind: "core.care_team_meeting", start_time: "12:00", staff_ids: [1]}]};
      };
      meetingsJump.onclick();
      assert.equal(document.activeElement, meetings.querySelector("button"));
      await document.activeElement.onclick();
      assert.deepEqual(loaded, ["hc/meetings-on"]);
      assert.equal(page().querySelector(".visit-card"), day);
      assert.equal(page().querySelector(".event-add").querySelector('[name="title"]'), title);
      assert.equal(title.value, "合成の入力中");
      assert.equal(meetingsJump.textContent, "会議 1件");
      assert.ok(document.activeElement === page().querySelector(".meeting-card"));
      page().querySelector(".day-planned-jump").onclick();
      assert.equal(document.activeElement, day);
      meetingsJump.onclick();
      assert.ok(document.activeElement === page().querySelector(".meeting-card"));
    }
  }
  // The day is usable even while its week is pending. Keep keyboard focus on the week
  // across this earlier paint unless the reader has already moved into the day.
  for (const move of [false, true]) {
    let release;
    sandbox.api = async kind => {
      if (kind === "hc/days") await new Promise(done => {release = done;});
      return scheduleApi(kind);
    };
    const loading = run('showDay("2026-06-16", {focus: "week-day", weekOpen: true})');
    for (let i = 0; i < 12; i++) await Promise.resolve();
    const day = page().querySelector(".visit-card"), bar = page().querySelector(".day-week-content");
    assert.ok(day, "the selected day is not blocked by the seven-day count");
    assert.equal(document.activeElement, bar);
    const prev = page().querySelector(".day-prev");
    if (move) prev.focus();
    release(); await loading;
    assert.equal(page().querySelector(".visit-card"), day);
    assert.equal(document.activeElement, move ? prev : bar.querySelector(".week-selected"));
  }
  for (const move of ["stay", "focus", "scroll"]) {
    let attempts = 0, finish;
    sandbox.api = async kind => {
      if (kind !== "hc/days") return scheduleApi(kind);
      if (!attempts++) throw new Error("合成の取得失敗");
      await new Promise(done => {finish = done;});
      return scheduleApi(kind);
    };
    await run('showDay("2026-06-16")');
    const weekContent = page().querySelector(".day-week-content");
    const button = weekContent.querySelector(".read-problem").querySelector("button");
    const dateButtons = weekContent.querySelectorAll(".week-day");
    assert.equal(dateButtons.length, 7, "a count failure does not take away the dates");
    assert.match(dateButtons[0].getAttribute("aria-label"), /予定未取得 実施未取得/);
    const previous = page().querySelector(".day-prev"), card = page().querySelector(".visit-card");
    const pending = button.onclick();
    assert.equal(document.activeElement, button);
    assert.ok(!button.disabled);
    assert.equal(button.getAttribute("aria-busy"), "true");
    assert.equal(button.getAttribute("aria-disabled"), "true");
    await button.onclick();
    assert.equal(attempts, 2);
    if (move === "focus") previous.focus();
    if (move === "scroll") run("scroller()").scrollTop += 300;
    finish(); await pending;
    assert.equal(weekContent.querySelector(".read-problem"), null);
    assert.equal(weekContent.querySelector(".week-selected"), dateButtons[0]);
    if (move === "scroll") assert.notEqual(document.activeElement, page().querySelector(".week-selected"));
    else assert.equal(document.activeElement, move === "focus" ? previous : page().querySelector(".week-selected"));
    assert.equal(page().querySelector(".visit-card"), card);
    assert.equal(button.getAttribute("aria-busy"), null);
    assert.equal(button.getAttribute("aria-disabled"), null);
  }
  // Compare several dates while counts are still on the wire. Replacing the
  // whole strip used to put unrelated actions under the next tap.
  const controller = sandbox.AbortController;
  try {
    sandbox.AbortController = AbortController;
    let countReads = 0, finish;
    const earlier = [], weeks = [], waiting = new Promise(resolve => {finish = resolve;});
    sandbox.api = async (kind, values, options) => {
      if (kind === "hc/days") {countReads++; weeks.push(options.signal); await waiting;}
      if (["hc/schedule", "hc/rounds", "hc/meetings-on"].includes(kind)) earlier.push(options.signal);
      return scheduleApi(kind);
    };
    const comparing = run('showDay("2026-06-16", {weekOpen: true})');
    const targets = () => page().querySelectorAll(".week-day");
    assert.equal(targets().length, 7);
    assert.match(targets()[0].getAttribute("aria-label"), /件数を読込中/);
    const next = targets()[2].onclick();
    assert.equal(earlier.length, 6);
    assert.ok(earlier.slice(0, 3).every(signal => signal.aborted));
    assert.ok(earlier.slice(3).every(signal => !signal.aborted));
    assert.equal(countReads, 1, "one in-flight week read serves both days");
    let departed = false;
    comparing.then(() => {departed = true;});
    await new Promise(setImmediate);
    assert.ok(departed && !weeks[0].aborted, "the previous day leaves while the displayed day still needs the counts");
    const third = targets()[2], fourth = targets()[3];
    assert.equal(document.activeElement, third);
    third.onkeydown({key: "ArrowRight", preventDefault() {}});
    finish();
    await Promise.all([comparing, next]);
    assert.equal(targets()[3], fourth, "the selected targets survive the update");
    assert.equal(document.activeElement, fourth, "counts do not pull focus back from the next date");
    assert.match(fourth.getAttribute("aria-label"), /予定2件 実施0件 中止1件/);
    assert.equal(run("hc.day"), "2026-06-18");
    await fourth.onclick();
    assert.equal(countReads, 2, "a settled count is never reused as today's data");
    assert.equal(run("hc.day"), "2026-06-19");
    const stalled = [];
    sandbox.api = async (kind, values, options) => {
      if (kind !== "hc/days") return scheduleApi(kind, values);
      stalled.push(options.signal);
      return new Promise(() => {}); // Even if the transport does not settle, release the old view.
    };
    const previous = run('showDay("2026-06-16")');
    const outside = page().querySelector(".day-prev").onclick();
    await new Promise(setImmediate);
    assert.deepEqual(stalled.map(signal => signal.aborted), [true, false]);
    run("hcTurn()");
    let released = false;
    Promise.all([previous, outside]).then(() => {released = true;});
    await new Promise(setImmediate);
    assert.ok(released, "leaving the week does not wait for a stalled network");
    assert.ok(stalled[1].aborted);
    sandbox.api = async kind => kind === "hc/days" ? {days: [{date: "2026-06-10", planned: 99}]} : scheduleApi(kind);
    await run('showDay("2026-06-16")');
    assert.match(content(page().querySelector(".day-week-content")), /読み込めませんでした/);
    assert.doesNotMatch(content(page().querySelector(".day-week-content")), /99/);
  } finally {
    sandbox.AbortController = controller;
    sandbox.api = scheduleApi;
  }
  // A delayed week must follow the current staff tab, with no new reads or replaced date buttons.
  try {
    run('hc.dayStaff = {actor: hc.actor, key: "all"}');
    let finish, requests = 0;
    const waited = new Promise(resolve => {finish = resolve;});
    const rows = Array.from({length: 7}, (_, i) => ({date: "2026-06-" + (16 + i),
      planned: 0, done: 0, cancelled: 0, by_staff: {}}));
    Object.assign(rows[0], {planned: 2, done: 1, by_staff: {1: {planned: 1}, 2: {done: 1}, none: {planned: 1}}});
    Object.assign(rows[1], {planned: 3, cancelled: 1, by_staff: {2: {planned: 3, cancelled: 1}}});
    sandbox.api = async (kind, params) => {
      if (kind === "hc/days") {
        assert.equal(params.view, "staff");
        requests++; await waited; return {days: rows};
      }
      if (kind === "hc/schedule" && params.date !== rows[0].date) {
        const visits = params.date === rows[1].date ? [4, 5, 6].map(id =>
          ({...visit(id, `${id + 9}:00`, null, params.date), staff_id: 2, staff_name: "合成 二"})) : [];
        return {visits, events: []};
      }
      if (kind === "hc/schedule") return {visits: [visit(1, "11:00", null),
        {...visit(2, "09:00", null), staff_id: 2, staff_name: "合成 二", status: "done"},
        {...visit(3, null, null), staff_id: null, staff_name: null}], events: []};
      return scheduleApi(kind);
    };
    const shown = run('showDay("2026-06-16")');
    await settle();
    const summary = page().querySelector(".week-summary"), dates = page().querySelectorAll(".week-day");
    const tabs = page().querySelector(".day-staff").querySelectorAll("button");
    const selectTab = name => tabs.find(item => item.textContent === name).onclick();
    await selectTab("合成 二");
    assert.match(dates[0].getAttribute("aria-label"), /合成 二 件数を読込中/);
    finish(); await shown;
    assert.match(content(summary), /合成 二の7日間.*予定 3件.*実施 1件.*中止 1件/s);
    assert.match(dates[0].getAttribute("aria-label"), /合成 二 予定0件 実施1件/);
    const mine = page().querySelector(".day-staff-mine");
    assert.match(mine.getAttribute("aria-label"), /自分の予定.*合成 一/);
    const rail = page().querySelector(".day-staff").querySelector(".tabs");
    const selected = tabs.find(tab => tab.textContent === "合成 二");
    const owner = page().querySelector(".day-staff-owner");
    Object.assign(rail, {clientWidth: 140, scrollLeft: 0});
    Object.assign(selected, {offsetLeft: 100, offsetWidth: 110});
    rail.listeners.scroll();
    assert.equal(owner.hidden, false, "browsing the tabs must not hide whose schedule is shown");
    assert.equal(owner.textContent, "合成 二の予定");
    rail.clientWidth = 260;
    rail.updateSelectionLabel();
    assert.equal(owner.hidden, true, "the label is redundant once the whole selected tab fits");
    mine.focus();
    await mine.onclick();
    assert.equal(run("hc.actor"), 1);
    assert.equal(run("hc.dayStaff.key"), 1);
    assert.equal(page().querySelector(".day-staff").querySelector("select").value, "1");
    assert.equal(document.activeElement, tabs.find(tab => tab.textContent === "合成 一"));
    assert.equal(page().querySelector(".day-staff-mine"), null);
    assert.match(content(summary), /合成 一の7日間\s+予定 1件\s+実施 0件\s+中止 0件/);
    await selectTab("未定");
    assert.match(content(summary), /担当未定の7日間.*予定 1件/s);
    await selectTab("合成 一");
    assert.match(dates[1].getAttribute("aria-label"), /合成 一 予定0件 実施0件 中止0件/);
    await selectTab("全員");
    assert.match(content(summary), /全員の7日間.*予定 5件.*実施 1件.*中止 1件/s);
    assert.equal(requests, 1);
    assert.equal(page().querySelectorAll(".week-day")[1], dates[1]);
    // An unassigned visit can be on a different day in the displayed week.
    await run('showDay("2026-06-17", {from: "2026-06-16"})');
    const unassigned = () => page().querySelector(".day-staff").querySelectorAll("button").find(b => b.textContent === "未定");
    assert.ok(unassigned(), "the week has unassigned visits even though this day has none");
    await unassigned().onclick();
    assert.match(content(page().querySelector(".week-summary")), /担当未定の7日間.*予定 1件/s);
    assert.doesNotMatch(content(page().querySelector(".day-entries")), /合成 患者4/);
    await page().querySelectorAll(".week-day")[2].onclick();
    await settle();
    assert.equal(run("hc.day"), "2026-06-18");
    assert.equal(unassigned().getAttribute("aria-selected"), "true");
    assert.match(content(page().querySelector(".week-summary")), /担当未定の7日間.*予定 1件/s);
    rows[0].planned--;
    delete rows[0].by_staff.none;
    await run('showDay("2026-06-17", {from: "2026-06-16"})');
    assert.equal(unassigned().getAttribute("aria-selected"), "true", "the last pending assignment can disappear");
    assert.match(content(page().querySelector(".week-summary")), /担当未定の7日間.*予定 0件/s);
    assert.doesNotMatch(content(page().querySelector(".day-entries")), /合成 患者4/);
    await page().querySelector(".day-staff-clear").onclick();
    assert.match(content(page().querySelector(".day-entries")), /合成 患者4/);
    await run('showDay("2026-06-17", {from: "2026-06-16"})');
    assert.equal(unassigned(), undefined, "a week with no unassigned work needs no extra tab");
    for (const broken of [null, {}, {1: {planned: -1}}, {...rows[0].by_staff, none: {}}, {1: {planned: 1, done: 1, cancelled: 0.5}}]) {
      rows[0].by_staff = broken;
      await run('showDay("2026-06-16")');
      const panel = page().querySelector(".day-week-content");
      assert.match(content(panel), /7日分の件数を読み込めませんでした/);
      assert.match(panel.querySelector(".week-day").getAttribute("aria-label"), /予定未取得/);
      assert.equal(panel.querySelectorAll(".week-day").length, 7);
    }
    // Older installations have no staff breakdown. Only show their complete, non-negative totals.
    for (const row of rows) delete row.by_staff;
    await run('showDay("2026-06-16")');
    assert.match(content(page().querySelector(".week-summary")), /全員の7日間.*予定 4件/s);
    for (const invalid of [-1, "0", null]) {
      rows[0].planned = invalid;
      await run('showDay("2026-06-16")');
      assert.match(content(page().querySelector(".day-week-content")), /7日分の件数を読み込めませんでした/);
    }
  } finally {
    sandbox.api = scheduleApi;
  }
  // The order is checked across everyone: the operator chose 全員 (by default the filter starts on the operator).
  run('hc.dayStaff = {actor: hc.actor, key: "all"}');
  await run('showDay("2026-06-16")');
  const text = content(page());
  // Rounds that could not be read are said so, and their visits stay listed one by one.
  assert.match(text, /巡回を読み込めませんでした/);
  assert.match(text, /合成 患者1/);
  assert.doesNotMatch(text, /この日の訪問は登録されていません/);
  // The all-day event sorts first, an untimed visit last; staff with only events can be picked.
  assert.match(text, /合成の休み[\s\S]*合成 患者1[\s\S]*合成 患者2/);
  const pick = page().querySelector(".day-staff").querySelectorAll("button").find(node => node.getAttribute("role") === "tab" && node.textContent === "合成 二");
  assert.ok(pick, "a staff member with only events is in the filter");
  const week = page().querySelectorAll(".week-day");
  assert.equal(week.length, 7);
  assert.equal(week[0].getAttribute("aria-current"), "date");
  assert.match(week[3].getAttribute("aria-label"), /中止1件/);
  assert.match(content(week[3].querySelector(".week-cancelled")), /1/);
  week[0].onkeydown({key: "End", preventDefault() {}});
  assert.equal(document.activeElement, week[6]);
  week[6].onkeydown({key: "ArrowLeft", preventDefault() {}});
  assert.equal(document.activeElement, week[5]);
  week[5].onkeydown({key: "ArrowUp", preventDefault() {}});
  assert.equal(document.activeElement, week[4]);
  week[4].onkeydown({key: "ArrowDown", preventDefault() {}});
  assert.equal(document.activeElement, week[5]);
  const missing = run("weekStrip")("2026-11-23", [{date: "2026-11-23", planned: null, done: 0}], () => {});
  assert.match(missing.querySelector(".week-day").getAttribute("aria-label"), /予定未取得 実施0件/);
  const axis = page().querySelector(".day-tools").querySelectorAll("button")[0];
  const dayOptions = page().querySelector(".day-filters").querySelector(".board-options");
  assert.equal(Boolean(dayOptions.open), false);
  dayOptions.open = true;
  axis.onclick();
  assert.equal(axis.getAttribute("aria-expanded"), "true");
  assert.equal(page().querySelector(".day-grid").hidden, false);
  assert.equal(document.activeElement, page().querySelector(".time-grid-scroll"));
  const trim = page().querySelector(".time-grid-filter").querySelector("input");
  const gridTimes = () => page().querySelector(".day-grid").querySelector("tbody").querySelectorAll("tr").filter(row => !row.hidden);
  const full = gridTimes().length;
  trim.checked = true; trim.onchange();
  assert.ok(gridTimes().length < full);
  assert.match(content(gridTimes()[0]), /終日/);
  assert.match(content(gridTimes().at(-1)), /未定/);
  const formBefore = page().querySelector(".event-add").querySelector("form");
  const eventButton = page().querySelector(".day-tools").querySelectorAll("button")[1];
  const eventPanel = page().querySelector(".event-add");
  eventButton.onclick();
  assert.equal(document.activeElement, eventPanel, "opening a second panel goes past the long time grid");
  eventButton.onclick();
  assert.equal(eventPanel.hidden, true);
  const eventTitle = formBefore.querySelector('[name="title"]'), eventNote = formBefore.querySelector('[name="note"]');
  const privacy = eventTitle.closest(".hc-field").previousElementSibling;
  assert.match(content(privacy), /個人情報/);
  assert.equal(eventTitle.getAttribute("aria-describedby"), privacy.id);
  assert.equal(eventNote.getAttribute("aria-describedby"), privacy.id);
  run("revealEditorField")(eventTitle);
  assert.equal(eventPanel.hidden, false);
  assert.equal(eventButton.getAttribute("aria-expanded"), "true");
  dayOptions.open = false;
  eventPanel.querySelector(".day-panel-return").click();
  assert.equal(document.activeElement, eventButton);
  assert.equal(dayOptions.open, true);
  assert.equal(eventPanel.hidden, false);
  pick.focus(); pick.onclick();
  assert.equal(document.activeElement, pick);
  assert.equal(pick.getAttribute("aria-selected"), "true");
  assert.equal(dayOptions.querySelector(".board-tools-state").hidden, true);
  assert.equal(page().querySelector(".day-entries").getAttribute("aria-label"), "合成 二の予定");
  dayOptions.open = false;
  assert.equal(dayOptions.contains(formBefore), false, "a pending save and retry stay outside the disclosure");
  assert.equal(page().querySelector(".event-add").hidden, false);
  assert.match(content(page().querySelector(".day-filters").querySelector(".chips")), /合成 二/);
  assert.equal(page().querySelector(".event-add").querySelector("form"), formBefore);
  assert.equal(page().querySelector(".day-grid").hidden, false);
  assert.equal(page().querySelectorAll(".time-grid-visit").length, 0);
  assert.equal(gridTimes().length, 1, "compact mode follows the tab, keeping an all-day event");
  trim.checked = false; trim.onchange();
  assert.ok(gridTimes().length >= 26);
  assert.equal(page().querySelector(".day-planned-jump"), null, "no jump to another staff member's visits");
  assert.match(content(page()), /担当　合成 二/);
  assert.doesNotMatch(content(page().querySelector(".day-visits")), /合成 患者1/);
  const grid = run("timeGrid")("2026-06-16", [visit(3, "05:58"), visit(4, "20:26"), visit(5, null)], [],
    [...events, {...events[0], title: "会議", all_day: 0, start_time: "12:09", end_time: "13:05"}]);
  const rows = grid.querySelector("tbody").querySelectorAll("tr");
  assert.match(content(rows[0]), /終日.*合成の休み/s);
  assert.match(content(rows[1]), /05:30.*05:58.*合成 患者3/s);
  assert.ok(rows.some(row => /12:00.*12:09〜13:05.*会議/s.test(content(row))));
  assert.match(content(rows.at(-2)), /20:00.*20:26.*合成 患者4/s);
  assert.match(content(rows.at(-1)), /未定.*合成 患者5/s);
  {
    const planned = {...visit(7, "05:58"), planned_minutes: 30, time_confirmed: true};
    const table = run("timeGrid")("2026-06-16", [planned, {...planned, visit_id: 8, start_time: "23:50"},
      {...planned, visit_id: 9, start_time: null}, {...planned, visit_id: 10, status: "done"}], [], []);
    const links = table.querySelectorAll(".time-grid-visit");
    assert.equal(content(links[0].querySelector(".time-grid-range")).trim(), "05:58〜06:28");
    assert.match(content(links[0].querySelector(".time-grid-state")), /予定.*時刻連絡済み/s);
    assert.doesNotMatch(content(links[1]), /〜|時刻連絡済み/, "never infer an actual end from the planned duration");
    assert.match(content(links[2]), /23:50〜翌 00:20/);
    assert.doesNotMatch(content(links[3]), /〜|時刻連絡済み|NaN/);
    const staff = run("hc.dayStaff"), previous = document.activeElement;
    try {
      run('hc.dayStaff = {actor: 1, key: "all"}');
      const day = run("dayBoard")("2026-06-16", {items: [planned],
        events: [...events, {...events[0], event_id: 22, note: "同名の別予定"}]}, {items: []});
      const filter = day.querySelector(".day-tools").querySelector("button");
      filter.click();
      day.querySelector(".time-grid-visit").focus();
      day.showMeetings([]);
      assert.equal(document.activeElement, day.querySelector(".time-grid-visit"));
      day.querySelectorAll(".time-grid-jump")[1].focus();
      day.showMeetings([]);
      assert.equal(document.activeElement, day.querySelectorAll(".time-grid-jump")[1]);
      document.activeElement.click();
      const card = day.querySelectorAll(".event-card")[1];
      assert.equal(document.activeElement, card);
      assert.match(content(card), /同名の別予定/);
      const edit = card.querySelectorAll("button").find(button => content(button) === "予定を編集");
      edit.click();
      const title = card.querySelector('[name="title"]');
      title.value = "未保存の予定";
      day.showMeetings([]);
      filter.click();
      assert.equal(day.querySelector(".day-grid").hidden, true);
      card.querySelector(".time-grid-back").click();
      assert.equal(document.activeElement, day.querySelectorAll(".time-grid-jump")[1]);
      assert.equal(filter.getAttribute("aria-expanded"), "true");
      assert.equal(card.querySelector('[name="title"]').value, "未保存の予定");
      assert.equal(day.querySelector(".time-grid-back"), null);
    } finally {
      run("hc").dayStaff = staff;
      document.activeElement = previous;
    }
  }
  const failed = run("dayBoard")("2026-06-16", null, null);
  assert.match(content(failed), /この日の訪問と職員の予定を読み込めませんでした/);
  assert.equal(failed.querySelector(".output-form"), null, "a failed daily read must not offer output for all staff");
  const many = run("dayBoard")("2026-06-16", {items: [1, 2, 3, 4].map(id => ({...visit(id, "12:00"), staff_id: id, staff_name: `合成職員${id}`}))}, {items: []});
  const chosen = many.querySelector(".day-staff").querySelector("select");
  chosen.selectedIndex = 3; chosen.onchange();
  assert.match(content(many.querySelector(".output-target")), /担当　合成職員3/);
  assert.equal(many.querySelectorAll(".time-grid-visit").length, 1);
  assert.equal(many.querySelectorAll(".visit-card").length, 1);
  const single = run("dayBoard")("2026-06-16", {items: [{...visit(1, "10:00"), staff_id: 3}]}, {items: []});
  assert.equal(single.querySelector(".day-staff").hidden, false);
  assert.equal(single.querySelector(".day-staff").querySelectorAll("button").length, 4,
    "keep the two active staff and the historical staff assignment alongside all");
  assert.equal(single.querySelector(".day-filters").querySelector(".board-tools-state").hidden, true,
    "the tools no longer contain the always-visible staff tabs");
  // The event form: date editable, 終日 clears and locks the times, a switched-off kind stays selectable as held.
  const form = run('staffEventForm("2026-06-16", {event_id: 3, version: 1, staff_id: 1, kind: "pharmacy.counter_shift", event_date: "2026-06-16", all_day: 0, start_time: "09:00", end_time: "10:00", title: "合成", note: ""}, () => {})');
  const kind = form.querySelector('[name="kind"]'), held = kind.options.find(option => option.value === "pharmacy.counter_shift");
  assert.ok(held && held.disabled && /今は使えない種類/.test(held.textContent));
  assert.equal(kind.value, "pharmacy.counter_shift");
  assert.equal(form.querySelector('[name="event_date"]').value, "2026-06-16");
  const allDay = form.querySelector('[name="all_day"]'), start = form.querySelector('[name="start_time"]');
  assert.equal(start.value, "09:00"); assert.equal(start.disabled, false);
  allDay.checked = true; allDay.onchange();
  assert.equal(start.value, ""); assert.equal(start.disabled, true);
  assert.equal(run('staffEventForm("2026-06-17", null, () => {})').querySelector('[name="event_date"]').value, "2026-06-17");
  // A saved write's warnings stay at the top of the screen through the rebuild, until closed.
  const beforeOutputFetch = sandbox.fetch;
  let posted = [];
  sandbox.fetch = async (route, options) => {
    posted.push([route, JSON.parse(options.body)]);
    return reply({record: {event_id: 10, version: 1, created_at: 868, staff_id: 2, kind: "core.leave",
      all_day: 1, start_time: null, end_time: null, event_date: "2026-06-16"},
      warnings: [{code: "visit_overlap", visit_id: 1, start_time: "10:00", label: "訪問", title: "合成 患者1"}]});
  };
  const create = run('staffEventForm("2026-06-16", null, () => showDay("2026-06-16"))');
  create.querySelector('[name="staff_id"]').value = "2";
  create.querySelector('[name="kind"]').value = "core.leave";
  create.querySelector('[name="all_day"]').checked = true;
  create.querySelector('[name="title"]').value = "合成の休み";
  await create.onsubmit({preventDefault() {}}); await settle();
  assert.equal(posted[0][0], "api/hc/staff-event.create");
  assert.equal(posted[0][1].values.event_date, "2026-06-16");
  const notice = page().querySelector(".hc-page").children[0];
  assert.match(notice.className, /hc-notice/);
  assert.match(content(notice), /保存しました。10:00の訪問（合成 患者1・訪問）と重なります。時間を確かめてください。/);
  assert.match(content(notice), /保存した予定を見る/);
  notice.querySelectorAll("button").find(node => node.textContent === "閉じる").onclick();
  await run('showDay("2026-06-16")');
  assert.equal(page().querySelector(".hc-notice"), null);
  {
    // A valid-looking receipt for a different day or staff member must not become the next edit's baseline.
    const held = {...events[0], event_date: "2026-06-16", created_at: 333};
    const valid = {...held, version: 2};
    let accepted = 0;
    const checkReply = async change => {
      sandbox.fetch = async () => reply({record: {...valid, ...change}, warnings: []});
      const edit = run("staffEventForm")(held.event_date, held, () => {accepted++;});
      await edit.onsubmit({preventDefault() {}});
      return edit;
    };
    for (const diff of [{created_at: 334}, {staff_id: 1}, {event_date: "2026-06-17"}, {kind: "core.meeting"},
      {all_day: 0}, {start_time: "08:00"}, {end_time: "09:00"}]) {
      assert.match(content(await checkReply(diff)), /保存結果を確認できません/);
      assert.equal(accepted, 0);
    }
    await checkReply({});
    assert.equal(accepted, 1);
    run("showNotice(null)");
  }
  // An overnight event is refused with a message that says how to enter it: two rows split at midnight.
  sandbox.fetch = async () => reply({error: "event_crosses_midnight", fields: ["end_time", "start_time"]}, false);
  const overnight = run('staffEventForm("2026-06-16", null, () => {})');
  await overnight.onsubmit({preventDefault() {}}); await settle();
  assert.match(content(overnight), /日付をまたぐ予定は1件では登録できません。その日の23:59までの予定と、翌日の00:00からの予定の2件に分けて登録してください。/);
  // eventCard deletes at the version it shows, after confirmation.
  sandbox.window = {print: () => printed++};
  let printed = 0;
  posted = [];
  sandbox.fetch = async (route, options) => {posted.push([route, JSON.parse(options.body)]); return reply({deleted: events[0]});};
  const card = run("eventCard")(events[0], "2026-06-16");
  const remove = card.querySelectorAll("button").find(node => node.textContent === "予定を削除");
  const priorReview = sandbox.reviewAction;
  let removal;
  sandbox.reviewAction = async options => {removal = options; return false;};
  await remove.onclick();
  assert.equal(posted.length, 0);
  assert.match(JSON.stringify(removal.fields), /合成の休み.*2026年6月16日.*終日.*合成 二/);
  sandbox.reviewAction = async () => true;
  await remove.onclick();
  sandbox.reviewAction = priorReview;
  run("hc.notice = null");
  assert.deepEqual(posted[0], ["api/hc/staff-event.delete", {id: 9, expected_version: 1, actor: 1}]);
  // The print list is built on the page from rows, follows the staff filter, and opens the browser's print.
  const output = run('dayOutputForm("2026-06-16")');
  output.pick(2, "合成 二", [{visit_id: 12, version: 4, patient_name: "合成 患者1"}]);
  assert.match(content(output.box), /個人情報/);
  posted = [];
  sandbox.fetch = async (route, options) => {posted.push([route, JSON.parse(options.body)]); return reply({title: "その日の訪問の一覧", date: "2026-06-16", columns: ["時刻", "患者"], rows: [["10:00", "<b>合成 患者1</b>"]], count: 1});};
  await output.box.querySelectorAll("button").find(node => node.textContent === "印刷する").onclick(); await settle();
  assert.equal(posted[0][0], "api/hc/output");
  assert.deepEqual(posted[0][1].expected_visits, [{visit_id: 12, version: 4}]);
  assert.deepEqual(posted[0][1].scope, {date: "2026-06-16", staff_id: 2});
  assert.equal(printed, 1);
  const sheet = document.body.children.find(node => node.className === "print-sheet");
  assert.ok(sheet, "the print list is a section of the page");
  assert.equal(sheet["aria-modal"], "true");
  assert.equal(document.getElementById("workspace").inert, true);
  assert.equal(document.activeElement.textContent, "閉じる");
  assert.match(content(sheet), /その日の訪問の一覧[\s\S]*合成 二[\s\S]*1件/);
  assert.equal(sheet.querySelector("td").textContent, "10:00");
  assert.ok(sheet.querySelectorAll("td").some(cell => cell.textContent === "<b>合成 患者1</b>"), "row text stays text");
  sheet.querySelectorAll("button").find(node => node.textContent === "閉じる").onclick();
  assert.ok(!document.body.children.includes(sheet));
  assert.equal(document.getElementById("workspace").inert, false);
  assert.equal(document.activeElement.textContent, "印刷する");
  // A footer may include the page URL. Mask the capability and current patient until the user returns.
  const savedHistory = sandbox.history, savedLocation = sandbox.location, savedURL = sandbox.URL;
  const sourceAddress = "http://127.0.0.1:5000/synthetic/#project=205";
  const addresses = [];
  sandbox.location = new URL(sourceAddress);
  sandbox.URL = URL;
  sandbox.history = {replaceState: (base, title, url) => addresses.push(url)};
  try {
    assert.equal(run("concealPrintAddress()"), true);
    assert.deepEqual(addresses, ["/"]);
    assert.equal(run("rememberedId()"), 205);
    assert.equal(run("workspaceRequest('api/generation')"), "http://127.0.0.1:5000/synthetic/api/generation");
    run("restorePrintAddress()");
    assert.deepEqual(addresses, ["/", sourceAddress]);
    sandbox.history.replaceState = () => {throw Error("not allowed");};
    assert.equal(run("concealPrintAddress()"), false);
    assert.equal(run("workspaceRequest('api/generation')"), "api/generation");
  } finally {
    sandbox.location = savedLocation; sandbox.history = savedHistory; sandbox.URL = savedURL;
  }
  // The scope travels with both the staff filter and the request. Clicking twice cannot make two records.
  run('hc.scope = "unit:4"');
  let complete;
  posted = [];
  sandbox.fetch = async (route, options) => {
    posted.push(JSON.parse(options.body));
    return new Promise(resolve => {complete = resolve;});
  };
  const button = output.box.querySelectorAll("button").find(node => node.textContent === "印刷する");
  const request = button.onclick();
  await button.onclick();
  await settle();
  assert.equal(posted.length, 1);
  assert.equal(button.disabled, true);
  assert.deepEqual(posted[0].scope, {date: "2026-06-16", staff_id: 2, patient_scope: "unit:4"});
  output.pick(1, "合成 一");
  complete(reply({title: "その日の訪問の一覧", date: "2026-06-16", columns: ["患者"], rows: [["先ほどの患者"]], count: 1}));
  await request;
  assert.equal(button.disabled, false);
  assert.equal(printed, 1, "a stale selection cannot open a print window");
  assert.match(content(output.box), /対象が変わったため/);
  run('hc.scope = "all"');
  const csv = output.box.querySelectorAll("button").find(node => node.textContent === "CSVを出力");
  const reload = output.box.querySelectorAll("button").find(node => node.textContent === "訪問一覧を更新する");
  try {
    for (const action of [button, csv]) {
      posted = [];
      output.pick("all", "全員", []);
      sandbox.fetch = async (route, options) => {
        posted.push(JSON.parse(options.body));
        return reply({error: "version_conflict"}, false);
      };
      await action.onclick();
      assert.deepEqual(posted[0].expected_visits, [], "an empty day must not silently include a new visit");
      assert.match(content(output.box), /訪問一覧が変わった/);
      assert.equal(reload.hidden, false);
      assert.equal(document.activeElement, reload);
      assert.equal(output.box.querySelector(".day-output").hidden, true);
      await action.onclick();
      assert.equal(posted.length, 1);
      assert.equal(printed, 1);
      output.pick(2, "合成 二", [{visit_id: 13, version: 3}]);
      assert.equal(reload.hidden, true);
      posted = [];
      sandbox.fetch = async (route, options) => {
        posted.push([route, options.method, options.body]);
        return reply({}, false, 413);
      };
      await action.onclick();
      assert.match(content(output.box), /担当か患者の範囲を絞って/);
      assert.deepEqual(posted.map(([route, method, raw]) => {
        const {report, format} = JSON.parse(raw);
        return [route, method, report, format];
      }), [["api/hc/output", "POST", "daily-visits", action === button ? "print" : "csv"]], "TV17-output-route");
    }
    const beforeNone = posted.length;
    for (const shown of [[], [{visit_id: 14, version: 1}]]) {
      output.pick("none", "未定", shown);
      for (const label of ["印刷する", "CSVを出力"]) {
        const actions = output.box.querySelectorAll("button").filter(node => node.textContent === label);
        assert.ok(actions.length, "TV17-missing " + label);
        for (const action of actions) await action.onclick();
      }
      assert.equal(posted.length, beforeNone, "TV17-unassigned");
      assert.match(content(output.box), /担当未定の訪問だけを出力することはできません/);
    }
  } finally {
    sandbox.fetch = beforeOutputFetch;
    delete sandbox.window;
    sandbox.api = realApi;
  }
}

// ---------- Leaving the page while the route panel is open (visit_route.js and pharmacy_routes.js) ----------
// Its own visibility listeners keep the rest of the page out of the round trip.
async function withRoutePanel(date, answers, check) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {hcPost: sandbox.hcPost, visitDrawing: sandbox.visitDrawing, reviewAction: sandbox.reviewAction,
    changeScheduleDay: sandbox.changeScheduleDay, MutationObserver: sandbox.MutationObserver, addEventListener: sandbox.addEventListener,
    removeEventListener: sandbox.removeEventListener};
  let leave = null;
  const {addEventListener, removeEventListener, hidden, activeElement} = document;
  const watchers = new Set(), requests = [], pens = {open: 0};
  const target = {key: "f-12", facility: true, name: "合成施設", status: "missing", position: null};
  const turn = async away => {
    document.hidden = away;
    for (const watcher of [...watchers]) watcher();
    await settle();
  };
  try {
    document.addEventListener = (type, fn) => {if (type === "visibilitychange") watchers.add(fn);};
    document.removeEventListener = (type, fn) => {watchers.delete(fn);};
    document.hidden = false;
    sandbox.addEventListener = (type, fn) => {if (type === "pagehide") leave = fn;};
    sandbox.removeEventListener = () => {};
    Element.prototype.reportValidity = () => true;
    sandbox.MutationObserver = class {observe() {} disconnect() {}};
    Object.assign(home, {enabled: true, routes: true, visitMap: true, actor: 2, scope: "all", csrf: "synthetic",
      staff: [{staff_id: 2, name: "合成 担当", qualifications: ["pharmacy.pharmacist"], active: true}],
      meta: {...home.meta, modules: [{name: "pharmacy"}], visit_kinds: {"pharmacy.home_visit": "訪問"}, meeting_kinds: {"core.care_team": "会議"}}});
    sandbox.visitDrawing = () => {pens.open++; return {draw() {}, edit() {}, clear() {pens.open--;}};};
    sandbox.hcPost = async (op, params) => {
      requests.push([op, params]);
      if (answers[op]) return answers[op](params);
      if (op === "route.map") return {state: "manual", map_version: "m1", items: [{...target, visits: 1, people: 1}]};
      if (op === "route.location") return {...target, version: "seen", address: "合成の住所", members: [], candidates: [],
        staff: [], can_edit: true, position: null};
      throw new Error(op);
    };
    const {panel} = run("routeCard")(date), select = panel.querySelector("select");
    panel.open = true;
    await panel.ontoggle();
    select.value = "2";
    await select.listeners.change();
    await check({home, panel, requests, turn, pens, body: panel.children[2], notice: panel.children[1], leave: () => leave()});
  } finally {
    Object.assign(document, {addEventListener, removeEventListener, hidden, activeElement});
    delete Element.prototype.reportValidity;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    for (const name of ["MutationObserver", "addEventListener", "removeEventListener"]) if (!saved[name]) delete sandbox[name];
  }
}

async function checkRouteKeepsInputsWhileAway() {
  const choices = [21, 22].map(id => ({id, patient_id: id, patient_name: "合成候補" + id, service_seconds: 1200}));
  let answerPlan = null, answerSave = null, refusePlan = null;
  const plan = {stops: [], mode: "manual", choices, version: "v1", unscheduled: [], unlocated: []};
  await withRoutePanel("2099-04-01", {
    "route.plan": () => refusePlan ? Promise.reject(Object.assign(new Error("合成の失敗"), {code: refusePlan})) : answerPlan ? new Promise(resolve => answerPlan.push(resolve)) : plan,
    "route.location.save": () => new Promise(resolve => {answerSave = resolve;}),
  }, async ({home, panel, requests, turn, pens, body, notice}) => {
    const form = panel.querySelector(".route-form"), result = panel.querySelector(".route-result");
    const maps = () => requests.filter(([op]) => op === "route.map").length;
    // Nothing typed: the map is simply read again.
    let reads = maps();
    await turn(true);
    assert.equal(body.hidden, true, "nothing in the panel names a patient while the page is away");
    assert.equal(pens.open, 0);
    await turn(false);
    assert.equal(body.hidden, false);
    assert.equal(maps(), reads + 1);
    assert.equal(pens.open, 1);
    assert.match(content(panel.querySelector(".route-standard")), /画面を離れたため、地図と試算を消しました/);

    await form.onsubmit({preventDefault() {}});
    const times = () => panel.querySelector(".route-order").querySelectorAll("input");
    assert.equal(times().length, 3);
    times().forEach((input, i) => {input.value = String(10 + i); input.valueAsNumber = 10 + i; input.oninput();});
    await panel.querySelector(".map-target").onclick();
    const place = panel.querySelector(".map-place-form"), [lon, lat] = place.querySelectorAll("input");
    Object.assign(lon, {value: "135.5", valueAsNumber: 135.5}); Object.assign(lat, {value: "34.5", valueAsNumber: 34.5});
    const kept = times();
    reads = maps();
    await turn(true);
    assert.equal(panel.open, true);
    assert.equal(body.hidden, true);
    assert.equal(pens.open, 0);
    assert.equal(panel.querySelectorAll(".map-target").length, 0);
    assert.equal(content(result).trim(), "");
    await turn(false);
    assert.equal(body.hidden, false);
    assert.equal(notice.role, "status");
    assert.match(content(notice), /画面を離れたため、地図と試算を消しました。入力は残っています。.*更新.*再計算/);
    assert.equal(maps(), reads, "a return never rebuilds the inputs by itself");
    await panel.querySelector(".map-tools").querySelectorAll("button").find(b => content(b) === "更新").onclick();
    assert.equal(maps(), reads + 1);
    assert.equal(pens.open, 1);
    assert.deepEqual(times().map(input => input.value), ["10", "11", "12"]);
    assert.ok(times().every((input, i) => input === kept[i]));
    assert.equal(panel.querySelector(".map-place-form"), place);
    assert.deepEqual([lon.value, lat.value], ["135.5", "34.5"]);

    // A calculation overtaken by the absence leaves no pending text and no locked editor.
    const order = panel.querySelector(".route-order-box").parentNode;
    const recalculate = () => panel.querySelector(".route-order-box").querySelector(".button-primary");
    const submit = () => panel.querySelector(".route-order-box").querySelector("form").onsubmit({preventDefault() {}});
    answerPlan = [];
    const lost = submit();
    assert.equal(order.inert, true);
    await turn(true);
    answerPlan.pop()(plan);
    await lost;
    await turn(false);
    assert.equal(order.inert, false);
    assert.doesNotMatch(content(result), /確認しています/);
    assert.ok(times().every((input, i) => input === kept[i]));

    // Recalculating rebuilds the editor. The keyboard lands on the new button, unless the reader has moved.
    const first = recalculate();
    first.focus();
    let pending = submit();
    answerPlan.pop()(plan);
    await pending;
    assert.notEqual(recalculate(), first);
    assert.equal(document.activeElement, recalculate());
    times().forEach(input => {input.valueAsNumber = 5;});
    pending = submit();
    lon.focus();
    answerPlan.pop()(plan);
    await pending;
    assert.equal(document.activeElement, lon);

    // An open confirmation survives the round trip, and an answer that arrives while away is reported on return.
    let decide;
    sandbox.reviewAction = () => new Promise(resolve => {decide = resolve;});
    const saving = place.onsubmit({preventDefault() {}});
    await turn(true); await turn(false);
    decide(true);
    await settle();
    assert.equal(requests.at(-1)[0], "route.location.save");
    await turn(true);
    answerSave({ok: true});
    await settle();
    assert.equal(requests.at(-1)[0], "route.location.save");
    await turn(false);
    await saving;
    assert.match(content(panel.querySelector(".route-standard")), /位置を登録しました/);

    // Another operator finds nothing of the previous one.
    answerPlan = null;
    await form.onsubmit({preventDefault() {}});
    assert.ok(panel.querySelector(".route-order-box"));

    // A trial changes nothing, so a lost or failed answer keeps the typed minutes and the map for another try.
    const typed = times();
    typed.forEach(input => {input.valueAsNumber = 7;});
    reads = maps();
    for (const code of ["outcome_unknown", "synthetic_failure"]) {
      refusePlan = code;
      await submit();
      assert.ok(times().length && times().every((input, i) => input === typed[i] && input.valueAsNumber === 7));
      assert.equal(pens.open, 1);
      assert.equal(form.querySelector(".button-primary").disabled, false);
      assert.match(content(result), code === "outcome_unknown" ? /計算結果を受け取れませんでした。もう一度計算してください/ : /読み込めませんでした。もう一度お試しください/);
    }
    assert.equal(maps(), reads);
    refusePlan = "version_conflict";
    await submit();
    assert.equal(panel.querySelector(".route-order-box"), null, "places that changed are never recalculated from old inputs");
    assert.equal(pens.open, 0);
    refusePlan = null;
    await panel.ontoggle();
    await form.onsubmit({preventDefault() {}});
    assert.ok(panel.querySelector(".route-order-box"));
    await turn(true);
    home.actor = 99;
    await turn(false);
    assert.equal(panel.open, false);
    assert.equal(panel.querySelector(".route-order-box"), null);
    assert.equal(panel.querySelectorAll(".map-target").length, 0);
  });
}

async function checkSuggestionKeepsInputsWhileAway() {
  const date = "2099-04-02", row = {patient_id: 5, patient_name: "合成患者", visit_id: 12, kind: "pharmacy.home_visit"};
  let answerPlan = null, moved = 0;
  const plan = {date, staff_id: 2, mode: "estimate", placed: 1, stops: [], choices: [{id: 12, ...row, service_seconds: 1200}],
    changes: [{...row, before: "10:00", after: "10:30", assigned: true}], unscheduled: [], unlocated: [], excluded: [],
    map: {items: []}, can_apply: true, review: "r1", as_of: "08:50", departure: "09:00", return_at: "12:00"};
  await withRoutePanel(date, {
    "route.candidates": params => ({date: params.date, staff_id: 2, activities: ["pharmacy.task.collection"], history: [],
      commitments: [], items: [], missing: [], unassigned: [row]}),
    "route.suggest": () => answerPlan ? new Promise(resolve => {answerPlan = resolve;}) : plan,
    "route.apply": () => ({ok: true, count: 1, batch_id: 3}),
    "route.location.save": () => ({ok: true}),
  }, async ({panel, requests, turn, pens, body, notice, leave}) => {
    sandbox.changeScheduleDay = async () => {moved++;};
    panel.querySelector(".route-tabs").querySelectorAll("button")[1].onclick();
    const criteria = panel.querySelector(".suggest-criteria");
    for (const input of criteria.querySelectorAll("input").filter(i => i.type === "number")) input.valueAsNumber = Number(input.value);
    await criteria.onchange();
    const form = panel.querySelector(".suggest-form"), meeting = panel.querySelector(".day-conference");
    const place = meeting.querySelectorAll("input").find(input => input.maxLength === 100);
    place.value = "合成の会議室";
    const make = form.querySelectorAll("button").find(b => content(b) === "ルートを提案");
    const propose = () => form.onsubmit({preventDefault() {}});
    const apply = () => button(panel.querySelector(".suggest-confirm"), "変更を確認して反映");
    await propose();
    assert.ok(apply());
    const order = panel.querySelector(".route-order-box");
    await turn(true);
    assert.equal(body.hidden, true);
    assert.equal(pens.open, 0);
    assert.equal(panel.querySelector(".suggest-confirm"), null);
    await turn(false);
    assert.equal(body.hidden, false);
    assert.match(content(notice), /入力は残っています。ルートを再計算してください/);
    assert.equal(panel.querySelector(".suggest-form"), form);
    assert.equal(panel.querySelector(".day-conference"), meeting);
    assert.equal(place.value, "合成の会議室");
    assert.equal(panel.querySelector(".route-order-box"), order);

    answerPlan = true;
    const lost = propose(), late = answerPlan;
    assert.equal(make.disabled, true);
    await turn(true);
    late(plan);
    await lost;
    await turn(false);
    assert.equal(make.disabled, false);
    assert.doesNotMatch(content(panel), /計算しています/);
    assert.equal(panel.querySelector(".suggest-confirm"), null);
    answerPlan = null;

    // Cancelling after the return drops the erased proposal; approving still sends it.
    let decide;
    sandbox.reviewAction = () => new Promise(resolve => {decide = resolve;});
    for (const approved of [false, true]) {
      await propose();
      assert.equal(notice.textContent, "", "a new proposal answers the notice");
      const sent = apply().onclick();
      await turn(true);
      assert.equal(pens.open, 0);
      assert.equal(panel.querySelector(".visit-review-list"), null);
      await turn(false);
      assert.ok(apply(), "an open review keeps the control that reports its outcome");
      decide(approved);
      await sent;
      assert.equal(requests.some(([op]) => op === "route.apply"), approved);
      if (approved) {
        const [asked, applied] = ["route.suggest", "route.apply"].map(name => requests.findLast(([op]) => op === name)[1]);
        assert.deepEqual({...applied.options}, {...asked.options, depart_time: plan.departure},
          "the proposal is confirmed with the departure it showed");
        assert.equal(applied.as_of, plan.as_of, "and with the time it was made");
      }
      if (!approved) assert.equal(panel.querySelector(".suggest-confirm"), null);
    }
    assert.equal(moved, 1);

    // An open place editor outlives its map: no control may point at the missing map, and the notice says how to go on.
    plan.map = {items: [{key: "f-12", facility: true, name: "合成施設", position: null}]};
    plan.excluded = [{...row, key: "f-12", reason: "missing"}];
    const mapPick = () => panel.querySelectorAll("button").find(b => /地図で位置を指定|地図での指定をやめる/.test(content(b)));
    const openPlace = async () => {
      await propose();
      await panel.querySelector(".map-unplaced").querySelector(".map-link").onclick();
      const location = panel.querySelector(".map-place-form"), [lon, lat] = location.querySelectorAll("input");
      Object.assign(lon, {value: "135.5", valueAsNumber: 135.5}); Object.assign(lat, {value: "34.5", valueAsNumber: 34.5});
      return location;
    };
    for (const picking of [false, true]) {
      const location = await openPlace(), [lon, lat] = location.querySelectorAll("input");
      assert.ok(mapPick());
      if (picking) mapPick().onclick();
      await turn(true);
      assert.equal(pens.open, 0);
      await turn(false);
      assert.equal(panel.querySelector(".map-place-form"), location);
      assert.deepEqual([lon.value, lat.value], ["135.5", "34.5"]);
      assert.equal(mapPick(), undefined);
      assert.match(content(notice), /位置を登録するか入力欄を閉じてから、ルートを再計算してください/);
      assert.equal(make.disabled, true);
      button(panel.querySelector(".map-place"), "閉じる").onclick();
      assert.equal(panel.querySelector(".map-place-form"), null);
      assert.equal(notice.textContent, "", "the closed editor is no longer asked for");
      assert.match(content(panel), /もう一度ルートを計算してください/);
      assert.equal(make.disabled, false);
      assert.equal(document.activeElement, make);
    }
    // Registering the kept position answers the notice as well.
    const location = await openPlace();
    await turn(true);
    await turn(false);
    sandbox.reviewAction = async () => true;
    await location.onsubmit({preventDefault() {}});
    assert.equal(requests.at(-1)[0], "route.location.save");
    assert.equal(notice.textContent, "");
    assert.match(content(panel), /位置を登録しました。入力した条件で再計算してください/);
    assert.equal(make.disabled, false);
    // A page kept in the history cache still loses everything.
    await turn(true);
    leave();
    assert.equal(panel.open, false);
    assert.equal(panel.querySelector(".suggest-form"), null);
  });
}

async function checkConferenceFields() {
  const home = vm.runInContext("hc", sandbox), before = {...home}, focused = document.activeElement;
  const saved = {readPatientRows: sandbox.readPatientRows, recordActions: sandbox.recordActions};
  try {
    Object.assign(home, {actor: 1, scope: "all", staff: [1, 2].map(staff_id => ({staff_id, name: "合成" + staff_id, active: true})),
      meta: {meeting_kinds: {"core.care_team_meeting": "サービス担当者会議"}}});
    sandbox.readPatientRows = async () => [{patient_id: 5, name: "合成 花子", status: "active"}];
    const submitted = [];
    sandbox.recordActions = (...args) => ({...saved.recordActions(...args), submit: draft => submitted.push(draft)});
    const form = sandbox.scheduleConference("2026-12-28", 1, () => {});
    form.open = true;
    await form.ontoggle();
    form.fillSlot([1, 2], "09:00", "09:30");
    const confirm = button(form, "会議の予定を確認");
    const patient = form.querySelectorAll("select")[1], inputs = form.querySelectorAll("input");
    const [start, end] = inputs.filter(input => input.type === "time");
    const attendees = inputs.filter(input => input.name === "attendee");
    const beforeTrip = form.querySelector('[name="travel_before"]'), afterTrip = form.querySelector('[name="travel_after"]');
    for (const field of [beforeTrip, afterTrip]) field.reportValidity = () => true;
    const issues = () => form.querySelector(".form-problems");
    const edit = (field, value) => {
      if (typeof value === "boolean") field.checked = value;
      else field.value = value;
      field.dispatchEvent(new StubEvent("input", {bubbles: true}));
    };
    confirm.onclick();
    assert.equal(patient.getAttribute("aria-invalid"), "true");
    assert.equal(issues().querySelectorAll("button").length, 1);
    issues().querySelector("button").onclick();
    assert.equal(document.activeElement, patient);
    const search = inputs.find(input => input.type === "search");
    edit(search, "該当なし"); search.oninput();
    assert.equal(patient.disabled, true);
    assert.equal(patient.getAttribute("aria-invalid"), "true");
    issues().querySelector("button").onclick();
    assert.equal(document.activeElement, search);
    edit(search, "合成"); search.oninput();
    assert.equal(patient.getAttribute("aria-invalid"), "true");
    edit(patient, "5");
    assert.ok(issues().hidden);
    edit(start, ""); edit(end, "");
    confirm.onclick();
    edit(start, "09:00");
    assert.equal(end.getAttribute("aria-invalid"), "true");
    assert.equal(issues().querySelectorAll("button").length, 1);
    edit(end, "08:45");
    for (const box of attendees) edit(box, false);
    confirm.onclick();
    assert.equal(issues().querySelectorAll("button").length, 2);
    assert.equal(end.getAttribute("aria-invalid"), "true");
    edit(attendees[1], true);
    edit(start, "08:15");
    assert.ok(issues().hidden);
    edit(beforeTrip, "496");
    edit(afterTrip, "916");
    confirm.onclick();
    assert.equal(submitted.length, 0);
    for (const field of [beforeTrip, afterTrip]) assert.equal(field.getAttribute("aria-invalid"), "true");
    edit(start, "08:14"); edit(end, "08:46");
    assert.equal(issues().querySelectorAll("button").length, 2);
    edit(start, "08:15"); edit(end, "08:45");
    edit(beforeTrip, "495");
    edit(afterTrip, "915");
    confirm.onclick();
    assert.equal(submitted.length, 1);
    const {patient: id, values} = submitted[0].body;
    assert.deepEqual([id, values.start_time, values.end_time, ...values.staff_ids], [5, "08:15", "08:45", 2]);
    assert.equal(submitted[0].review.accept, "会議を登録");
    assert.equal(form.dataset.unsaved, "true");
    submitted[0].clearDraft();
    assert.equal(form.dataset.unsaved, undefined);
  } finally {Object.assign(home, before); Object.assign(sandbox, saved); document.activeElement = focused;}
}

async function checkPatientPickerFailure() {
  const home = vm.runInContext("hc", sandbox), before = {...home}, saved = sandbox.readPatientRows, focused = document.activeElement;
  let fail = true;
  try {
    Object.assign(home, {actor: 1, scope: "all"});
    sandbox.readPatientRows = async () => {
      if (fail) throw new Error("合成の失敗");
      return [{patient_id: 5, name: "合成 花子", kana: "ゴウセイ ハナコ", status: "active"}];
    };
    const picker = sandbox.scheduledPatientPicker("合成の患者"), search = picker.fields[0].querySelector("input");
    const retry = button(picker.note, "もう一度読み込む");
    search.value = "合成"; search.oninput();
    assert.doesNotMatch(content(picker.note), /該当する患者がいません/, "unread is not empty");
    assert.equal(retry.hidden, true);
    await picker.load();
    for (const act of [() => search.oninput(), () => picker.reset()]) {
      act();
      assert.match(content(picker.note), /患者を読み込めませんでした/);
      assert.doesNotMatch(content(picker.note), /該当する患者がいません/);
    }
    assert.equal(retry.hidden, false);
    fail = false;
    await retry.onclick();
    assert.equal(retry.hidden, true);
    assert.equal(document.activeElement, search);
    assert.deepEqual(picker.pick.options.map(option => option.value), ["", "5"]);
    search.value = "該当なし"; search.oninput();
    assert.match(content(picker.note), /該当する患者がいません/);
  } finally {
    sandbox.readPatientRows = saved; Object.assign(home, before); document.activeElement = focused;
  }
}

function checkClaimHint() {
  const hint = /請求済みにするには、先に訪問を実施済みにしてください/;
  const editor = (status, claim = "pending", no_claim = false, kind = "pharmacy.home_visit") => sandbox.visitTaskEditor(
    {visit_id: 12, patient_id: 5, patient_name: "合成患者", visit_date: "2099-04-02", status, kind},
    {version: 1, visit_tasks: {collection: "none", prescription: "none", paperwork: "none", claim,
      billing: {no_claim, reason: "changing", revision: "b1"}}}, () => {});
  const open = editor("planned"), claim = open.querySelector('[name="claim"]');
  const note = find(open, node => hint.test(node.textContent));
  assert.ok(note);
  assert.equal(claim["aria-describedby"], note.id);
  for (const form of [editor("done"), editor("planned", "submitted"), editor("planned", "pending", true),
    editor("planned", "none", false, "pharmacy.task.collection")]) assert.doesNotMatch(content(form), hint);
}

// The first operator is often chosen after the server asked for one: what was typed until then is that operator's.
async function checkFirstOperatorKeepsInput() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), Input = document.createElement("input").constructor;
  const saved = {api: sandbox.api, fetch: sandbox.fetch, readPatientRows: sandbox.readPatientRows, reviewAction: sandbox.reviewAction,
    startNotificationCenter: sandbox.startNotificationCenter};
  const before = Object.fromEntries(["enabled", "resident", "readOnly", "actor", "mode", "officeSection", "staff", "meta", "day", "csrf",
    "page", "visitMap", "routes", "user", "scope"].map(key => [key, home[key]]));
  const select = document.getElementById("hc-actor"), chosen = select.value, own = Object.getOwnPropertyDescriptor(Input.prototype, "validity");
  let asked = 0;
  const posts = [];
  const choose = async id => {select.value = id; await select.onchange(); await settle();};
  try {
    Input.prototype.reportValidity = () => true;
    Object.defineProperty(Input.prototype, "validity", {configurable: true, get: () => ({valid: true})});
    Object.assign(home, {enabled: true, resident: false, readOnly: false, actor: null, mode: "visits", day: "2026-06-16", csrf: "synthetic",
      visitMap: true, routes: true, user: null, scope: "all",
      staff: [1, 2].map(id => ({staff_id: id, name: `合成 職員${id}`, active: true, version: 1})),
      meta: {qualifications: {}, roles: {}, visit_kinds: {synthetic: "合成の訪問"}, staff_event_kinds: {training: "研修"}, meeting_kinds: {}}});
    sandbox.startNotificationCenter = () => {};
    sandbox.reviewAction = async () => {asked++; return false;};
    sandbox.api = async kind => kind === "hc/schedule" ? {visits: [], events: []} : kind === "hc/urgent-staffing" ? {proposals: []} : {items: [], days: []};
    sandbox.fetch = async (route, options) => {
      const body = JSON.parse(options.body), op = route.replace("api/hc/", "");
      posts.push([op, body]);
      if (!body.actor) return reply({error: "actor_required"}, false);
      return reply(op === "route.map" ? {state: "ready", origin: null, items: []} : {});
    };
    await run('showDay("2026-06-16")');
    const page = home.page, map = page.querySelector(".visit-map-panel");
    map.open = true; await map.ontoggle();
    assert.match(content(map), /操作者を選んでください/);
    const form = page.querySelector(".event-add").querySelectorAll("form").at(-1), title = form.querySelector('[name="title"]');
    form.querySelector('[name="staff_id"]').value = "1"; title.value = "合成の研修";
    form.dispatchEvent(new StubEvent("input", {bubbles: true}));
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.match(content(form), /操作者を選んでください/);
    await choose("1");
    assert.deepEqual([home.actor, asked], [1, 0], "nothing typed so far belongs to another operator");
    assert.ok(home.page === page && page.contains(form), "the day is not rebuilt around the form");
    assert.equal(title.value, "合成の研修");
    assert.equal(posts.at(-1)[0], "route.map", "the open map is read for the new operator");
    await form.onsubmit({preventDefault() {}}); await settle();
    const sent = posts.filter(([op]) => op === "staff-event.create").at(-1)[1];
    assert.deepEqual([sent.actor, sent.values.title], [1, "合成の研修"]);
    run("trackEditor")(form, false);

    // One operator to another still asks first, and a refusal keeps the first one.
    await run('showDay("2026-06-16")');
    const other = home.page.querySelector(".event-add").querySelectorAll("form").at(-1);
    other.querySelector('[name="title"]').value = "合成の休み";
    other.dispatchEvent(new StubEvent("input", {bubbles: true}));
    await choose("2");
    assert.deepEqual([home.actor, asked], [1, 1]);
    run("trackEditor")(other, false);

    Object.assign(home, {actor: null, mode: "office", officeSection: "urgent"}); select.value = "";
    sandbox.readPatientRows = async () => [{patient_id: 7, name: "合成 患者", kana: "", version: 1}];
    await run("showOffice()"); await settle();
    const urgent = home.page.querySelector(".urgent-form"), planner = urgent.querySelector(".urgent-plan");
    const minutes = urgent.querySelectorAll("input").find(input => input.type === "number");
    minutes.value = "25";
    await choose("1");
    assert.ok(home.page.contains(urgent), "the conditions alone are kept too");
    assert.equal(minutes.value, "25");
    await choose(""); // Dropping the operator rebuilds the page, as before.
    const fresh = home.page.querySelector(".urgent-form"), plan = fresh.querySelector(".urgent-plan");
    assert.notEqual(fresh, urgent);
    plan.open = true; plan.ontoggle(); await settle();
    const [staff, add] = plan.querySelectorAll("select");
    staff.value = "1"; fresh.querySelector(".urgent-fields").querySelector("select").value = "synthetic";
    add.value = "7"; add.onchange();
    assert.ok(run("pageDrafts.has(urgentDraft)"), "patients picked before an operator are protected from leaving");
    const button = plan.querySelector(".button-primary");
    assert.equal(button.disabled, true);
    asked = 0;
    await choose("1");
    assert.equal(asked, 0);
    assert.equal(home.page.contains(fresh) && plan.querySelector(".urgent-chosen").children.length, 1);
    assert.ok(run("hasEditors")(home.page), "an attributed selection is protected as an edit");
    assert.ok(run("urgentDraft === null"));
    assert.equal(button.disabled, false);
    assert.doesNotMatch(content(plan.querySelector(".urgent-status")), /操作者|条件を変更/);
    await button.onclick();
    const asks = posts.filter(([op]) => op === "visit-proposal.preview");
    assert.deepEqual([asks.length, asks[0][1].actor, asks[0][1].patient_ids], [1, 1, [7]]);
    run("trackEditor")(fresh, false);
  } finally {
    delete Input.prototype.reportValidity;
    if (own) Object.defineProperty(Input.prototype, "validity", own); else delete Input.prototype.validity;
    Object.assign(sandbox, saved); Object.assign(home, before); select.value = chosen;
  }
}


// --- #1843. 時間表の重なり: 終端を含めない判定と両方向の到達 ---
async function checkTimeGridOverlaps() {
  const run = code => vm.runInContext(code, sandbox);
  const visit = (id, start, minutes, attrs = {}) => ({visit_id: id, patient_id: id, patient_name: "合成 患者" + id,
    start_time: start, status: "planned", kind: "pharmacy.visit", visit_date: "2026-06-16", version: 1,
    staff_id: 1, staff_name: "合成 職員", planned_minutes: minutes, ...attrs});
  // 13:00〜14:00 と 14:00 開始は重ならない。13:35 開始は重なる。
  const first = visit(1, "13:00", 60), touching = visit(2, "14:00", 30), cutting = visit(3, "13:35", 30);
  // 接するだけの2件: 13:00〜13:30 と 13:30〜14:00 は重ならない。
  let pairGrid = sandbox.timeGrid("2026-06-16", [first, touching], [], []);
  document.body.append(pairGrid);
  assert.equal(pairGrid.querySelectorAll(".time-grid-overlap-link").length, 0,
    "14:00 開始は 13:00〜14:00 と接するだけで重ならない");
  pairGrid.remove();
  let grid = sandbox.timeGrid("2026-06-16", [first, cutting], [], []);
  document.body.append(grid);
  const linkOf = key => grid.querySelector(`[data-grid-key="visit:${key}"]`);
  const overlapOf = key => {
    const cell = linkOf(key)?.closest("td");
    return cell ? [...cell.querySelectorAll(".time-grid-overlap-link")].map(node => content(node)) : [];
  };
  assert.equal(overlapOf(1).length, 1, "13:35 開始とは重なる");
  assert.equal(overlapOf(3).length, 1, "重なりは両方向に出る");
  assert.match(overlapOf(1)[0], /13:35/);
  assert.match(overlapOf(1)[0], /合成 患者3/);
  assert.match(overlapOf(3)[0], /13:00〜14:00/);
  // 文字一覧とタップで相手へ到達し、予定の操作（詳細を開く等）を誤発火しない。
  const jump = linkOf(3).closest("td").querySelector(".time-grid-overlap-link");
  const before = document.activeElement;
  let stopped = true;
  jump.onclick({stopPropagation: () => {}, preventDefault: () => {}});
  assert.equal(document.activeElement, linkOf(1), "タップで重なった相手の予定へ移る");
  assert.equal(grid.querySelectorAll(".time-grid-overlap-link").length, 2, "重なった2件だけ");
  grid.remove();
  // 担当が違えば重なりにしない。
  grid = sandbox.timeGrid("2026-06-16", [first, {...cutting, visit_id: 4, staff_id: 2, staff_name: "合成 別職員"}], [], []);
  document.body.append(grid);
  assert.equal(grid.querySelectorAll(".time-grid-overlap-link").length, 0, "担当違いは重なりにしない");
  grid.remove();
  // 同行は同行する職員の列で重なる。
  grid = sandbox.timeGrid("2026-06-16", [first, {...cutting, visit_id: 5, staff_id: 2, staff_name: "合成 同行", joined: true},
    {...first, visit_id: 6, staff_id: 2, staff_name: "合成 同行"}], [], []);
  document.body.append(grid);
  const companionCell = grid.querySelector('[data-grid-key="visit:5:2"]')?.closest("td") ||
    grid.querySelectorAll("td")[2];
  assert.ok(grid.querySelectorAll(".time-grid-overlap-link").length >= 2, "同行先の列でも重なる");
  grid.remove();
  // 取消・所要不明・終日は重なりに数えない。所要不明は空白を空き時間と読ませないよう示す。
  grid = sandbox.timeGrid("2026-06-16", [first, {...cutting, visit_id: 7, status: "cancelled"},
    {...cutting, visit_id: 8, planned_minutes: null}], [],
    [{event_id: 1, staff_id: 1, staff_name: "合成 職員", title: "終日の予定", all_day: 1}]);
  document.body.append(grid);
  assert.equal(grid.querySelectorAll(".time-grid-overlap-link").length, 0, "取消と所要不明は重なりに数えない");
  assert.match(content(linkOf(8)), /所要時間は未定/);
  assert.doesNotMatch(content(linkOf(1)), /所要時間は未定/);
  grid.remove();
  // 日またぎ: 23:50〜翌00:20 と 23:55 開始は重なる。
  grid = sandbox.timeGrid("2026-06-16", [visit(1, "23:50", 30), visit(2, "23:55", 30)], [], []);
  document.body.append(grid);
  assert.equal(grid.querySelectorAll(".time-grid-overlap-link").length, 2, "日またぎの区間も重なる");
  grid.remove();
  // 会議は出席者の列で訪問と重なる。開始だけの実績は予定の比較に変換しない。
  const meeting = {meeting_id: 1, kind: "care_conference", start_time: "13:15", end_time: "14:00",
    staff_ids: [1], patient_name: null, patient_id: null, staff_id: 1};
  grid = sandbox.timeGrid("2026-06-16", [{...first, actual_start_time: "13:05"}], [], [], [meeting]);
  document.body.append(grid);
  const overlaps = grid.querySelectorAll(".time-grid-overlap-link");
  assert.ok(overlaps.length >= 2, "会議と訪問の重なり");
  assert.match(content(grid), /13:15〜14:00/);
  grid.remove();
}

// ---------- N07: why one appointment changed, and what one bulk operation did ----------
const HISTORY = "hc/history/visit", BATCH = "hc/history/batch";
const deferred = () => {let resolve, reject; const promise = new Promise((done, fail) => {resolve = done; reject = fail;}); return {promise, resolve, reject};};
const visitChange = (version, extra = {}) => ({at: 1798700000 + version, kind: "visit.update", kind_label: "訪問の変更", actor: "合成職員" + version,
  entity_id: 71, version, visit_date: "2099-04-02", start_time: "10:00", fields: [{field: "担当", before: 2, after: 3}], ...extra});
const batchEntry = (kind, fields, extra = {}) => ({at: 1798700100, kind, kind_label: "その他の操作", actor: "合成職員乙", entity_id: 9, version: null,
  visit_date: null, start_time: null, fields: Object.entries(fields).map(([field, after]) => ({field, before: null, after})), ...extra});
const applied = visits => batchEntry("visit_batch.apply", {count: visits.length, "種類": "core.reassign", visit_ids: visits});
const undone = (reverted_items, skipped = []) => batchEntry("visit_batch.revert", {reverted_items, skipped}, {at: 1798700200, actor: "合成職員丙"});

async function withVisitHistory(check) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const parts = visitParts();
  const saved = Object.fromEntries(["api", "hcPost", "setScreen", "reviewAction", "visitWork"].map(key => [key, sandbox[key]]));
  const box = document.createElement("div"), h = {run, home, box, reads: [], others: [], writes: [], answers: {}, live: true};
  document.body.append(box);
  const visit = {visit_id: 71, patient_id: 7, visit_date: "2099-04-02", start_time: "10:00", staff_id: 3, version: 4, status: "planned",
    kind: "core.other", created_at: 123};
  try {
    Object.assign(home, {actor: 1, scope: "all", scopeResolved: null, readOnly: false});
    sandbox.visitWork = () => null;
    for (const name of ["hcPost", "setScreen", "reviewAction"]) sandbox[name] = async (...args) => {h.writes.push([name, ...args]);};
    sandbox.api = withoutTags(async (kind, params = {}) => {
      if (!Object.hasOwn(h.answers, kind)) {h.others.push(kind); return {items: []};}
      h.reads.push([kind, {...params}]);
      return h.answers[kind](params);
    });
    // The row behind a day card, a month's day and the patient's own list is this one.
    await run("patientVisits")(box, {patient_id: 7, name: "合成 太郎"}, async () => {}, () => h.live, true, visit.visit_date,
      async () => {}, async () => ({items: [visit], more: false}), {visit: 71, date: visit.visit_date});
    parts.keep(box);
    h.open = async (start, on = true, root = box) => {
      const summary = find(root, node => node.tagName === "summary" && content(node).trim().startsWith(start));
      assert.ok(summary, start + " の入口がない");
      summary.parentNode.open = on;
      await summary.parentNode.ontoggle();
      return summary.parentNode;
    };
    h.history = on => h.open("この訪問の変更履歴", on);
    await check(h);
    assert.deepEqual(h.writes, [], "reading a history saves nothing, moves nowhere and asks nothing");
    assert.ok(!h.others.includes("hc/visit-batch"), "the withheld values are not looked up elsewhere");
  } finally {
    for (const control of sandbox.editingControls(box)) sandbox.trackEditor(control, false);
    parts.close();
    box.remove(); Object.assign(sandbox, saved);
    for (const key of Object.keys(home)) if (!(key in before)) delete home[key];
    Object.assign(home, before);
  }
}

const checkOneVisitHistory = () => withVisitHistory(async h => {
  const rows = [visitChange(4, {fields: [{field: "担当", before: 2, after: 3}, {field: "備考", changed: true}]}), visitChange(3), visitChange(2)];
  h.answers[HISTORY] = ({offset}) => offset ? {items: [visitChange(1, {kind: "visit.create"})], more: false, offset: 53} : {items: rows, more: true, offset: 50};
  assert.deepEqual(h.reads, [], "nothing is read before the reader asks");
  const panel = await h.history();
  assert.deepEqual(h.reads, [[HISTORY, {id: 71}]]);
  assert.equal(panel.querySelectorAll(".visit-change").length, 3, "every edition is its own row");
  const row = panel.querySelector(".visit-change");
  // Which change moved the visit to another member of staff is seen without opening each one. No value is named here.
  assert.match(content(row.firstElementChild), /変更した項目　担当、備考/);
  assert.doesNotMatch(content(row.firstElementChild), /職員ID/);
  row.open = true; await row.ontoggle();
  assert.match(content(row), /訪問番号 71.*合成職員4.*職員ID 2 → 職員ID 3.*備考.*変更あり/s);
  // The next page is counted in rows shown, not in the server's page size.
  await button(panel, "以前の変更を表示").onclick();
  assert.deepEqual(h.reads.at(-1), [HISTORY, {id: 71, offset: 3}]);
  assert.equal(panel.querySelectorAll(".visit-change").length, 4);
  assert.equal(button(panel, "以前の変更を表示"), null);
  assert.equal(panel.querySelectorAll("form, input, select").length, 0);
  // Closing releases it and opening reads again.
  await h.history(false);
  assert.equal(panel.querySelector(".visit-change"), null);
  h.answers[HISTORY] = () => ({items: [], more: false, offset: 50});
  await h.history();
  assert.match(content(panel), /変更の記録は見つかりません/);
  // A row of another visit is never shown as this one's.
  await h.history(false);
  h.answers[HISTORY] = () => ({items: [visitChange(4, {entity_id: 72})], more: false, offset: 50});
  await h.history();
  assert.match(content(panel), /読み込めませんでした/);
  assert.doesNotMatch(content(panel), /合成職員4/);
});

// This read has no boundary: a change saved between two pages moves every row down by one.
const checkVisitHistoryMoves = () => withVisitHistory(async h => {
  h.answers[HISTORY] = ({offset}) => offset ? {items: [visitChange(3), visitChange(2)], more: false, offset: 52} :
    {items: [visitChange(4), visitChange(3)], more: true, offset: 50};
  const panel = await h.history();
  await button(panel, "以前の変更を表示").onclick();
  assert.equal(panel.querySelectorAll(".visit-change").length, 2, "no edition is listed twice");
  assert.match(content(panel), /表示中に履歴が変わりました/);
  h.answers[HISTORY] = () => ({items: [visitChange(5), visitChange(4), visitChange(3), visitChange(2)], more: false, offset: 50});
  await button(panel, "もう一度読み込む").onclick();
  assert.equal(panel.querySelectorAll(".visit-change").length, 4);
});

const denied = () => {throw Object.assign(new Error("合成の拒否"), {code: "project_not_allowed", status: 403});};
const broken = () => {throw Object.assign(new Error("合成の失敗"), {code: "connection_failed"});};
// A refusal takes the rows already shown away. A broken connection says nothing about the reader's range.
const checkVisitHistoryDenied = () => withVisitHistory(async h => {
  const first = {items: [visitChange(4), visitChange(3)], more: true, offset: 50};
  let next = broken;
  h.answers[HISTORY] = ({offset}) => offset ? next() : first;
  const panel = await h.history();
  await button(panel, "以前の変更を表示").onclick();
  assert.equal(panel.querySelectorAll(".visit-change").length, 2);
  assert.match(content(panel), /以前の記録を読み込めませんでした/);
  next = denied;
  h.answers[HISTORY] = ({offset}) => offset ? next() : denied();
  await button(panel, "以前の変更を表示").onclick(); await settle();
  assert.equal(panel.querySelectorAll(".visit-change").length, 0);
  assert.match(content(panel), /記録を読み込めませんでした/);
  assert.doesNotMatch(content(panel), /合成職員|読み込んでいます/);
});

const checkPatientHistoryDenied = () => withVisitHistory(async h => {
  const nav = h.run("hcNav"), {invalidatePatient} = nav, PATIENT = "hc/history/patient";
  let gone = 0;
  nav.invalidatePatient = () => {++gone; h.live = false; h.box.replaceChildren();};
  try {
    const start = async () => {
      h.live = true;
      h.box.replaceChildren(h.run("historyCard")(7, () => h.live));
      await find(h.box, node => node.tagName === "button" && /履歴を読む/.test(content(node))).onclick(); await settle();
    };
    const page = {items: [visitChange(4)], more: true, through: 9};
    let next = broken;
    h.answers[PATIENT] = ({offset}) => offset ? next() : page;
    await start();
    await button(h.box, "以前の変更を表示").onclick();
    assert.equal(h.box.querySelectorAll(".visit-change").length, 1);
    assert.equal(gone, 0);
    next = denied;
    await button(h.box, "以前の変更を表示").onclick(); await settle();
    assert.equal(gone, 1, "the chart is taken away with the rows already shown");
    h.answers[PATIENT] = broken;
    await start();
    assert.equal(gone, 1);
    assert.match(content(h.box), /変更履歴を読み込めませんでした/);
    h.answers[PATIENT] = denied;
    await start();
    assert.equal(gone, 2);
    // A late refusal belongs to the chart that was left.
    const reply = deferred();
    h.answers[PATIENT] = () => reply.promise;
    const opening = start();
    await settle();
    h.live = false;
    reply.reject(Object.assign(new Error("合成の拒否"), {code: "project_not_allowed", status: 403}));
    await opening; await settle();
    assert.equal(gone, 2);
  } finally {nav.invalidatePatient = invalidatePatient;}
});

const checkVisitHistoryLateReplies = () => withVisitHistory(async h => {
  const answer = {items: [visitChange(4)], more: false, offset: 50};
  const held = async change => {
    const reply = deferred();
    h.answers[HISTORY] = () => reply.promise;
    const opening = h.history();
    await change();
    reply.resolve(answer);
    await opening; await settle();
    return content(h.box);
  };
  assert.doesNotMatch(await held(() => h.history(false)), /合成職員4/, "closed before the answer");
  const wide = await held(() => {h.home.scope = "mine"; h.home.scopeResolved = {patients: [7], projects: []};});
  assert.doesNotMatch(wide, /合成職員4|読み込んでいます/, "the range changed before the answer");
  assert.match(wide, /画面を更新/);
  // The visit was drawn for the earlier range, so opening again reads nothing for it.
  await h.history(false);
  const count = h.reads.length;
  await h.history();
  assert.equal(h.reads.length, count);
  assert.match(content(h.box), /画面を更新/);
  await h.history(false);
  Object.assign(h.home, {scope: "all", scopeResolved: null});
  h.answers[HISTORY] = () => answer;
  const panel = await h.history();
  assert.match(content(panel), /合成職員4/);
  // The next operator starts from a closed history.
  h.home.actor = 2;
  for (const control of h.box.querySelectorAll(".actor-restricted")) control.refreshActor?.();
  assert.equal(panel.open, false);
  assert.doesNotMatch(content(panel), /合成職員4/);
  h.live = false;
  const left = h.reads.length;
  await h.history();
  assert.equal(h.reads.length, left, "a screen that was left reads nothing");
});

const checkBatchHistory = () => withVisitHistory(async h => {
  h.answers[HISTORY] = () => ({more: false, offset: 50, items: [
    visitChange(4, {batches: [{batch_id: 10, kind: "core.revert", kind_label: "取り消し"}]}),
    visitChange(3, {batches: [{batch_id: 9, kind: "core.reassign", kind_label: "振り直し"}]})]});
  const panel = await h.history(), [undo, moved] = panel.querySelectorAll(".visit-change");
  for (const row of [undo, moved]) {row.open = true; await row.ontoggle();}
  assert.equal(h.reads.length, 1, "opening a change does not read its bulk operation");
  const read = async (reply, row = moved, label = "まとめ操作　振り直し（操作番号 9）") => {
    h.answers[BATCH] = () => reply;
    await h.open(label, false, row);
    const node = await h.open(label, true, row);
    assert.deepEqual([...node.querySelectorAll("button, form, input")].map(control => content(control).trim()).filter(text => text !== "もう一度読み込む"), [],
      "nothing here undoes or edits");
    assert.doesNotMatch(content(node), /object Object|visit_ids|reverted_items|skipped|core\.|undefined|null/);
    return content(node);
  };
  const base = {kind: "core.reassign", kind_label: "振り直し", visits: [71, 72]};
  const whole = await read({...base, entries: [applied([71, 72])]});
  assert.deepEqual(h.reads.at(-1), [BATCH, {id: 9}]);
  assert.match(whole, /振り直し.*71、72.*元に戻した記録なし.*実行.*合成職員乙/s);
  assert.doesNotMatch(whole, /全2件|訪問番号 9(?!\d)/, "the count is of this range only, and 9 is not a visit");
  const part = await read({...base, entries: [undone([72], [{visit_id: 71, skip_reason: "already_done"}]), applied([71, 72])]});
  assert.match(part, /2件のうち1件を元に戻した/);
  assert.match(part, /元に戻した.*合成職員丙.*72.*戻さなかった.*71（実施済みです）/s);
  assert.match(await read({...base, entries: [undone([71, 72]), applied([71, 72])]}), /2件すべてを元に戻した/);
  // A second try can restore what the first one left.
  assert.match(await read({...base, entries: [undone([71]), undone([72], [{visit_id: 71, skip_reason: "future_reason"}]), applied([71, 72])]}),
    /2件すべてを元に戻した.*71（理由を確認できません）/s);
  assert.match(await read({...base, visits: [71], entries: [applied([71])]}), /今の表示範囲.*1件/s);
  // Outside the range and unknown read the same: neither is called an operation without a record.
  const none = await read({entries: [], kind: null, kind_label: null, visits: []});
  assert.match(none, /今の表示範囲では確認できません/);
  assert.doesNotMatch(none, /元に戻した|0件/);
  for (const wrong of [{...base, entries: [{...applied([71]), entity_id: 8}]}, {...base, visits: [72], entries: [applied([72])]}, {...base, entries: null}]) {
    const text = await read(wrong);
    assert.match(text, /読み込めませんでした/);
    assert.doesNotMatch(text, /合成職員乙/);
  }
  // The undo itself is another operation. Its record is kept with the original, so nothing is missing here.
  const back = await read({kind: "core.revert", kind_label: "取り消し", visits: [71], entries: []}, undo, "まとめ操作　元に戻した変更（操作番号 10）");
  assert.match(back, /1つ前の変更/);
  assert.doesNotMatch(back, /元に戻した記録なし|見つかりません/);
  // A slow answer for one operation is dropped when it is closed first.
  const late = deferred();
  h.answers[BATCH] = () => late.promise;
  await h.open("まとめ操作　振り直し", false, moved);
  const waiting = h.open("まとめ操作　振り直し", true, moved);
  await h.open("まとめ操作　振り直し", false, moved);
  late.resolve({...base, entries: [applied([71, 72])]});
  await waiting;
  assert.doesNotMatch(content(moved), /合成職員乙/);
});

// A day card opens the patient, not the visit. The reason for a changed visit is read beside the card, without leaving the day.
const checkDayVisitHistory = () => withVisitHistory(async h => {
  const row = (visit_id, extra) => ({visit_id, patient_id: visit_id, patient_name: "合成 患者" + visit_id, visit_date: "2099-04-02", start_time: "10:00",
    staff_id: 3, staff_name: "合成 三", version: 2, status: "planned", kind: "core.other", created_at: 123, ...extra});
  const wraps = [row(71, {}), row(72, {status: "done"}), row(73, {status: "cancelled"}), row(74, {version: 1})]
    .map(visit => h.run("visitMoveWrap")(visit, () => {}));
  h.box.replaceChildren(...wraps);
  const entries = wraps.map(wrap => find(wrap, node => node.tagName === "summary" && content(node).trim() === "変更履歴"));
  // Only a visit written again after its registration has a change to explain.
  assert.deepEqual(entries.map(Boolean), [true, true, true, false]);
  assert.match(entries[0].getAttribute("aria-label"), /変更履歴.*合成 患者71.*患者ID 71/);
  assert.deepEqual(h.reads, []);
  h.answers[HISTORY] = ({id}) => ({items: [visitChange(2, {entity_id: id})], more: false, offset: 50});
  const panel = await h.open("変更履歴", true, wraps[1]);
  assert.deepEqual(h.reads, [[HISTORY, {id: 72}]]);
  assert.match(content(panel), /訪問番号 72.*合成職員2/s);
  // A resident's row in a round is one appointment too.
  const visits = [row(75, {staff_id: 1}), row(76, {version: 1, staff_id: 1})];
  const round = h.run("roundCard")({round_id: 5, facility_id: 1, facility_name: "合成施設", unit_id: null, round_date: "2099-04-02", start_time: "10:00",
    status: "planned", staff_id: 1, staff_name: "合成 一", version: 1, visits_digest: "a".repeat(64), visits});
  assert.deepEqual([...round.querySelectorAll("li")].map(item => /変更履歴/.test(content(item))), [true, false]);
});

async function checkVisitCauseRecordPicker() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc");
  const before = {meta: home.meta, scope: home.scope, actor: home.actor, scopeResolved: home.scopeResolved,
    api: sandbox.api, modules: home.modules, reviewAction: sandbox.reviewAction, csrfPost: sandbox.csrfPost,
    newRequestKey: sandbox.newRequestKey};
  const reads = [];
  try {
    home.scope = "mine";
    home.actor = 1;
    home.scopeResolved = {patients: [4], projects: []};
    home.meta = {...home.meta, modules: [{name: "pharmacy"}, {name: "clinic"}],
      visit_causes: {"core.cause.rx_change": "処方の変更", "core.cause.phone": "電話", "core.cause.mcs_post": "MCS の投稿"},
      visit_cause_targets: {
        "core/visit": {label: "訪問", causes: ["core.cause.rx_change", "core.cause.phone"]},
        "pharmacy/prescription": {label: "処方", causes: ["core.cause.rx_change"]},
      }};
    sandbox.api = async (route, params) => {
      reads.push([route, {...params}]);
      if (route === "hc/pharmacy/prescriptions") return params.offset ? {items: [
        {prescription_id: 34, version: 2, issued_on: "2026-11-01", institution: "合成旧医院", drug_name: "合成旧薬"}],
        more: false} : {items: [
        {prescription_id: 31, version: 4, issued_on: "2026-12-01", institution: "合成医院", drug_name: "合成薬"}], more: true};
      if (route === "hc/visits") return {items: [
        {visit_id: 71, patient_id: 4, visit_date: "2026-12-20", start_time: "10:00", kind: "core.other",
          status: "planned", version: 2},
        {visit_id: 72, patient_id: 4, visit_date: "2026-12-19", start_time: null, kind: "core.other",
          status: "cancelled", version: 3}], more: false};
      throw new Error(route);
    };
    const form = run("patientVisitForm")({patient_id: 4, name: "合成 花子"}, null, async () => {});
    const cause = actualField(form, "cause"), ref = actualField(form, "cause_ref");
    cause.value = "core.cause.rx_change";
    cause.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(ref.closest(".hc-field").hidden, true, "the reference number is never typed");
    assert.match(content(form), /関連する記録は未選択/);

    await button(form, "記録を選ぶ").onclick();
    assert.deepEqual(reads, []);
    await button(form, "処方から選ぶ").onclick();
    await settle();
    assert.deepEqual(reads.at(-1), ["hc/pharmacy/prescriptions", {patient: 4, offset: 0, part: "cause-targets", scope: "mine", actor: 1}]);
    await button(form, "前の記録を表示").onclick();
    await settle();
    assert.deepEqual(reads.at(-1), ["hc/pharmacy/prescriptions",
      {patient: 4, offset: 1, part: "cause-targets", scope: "mine", actor: 1}]);
    assert.match(content(form), /合成旧医院/);
    find(form, node => node.className?.split(" ").includes("sheet-post") && content(node).includes("処方 34")).onclick();
    assert.equal(ref.value, "record:pharmacy/prescription/34/2");
    assert.match(content(form), /処方 34（版 2）/);
    assert.ok(button(form, "記録を外す"));

    await button(form, "記録を選ぶ").onclick();
    await button(form, "訪問から選ぶ").onclick();
    await settle();
    assert.deepEqual(reads.at(-1), ["hc/visits", {patient: 4, offset: 0, scope: "mine", actor: 1}]);
    assert.doesNotMatch(content(form), /訪問 72/);
    find(form, node => node.className?.split(" ").includes("sheet-post") && content(node).includes("訪問 71")).onclick();
    assert.equal(ref.value, "record:core/visit/71/2");

    cause.value = "core.cause.phone";
    cause.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(ref.value, "record:core/visit/71/2", "a visit reference remains valid for another visit-based cause");
    cause.value = "core.cause.mcs_post";
    cause.dispatchEvent(new StubEvent("change", {bubbles: true}));
    assert.equal(ref.value, "", "an incompatible record is not silently kept");
    assert.match(content(form), /投稿は未選択/);

    const host = document.createElement("div");
    document.body.append(host);
    try {
      home.meta = {...home.meta, visit_kinds: {"core.other": "その他"}};
      sandbox.reviewAction = async () => true;
      sandbox.newRequestKey = () => "synthetic-only";
      const read = sandbox.api;
      sandbox.api = async (route, params) => {
        if (route === "hc/visit-move-preview") return {preview: {visit_id: null, patient_id: 4, version: null,
          visit_date: params.visit_date, start_time: params.start_time === "none" ? null : params.start_time,
          staff_id: params.staff_id === "none" ? null : Number(params.staff_id), kind: params.kind}, warnings: [], day_token: "synthetic-day"};
        return read(route, params);
      };
      sandbox.csrfPost = async () => ({ok: false, data: {error: "invalid_fields", fields: ["cause_ref"]}});
      const refused = run("patientVisitForm")({patient_id: 4, name: "合成 花子"}, null, async () => {}, "2026-12-20",
        {defaults: {cause: "core.cause.rx_change", cause_ref: "record:pharmacy/prescription/31/4"}});
      host.append(refused);
      const choose = button(refused, "記録を選ぶ");
      await refused.onsubmit({preventDefault() {}});
      const issue = refused.querySelector(".form-problems")?.querySelector("button");
      assert.ok(issue, "the refused reference is listed in the input-error summary");
      assert.equal(choose.closest(".hc-field").classList.contains("invalid"), true,
        "the explanation is beside the record choice, not inside the hidden input's box");
      issue.onclick();
      assert.equal(document.activeElement, choose, "the error summary moves to the record choice button");
      actualField(refused, "cause_ref").dispatchEvent(new StubEvent("input", {bubbles: true}));
      assert.equal(choose.closest(".hc-field").classList.contains("invalid"), false, "choosing again clears the picker error");
      assert.equal(choose.getAttribute("aria-describedby"), null);
      refused.remove();
    } finally {host.remove();}
    form.remove();

    const turn = sandbox.careScopeGuard();
    turn.workTarget = {patient: 4, prescription: 31, prescriptionVersion: 4, current: turn};
    const inherited = run("visitCauseContextDefault")(4, turn);
    assert.equal(inherited.cause, "core.cause.rx_change");
    assert.equal(inherited.cause_ref, "record:pharmacy/prescription/31/4");
    const carried = run("patientVisitForm")({patient_id: 4, name: "合成 花子"}, null, async () => {}, "", {defaults: inherited});
    assert.equal(actualField(carried, "cause").value, "core.cause.rx_change");
    assert.equal(actualField(carried, "cause_ref").value, "record:pharmacy/prescription/31/4");
    assert.match(content(carried), /処方 31（版 4）/);
    carried.remove();

    const activeTargets = {...home.meta.visit_cause_targets};
    home.meta = {...home.meta, known_visit_cause_targets: activeTargets,
      visit_cause_targets: {}};
    const disabledOwner = run("patientVisitForm")({patient_id: 4, name: "合成 花子"}, null, async () => {}, "", {defaults: inherited});
    assert.match(content(disabledOwner), /処方 31（版 4）/, "a stored reference remains visible after its owner is disabled");
    assert.equal(find(disabledOwner, node => node.textContent === "記録を選ぶ").hidden, true);
    assert.equal(find(disabledOwner, node => node.textContent === "記録を外す").hidden, false);
    assert.equal(actualField(disabledOwner, "cause_ref").closest(".hc-field").hidden, true);
    disabledOwner.remove();
    home.meta = {...home.meta, visit_cause_targets: activeTargets};

    home.meta.visit_cause_targets["clinic/instruction"] = {label: "診療指示", causes: ["core.cause.physician_order"]};
    home.modules = {...home.modules, clinic: {causeTargets: {instruction: {
      fromWorkTarget: () => ({id: 31, version: 1, cause: "core.cause.physician_order"})}}}};
    assert.deepEqual(Object.keys(run("visitCauseContextDefault")(4, turn)), [], "two possible owners are never guessed");
  } finally {
    run("changedEditors.clear(); syncUnloadGuard()");
    home.meta = before.meta;
    home.scope = before.scope;
    home.actor = before.actor;
    home.scopeResolved = before.scopeResolved;
    sandbox.api = before.api;
    sandbox.reviewAction = before.reviewAction;
    sandbox.csrfPost = before.csrfPost;
    sandbox.newRequestKey = before.newRequestKey;
    home.modules = before.modules;
  }
}

module.exports = [
  collected("1843 checkTimeGridOverlaps", checkTimeGridOverlaps),
  collected("N07 a changed visit on the day", checkDayVisitHistory),
  collected("N07 one visit's history is read on request", checkOneVisitHistory),
  collected("N07 a change saved between two pages", checkVisitHistoryMoves),
  collected("N07 late replies, another range and another operator", checkVisitHistoryLateReplies),
  collected("a refused page of one visit's history", checkVisitHistoryDenied),
  collected("a refused page of a patient's history", checkPatientHistoryDenied),
  collected("N07 a bulk operation and its undo", checkBatchHistory),
  collected("visit recording review resumes at its statement", checkAudioResumeOpensTheStatementOfADoneVisit),
  direct(checkBulkLinkReview),
  collected("checkRoomIntake", checkRoomIntake),
  collected("checkQuietRooms", checkQuietRooms),
  direct(checkRouteStaffRace),
  collected("checkRouteKeepsInputsWhileAway", checkRouteKeepsInputsWhileAway),
  whenPharmacy(collected("checkSuggestionKeepsInputsWhileAway", checkSuggestionKeepsInputsWhileAway)),
  collected("checkPatientPickerFailure", checkPatientPickerFailure),
  whenPharmacy(collected("checkClaimHint", checkClaimHint)),
  direct(checkScheduleRotation),
  direct(checkDayScheduleAndOutput),
  direct(checkDayAvailability),
  direct(checkConferenceFields),
  direct(checkHistoryPages),
  direct(checkPatientVisitReview),
  direct(checkPatientLabels),
  direct(checkVisitSlots),
  collected("contributed reports beside the visit list", checkContributedReports),
  collected("checkVisitSlotMinutes", checkVisitSlotMinutes),
  direct(checkVisitMove),
  collected("V-3 checkVisitActualTimesForm", checkVisitActualTimesForm),
  collected("visit completion pending with unchanged defaults", checkVisitCompletionPending),
  collected("the row of a visit recorded as done while its editor is open", checkRowAfterVisitDone),
  collected("the day after a visit whose progress changed is closed", checkDayAfterVisitRun),
  collected("the day after a contact is recorded from a visit", checkDayAfterVisitContact),
  collected("recorded visit progress labels", checkVisitProgressLabels),
  collected("V-3p checkPharmacyVisitActualTimes", checkPharmacyVisitActualTimes),
  whenPharmacy(collected("選択した訪問から記録を開始する", checkRecordFromSchedule)),
  whenPharmacy(collected("調剤から新しい訪問を予定して同じ指図へ戻る", checkScheduleFromOrder)),
  collected("状態の表にない訪問の操作を出さない", checkVisitStateControls),
  whenPharmacy(collected("同日の実績確定後に履歴から使用回ごとに確認", checkVisitSplitHistory)),
  whenPharmacy(collected("訪問の目的と申し送り、印の読取り失敗", checkVisitPurposeHistory)),
  whenPharmacy(collected("訪問のきっかけの記録を番号入力なしで選ぶ", checkVisitCauseRecordPicker)),
  collected("V-4 checkVisitActualTimesDisplay", checkVisitActualTimesDisplay),
  direct(checkVisitTargetReads),
  collected("A2-13d checkVisitTargetFirstRow", checkVisitTargetFirstRow),
  collected("checkFirstOperatorKeepsInput", checkFirstOperatorKeepsInput),
];
