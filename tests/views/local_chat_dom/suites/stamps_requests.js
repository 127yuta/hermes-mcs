"use strict";
// Local stamps, feedback, and requests with their receipts.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {StubEvent, document, timers, sandbox, realApi, content, button, tick, settle, runTimers, reply,
  lostAnswers, buttonTexts} = require("../runtime");
const {a1Day, a1Post, a1Run, a1Flush, a1Col, a1Open, a1Close, a1Saved} = require("../chat_support");
const {residentSession, requestForm} = require("../resident_support");
const {direct} = require("../registry");

// ---------- Resident-screen write paths (ops.js): stamps, requests and their receipts ----------
async function checkStampOperatorSettings() {
  const run = code => vm.runInContext(code, sandbox);
  const hc = run("hc"), old = {...hc};
  const {fetch, reviewAction, checkResidentSession, newRequestKey, awaitOpsReceipt} = sandbox;
  const people = [
    {staff_id: 1, name: "合成 甲", active: true, allowed: false},
    {staff_id: 2, name: "合成 乙", active: false, allowed: true},
    {staff_id: 3, name: "合成 丙", active: false, allowed: false},
  ];
  const reads = [], posts = [], checks = [], reviews = [], queued = [];
  const view = {operators: people, version: "revision-1", enabled: true, account_configured: true};
  let answer = null, hold, fail = false, whileSaving = null, publish = true, failList = false, revision = 1;
  let unresolved = false;
  const panel = (current = () => true) => run("stampOperatorSettings")(current);
  const open = async box => {box.open = true; box.ontoggle(); await tick();};
  try {
    residentSession();
    Object.assign(hc, {officeWide: true, readOnly: false, staffAdmin: true, stamps: "not_operator"});
    // Keep the real request path, including the allowed write destinations and CSRF headers.
    sandbox.fetch = async (route, options) => {
      const reply = (status, result) => ({ok: status === 200, status, json: async () => JSON.parse(JSON.stringify(result))});
      if (!options.method || options.method === "GET") {
        if (route.startsWith("api/ops/receipt")) {
          if (unresolved) return reply(200, {receipt: {outcome: "queued"}});
          const applied = queued.shift() || {};
          if (publish) {
            people.find(person => person.staff_id === applied.staff_id).allowed = applied.allowed;
            view.version = "revision-" + ++revision;
          }
          return reply(200, {receipt: {outcome: "applied"}});
        }
        reads.push(route);
        if (failList) return reply(503, {error: "settings_unavailable"});
        return reply(200, {...view, all_local_operators_listed: true,
          operators: people.filter(person => person.active || person.allowed)});
      }
      assert.equal(options.headers["X-MCS-CSRF"], "synthetic");
      const data = JSON.parse(options.body);
      posts.push([route, data]);
      if (fail === "enqueue_failed") return reply(503, {error: fail});
      if (fail) return reply(409, {error: "settings_changed"});
      await new Promise(resolve => {hold = resolve;});
      queued.push(data);
      return reply(200, {outcome: "queued", command_id: data.command_id, payload_hash: "payload-1"});
    };
    sandbox.checkResidentSession = async opts => {checks.push(opts.fresh); whileSaving?.(); return true;};
    sandbox.newRequestKey = () => "request-key";
    sandbox.reviewAction = async review => {reviews.push(review); return answer;};
    const box = panel();
    assert.equal(reads.length, 0, "opening settings does not load the roster");
    await open(box);
    assert.deepEqual(reads, ["api/hc/stamp-operators?"]);
    assert.doesNotMatch(content(box), /合成 丙/);
    const inactive = box.querySelectorAll(".stamp-operator-row")[1];
    assert.match(content(inactive), /合成 乙\s*（職員ID 2）\s*無効\s*登録済み\s*解除/);
    assert.deepEqual(box.querySelectorAll("button").map(b => b.textContent), ["登録", "解除"]);
    const enroll = box.querySelector("button");
    await enroll.onclick();
    assert.match(reviews[0].reason.label, /必須/);
    answer = "  ";
    await enroll.onclick();
    assert.equal(posts.length, 0, "neither cancel nor whitespace approves a change");
    answer = "  担当者変更  ";
    enroll.focus();
    const pending = enroll.onclick();
    await tick();
    await enroll.onclick();
    assert.deepEqual(posts, [["api/hc/stamp-operators", {staff_id: 1, allowed: true,
      version: "revision-1", command_id: "request-key", reason: "担当者変更", confirm_human: true}]]);
    const again = panel();
    await open(again);
    assert.equal(reads.length, 1, "a reopened panel waits for any in-flight save");
    hold();
    await pending;
    await tick();
    assert.deepEqual(checks, [true]);
    const removal = box.querySelector("button");
    assert.equal(removal.textContent, "解除");
    assert.equal(document.activeElement, removal, "the same person's new button takes the focus");
    assert.equal(again.querySelector("button").textContent, "解除");
    fail = true;
    const elsewhere = document.createElement("input"), second = again.querySelectorAll("button")[1];
    second.focus();
    whileSaving = () => elsewhere.focus();
    await second.onclick();
    whileSaving = null;
    assert.equal(document.activeElement, elsewhere, "a reader who moved on keeps their place");
    assert.equal(posts[1][1].staff_id, 2);
    assert.equal(posts[1][1].allowed, false);
    assert.equal(posts[1][1].version, "revision-2");
    assert.match(content(again), /別の変更/);
    assert.equal(posts.length, 2, "a conflict only re-reads, never re-submits");
    people[0].allowed = false;
    view.registration_full = true;
    again.open = false; again.ontoggle();
    await open(again);
    assert.match(content(again), /上限/);
    assert.equal(again.querySelector("button").disabled, true);
    assert.equal(again.querySelectorAll("button")[1].disabled, false);
    await again.querySelector("button").onclick();
    assert.equal(posts.length, 2, "a full roster still allows removal, never an extra registration");
    const stale = again.querySelectorAll("button")[1];
    assert.equal(stale.disabled, false);
    hc.user = {...hc.user, staff_id: 4};
    await stale.onclick();
    assert.equal(posts.length, 2, "a different login cannot act on the old list");
    fail = false;
    const last = panel();
    await open(last);
    const leaving = last.querySelectorAll("button")[1];
    leaving.focus();
    const leave = leaving.onclick();
    await tick();
    hold();
    await leave;
    assert.equal(last.querySelectorAll(".stamp-operator-row").length, 1);
    assert.equal(document.activeElement, last.querySelector(".state-note"), "a person who left the list hands the focus to the result");
    assert.match(content(last), /解除しました/);
    // A committed receipt precedes publication, which can be delayed, fail or
    // be superseded by another change. None of those should invite a replay.
    people[0].allowed = true;
    view.registration_full = false;
    publish = false;
    const slow = panel();
    let changes = 0;
    slow.onOperatorChange = () => {changes++;};
    await open(slow);
    const saving = slow.querySelector("button").onclick();
    await tick();
    hold();
    await saving;
    const submitted = posts.length;
    assert.doesNotMatch(content(slow), /解除しました/);
    assert.match(content(slow), /現在の権限と一致しません/);
    assert.deepEqual(slow.querySelectorAll("button").map(b => b.textContent), ["送信権限を確認"]);
    failList = true;
    slow.querySelector("button").focus();
    await slow.querySelector("button").onclick();
    assert.equal(document.activeElement, slow.querySelector(".state-note"));
    assert.doesNotMatch(content(slow), /解除しました/);
    assert.match(content(slow), /一覧を取得できません/);
    failList = false;
    view.version = "changed-other-operator";
    people[2].allowed = true;
    slow.querySelector("button").focus();
    const changed = slow.querySelector("button").onclick();
    elsewhere.focus();
    await changed;
    assert.equal(document.activeElement, elsewhere, "a delayed recheck cannot pull focus back");
    assert.doesNotMatch(content(slow), /解除しました/);
    slow.open = false; slow.ontoggle();
    await open(slow);
    assert.match(content(slow), /現在の権限と一致しません/);
    const reopened = panel();
    await open(reopened);
    assert.deepEqual(reopened.querySelectorAll("button").map(b => b.textContent), ["送信権限を確認"], "another visit to settings also resumes the check");
    people[0].allowed = false;
    view.version = "removal-visible";
    slow.querySelector("button").focus();
    await slow.querySelector("button").onclick();
    assert.match(content(slow), /解除しました/);
    assert.equal(document.activeElement, slow.querySelector(".state-note"));
    assert.ok(changes > 0);
    assert.equal(posts.length, submitted, "only GETs while reconciling a delayed removal");
    const visible = run("stampAssignmentVisible");
    const removed = {staff_id: 2, allowed: false, active: false, version: "before"};
    assert.equal(visible({...view, operators: []}, removed), false);
    assert.equal(visible({...view, operators: [], all_local_operators_listed: false}, removed), false);
    assert.equal(visible({...view, operators: [], all_local_operators_listed: true}, removed), true);
    assert.equal(visible({...view, version: "before", operators: people}, removed), false);
    assert.equal(visible({...view, account_configured: false, operators: people}, removed), false);
    // Leave settings before the receipt arrives. The same login must get
    // its session refreshed, then reconcile without another write.
    publish = true;
    hc.user = {...hc.user, staff_id: 1};
    let here = true;
    const leavingPage = panel(() => here);
    await open(leavingPage);
    const priorChecks = checks.length, priorPosts = posts.length;
    const leavingSelf = leavingPage.querySelector("button").onclick();
    await tick(); here = false; hold(); await leavingSelf;
    assert.equal(checks.length, priorChecks + 1, "own permissions are refreshed off-screen");
    const returned = panel();
    await open(returned);
    assert.equal(returned.querySelector("button").textContent, "解除");
    assert.equal(posts.length, priorPosts + 1);
    // Simulate a timeout, then check the exact receipt on a new visit.
    unresolved = true;
    sandbox.awaitOpsReceipt = async () => ({outcome: "unknown"});
    const timedOut = returned.querySelector("button").onclick();
    await tick(); hold(); await timedOut;
    assert.deepEqual(returned.querySelectorAll("button").map(b => b.textContent), ["送信権限を確認"]);
    const timeoutPage = panel();
    await open(timeoutPage);
    assert.deepEqual(timeoutPage.querySelectorAll("button").map(b => b.textContent), ["送信権限を確認"]);
    const login = hc.user;
    hc.user = {...login, staff_id: 4};
    const unrelated = panel();
    await open(unrelated);
    assert.doesNotMatch(content(unrelated), /送信権限を確認|受付結果/);
    hc.user = login;
    unresolved = false;
    await timeoutPage.querySelector("button").onclick();
    assert.match(content(timeoutPage), /解除しました/);
    assert.equal(posts.length, priorPosts + 2, "a timeout and return never repeat the change");
    fail = "enqueue_failed";
    await timeoutPage.querySelector("button").onclick();
    assert.match(content(timeoutPage), /受け付けられません/);
    assert.equal(timeoutPage.querySelector("button").textContent, "登録");
    const retry = panel();
    await open(retry);
    assert.equal(retry.querySelector("button").textContent, "登録", "definite failures do not hold all operators");
    assert.equal(posts.length, priorPosts + 3, "never retry the write automatically");
    fail = false;
    sandbox.awaitOpsReceipt = awaitOpsReceipt;
    people[0].allowed = true;
    publish = false;
    here = true;
    hc.stamps = true;
    const revoke = panel(() => here);
    await open(revoke);
    const oldChecks = checks.length;
    const revoking = revoke.querySelector("button").onclick();
    await tick(); here = false; hold(); await revoking;
    assert.equal(checks.length, oldChecks, "the receipt alone is too early for an off-screen session read");
    assert.equal(hc.stamps, null);
    assert.equal(run("sessionStampPermission(true)"), null, "a background check cannot revive the old send buttons");
    assert.equal(run('sessionStampPermission("not_operator")'), "not_operator");
    people[0].allowed = false; view.version = "self-removed";
    const confirmed = panel();
    await open(confirmed);
    assert.equal(checks.length, oldChecks + 1);
    assert.match(content(confirmed), /解除しました/);
    assert.equal(posts.length, priorPosts + 4);
    view.account_configured = false;
    const unbound = panel();
    await open(unbound);
    assert.equal(unbound.querySelectorAll("button").length, 0);
    assert.match(content(unbound), /共有のMCSアカウント/);
  } finally {
    Object.assign(hc, old);
    Object.assign(sandbox, {fetch, reviewAction, checkResidentSession, newRequestKey, awaitOpsReceipt});
  }
}
async function checkLocalStampControls() {
  await checkStampOperatorSettings();
  const run = code => vm.runInContext(code, sandbox);
  residentSession();
  const post = {project_id: 101, message_id: 5, generation_id: "shown", body_state: "full"};
  const controls = self => run("localStampControls")({...post, stamps: {state: "observed", self}}).querySelector(".stamp-controls");
  assert.match(content(run("localStampControls")({...post, stamps: {state: "not_fetched"}})), /取得後に送信できます/);
  const observed = {...post, stamps: {state: "observed", self: ""}};
  const unavailable = (row, expected) => {
    const notice = run("localStampControls")(row);
    assert.match(content(notice), expected);
    assert.deepEqual(buttonTexts(notice), []);
  };
  unavailable({...post, stamps: {state: "observed", refresh_failed: true}}, /再取得に失敗/);
  unavailable({...post, stamps: {state: "observed", own_state: "unknown", self: "👀🙆"}}, /自分のスタンプを特定できません/);
  unavailable({...post, stamps: {state: "observed", own_state: "observed", archived: true}}, /アーカイブ済み/);
  unavailable({...observed, generation_id: null}, /取得時点/);
  const admin = run("hc.staffAdmin"), reader = run("hc.readOnly"), officeWide = run("hc.officeWide");
  try {
    run("hc.resident = false");
    const local = run("localStampControls")(observed);
    assert.match(content(local.querySelector("summary")), /スタンプ送信不可.*端末用/);
    assert.equal(Boolean(local.open), false);
    assert.deepEqual(buttonTexts(local), []);
    const missing = run("localStampControls")({...post, stamps: {state: "not_fetched"}});
    assert.equal(missing.dataset.unfetched, "1");
    assert.match(content(missing), /未取得・送信不可[\s\S]*端末用/);
    assert.doesNotMatch(content(missing), /取得後に送信できます/);
    const failed = run("localStampControls")({...post, stamps: {state: "not_fetched", refresh_failed: true}});
    assert.equal(failed.dataset.unfetched, undefined);
    assert.match(content(failed), /再取得失敗・送信不可[\s\S]*「更新」[\s\S]*端末用/);
    assert.deepEqual(buttonTexts(failed), []);
    run("hc.resident = true; hc.readOnly = true");
    unavailable(observed, /閲覧専用/);
    run("hc.readOnly = false; hc.staffAdmin = false; hc.stamps = 'not_operator'");
    unavailable(observed, /操作者/);
    assert.match(content(run("localStampControls")(observed).querySelector("summary")), /操作者未登録/);
    assert.doesNotMatch(run("stampSystemStatus()"), /homecare:/);
    assert.equal(run("localStampControls")(observed).querySelector("button"), null);
    run("hc.staffAdmin = true; hc.officeWide = false");
    assert.equal(run("localStampControls")(observed).querySelector("button"), null);
    run("hc.officeWide = true");
    assert.match(run("stampSystemStatus()"), /事業所の設定/);
    assert.match(content(run("localStampControls")(observed).querySelector("button")), /送信者の設定/);
    run("hc.stamps = 'sending_disabled'");
    const disabled = run("localStampControls")(observed);
    assert.match(content(disabled), /MCSアカウント/);
    assert.match(content(disabled.querySelector("button")), /送信者の設定/);
    assert.equal(disabled.querySelector(".stamp-controls"), null);
    run("hc.stamps = 'intake_unavailable'");
    unavailable(observed, /取込設定/);
    run("hc.stamps = 'config_unreadable'");
    unavailable(observed, /事業所のMacで送信設定/);
    run("hc.staffAdmin = false");
    unavailable(observed, /送信設定を読み取れません。管理者/);
    assert.equal(run("localStampControls")({...post, body_state: "deleted"}), null);
  } finally {
    Object.assign(run("hc"), {readOnly: reader, staffAdmin: admin, officeWide, stamps: true});
  }
  // Compact cards expose the same picker as standard cards without opening the secondary controls.
  const cs = run('chatColumn("feed")'), oldDensity = cs.density;
  try {
    cs.density = "compact";
    const card = row => run("chatPost")({...post, body_text: "合成の本文", body_complete: true, ...row}, cs, {feed: true});
    for (const row of [{}, {parent_id: 3, reply_card: null}]) {
      const node = card({...row, stamps: {state: "observed", self: ""}});
      assert.ok(node.querySelector(".chat-footer-keep").querySelector(".stamp-picker"));
      assert.equal(node.querySelectorAll(".stamp-picker").length, 1);
      assert.equal(Boolean(node.querySelector(".chat-tiers").querySelector(".stamp-picker")), false);
      assert.deepEqual(buttonTexts(node.querySelector(".stamp-controls")), ["見ました", "承知", "感謝", "いいね", "完了"]);
    }
    const unavailable = card({stamp_line: "スタンプ 未取得", stamps: {state: "not_fetched"}});
    assert.equal(content(unavailable).split("スタンプ 未取得").length, 2);
    assert.match(content(unavailable.querySelector(".stamp-read-problem").querySelector("summary")), /未取得・送信不可/);
    assert.ok(unavailable.querySelector(".chat-footer-keep").querySelector(".stamp-unavailable"));
    assert.equal(Boolean(unavailable.querySelector(".stamp-picker")), false);
  } finally {cs.density = oldDensity;}
  // The snapshot names one's own stamp by its emoji: that kind is not offered again, and it can be taken back.
  const menu = run("localStampControls")(observed);
  assert.equal(menu.querySelector("details"), null, "all five actions are one tap from the post");
  assert.equal(menu.querySelectorAll(".stamp-image").length, 5);
  assert.doesNotMatch(content(menu), /押すと送信/);
  assert.match(menu.getAttribute("aria-label"), /MCSスタンプ/);
  const kinds = ["viewed", "accepted", "thanked", "good", "completed"];
  const icons = ["👀", "🙆", "🙏", "👍", "✅"];
  for (const [i, self] of icons.entries()) {
    const selected = run("localStampControls")({...observed, stamps: {...observed.stamps, self}});
    assert.ok(selected.querySelector(".stamp-heading").hidden);
    const options = selected.querySelectorAll(".stamp-button");
    assert.deepEqual(options.map(option => option.dataset.stampKind), kinds);
    assert.equal(options[i].textContent, "取り消し");
    assert.ok(options[i].querySelector(".stamp-" + kinds[i]));
    assert.equal(options[i].getAttribute("aria-pressed"), "true");
    assert.equal(options.filter(item => item.getAttribute("aria-pressed") === "true").length, 1);
    assert.ok(options[i].getAttribute("aria-label").includes(buttonTexts(controls(""))[i]));
  }
  const viewed = buttonTexts(controls("👀"));
  assert.ok(viewed.includes("取り消し"), "own 見ました can be cancelled");
  assert.ok(!viewed.includes("見ました"), "own 見ました is not offered again");
  assert.deepEqual(buttonTexts(controls("")), ["見ました", "承知", "感謝", "いいね", "完了"]);
  assert.deepEqual(buttonTexts(controls(null)), ["見ました", "承知", "感謝", "いいね", "完了"]);
  assert.ok(buttonTexts(controls("❔")).includes("取り消し"), "an own stamp of a kind this page does not know can still be cancelled");
}
async function checkLocalStampSend() {
  const run = code => vm.runInContext(code, sandbox);
  residentSession();
  const previousReview = sandbox.reviewAction, previousApi = sandbox.api;
  run('state.project = 101; state.openPatient = {project_id: 101, heading: "合成 花子"}');
  sandbox.reviewAction = async () => {throw new Error("a stamp press is the approval");};
  sandbox.api = realApi;
  const row = {project_id: 101, message_id: 5, generation_id: "shown", body_state: "full", stamps: {state: "observed", self: ""}};
  const statusOf = box => box.children.filter(child => child.className === "stamp-status");
  // Accepted: queued, the button stays pressed, and the poll reports the outcome.
  let box = run("localStampControls")(row), press = button(box, "見ました"), posted;
  sandbox.fetch = async (route, options) => {
    if (route === "api/hc/stamp") {posted = JSON.parse(options.body); return reply({command_id: "11111111-1111-4111-8111-111111111111", state: "queued"});}
    return reply({state: "rejected", error: "stamp_own_changed"});
  };
  await press.onclick(); await settle();
  assert.equal(posted.generation_id, "shown");
  assert.deepEqual([posted.op, posted.reaction_type, posted.reason], ["add", "viewed", "まちそいのスタンプ操作：「見ました」を送信"]);
  assert.equal(press.disabled, true, "an accepted stamp is not sent twice from the same button");
  assert.match(statusOf(box)[0].textContent, /拒否/);
  assert.ok(box.querySelector(".stamp-refresh"));
  assert.doesNotMatch(statusOf(box)[0].textContent, /stamp_own_changed/, "staff read words, not error codes");
  assert.equal(button(run("localStampControls")(row), "承知").disabled, true, "a second view of this post shares the lock");
  // Lost answer: the stamp may have been queued, so it is 結果不明 and the button stays pressed.
  for (const lost of lostAnswers()) {
    run("stampAttempts.clear()");
    box = run("localStampControls")(row); press = button(box, "承知");
    sandbox.fetch = lost;
    await press.onclick();
    assert.match(statusOf(box)[0].textContent, /結果不明/);
    assert.equal(press.disabled, true);
    assert.equal(box.querySelectorAll(".stamp-recheck").length, 0, "a lost response has no receipt identifier");
    assert.ok(box.querySelector(".stamp-refresh"), "the post itself can be refreshed without sending again");
    assert.match(statusOf(box)[0].textContent, /再送しない/);
    assert.equal(button(run("localStampControls")(row), "完了").disabled, true);
  }
  run("stampAttempts.clear()");
  // An intake file may already have been consumed when directory sync fails.
  const command = "11111111-1111-4111-8111-111111111111";
  for (const [ok, id, checks] of [[false, command, 1], [false, "broken", 0], [true, command, 0]]) {
    const routes = [];
    let finish;
    const receipt = new Promise(resolve => {finish = resolve;});
    sandbox.fetch = async (route, options) => {
      routes.push([route, options?.method || "GET"]);
      if (route === "api/hc/stamp") return reply({outcome: "unknown", command_id: id}, ok, ok ? 200 : 503);
      return receipt;
    };
    box = run("localStampControls")(row);
    await button(box, "完了").onclick(); await settle();
    assert.match(content(box), checks ? /受付結果を確認中/ : /結果不明/);
    assert.doesNotMatch(content(box), /受理（送信待ち）|11111111/);
    await button(box, "承知").onclick();
    assert.equal(routes.length, 1 + checks);
    assert.deepEqual(routes[0], ["api/hc/stamp", "POST"]);
    if (checks) {
      assert.deepEqual(routes[1], ["api/hc/stamp-status?id=" + command, "GET"]);
      finish(reply({state: "confirmed"})); await settle();
      assert.match(content(box), /完了を送信しました/);
    }
    run("stampAttempts.clear()");
  }
  // A refusal the server answered is definite: the button comes back, and a second refusal replaces the note.
  box = run("localStampControls")(row); press = button(box, "感謝");
  sandbox.fetch = async () => reply({error: "stamp_own_changed"}, false);
  await press.onclick(); await press.onclick();
  assert.equal(statusOf(box).length, 1, "refusals do not stack notes");
  assert.ok(box.querySelector(".stamp-heading").hidden);
  assert.equal(box.querySelector(".stamp-heading").children.length, 0);
  assert.match(statusOf(box)[0].textContent, /自分のスタンプが変わりました/);
  assert.equal(press.disabled, false);
  sandbox.fetch = async route => reply({error: "stamp_snapshot_changed"}, false, 400);
  await press.onclick();
  assert.match(statusOf(box)[0].textContent, /表示後にデータが更新されました/);
  assert.ok(box.querySelector(".stamp-refresh"));
  for (const [check, detail] of [["unverified", "本人IDを取得できません"], ["mismatch", "設定と異なります"],
                                  [undefined, "照合できませんでした"]]) {
    run("stampAttempts.clear()");
    box = run("localStampControls")(row);
    sandbox.fetch = async route => route === "api/hc/stamp"
      ? reply({command_id: "11111111-1111-4111-8111-111111111111"})
      : reply({state: "rejected", error: "stamp_account_mismatch", stamp_account_check: check});
    await button(box, "承知").onclick(); await settle();
    assert.ok(statusOf(box)[0].textContent.includes(detail));
  }
  run("stampAttempts.clear()");
  for (const [error, detail] of [["stamp_result_unknown", "再送しないで"], ["stamp_restore_hold", "復元"],
      ["stamp_witness_capacity", "上限"], ["stamp_witness_invalid", "操作記録"], ["stamp_receipt_invalid", "承認記録"],
      ["stamp_target_changed", "投稿の状態が変わりました"], ["stamp_reconcile_expired", "再送していません"],
      ["stamp_server_rejected", "MCSが操作を"], ["source_missing", "元の投稿"], ["constructor", "理由を判別できません"]]) {
    box = run("localStampControls")(row);
    sandbox.fetch = async route => route === "api/hc/stamp"
      ? reply({command_id: command}) : reply({state: "rejected", error});
    await button(box, "感謝").onclick(); await settle();
    assert.ok(statusOf(box)[0].textContent.includes(detail), error);
    assert.ok(!statusOf(box)[0].textContent.includes(error));
    run("stampAttempts.clear()");
  }
  // The configuration may become unreadable after login, before admission.
  box = run("localStampControls")(row);
  sandbox.fetch = async route => {
    assert.equal(route, "api/hc/stamp");
    return reply({error: "config_unreadable"}, false, 503);
  };
  await button(box, "承知").onclick(); await settle();
  assert.match(statusOf(box)[0].textContent, /送信設定を読み取れません/);
  assert.doesNotMatch(statusOf(box)[0].textContent, /結果不明|送信待ち|操作者未登録/);
  run("stampAttempts.clear()");
  // Switch directly. A fast second press while admission is pending must not queue another operation.
  box = run("localStampControls")({...row, stamps: {state: "observed", self: "🙆"}});
  const sent = [];
  sandbox.fetch = async (route, options) => {
    if (route === "api/hc/stamp") {
      sent.push(JSON.parse(options.body));
      return reply({command_id: "11111111-1111-4111-8111-111111111111"});
    }
    return reply({state: "confirmed"});
  };
  await Promise.all([button(box, "感謝").onclick(), button(box, "完了").onclick()]);
  await settle();
  assert.equal(sent.length, 1);
  assert.deepEqual([sent[0].project_id, sent[0].message_id, sent[0].op, sent[0].reaction_type], [101, 5, "add", "thanked"]);
  assert.equal(sent[0].reason, "まちそいのスタンプ操作：「承知」から「感謝」に変更");
  run("stampAttempts.clear()");
  // 取り消し sends a cancel without a kind; the poll reports a confirmed send, and says when it stops following.
  box = run("localStampControls")({...row, stamps: {state: "observed", self: "👀"}}); press = button(box, "取り消し");
  let states = ["queued", "confirmed"];
  sandbox.fetch = async (route, options) => route === "api/hc/stamp"
    ? (posted = JSON.parse(options.body), reply({command_id: "11111111-1111-4111-8111-111111111111"}))
    : reply({state: states.shift()});
  await press.onclick(); await settle();
  assert.equal(posted.generation_id, "shown");
  assert.equal(posted.op, "cancel"); assert.equal("reaction_type" in posted, false);
  assert.equal(posted.reason, "まちそいのスタンプ操作：「見ました」を取り消し");
  await runTimers();
  assert.equal(statusOf(box)[0].textContent, "見ましたを取り消しました");
  run("stampAttempts.clear()");
  const closed = run("localStampControls")(row), thread = document.createElement("div");
  thread.append(closed);
  const cached = {thread, generation: run("state.generation")};
  const reopen = () => run("chatInlineThread")(row, {inlineThreads: new Map([["reply", cached]])}, "reply");
  box = run("localStampControls")(row); press = button(box, "いいね");
  states = [];
  await press.onclick(); await settle();
  for (let i = 0; i < 10 && timers.length; i++) await runTimers();
  assert.match(statusOf(box)[0].textContent, /結果不明。自動確認を終了しました/);
  const checks = [];
  sandbox.fetch = async (route, options) => {
    checks.push([route, options?.method || "GET"]);
    return reply({state: ["queued", "unknown", "confirmed"][checks.length - 1]});
  };
  assert.equal(reopen(), cached);
  assert.ok(button(closed, "送信結果を再確認"), "a closed reply picks up the feed's receipt on reopen");
  assert.equal(button(closed, "いいね").disabled, true);
  const refreshed = run("localStampControls")(row);
  const retry = button(refreshed, "送信結果を再確認");
  assert.ok(retry, "a redraw of the same snapshot keeps the receipt check");
  assert.equal(refreshed.querySelector(".stamp-refresh"), null, "prefer the actual receipt when available");
  await Promise.all([retry.onclick(), retry.onclick()]);
  assert.equal(checks.length, 1);
  assert.match(statusOf(box)[0].textContent, /結果待ち。再送しないでください/);
  assert.ok(press.disabled);
  await button(box, "送信結果を再確認").onclick();
  assert.equal(checks.length, 2);
  assert.match(statusOf(box)[0].textContent, /結果不明/);
  await button(box, "送信結果を再確認").onclick();
  assert.equal(checks.length, 3);
  assert.ok(checks.every(([route, method]) => route.includes("stamp-status?id=11111111-1111-4111-8111-111111111111") && method === "GET"));
  assert.equal(statusOf(box)[0].textContent, "いいねを送信しました");
  assert.ok(press.disabled);
  reopen();
  assert.equal(statusOf(closed)[0].textContent, "いいねを送信しました");
  assert.equal(closed.querySelector(".stamp-recheck"), null);
  assert.equal(timers.length, 0, "a manual receipt read does not restart polling");
  run("stampAttempts.clear()");
  sandbox.reviewAction = previousReview;
  sandbox.api = previousApi;
  await checkStampPermissionRefresh();
}
async function checkStampRefresh() {
  const saved = a1Saved(), run = a1Run, staff = run("hc"), before = {...staff};
  const {fetch} = sandbox, {querySelectorAll} = document;
  const snapshot = run("({generation: state.generation, snapshotAt: state.snapshotAt, snapshotWarnings: state.snapshotWarnings})");
  const picker = () => a1Col("feed").querySelector(".stamp-picker");
  let generation = "initial", own = "", other = null, hold, receipt, writes = 0, reads = 0;
  let replyHold, replyOwn = "", allowed = true, receiptReads = 0;
  try {
    residentSession();
    run('hc.login = "synthetic"; hc.readOnly = hc.staffAdmin = hc.personalViewer = false; hc.device = null; state.generation = "initial"; pendingSnapshot(null)');
    let observed = 1, evidenceHold;
    await a1Open(async (kind, params) => {
      if (kind === "evidence") {
        const message = a1Post(params.message, {parent_id: params.message === 331 ? 330 : null, generation_id: generation, body_text: "合成 " + generation,
          stored_replies: 0, reply_count: 0, stamps: {state: "observed", self: own, observed_at: observed}});
        if (evidenceHold) await evidenceHold;
        return {message};
      }
      if (kind === "session") {
        if (hold) await hold;
        return {resident: true, login: "synthetic", user: {staff_id: 1}, csrf: "synthetic",
          read_only: false, staff_admin: false, personal_viewer: false, homecare: true, stamps: allowed};
      }
      if (kind === "generation") return {generation_id: generation, generated_at: a1Day};
      if (kind === "hc/stamp-status") {receiptReads++; return receipt || {state: "confirmed"};}
      if (kind === "thread") {
        if (replyHold) await replyHold;
        return {project_id: 101, items: [a1Post(331, {parent_id: 330, generation_id: generation,
          stamps: {state: "observed", self: replyOwn}})], next_cursor: null};
      }
      if (kind === "chats") {
        reads++;
        const row = a1Post(330, {generation_id: generation, stored_replies: 1, reply_count: 1, stamps: {state: "observed", self: own, observed_at: observed}});
        const items = [row];
        if (other !== null) items.push(a1Post(329, {generation_id: generation, stamps: {state: "observed", self: other}}));
        return {generation_id: generation, items, next_cursor: null, replies: []};
      }
      return {items: [], next_cursor: null};
    }, {actor: 1});
    const timeline = document.getElementById("timeline");
    document.querySelectorAll = selector => timeline.querySelectorAll(selector);
    sandbox.fetch = async (route, options) => {
      assert.equal(route, "api/hc/stamp");
      const body = JSON.parse(options.body);
      assert.equal(body.generation_id, generation);
      writes++;
      own = body.op === "cancel" ? "" : run("stampKinds")[body.reaction_type][1];
      if (writes > 1) generation = "gen" + writes;
      return reply({command_id: "11111111-1111-4111-8111-111111111111", outcome: "queued"});
    };
    await button(picker(), "承知").onclick(); await a1Flush();
    assert.equal(reads, 1, "a receipt alone cannot refresh an old snapshot");
    assert.ok(button(picker(), "更新"));
    generation = "gen1";
    await run("pollSnapshotGeneration()"); await a1Flush();
    assert.equal(run("state.generation"), generation);
    assert.equal(picker().querySelector(".stamp-cancel").dataset.stampKind, "accepted");
    await button(picker(), "感謝").onclick(); await a1Flush();
    assert.equal(picker().querySelector(".stamp-cancel").dataset.stampKind, "thanked");
    let resume;
    hold = new Promise(resolve => {resume = resolve;});
    await button(picker(), "取り消し").onclick(); await a1Flush();
    assert.equal(writes, 3);
    assert.equal(own, "");
    assert.equal(run("pendingSnapshotGeneration.generation_id"), "gen3");
    document.body.focus();
    resume(); await a1Flush();
    assert.equal(run("state.generation"), "gen2", "moving on during the session check protects the current screen");
    assert.equal(reads, 3);
    await run("refreshChatDeck()"); await a1Flush();
    assert.equal(picker().querySelector(".stamp-cancel"), null);
    assert.equal(writes, 3);
    // The screen can get the new post before the read of its command receipt finishes.
    receipt = new Promise(resolve => {resume = resolve;});
    await button(picker(), "完了").onclick(); await a1Flush();
    await run("refreshChatDeck()"); await a1Flush();
    assert.equal(run("state.generation"), "gen4");
    assert.ok(button(picker(), "取り消し").disabled);
    resume({state: "confirmed"}); await a1Flush();
    assert.equal(picker().querySelector(".stamp-cancel").dataset.stampKind, "completed");
    assert.equal(button(picker(), "取り消し").disabled, false);
    assert.equal(picker().querySelector(".stamp-controls").hidden, false);
    assert.equal(writes, 4);
    receipt = {state: "unknown"};
    await button(picker(), "いいね").onclick(); await a1Flush();
    own = "✅";  // Only another post changed in this publication.
    await run("refreshChatDeck()"); await a1Flush();
    assert.equal(run("state.generation"), "gen5");
    assert.ok(button(picker(), "いいね").disabled);
    assert.ok(button(picker(), "送信結果を再確認"));
    const readsBefore = receiptReads;
    allowed = "sending_disabled";
    await run("checkResidentSession({fresh: true})");
    assert.match(content(picker()), /送信設定を確認/);
    assert.equal(picker().querySelectorAll(".stamp-button").length, 0);
    receipt = {state: "queued"};
    await button(picker(), "送信結果を再確認").onclick(); await a1Flush();
    assert.equal(receiptReads, readsBefore + 1);
    assert.equal(writes, 5, "disabled settings allow only the existing receipt read");
    assert.match(content(picker()), /結果待ち。再送しないでください/);
    assert.equal(picker().querySelectorAll(".stamp-button").length, 0);
    allowed = true;
    await run("checkResidentSession({fresh: true})");
    assert.ok(button(picker(), "いいね").disabled);
    receipt = {state: "confirmed"};
    button(picker(), "送信結果を再確認").focus();
    await button(picker(), "送信結果を再確認").onclick(); await a1Flush();
    assert.equal(document.activeElement, picker(), "removing the receipt button retains focus on the replacement card");
    assert.ok(button(picker(), "いいね").disabled, "still displaying the previous choice");
    own = "👍"; generation = "published";
    await run("pollSnapshotGeneration()"); await a1Flush();
    assert.equal(run("state.generation"), "published");
    assert.equal(picker().querySelector(".stamp-cancel").dataset.stampKind, "good");
    assert.equal(writes, 5, "rechecking a result must not post it again");
    const cancel = button(picker(), "取り消し");
    assert.ok(cancel && !cancel.disabled && !picker().querySelector(".stamp-controls").hidden);
    await cancel.onclick(); await a1Flush();
    assert.equal(writes, 6);
    assert.equal(own, "");
    other = ""; generation = "pair";
    await run("refreshChatDeck()"); await a1Flush();
    const cards = () => a1Col("feed").querySelectorAll(".stamp-picker");
    const requests = [];
    sandbox.fetch = async (route, options) => {
      const body = JSON.parse(options.body);
      requests.push([body.message_id, body.reaction_type]);
      return reply({command_id: requests.length + "1111111-1111-4111-8111-111111111111", outcome: "queued"});
    };
    receipt = new Promise(resolve => {resume = resolve;});
    await button(cards()[0], "承知").onclick(); await a1Flush();
    other = "🙏"; generation = "partial"; receipt = {state: "confirmed"};
    const priorReads = reads;
    await button(cards()[1], "感謝").onclick(); await a1Flush();
    assert.equal(reads, priorReads);
    own = "🙆"; generation = "both";
    resume({state: "confirmed"}); await a1Flush();
    assert.equal(reads, priorReads + 1);
    assert.deepEqual(requests, [[330, "accepted"], [329, "thanked"]]);
    assert.deepEqual(cards().map(box => box.querySelector(".stamp-cancel").dataset.stampKind), ["accepted", "thanked"]);
    // A late rejection must also release the focused, successful post's deferred refresh.
    receipt = new Promise(resolve => {resume = resolve;});
    await button(cards()[0], "完了").onclick(); await a1Flush();
    other = "👍"; generation = "mixed"; receipt = {state: "confirmed"};
    await button(cards()[1], "いいね").onclick(); await a1Flush();
    assert.equal(reads, priorReads + 1);
    resume({state: "rejected", error: "stamp_own_changed"}); await a1Flush();
    assert.equal(reads, priorReads + 2);
    assert.deepEqual(requests.slice(2), [[330, "completed"], [329, "good"]]);
    assert.match(content(cards()[0].querySelector(".stamp-status")), /拒否/);
    assert.equal(button(cards()[0], "完了").disabled, false, "the new observation has fresh actions");
    assert.deepEqual(cards().map(box => box.querySelector(".stamp-cancel").dataset.stampKind), ["accepted", "good"]);
    a1Col("feed").querySelector(".chat-inline-replies-toggle").onclick(); await a1Flush();
    const child = () => a1Col("feed").querySelector(".chat-inline-reply").querySelector(".stamp-picker");
    for (const leave of [false, true]) {
      replyHold = new Promise(resolve => {resume = resolve;});
      generation = leave ? "reply-two" : "reply-one";
      replyOwn = leave ? "🙏" : "🙆";
      await button(child(), leave ? "感謝" : "承知").onclick(); await a1Flush();
      const thread = a1Col("feed").querySelector(".chat-inline-thread");
      assert.ok(document.activeElement === thread, "a new reply page holds focus until the receipt can be shown");
      if (leave) document.body.focus();
      resume(); await a1Flush();
      assert.ok(document.activeElement === (leave ? document.body : child()), "only restore the reply when focus stayed");
      assert.equal(child().querySelector(".stamp-cancel").dataset.stampKind, leave ? "thanked" : "accepted");
    }
    assert.deepEqual(requests.slice(4), [[331, "accepted"], [331, "thanked"]]);
    receipt = new Promise(resolve => {resume = resolve;});
    await button(cards()[0], "感謝").onclick(); await a1Flush();
    observed++; generation = "during";
    await run("refreshChatDeck()"); await a1Flush();
    resume({state: "confirmed"}); await a1Flush();
    assert.match(content(cards()[0]), /感謝に変更しました/);
    assert.ok(button(cards()[0], "感謝").disabled);
    const detail = document.getElementById("detail-content");
    await run("openDetail")({project_id: 101, message_id: 330}, {expandOriginal: true});
    assert.ok(detail.querySelector(".stamp-controls").hidden);
    own = "🙏"; generation = "after";
    await run("refreshChatDeck()"); await a1Flush();
    assert.match(content(detail), /合成 after/);
    assert.ok(detail.querySelector(".post-original").open);
    assert.equal(detail.querySelector(".stamp-cancel").dataset.stampKind, "thanked");
    assert.equal(detail.querySelector(".stamp-controls").hidden, false);
    evidenceHold = new Promise(resolve => {resume = resolve;});
    generation = "late";
    await run("refreshChatDeck()"); await a1Flush();
    evidenceHold = null;
    const switched = run("openDetail")({project_id: 101, message_id: 329});
    resume(); await switched; await a1Flush();
    assert.equal(run('$("message-info").initialRow.message_id'), 329);
    await run("openDetail")(a1Post(331, {parent_id: 330}), {expandOriginal: true});
    generation = "reply-refreshed";
    await run("refreshChatDeck()"); await a1Flush();
    assert.equal(run('$("message-info").initialRow.message_id'), 331);
    assert.match(content(detail.querySelector(".thread-reply")), /合成 reply-refreshed/);
    assert.ok(detail.querySelector(".thread-reply").querySelector(".post-original").open);
    run("closeDetail()");
    receipt = {state: "confirmed"};
    await button(cards()[0], "承知").onclick(); await a1Flush();
    assert.ok(button(cards()[0], "承知").disabled);
    generation = "later-observation"; observed++;
    await run("refreshChatDeck()"); await a1Flush();
    assert.ok(!button(cards()[0], "承知").disabled);
  } finally {
    document.querySelectorAll = querySelectorAll;
    sandbox.fetch = fetch;
    run("stampAttempts.clear(); pendingSnapshot(null)");
    Object.assign(run("state"), snapshot);
    await a1Close(saved);
    Object.assign(staff, before);
  }
}
async function checkStampPermissionRefresh() {
  const run = a1Run, staff = run("hc"), before = {...staff};
  const {api} = sandbox, {querySelectorAll} = document, generation = run("state.generation");
  const row = a1Post(55, {generation_id: "stamp-session", stamps: {state: "observed", self: ""}});
  const thread = document.createElement("div"), entry = {thread, generation: row.generation_id};
  const reopen = () => run("chatInlineThread")(row, {inlineThreads: new Map([["reply", entry]])}, "reply");
  const feed = () => a1Col("feed");
  let stamps = true;
  try {
    residentSession();
    run('hc.login = "synthetic"; hc.readOnly = hc.staffAdmin = hc.personalViewer = false; hc.device = null; hc.stamps = "intake_unavailable"; state.generation = "stamp-session"; pendingSnapshot(null)');
    await a1Open(async kind => {
      if (kind === "session") return {resident: true, login: "synthetic", user: {staff_id: 1}, csrf: "synthetic",
        read_only: false, staff_admin: false, personal_viewer: false, homecare: true, stamps};
      if (kind === "generation") return null;
      if (kind === "chats") return {items: [row], next_cursor: null, replies: []};
      return {items: [], next_cursor: null};
    }, {actor: 1});
    const timeline = document.getElementById("timeline");
    document.querySelectorAll = selector => timeline.querySelectorAll(selector);
    assert.match(content(feed()), /取込設定を確認/);
    thread.append(run("localStampControls")(row));
    await run("refreshChatDeck()");
    await a1Flush();
    assert.ok(feed().querySelector(".stamp-picker"), "refresh checks restored access even without a generation change");
    reopen();
    assert.ok(thread.querySelector(".stamp-picker"), "a closed reply also gets the current controls");
    const card = feed().querySelector(".stamp-picker");
    card.querySelector(".stamp-button").focus();
    stamps = "not_operator";
    assert.equal(await run("checkResidentSession({fresh: true})"), true);
    assert.equal(feed().querySelector(".stamp-picker"), null);
    assert.match(content(feed()), /操作者未登録/);
    assert.equal(document.activeElement, feed().querySelector(".stamp-unavailable").querySelector("summary"));
    reopen();
    assert.equal(thread.querySelector(".stamp-picker"), null);
    assert.match(content(thread), /操作者未登録/);
    stamps = true;
    await run("checkResidentSession({fresh: true})");
    assert.ok(feed().querySelector(".stamp-picker"));
    assert.equal(document.activeElement, feed().querySelector(".stamp-picker"),
      "Enter on the permission explanation must not carry over to a one-tap command");
  } finally {
    document.querySelectorAll = querySelectorAll;
    await a1Close({api: sandbox.api, actor: before.actor});
    sandbox.api = api;
    Object.assign(staff, before);
    run("state").generation = generation;
  }
}
async function checkFeedbackConfirmNamesItsNotification() {
  // A notification's dismissal or error report is confirmed with the notification it was built from;
  // the task and off-MCS confirms keep their exact body.
  residentSession();
  const payload = {cmd: "ops.signal_dismiss", command_id: "44444444-4444-4444-8444-444444444444"};
  const calls = [];
  sandbox.fetch = async (route, options) => {
    calls.push([route, options?.body && JSON.parse(options.body)]);
    if (route.endsWith(".preview")) return reply({payload, payload_hash: "d".repeat(64)});
    return reply({receipt: {command_id: payload.command_id, payload_hash: "d".repeat(64), outcome: "queued"}});
  };
  sandbox.__body = {notification_id: 7, operation: "dismiss", signal_key: "synthetic-key"};
  await vm.runInContext('runOpsCommand("notification-retire", __body, null, async () => ({outcome: "applied"}))', sandbox);
  await vm.runInContext('runOpsCommand("external", __body, null, async () => ({outcome: "applied"}))', sandbox);
  delete sandbox.__body;
  assert.deepEqual(calls.filter(([route]) => route.endsWith(".confirm")), [
    ["api/ops/notification-retire.confirm", {notification_id: 7, payload, payload_hash: "d".repeat(64)}],
    ["api/ops/external.confirm", {payload, payload_hash: "d".repeat(64)}]]);
}
async function checkChatRequestSource() {
  const run = code => vm.runInContext(code, sandbox);
  const mode = run("hc.mode"), panel = document.getElementById("panel-view");
  const {openLinkedPatient, api} = sandbox;
  const room = {project_id: 101, project_ids: [101, 102], patient_name: "合成統合"};
  const post = {project_id: 102, message_id: 23, body_state: "full", patient_name: "合成投稿先"};
  const calls = [];
  try {
    residentSession();
    const start = () => {
      run('hc.mode = "chats"; state.project = null; state.openPatient = null');
      panel.replaceChildren();
      return sandbox.requestCreateButton(post);
    };
    sandbox.openLinkedPatient = async project => {
      calls.push(project);
      run('hc.mode = "patients"; ++state.patientRequest; state.project = 101');
      run("state").openPatient = room;
    };
    sandbox.api = async (kind, params) => {
      if (kind === "requests") calls.push(params.project);
      return {...room, items: []};
    };
    await start().onclick();
    assert.deepEqual(calls, [102], "feed request opens the originating room");
    assert.match(content(panel), /合成統合.*MCS ID 102/);
    await button(panel, "依頼一覧へ戻る").onclick();
    assert.deepEqual(calls, [102, 101], "the list belongs to the pair, never a null project");
    const late = start().onclick();
    run("++state.patientRequest");
    await late;
    assert.equal(panel.querySelector(".request-form"), null);
  } finally {
    Object.assign(sandbox, {openLinkedPatient, api});
    run("hc").mode = mode;
  }
}
async function checkChatRequestDraft() {
  const run = a1Run, byId = id => document.getElementById(id), panel = byId("panel-view");
  const {api, loadHcPatients, loadMain, rememberedPatient, reviewAction} = sandbox;
  const saved = run("({mode:hc.mode, enabled:hc.enabled, patientView:hc.patientView, page:hc.page, scope:hc.scope})");
  const prior = run("({project:state.project, openPatient:state.openPatient, panel:state.panel, query:state.query})");
  const prompts = [], search = byId("message-search"), oldQuery = search.value;
  let release, accept = false;
  try {
    residentSession();
    search.value = "";
    run('hc.enabled=true; hc.mode="chats"; hc.patientView="mcs"; hc.scope="all"; state.project=null; state.openPatient=null; state.panel=""; state.query=""');
    sandbox.loadHcPatients = () => new Promise(resolve => {release = resolve;});
    // checkOpenMcsPatientSelection stubs loadMain for later checks. Use the real post reader
    // for the timeline reached from this room and after explicitly discarding the draft.
    sandbox.loadMain = () => {
      panel.replaceChildren();
      return sandbox.loadTimeline();
    };
    sandbox.rememberedPatient = async () => ({project_id: 101, patient_name: "合成患者", message_count: 2,
      fetch_state: "complete", history_floor: -1});
    sandbox.api = async (kind, params) => ({project_id: 101, message: kind === "evidence" ? a1Post(params.message) : null,
      items: kind === "timeline" ? [a1Post(51)] : [], next_cursor: null});
    sandbox.reviewAction = async spec => {prompts.push(spec.title); return accept;};
    const pending = sandbox.requestCreateButton(a1Post(50)).onclick();
    await a1Flush();
    assert.equal(typeof release, "function");
    assert.match(content(panel), /起点の投稿 50 を開く/, "opening the linked request does not wait for the sidebar");
    await run('showView("")');
    await a1Flush();
    await byId("timeline").querySelector(".request-create").onclick();
    const {form, title} = requestForm();
    title.value = "合成の下書き";
    form.dispatchEvent(new StubEvent("input"));
    const preserved = () => {
      assert.equal(panel.querySelector(".request-form"), form);
      assert.equal(title.value, "合成の下書き");
      assert.match(content(panel), /起点の投稿 51 を開く/);
      assert.equal(run("hasEditors(hc.page)"), true);
    };
    release();
    await pending;
    preserved();
    await panel.querySelector(".request-target").querySelector("button").onclick();
    await byId("detail-content").querySelector(".request-create").onclick();
    preserved();
    await run('showView("")');
    preserved();
    const chosen = () => byId("record-index").querySelectorAll(".ledger-link")
      .filter(node => node["aria-current"]).map(node => node.dataset.view);
    await byId("record-index").querySelectorAll(".ledger-link")[0].onclick();
    assert.deepEqual(chosen(), ["@requests"], "the index follows the draft check, not the press");
    preserved();
    byId("message-search").value = "合成検索";
    await run('searchPosts("合成検索", true)');
    assert.equal(prompts.length, 3, "typing alone cannot prompt or discard the draft");
    await byId("message-form").onsubmit({preventDefault() {}});
    preserved();
    await byId("clear-search").onclick();
    preserved();
    assert.equal(byId("message-search").value, "合成検索");
    assert.deepEqual(prompts, Array(5).fill("未保存の入力があります"));
    accept = true;
    await run('showView("")');
    await a1Flush();
    assert.equal(panel.querySelector(".request-form"), null);
    assert.ok(byId("timeline").querySelector(".request-create"));
  } finally {
    release?.();
    Object.assign(sandbox, {api, loadHcPatients, loadMain, rememberedPatient, reviewAction});
    Object.assign(run("hc"), saved);
    Object.assign(run("state"), prior);
    search.value = oldQuery;
    run("viewTabs()");
  }
}

async function checkRequestCreate() {
  const run = code => vm.runInContext(code, sandbox);
  residentSession();
  run('state.project = 101; state.openPatient = {project_id: 101, heading: "合成 花子"}');
  const payload = {cmd: "request.create", command_id: "22222222-2222-4222-8222-222222222222",
    project_id: 101, source_message_id: 5, title: "合成の依頼", reason: "合成の理由"};
  let calls = [], confirmAnswer, dialog = "";
  const previousReview = sandbox.reviewAction;
  sandbox.reviewAction = async ({title, fields}) => {
    dialog = fields.map(([label, value]) => label + ": " + value).join("\n");
    await Promise.resolve(); // A submit that omits await would reach confirm before approval.
    calls.push(["review", title]);
    return true;
  };
  sandbox.fetch = async (route, options) => {
    calls.push([route, options?.body && JSON.parse(options.body)]);
    if (route === "api/ops/request.preview") return reply({payload: structuredClone(payload), payload_hash: "a".repeat(64)});
    if (route === "api/ops/request.confirm") return confirmAnswer();
    return reply({receipt: {outcome: "not_processed"}});
  };
  payload.source_hash = "b".repeat(64);
  await sandbox.requestCreateButton({project_id: 101, message_id: 5, body_state: "full", source_hash: "c".repeat(64)}).onclick();
  const changed = requestForm();
  changed.title.value = "合成の依頼"; changed.reason.value = "合成の理由";
  await changed.send();
  assert.match(changed.outcome.textContent, /起点の投稿が変わっています/);
  assert.equal(changed.title.value, "合成の依頼");
  assert.equal(changed.title.disabled, false);
  assert.equal(dialog, "");
  assert.deepEqual(calls.map(([route]) => route), ["api/ops/request.preview"]);
  assert.ok(!("source_hash" in calls[0][1]), "the server still chooses the request hash");
  calls = [];
  run('requestFormPanel({mode: "create", project: 101, sourceMessageId: 5})');
  let page = requestForm();
  page.title.value = "合成の依頼"; page.reason.value = "合成の理由";
  // A stale preview has no path to a dialog. Its form was replaced before it arrived.
  let finish;
  const normalFetch = sandbox.fetch;
  sandbox.fetch = async () => new Promise(resolve => {finish = resolve;});
  const late = page.send();
  assert.equal(page.title.disabled, true, "preview keeps displayed and sent values together");
  run("shell.main()");
  finish(reply({payload, payload_hash: "a".repeat(64)})); await late;
  assert.equal(dialog, "");
  sandbox.fetch = normalFetch;
  // The confirm answer is lost: the outcome is unknown, never "not sent", and only the same payload may go again.
  const preview = {action: "create", project_id: 101, source_message_id: 5, title: "合成の依頼", reason: "合成の理由"};
  const confirmation = {payload: structuredClone(payload), payload_hash: "a".repeat(64)};
  const sendReviewed = async page => {
    const start = calls.length;
    await page.send();
    assert.deepEqual(calls.slice(start), [
      ["api/ops/request.preview", preview], ["review", "依頼の作成内容"], ["api/ops/request.confirm", confirmation]
    ], "each fresh preview requires one review before confirmation");
    assert.match(dialog, /MCS ID 101[\s\S]*起点の投稿: 5[\s\S]*担当: 未定[\s\S]*期限: 未設定[\s\S]*理由: 合成の理由/);
    assert.match(dialog, /合成 花子/, "the confirmation names the patient");
  };
  const previousApi = sandbox.api, home = run("hc"), clock = run("Date"), now = clock.now;
  const {scope, scopeResolved, enabled, navLoaded, navCounts} = home;
  const lostReplies = lostAnswers().slice(1);
  assert.equal(lostReplies.length, 2);
  assert.equal(run("pendingBadges"), null);
  try {
    clock.now = () => Date.UTC(2026, 11, 17, 16);
    for (const lost of lostReplies) {
      Object.assign(home, {scope: "all", scopeResolved: null, enabled: true, navLoaded: true, navCounts: {today: 0, visits: 0}});
      run('requestFormPanel({mode: "create", project: 101, sourceMessageId: 5})');
      const other = requestForm(); other.title.value = "合成の依頼"; other.reason.value = "合成の理由";
      const reads = [];
      sandbox.api = async (kind, data) => {
        reads.push([kind, structuredClone(data)]);
        if (kind === "ops/receipt") return {receipt: {outcome: "applied"}};
        if (kind === "followups") return {counts: {task: 2}};
        if (kind === "hc/days") return {days: [{planned: 3, done: 1}]};
        throw new Error(`unexpected ${kind}`);
      };
      confirmAnswer = lost;
      await sendReviewed(other);
      const submitted = calls.length;
      assert.deepEqual(reads, [], "an unknown result waits for the operator to check");
      assert.match(other.outcome.textContent, /結果不明/); assert.equal(other.title.disabled, true);
      const check = button(other.form, "処理結果を確認");
      assert.equal(check.hidden, false);
      await check.onclick();
      await run("pendingBadges?.done");
      assert.deepEqual(reads, [["ops/receipt", {command_id: confirmation.payload.command_id, payload_hash: confirmation.payload_hash}],
        ["followups", {badge: "counts"}], ["hc/days", {from: "2026-12-18", view: "badge"}]]);
      assert.deepEqual([home.navCounts.today, home.navCounts.visits], [2, 4]);
      assert.match(other.outcome.textContent, /適用されました/);
      assert.equal(check.hidden, true); assert.equal(other.submit.disabled, true);
      assert.equal(calls.length, submitted, "reading a receipt never submits, reviews or confirms again");
    }
  } finally {
    clock.now = now;
    Object.assign(home, {scope, scopeResolved, enabled, navLoaded, navCounts});
    sandbox.api = previousApi;
    run('renderNavBadges("today"); renderNavBadges("visits")');
  }
  run('requestFormPanel({mode: "create", project: 101, sourceMessageId: 5})');
  page = requestForm(); page.title.value = "合成の依頼"; page.reason.value = "合成の理由";
  confirmAnswer = async () => {throw new TypeError("Failed to fetch");};
  await sendReviewed(page);
  assert.doesNotMatch(page.outcome.textContent, /送信できませんでした/);
  assert.match(page.outcome.textContent, /結果不明/);
  assert.equal(page.title.disabled, true, "the unconfirmed request is not edited into another one");
  assert.equal(page.submit.disabled, false);
  // A refused resend (a busy server, a changed session) settles nothing: the same payload may go again.
  for (const refused of [async () => reply({error: "access_log_unavailable"}, false, 503), async () => ({ok: false, status: 403, json: async () => {throw new SyntaxError("not JSON");}})]) {
    confirmAnswer = refused;
    await page.send();
    assert.match(page.outcome.textContent, /結果不明/);
    assert.equal(page.submit.disabled, false, "a resend of the same command id stays possible");
    assert.equal(page.title.disabled, true);
  }
  calls = [];
  confirmAnswer = async () => reply({receipt: {command_id: payload.command_id, payload_hash: "a".repeat(64), outcome: "queued"}});
  await page.send();
  assert.deepEqual(calls.map(([route]) => route).filter(route => route.includes("preview")), [], "a resend is not a new preview (a new command id)");
  assert.deepEqual(calls.find(([route]) => route === "api/ops/request.confirm")[1], {payload, payload_hash: "a".repeat(64)});
  assert.match(page.outcome.textContent, /受理/);
  assert.equal(page.submit.disabled, true, "a queued request is not sent twice");
  // A 200 whose enqueue durability is unknown is not 受理, and its last answer never becomes 受理（処理待ち）.
  run('requestFormPanel({mode: "create", project: 101, sourceMessageId: 5})');
  page = requestForm(); page.title.value = "合成の依頼"; page.reason.value = "合成の理由";
  confirmAnswer = async () => reply({receipt: {command_id: payload.command_id, payload_hash: "a".repeat(64), outcome: "unknown", error: "queue_durability_unknown"}});
  await page.send();
  assert.match(page.outcome.textContent, /結果不明/);
  assert.doesNotMatch(page.outcome.textContent, /受理/);
  for (let i = 0; i < 80 && timers.length; i++) await runTimers();
  assert.doesNotMatch(page.outcome.textContent, /受理/);
  // A refusal the server answered is definite and the form stays editable.
  run('requestFormPanel({mode: "create", project: 101, sourceMessageId: 5})');
  page = requestForm(); page.title.value = "合成の依頼"; page.reason.value = "合成の理由";
  confirmAnswer = async () => reply({error: "source_changed"}, false);
  await page.send();
  assert.match(page.outcome.textContent, /起点の投稿が変わっています/);
  assert.ok(!page.title.disabled); assert.equal(page.submit.disabled, false);
  // So is the gate's bare 403 (no JSON): the feature is unavailable, nothing was queued.
  confirmAnswer = async () => ({ok: false, status: 403, json: async () => {throw new SyntaxError("not JSON");}});
  await page.send();
  assert.match(page.outcome.textContent, /依頼の操作は今は使えません/);
  assert.ok(!page.title.disabled); assert.equal(page.submit.disabled, false);
  sandbox.reviewAction = previousReview;
}
async function checkRequestUpdateAndReceipt() {
  const run = code => vm.runInContext(code, sandbox);
  residentSession();
  run('state.project = 101; state.openPatient = {project_id: 101, heading: "合成 花子"}');
  const item = {request_id: 7, title: "合成の依頼", status: "open", revision: 3, current_source_hash: "b".repeat(64), assignee: null, due_date: null};
  sandbox.item = item;
  let dialog = "", receipts = [];
  const previousReview = sandbox.reviewAction;
  sandbox.reviewAction = async ({fields}) => {dialog = fields.map(([label, value]) => label + ": " + value).join("\n"); return true;};
  sandbox.fetch = async (route, options) => {
    const body = options?.body && JSON.parse(options.body);
    if (route === "api/ops/request.preview") return reply({payload: {cmd: "request.update", project_id: 101, request_id: 7, reason: body.reason, command_id: "33333333-3333-4333-8333-333333333333", patch: body.patch}, payload_hash: "c".repeat(64)});
    if (route === "api/ops/request.confirm") return reply({receipt: {command_id: "33333333-3333-4333-8333-333333333333", payload_hash: "c".repeat(64), outcome: "queued"}});
    const next = receipts.shift();
    if (next instanceof Error) throw next;
    return reply({receipt: next});
  };
  run('requestFormPanel({mode: "edit", project: 101, item})');
  let page = requestForm(); page.reason.value = "合成の理由";
  await page.send();
  assert.equal(page.outcome.textContent, "変更がありません。");
  const status = page.form.querySelector("select");
  status.value = "done";
  // The receipt poll keeps going through a slow or failed lookup until the runner answers.
  receipts = [{outcome: "not_processed"}, new TypeError("Failed to fetch"), {outcome: "result_unavailable"}, {outcome: "applied"}];
  await page.send();
  assert.match(dialog, /合成 花子/); assert.match(dialog, /状態: 受け入れ待ち → 完了/);
  for (let i = 0; i < 5 && timers.length; i++) await runTimers();
  assert.match(page.outcome.textContent, /適用されました/);
  // A refusal recorded by the runner is worded for staff.
  run('requestFormPanel({mode: "edit", project: 101, item})');
  page = requestForm(); page.reason.value = "合成の理由"; page.form.querySelector("select").value = "done";
  receipts = [{outcome: "rejected", error: "revision_conflict"}];
  await page.send();
  assert.match(page.outcome.textContent, /他の人が先に更新しています/);
  assert.doesNotMatch(page.outcome.textContent, /revision_conflict/);
  sandbox.reviewAction = previousReview;
}
async function checkRequestListFollowsPatient() {
  const original = {api: sandbox.api, fetch: sandbox.fetch};
  try {await exerciseRequestList();}
  finally {Object.assign(sandbox, original);}
}
async function exerciseRequestList() {
  const run = code => vm.runInContext(code, sandbox), view = document.getElementById("panel-view");
  residentSession();
  run('state.project = 101');
  const answers = [];
  sandbox.fetch = () => new Promise(resolve => answers.push(resolve));
  sandbox.api = kind => kind === "requests" ? new Promise(resolve => answers.push(response => resolve(response.json()))) : new Promise(() => {});
  const old = run("openRequestsPanel")(101);
  run("selectPatient")({project_id: 102, heading: "合成 太郎", message_count: 1, fetch_state: "complete"});
  answers.shift()(reply({items: [{request_id: 1, title: "前の患者の合成依頼", status: "open", revision: 1, updated_at: 1793491200}]}));
  await old;
  assert.doesNotMatch(content(view), /前の患者の合成依頼/);
  // Beyond one page the list says so and loads the rest on demand.
  run('state.project = 101');
  const shown = run("openRequestsPanel")(101);
  answers.shift()(reply({items: [{request_id: 2, title: "合成依頼A", status: "open", revision: 1, updated_at: 1793491200}], next_cursor: "page2"}));
  await shown;
  const more = button(view, "さらに表示");
  assert.ok(more, "a list with more pages offers the rest");
  const loading = more.onclick();
  assert.equal(document.activeElement, more);
  assert.equal(more.getAttribute("aria-busy"), "true");
  await more.onclick();
  assert.equal(answers.length, 1, "ignore repeated activation while this page is in flight");
  const firstEdit = button(view, "編集");
  firstEdit.focus();
  answers.shift()(reply({items: [{request_id: 3, title: "合成依頼B", status: "open", revision: 1, updated_at: 1793491200}], next_cursor: "page3"}));
  await loading;
  assert.match(content(view), /合成依頼A[\s\S]*合成依頼B/);
  assert.equal(document.activeElement, firstEdit, "a late result must not steal focus from an earlier request");
  assert.equal(more.getAttribute("aria-disabled"), null);
  const last = more.onclick();
  answers.shift()(reply({items: [{request_id: 4, title: "合成依頼C", status: "open", revision: 1, updated_at: 1793491200}], next_cursor: null}));
  await last;
  assert.equal(button(view, "さらに表示"), null);
  assert.equal(document.activeElement.tagName, "article");
  assert.match(content(document.activeElement), /合成依頼C/);
  const another = run("openRequestsPanel")(101);
  answers.shift()(reply({items: [{request_id: 5, title: "合成依頼D", status: "open", revision: 1, updated_at: 1793491200}], next_cursor: "page2"}));
  await another;
  const end = button(view, "さらに表示").onclick();
  answers.shift()(reply({items: [], next_cursor: null}));
  await end;
  assert.equal(button(view, "さらに表示"), null);
  assert.match(content(document.activeElement), /表示できる依頼はここまで/);
  await checkRequestSearchTarget();
  await checkNotifyLevelFromList();
  await checkContextRecheck();
}
async function checkRequestSearchTarget() {
  const run = code => vm.runInContext(code, sandbox), view = document.getElementById("panel-view");
  const {api, openLinkedPatient} = sandbox, state = run("state"), saved = state.openPatient;
  const bar = document.getElementById("open-search-all");
  const item = {request_id: 8, project_id: 102, title: "合成の依頼", status: "done", updated_at: 1793491200};
  const pair = {project_id: 101, project_ids: [101, 102]};
  const hit = {source: "requests", project_id: 102, request_id: 8, status: "open"};
  const open = () => run("searchHitAction")(hit)();
  state.openPatient = pair;
  try {
    run("installCareSearch()");
    bar.rememberSearch("合成", "all", "relevance", run("searchHitKey")(hit));
    sandbox.openLinkedPatient = project => {assert.equal(project, 102);};
    const query = [];
    let items = [item];
    sandbox.api = async (kind, opts) => {
      query.push([kind, {...opts}]);
      return {...pair, items};
    };
    await open();
    assert.deepEqual(query, [["requests", {project: 101, request_id: 8}]]);
    assert.match(content(view), /検索後に状態が変わりました/);
    assert.match(content(view), /合成の依頼/);
    assert.ok(button(view, "「完了」の依頼一覧"));
    const back = view.querySelector(".care-search-back");
    assert.equal(back.tagName, "button");
    assert.match(content(back), /検索結果に戻る/);
    assert.equal(typeof back.onclick, "function");
    assert.ok(view.querySelector(".request-edit"));
    bar.takeSearch();
    items = [{...item, source_state: "source_missing"}];
    await open();
    assert.equal(view.querySelector(".care-search-back"), null);
    assert.match(content(view), /編集できません/);
    assert.equal(view.querySelector(".request-edit"), null);
    for (items of [[], [{...item, project_id: 101}], [{...item, request_id: 9}], [item, item]]) {
      await open();
      assert.match(content(view), /選んだ依頼をこの患者の記録で確認できませんでした/);
      assert.doesNotMatch(content(view), /合成の依頼/);
    }
    let finish;
    sandbox.api = () => new Promise(resolve => {finish = resolve;});
    const pending = open();
    await tick();
    state.openPatient = {project_id: 101};
    finish({...pair, items: [item]});
    await pending;
    assert.doesNotMatch(content(view), /合成の依頼/);
  } finally {
    bar.takeSearch();
    sandbox.openLinkedPatient = openLinkedPatient;
    state.openPatient = saved;
    sandbox.api = api;
  }
}
async function checkContextRecheck() {
  const run = code => vm.runInContext(code, sandbox), state = run("state"), hc = run("hc");
  const page = document.getElementById("panel-view");
  const {api, opsPost, reviewAction} = sandbox, saved = {...hc}, generation = state.generation, opened = state.openPatient;
  const calls = [], receipt = {command_id: "synthetic-command", payload_hash: "synthetic-hash"};
  const open = () => run("openRequestsPanel(101)");
  const controls = () => page.querySelectorAll(".context-recheck");
  const choose = () => controls()[0].querySelector("button").onclick();
  try {
    state.generation = "synthetic";
    state.openPatient = {project_id: 101, heading: "合成"};
    Object.assign(hc, {officeWide: true, staffAdmin: false, scope: "all"});
    sandbox.api = async kind => kind === "ops/receipt" ? {receipt: {...receipt, outcome: "applied"}} : {items: []};
    sandbox.opsPost = async (path, body) => {
      calls.push(path);
      assert.equal(body.generation_id, "synthetic");
      if (path.endsWith(".confirm")) return {receipt};
      const part = {held: 0, failed: 0, quality_held: 0};
      return {generation_id: "synthetic", rows: 1, other_patients: 0, unreadable_rows: 0,
        released: {scan: {...part, held: 1}, progress: part}, payload_hash: receipt.payload_hash,
        payload: {project_id: 101, command_id: receipt.command_id, cmd: "ops.patient_context_recheck"}};
    };
    await open();
    assert.equal(controls().length, 0);
    hc.staffAdmin = true;
    await open();
    assert.equal(calls.length, 0);
    sandbox.reviewAction = async ({fields}) => {
      assert.match(fields[0][1], /MCS ID 101/);
      assert.match(fields[1][1], /原資料 1件/);
      return true;
    };
    await Promise.all([choose(), choose(), choose()]);
    assert.deepEqual(calls, ["api/ops/context-recheck.preview", "api/ops/context-recheck.confirm"]);
    assert.match(content(controls()[0]), /保留を解除しました/);
    await choose();
    assert.equal(calls.length, 2);
    for (const change of [() => {hc.scope = "mine";}, () => {hc.staffAdmin = false;},
      () => {state.generation = "changed";}, () => {state.openPatient = {project_id: 101, project_ids: [101, 102]};}]) {
      Object.assign(hc, {scope: "all", staffAdmin: true});
      state.generation = "synthetic";
      state.openPatient = {project_id: 101};
      await open();
      calls.length = 0;
      sandbox.reviewAction = async () => {change(); return true;};
      await choose();
      assert.deepEqual(calls, ["api/ops/context-recheck.preview"]);
    }
  } finally {
    Object.assign(hc, saved);
    state.generation = generation;
    state.openPatient = opened;
    Object.assign(sandbox, {api, opsPost, reviewAction});
  }
}

async function checkNotifyLevelFromList() {
  const run = code => vm.runInContext(code, sandbox), view = document.getElementById("panel-view");
  const {api, opsPost, reviewAction} = sandbox, user = run("hc.user");
  const calls = [], receipt = {command_id: "synthetic-notify", payload_hash: "synthetic-hash"};
  sandbox.api = async kind => {
    if (kind === "ops/receipt") {calls.push(kind); return {receipt: {...receipt, outcome: "applied"}};}
    return {items: [], next_cursor: null};
  };
  sandbox.opsPost = async (path, body) => {
    calls.push(path);
    if (path.endsWith(".preview")) {
      return {payload: {...body, command_id: receipt.command_id, cmd: "ops.patient_notify_level_set"}, payload_hash: receipt.payload_hash};
    }
    return {receipt: {...receipt, outcome: "queued"}};
  };
  const setting = async () => {
    await run("openRequestsPanel(101)");
    button(view, "通知レベルの設定").onclick();
    const form = view.querySelector(".notify-level-form");
    form.querySelector("select").value = "reduced";
    form.querySelector("input").value = "14";
    form.querySelector("textarea").value = "合成の理由";
    return form;
  };
  try {
    const form = await setting();
    const immediate = /緊急または未判定の投稿、自事業所宛ての依頼、宛先が不明な依頼は、どのレベルでもすぐに通知/;
    assert.match(content(form), immediate);
    assert.match(content(form), /まとめ通知が有効な場合/);
    let description;
    sandbox.reviewAction = async review => {calls.push(review.title); description = review.description; return true;};
    await form.onsubmit({preventDefault() {}});
    assert.match(description, immediate);
    assert.deepEqual(calls, ["api/ops/notify-level.preview", "通知レベルを変更しますか", "api/ops/notify-level.confirm", "ops/receipt"]);
    assert.equal(form.querySelector(".request-outcome").dataset.state, "applied");
    for (const replace of [() => run("openRequestsPanel(101, 'done')"), () => run("hc.user = {staff_id: 2}")]) {
      calls.length = 0;
      const active = await setting();
      sandbox.reviewAction = async () => {await replace(); return true;};
      await active.onsubmit({preventDefault() {}});
      assert.deepEqual(calls, ["api/ops/notify-level.preview"], "a replaced page or user cannot confirm a previous preview");
    }
  } finally {
    sandbox.__notifyUser = user;
    run("hc.user = __notifyUser; delete globalThis.__notifyUser");
    Object.assign(sandbox, {api, opsPost, reviewAction});
  }
}

module.exports = [
  direct(checkLocalStampControls),
  direct(checkLocalStampSend),
  direct(checkStampRefresh),
  direct(checkFeedbackConfirmNamesItsNotification),
  direct(checkChatRequestSource),
  direct(checkChatRequestDraft),
  direct(checkRequestCreate),
  direct(checkRequestUpdateAndReceipt),
  direct(checkRequestListFollowsPatient),
];
