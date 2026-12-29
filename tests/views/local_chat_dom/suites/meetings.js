"use strict";
// The items a module declares for its own kinds of meetings (meta.meeting_forms), in the form and in the list.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, find, findAll, button, settle, runTimers, timers} = require("../runtime");
const {collected} = require("../registry");

const KIND = "nursing.service_meeting";
const ITEMS = [
  {key: "invitee", label: "招集の相手", type: "text", options: {}, limit: 60, required: false},
  {key: "reply", label: "回答", type: "select", options: {attend: "出席", absent: "欠席"}, limit: null, required: false},
  {key: "urgent", label: "急ぎ", type: "checkbox", options: {}, limit: null, required: false},
];

async function withMeetings(items, check) {
  const hc = vm.runInContext("hc", sandbox), prior = {staff: hc.staff, meta: hc.meta};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost};
  const posts = [];
  try {
    hc.staff = [];
    hc.meta = {...hc.meta, meeting_kinds: {"core.care_team_meeting": "サービス担当者会議", [KIND]: "合成の会議"},
      meeting_reasons: {}, meeting_attendance: {}};
    delete hc.meta.meeting_forms;
    if (items) hc.meta.meeting_forms = {[KIND]: items};
    sandbox.api = async () => ({items: []});
    sandbox.hcPost = async (op, body) => {
      posts.push({op, body});
      return {record: {meeting_id: 4, patient_id: 1, version: 9, staff_ids: []}};
    };
    const open = async record => {
      sandbox.__meeting = record;
      const form = vm.runInContext("meetingForm(1, __meeting, () => {})", sandbox);
      await settle();
      const field = name => form.querySelector(`[name="${name}"]`);
      return {form, field, item: key => field(`${KIND}.${key}`),
        pick: kind => {field("kind").value = kind; field("kind").onchange();},
        send: async () => {posts.length = 0; await form.onsubmit({preventDefault() {}}); return posts[0]?.body.values;}};
    };
    await check(open);
  } finally {
    Object.assign(hc, prior); Object.assign(sandbox, saved);
    delete sandbox.__meeting;
  }
}

const meeting = extra => ({meeting_id: 4, patient_id: 1, version: 2, kind: KIND, meeting_date: "2026-12-20", staff_ids: [], ...extra});

async function drawsDeclaredItems() {
  await withMeetings(ITEMS, async open => {
    const {form, field, item, pick, send} = await open(null);
    const group = item("invitee").closest(".hc-group");
    assert.equal(group.hidden, true, "no kind is chosen yet");
    pick(KIND);
    assert.equal(group.hidden, false);
    assert.equal(item("invitee").maxLength, 60);
    field("meeting_date").value = "2026-12-20";
    item("invitee").value = "合成の事業所"; item("reply").value = "attend"; item("urgent").checked = true;
    pick("core.care_team_meeting");
    assert.equal(group.hidden, true);
    assert.match(content(form), /合成の会議の項目の入力は保存されません/);
    pick(KIND);
    assert.doesNotMatch(content(form), /保存されません/);
    const values = await send();
    assert.deepEqual({...values.module_values}, {invitee: "合成の事業所", reply: "attend", urgent: true});
    assert.deepEqual(Object.keys(values).filter(key => key.startsWith("nursing.")), []);
  });
}

async function leavesUntouchedItemsOut() {
  await withMeetings(ITEMS, async open => {
    const blank = await open(meeting());
    assert.equal(Object.hasOwn(await blank.send(), "module_values"), false, "an empty record would fix the kind");
    const core = await open(meeting({kind: "core.care_team_meeting"}));
    core.item("invitee").value = "合成";
    assert.equal(Object.hasOwn(await core.send(), "module_values"), false, "another kind's items are not sent");
  });
  await withMeetings([{...ITEMS[0], required: true}], async open => {
    // A meeting reserved from the visit schedule has no items yet; its place can still be corrected on its own.
    const reserved = await open(meeting());
    assert.match(content(reserved.form), /招集の相手（必須）/);
    assert.equal(Object.hasOwn(await reserved.send(), "module_values"), false);
    for (const record of [null, meeting({kind: "core.care_team_meeting"})]) {
      const chosen = await open(record);
      chosen.pick(KIND);
      chosen.field("meeting_date").value = "2026-12-20";
      assert.deepEqual({...(await chosen.send()).module_values}, {invitee: ""}, "the server names the missing item");
    }
  });
  await withMeetings([{...ITEMS[0], required: true}, ITEMS[1]], async open => {
    const partly = await open(meeting());
    partly.item("reply").value = "attend";
    assert.deepEqual({...(await partly.send()).module_values}, {invitee: "", reply: "attend"}, "entering one item demands the required one");
  });
}

async function keepsStoredItems() {
  await withMeetings(ITEMS, async open => {
    const stored = await open(meeting({module_part: {invitee: "合成の事業所", reply: "absent", urgent: true}}));
    assert.equal(stored.item("invitee").value, "合成の事業所");
    assert.equal(stored.item("reply").value, "absent");
    assert.equal(stored.item("urgent").checked, true);
    assert.equal(stored.field("kind").disabled, true, "stored items fix the kind");
    stored.item("invitee").value = ""; stored.item("reply").value = ""; stored.item("urgent").checked = false;
    assert.deepEqual({...(await stored.send()).module_values}, {invitee: "", reply: "", urgent: false}, "stored items can be cleared");
    // Unread items are never offered as empty: saving would erase them.
    const unread = await open(meeting({module_part_unavailable: true}));
    assert.equal(unread.item("invitee"), null);
    assert.match(content(unread.form), /種類別の項目を読み込めませんでした/);
    assert.equal(Object.hasOwn(await unread.send(), "module_values"), false);
  });
}

async function listsStoredItems() {
  await withMeetings(ITEMS, async () => {
    const facts = record => [...vm.runInContext("meetingFacts", sandbox)(record)].map(pair => [...pair]);
    const part = facts(meeting({module_part: {invitee: "合成の事業所", reply: "absent", urgent: true}}));
    for (const pair of [["招集の相手", "合成の事業所"], ["回答", "欠席"], ["急ぎ", "はい"]]) {
      assert.ok(part.some(([label, value]) => label === pair[0] && value === pair[1]), pair[0]);
    }
    assert.equal(facts(meeting()).some(([label]) => label === "招集の相手"), false);
  });
}

async function namesWhyAKindIsRefused() {
  await withMeetings(ITEMS, async open => {
    sandbox.hcPost = async () => {throw Object.assign(new Error("合成の拒否"), {code: "invalid_fields", fields: ["kind"]});};
    const fixed = /会議の種類は変更できません/, gone = /この種類は現在選べません。画面を更新してください。/;
    const changed = await open(meeting({kind: "core.care_team_meeting"}));
    changed.pick(KIND);
    await changed.send();
    assert.match(content(changed.form), fixed);
    assert.doesNotMatch(content(changed.form), gone);
    for (const record of [null, meeting()]) {
      const same = await open(record);
      same.pick(KIND);
      await same.send();
      assert.match(content(same.form), gone);
      assert.doesNotMatch(content(same.form), fixed, "nobody tried to change the kind");
    }
  });
}

async function hidesTheEmptyNotice() {
  await withMeetings(ITEMS, async open => {
    const {field, item, pick} = await open(null);
    const notice = find(field("kind").closest(".hc-field"), node => node.getAttribute?.("role") === "status");
    assert.equal(notice.hidden, true, "an empty notice takes no space");
    pick(KIND);
    item("invitee").value = "合成の事業所";
    pick("core.care_team_meeting");
    assert.equal(notice.hidden, false);
    pick(KIND);
    assert.equal(notice.hidden, true);
  });
}

async function explainsADisabledKind() {
  await withMeetings(null, async () => {
    const reason = /職種の機能はいま使われていないため、編集できません/;
    const draw = record => sandbox.meetingEntry({patient_id: 1, name: "合成 花子"}, record, () => {});
    const usual = draw(meeting());
    assert.ok(button(usual, "会議を編集"));
    assert.doesNotMatch(content(usual), reason);
    delete vm.runInContext("hc", sandbox).meta.meeting_kinds[KIND];
    const off = draw(meeting({place: "合成の会場", conveyed_note: "合成の要点"}));
    assert.equal(button(off, "会議を編集"), null, "every save would be refused");
    assert.match(content(off), reason);
    assert.match(content(off), /合成の会場/, "what is stored stays readable");
    assert.ok(button(off, "照会回答書を作成"), "the other operations do not check the kind");
  });
}

async function unchangedWithoutDeclaration() {
  await withMeetings(null, async open => {
    const {form, send} = await open(meeting({kind: "core.care_team_meeting"}));
    assert.equal(form.querySelectorAll("fieldset").filter(node => node.className === "hc-group").length, 4);
    assert.equal(Object.hasOwn(await send(), "module_values"), false);
  });
}

// The summary card of the live conference, beside a real meeting form. A step replaces summary to change what the server answers.
const SUMMARY = {
  status: "none", purpose: "core.meeting_summary", target_id: 4, run_id: null, updated_at: null, can_start: true, blocked_reason: null,
  unavailable_reason: null, stale: false, progress: null, parts: null, more: false, incomplete: false, fields: [], issues: [],
};
const point = (field, label, text, n, verbatim = false) => ({field, label, text, verbatim,
  refs: [{turn: n + 100, segment: n, audio_id: 9, version: 1, start: 0, end: 4, start_sample: 16000 * 65, quote: "合成の発言です。"}]});
async function withSummaryCard(first, check, {record = {}} = {}) {
  await withMeetings(null, async () => {
    const saved = {api: sandbox.api, hcPost: sandbox.hcPost};
    const reads = [], posts = [], state = {summary: {...SUMMARY, ...first}, run: null, start: {state: "running", run: "r1"}, error: null, recorded: true};
    let card = null, form = null;
    timers.length = 0;
    sandbox.api = async (route, query) => {
      reads.push(route);
      if (state.error) throw state.error;
      if (route === "hc/audio-recordings" && state.older && !query.offset) return {items: [{audio_id: 8, meeting_id: 5}], more: true};
      if (route === "hc/audio-recordings") return {items: state.recorded ? [{audio_id: 9, meeting_id: 4}] : []};
      if (route === "hc/audio-recording") return {recording: {audio_id: 9, meeting_id: 4, version: 1}, summary: state.summary};
      if (route === "hc/inference-run") return state.run;
      return {items: []};
    };
    sandbox.hcPost = async (op, body) => {posts.push({op, body}); return state.start;};
    try {
      form = sandbox.meetingForm(1, meeting({kind: "core.regular", ...record}), () => {});
      card = sandbox.meetingRunSummaryCard({patient_id: 1}, meeting(), null, () => true, () => form);
      document.body.append(form, card);
      await card.refresh();
      await check({card, form, state, reads, posts, notes: name => form.querySelector(`[name="${name}"]`)});
    } finally {
      card?.dispose(); card?.remove(); form?.remove();
      timers.length = 0;
      Object.assign(sandbox, saved);
    }
  });
}
const summaryStart = card => find(card, node => node.tagName === "button" && /^ローカルAIで要約を/.test(node.textContent));

async function offersASummaryOnlyWhenItCanStart() {
  const reason = "このMacのローカルAIは、要約の評価がまだ承認されていません。";
  for (const status of ["none", "failed", "interrupted", "ready"]) {
    await withSummaryCard({status, can_start: false, unavailable_reason: reason, stale: true, fields: status === "ready" ? [point("decided", "決まったこと", "合成", 1)] : []},
      async ({card}) => {
        assert.equal(summaryStart(card), null, status);
        assert.match(content(card), new RegExp(reason));
        assert.doesNotMatch(content(card), /作成できます。/);
      });
  }
  await withSummaryCard({can_start: false}, async ({card}) => assert.match(content(card), /今は要約を作成できません。/));
  await withSummaryCard({}, async ({card}) => {
    assert.ok(summaryStart(card));
    assert.match(content(card), /文字起こしが完了しています。/);
  });
  await withSummaryCard({}, async ({card, state}) => {
    state.error = new Error("合成の読取り失敗");
    await card.refresh();
    assert.match(content(card), /要約を読み込めませんでした。/);
    assert.doesNotMatch(content(card), /作成できます。/);
    state.error = null; state.recorded = false;
    await card.refresh();
    assert.equal(summaryStart(card), null);
    assert.ok(button(card, "要約の状態を更新"));
  });
}

async function findsAnOlderConference() {
  await withSummaryCard({}, async ({card, state, reads}) => {
    state.older = true;
    reads.length = 0;
    await card.refresh();
    assert.ok(summaryStart(card), "the recording is on the second page");
    assert.equal(reads.filter(route => route === "hc/audio-recordings").length, 2);
  });
}

async function keepsParticipantRoles() {
  const roundTrip = text => sandbox.formatMeetingParticipants(sandbox.parseMeetingParticipants(text));
  const entries = [{role: "家族", name: ""}, {role: "", name: "合成 花子"}, {role: "主治医", name: "合成 医師"}];
  const text = sandbox.formatMeetingParticipants(entries);
  assert.equal(text, "家族：\n合成 花子\n主治医：合成 医師");
  assert.deepEqual(JSON.parse(JSON.stringify(sandbox.parseMeetingParticipants(text))), entries);
  assert.equal(roundTrip(text), text);
}

async function savesWithTheNewestVersion() {
  const versions = [];
  await withMeetings(null, async open => {
    const {form, field} = await open(meeting({kind: "core.care_team_meeting"}));
    const answer = sandbox.hcPost;
    sandbox.hcPost = async (op, body) => {versions.push(body.expected_version); return answer(op, body);};
    // The form stays on the page when the reading after a save fails.
    for (const text of ["合成の1回目", "合成の2回目"]) {
      field("note").value = text;
      field("note").dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      await form.onsubmit({preventDefault() {}});
      await settle();
    }
    assert.deepEqual(versions, [2, 9]);
  });
}

async function keepsUnsavedParticipants() {
  await withMeetings(null, async () => {
    const review = sandbox.reviewAction, posts = [];
    let entry = null;
    sandbox.hcPost = async (op, body) => {
      posts.push({op, body});
      return {record: {...meeting({kind: "core.regular"}), version: 3, ...body.values}};
    };
    vm.runInContext("hc", sandbox).meta.meeting_kinds["core.regular"] = "合成の定例会議";
    try {
      entry = sandbox.meetingEntry({patient_id: 1, name: "合成 太郎"}, meeting({kind: "core.regular"}), () => {});
      document.body.append(entry);
      await button(entry, "カンファレンスを始める（録音・入力）").onclick();
      await settle();
      const run = entry.querySelector(".meeting-run"), name = () => run.querySelector(".meeting-participant-row").querySelectorAll("input")[1];
      const type = value => {name().value = value; name().oninput();};
      type("合成 長男");
      button(run, "参加者を登録").onclick();
      assert.equal(name().value, "合成 長男", "asking for the open form again keeps the input");
      // Leaving asks first, and refusing keeps the input.
      sandbox.reviewAction = async () => false;
      await button(run, "後で入力する").onclick();
      await settle();
      assert.equal(name().value, "合成 長男");
      assert.ok(sandbox.hasEditors(run));
      sandbox.reviewAction = async () => true;
      await button(run, "後で入力する").onclick();
      await settle();
      assert.equal(run.querySelector(".meeting-participants-setup"), null);
      // Saving the record sends what is entered but not yet saved on its own.
      button(run, "参加者を登録").onclick();
      assert.equal(name().value, "");
      type("合成 長女");
      await run.querySelector("form").onsubmit({preventDefault() {}});
      await settle();
      assert.equal(posts.at(-1).op, "meeting.update");
      assert.equal(posts.at(-1).body.values.participants_note, "合成 長女");
    } finally {
      sandbox.reviewAction = review;
      entry?.querySelector(".meeting-audio")?.remove();
      entry?.querySelector(".meeting-transcript")?.remove();
      entry?.remove();
      vm.runInContext("audioForget()", sandbox);
    }
  });
}

async function keepsParticipantsTypedDuringASave() {
  await withMeetings(null, async () => {
    const posts = [];
    let entry = null, version = 2;
    sandbox.hcPost = (op, body) => new Promise(resolve => posts.push({body, answer: () =>
      resolve({record: {...meeting({kind: "core.regular"}), ...body.values, version: ++version}})}));
    vm.runInContext("hc", sandbox).meta.meeting_kinds["core.regular"] = "合成の定例会議";
    try {
      entry = sandbox.meetingEntry({patient_id: 1, name: "合成 太郎"}, meeting({kind: "core.regular"}), () => {});
      document.body.append(entry);
      await button(entry, "カンファレンスを始める（録音・入力）").onclick();
      await settle();
      const run = entry.querySelector(".meeting-run"), name = () => run.querySelector(".meeting-participant-row").querySelectorAll("input")[1];
      const type = value => {name().value = value; name().oninput();};
      type("合成 長男");
      const saving = button(run, "参加者を保存").onclick();
      type("合成 長女");
      posts[0].answer();
      await saving;
      await settle();
      assert.equal(posts[0].body.values.participants_note, "合成 長男");
      assert.equal(name().value, "合成 長女");
      assert.ok(sandbox.hasEditors(run), "the later input is still unsaved");
      assert.match(content(run.querySelector(".meeting-participants-slot")), /合成 長男/);
      const again = button(run, "参加者を保存").onclick();
      posts[1].answer();
      await again;
      await settle();
      assert.deepEqual([posts[1].body.expected_version, posts[1].body.values.participants_note], [3, "合成 長女"]);
      assert.equal(run.querySelector(".meeting-participants-setup"), null);
      assert.equal(sandbox.hasEditors(run), false);
    } finally {
      entry?.querySelector(".meeting-audio")?.remove();
      entry?.querySelector(".meeting-transcript")?.remove();
      entry?.remove();
      vm.runInContext("audioForget()", sandbox);
    }
  });
}

async function followsALongSummary() {
  // Started here: the run's own answer counts the parts, and one lost answer is not a failure.
  await withSummaryCard({}, async ({card, state, posts, reads}) => {
    state.run = {state: "running", completed: 3, total: 9};
    await summaryStart(card).onclick();
    assert.deepEqual([posts[0].op, posts[0].body.target, summaryStart(card)], ["inference.start", 4, null]);
    await runTimers();
    assert.match(content(card), /要約を作成しています（3\/9）。画面を離れても続きます。/);
    state.error = new Error("offline");
    await runTimers();
    assert.doesNotMatch(content(card), /完了できませんでした/);
    state.error = null; state.run = {state: "done"};
    state.summary = {...SUMMARY, status: "ready", fields: [point("decided", "決まったこと", "合成の決定。", 1)]};
    await runTimers();
    assert.match(content(card), /合成の決定。/);
    assert.equal(timers.length, 0);
    assert.ok(reads.includes("hc/inference-run"));
  });
  // Reopened while a colleague's run goes on: that run answers "gone" here, so the recording tells the progress.
  await withSummaryCard({status: "running", run_id: "other", progress: {completed: 1, total: 9}}, async ({card, state}) => {
    assert.match(content(card), /（1\/9）/);
    state.run = {state: "gone"};
    await runTimers();
    state.summary = {...state.summary, progress: {completed: 5, total: 9}};
    await runTimers();
    assert.match(content(card), /（5\/9）/);
    assert.equal(summaryStart(card), null);
    state.summary = {...SUMMARY, status: "ready", fields: [point("decided", "決まったこと", "合成の決定。", 1)]};
    await runTimers();
    assert.match(content(card), /合成の決定。/);
  });
  await withSummaryCard({}, async ({card, state}) => {
    state.run = {state: "unavailable"};
    await summaryStart(card).onclick();
    await runTimers();
    assert.match(content(card), /要約を完了できませんでした。/);
    assert.equal(summaryStart(card).textContent, "ローカルAIで要約を再試行");
    state.start = {state: "busy"};
    await summaryStart(card).onclick();
    assert.match(content(card), /ほかの処理が動いています。/);
    assert.equal(summaryStart(card).disabled, false);
  });
}

async function keepsThePointsWhileRemaking() {
  const earlier = {status: "ready", fields: [point("decided", "決まったこと", "前の決定。", 1)], parts: {total: 9, failed: 1}};
  // Reopened during a remake: the earlier points and their notice stay beside the progress, and can still be added.
  await withSummaryCard({...earlier, status: "running", run_id: "r1", progress: {completed: 3, total: 9}}, async ({card, state, notes}) => {
    assert.match(content(card), /要約を作成しています（3\/9）。/);
    assert.match(content(card), /前の決定。/);
    assert.match(content(card), /一部（1\/9）を要約できませんでした。/);
    assert.equal(summaryStart(card), null);
    button(card, "決まったことに追記").onclick();
    assert.equal(notes("decided_note").value, "・前の決定。");
    state.run = {state: "unavailable"};
    await runTimers();
    assert.match(content(card), /作り直しを完了できませんでした。/);
    assert.match(content(card), /前の決定。/);
    assert.equal(summaryStart(card).textContent, "ローカルAIで要約を再作成");
  });
  await withSummaryCard({...earlier, retry_failed: true}, async ({card}) => {
    assert.match(content(card), /作り直しを完了できませんでした。/);
    assert.match(content(card), /前の決定。/);
    assert.ok(summaryStart(card));
  });
  await withSummaryCard({...earlier, retry_failed: true, can_start: false, unavailable_reason: "合成の理由。"}, async ({card}) => {
    assert.match(content(card), /作り直しを完了できませんでした。合成の理由。/);
    assert.equal(summaryStart(card), null);
  });
}

async function showsEverySourceOfAPoint() {
  const long = "合成の長い発言です。".repeat(20) + "使わないことにします。", source = point("decided", "決まったこと", "合成の決定。", 1);
  source.refs = [{...source.refs[0], quote: long}, {...source.refs[0], segment: 2, quote: "二つ目の発言。"}, {...source.refs[0], segment: 3, quote: long}];
  await withSummaryCard({status: "ready", fields: [source]}, async ({card, notes}) => {
    assert.deepEqual(card.querySelectorAll(".audio-manager-summary-quote").map(node => node.textContent), [`「${long}」`, "「二つ目の発言。」"]);
    button(card, "決まったことに追記").onclick();
    assert.equal(notes("decided_note").value, "・合成の決定。", "only the point goes into the record");
  });
}

async function namesOnlyKnownGaps() {
  const failed = {state: "part_failed", reason: "invalid", turn_from: 1, turn_to: 20};
  const told = "届いていない音声か、文字になっていない録音があります。", other = "要約に含まれていない部分があります。";
  for (const [issues, expected] of [
    [[failed, {state: "more", count: 40}], []],
    [[{state: "gap"}, {state: "more", count: 40}], [told]],
    [[{state: "合成の未知の状態"}], [other]],
    [[null, {}, "x"], []],
  ]) {
    await withSummaryCard({status: "ready", fields: [point("decided", "決まったこと", "合成。", 1)], issues}, async ({card}) => {
      assert.deepEqual(card.querySelectorAll(".state-note").map(node => node.textContent), expected);
      assert.doesNotMatch(content(card), /undefined|part_failed|未知の状態/);
    });
  }
}

async function groupsThePointsOfASummary() {
  const fields = [point("next_steps", "次にすること", "後の予定。", 1), point("decided", "決まったこと", "一つ目。", 2),
    point("overview", "会議の要点", "全体の話。", 3), point("decided", "決まったこと", "えっと二つ目です", 4, true)];
  await withSummaryCard({status: "ready", fields, parts: {total: 9, failed: 0}}, async ({card}) => {
    const groups = card.querySelectorAll(".audio-manager-summary-group");
    assert.deepEqual(groups.map(node => node.children[0].textContent), ["会議の要点（1件）", "決まったこと（2件）", "次にすること（1件）"]);
    const items = groups[1].querySelectorAll(".audio-manager-summary-item");
    assert.deepEqual(items.map(node => /^原文$/m.test(content(node))), [false, true]);
    // A reworded point shows its source without a hover; a verbatim one is not repeated.
    assert.deepEqual(items.map(node => node.querySelectorAll(".audio-manager-summary-quote").map(quote => quote.textContent)),
      [["「合成の発言です。」"], []]);
    assert.ok(button(items[1], "発言 #4 01:05"), "the number is the one the transcript shows");
    assert.deepEqual(card.querySelectorAll(".state-note"), []);
  });
  await withSummaryCard({status: "ready", fields, stale: true, more: true, parts: {total: 9, failed: 2},
    issues: [{state: "part_failed"}, {state: "gap"}]}, async ({card}) => {
    assert.deepEqual(card.querySelectorAll(".state-note").map(node => node.textContent), ["文字起こしが更新されました。",
      "一部（2/9）を要約できませんでした。", "届いていない音声か、文字になっていない録音があります。", "件数が多いため、一部の項目を省いています。"]);
    assert.equal(findAll(card, node => node.tagName === "button" && node.textContent === "ローカルAIで要約を再作成").length, 1);
  });
  await withSummaryCard({status: "ready", parts: {total: 1, failed: 0}}, async ({card}) =>
    assert.match(content(card), /要点になる発言は見つかりませんでした。/));
}

async function addsPointsToTheRecord() {
  const fields = [point("overview", "会議の要点", "全体の話。", 1), point("conveyed", "伝えたこと", "伝えた話。", 2), point("decided", "決まったこと", "決めた話。", 3),
    point("next_steps", "次にすること", "次の話。", 4), point("issues", "確認が必要な点", "確かめる話。", 5)];
  await withSummaryCard({status: "ready", fields}, async ({card, form, notes, posts}) => {
    assert.equal(notes("decided_note").closest(".hc-group").hidden, true, "the group starts hidden for this kind");
    for (const label of ["メモ", "伝えたこと", "決まったこと", "次にすること"]) button(card, `${label}に追記`).onclick();
    button(card, "メモに追記").onclick();
    assert.deepEqual(["conveyed_note", "decided_note", "next_steps", "note"].map(name => notes(name).value),
      ["・伝えた話。", "・決めた話。", "・先の予定\n・次の話。", "・全体の話。\n・確かめる話。"]);
    assert.equal(notes("decided_note").closest(".hc-group").hidden, false, "the added text is visible");
    assert.equal(form.dataset.unsaved, "true");
    assert.deepEqual(posts, [], "nothing is saved without the staff");
    // The same point is not added twice, not even after the card is drawn again or the line was reworded.
    const added = button(card.querySelectorAll(".audio-manager-summary-group")[2], "追記済み");
    assert.equal(added.disabled, true);
    added.onclick();
    notes("decided_note").value = "・手直しした話。";
    await card.refresh();
    assert.equal(button(card, "決まったことに追記"), null);
    assert.equal(notes("decided_note").value, "・手直しした話。");
  }, {record: {next_steps: "・先の予定\n"}});
  await withSummaryCard({status: "ready", fields: [fields[4]]}, async ({card, notes}) => {
    button(card, "メモに追記").onclick();
    assert.equal(notes("note").value, "長".repeat(495), "a note the server would refuse is left as it was");
    assert.match(content(card), /欄の上限（500文字）を超えるため、追記できません。/);
    notes("note").value = "";
    button(card, "メモに追記").onclick();
    assert.equal(notes("note").value, "・確かめる話。");
  }, {record: {note: "長".repeat(495)}});
  // A template placed by the form counts as edited once a point is in it, so changing the kind keeps both.
  await withMeetings(null, async () => {
    const form = sandbox.meetingForm(1, meeting({kind: "core.discharge_conference"}), () => {}, {autoTemplateOnOpen: true});
    const decided = form.querySelector('[name="decided_note"]'), kind = form.querySelector('[name="kind"]');
    assert.equal(form.addNote("decided_note", "決めた話。"), "");
    kind.value = "core.care_team_meeting";
    kind.onchange();
    assert.match(decided.value, /病状・ADL[\s\S]*\n・決めた話。$/);
  });
}

module.exports = [
  collected("a conference summary is offered only when it can start, and says why not", offersASummaryOnlyWhenItCanStart),
  collected("the summary finds a conference beyond the newest recordings", findsAnOlderConference),
  collected("a participant's role without a name survives saving", keepsParticipantRoles),
  collected("a second save of a meeting uses the version of the first", savesWithTheNewestVersion),
  collected("participants being entered are not lost", keepsUnsavedParticipants),
  collected("participants typed during a save are not lost", keepsParticipantsTypedDuringASave),
  collected("a long conference summary shows its progress here and for a colleague's run", followsALongSummary),
  collected("the earlier points stay while a summary is made again or when that fails", keepsThePointsWhileRemaking),
  collected("a reworded point shows every source in full", showsEverySourceOfAPoint),
  collected("the gaps of a summary are told in words the page knows", namesOnlyKnownGaps),
  collected("the points of a conference summary are grouped, with what is missing or outdated", groupsThePointsOfASummary),
  collected("a point of the summary is added once to its note and left for the staff to save", addsPointsToTheRecord),
  collected("a module's meeting items are drawn and sent for their own kind", drawsDeclaredItems),
  collected("meeting items nobody entered are left out", leavesUntouchedItemsOut),
  collected("stored meeting items are kept, cleared only by hand and never blanked when unread", keepsStoredItems),
  collected("stored meeting items are listed", listsStoredItems),
  collected("a refused meeting kind says whether it was changed", namesWhyAKindIsRefused),
  collected("the notice of unsaved meeting items is hidden while empty", hidesTheEmptyNotice),
  collected("a meeting of a disabled module says why it cannot be edited", explainsADisabledKind),
  collected("the meeting form without a declaration is unchanged", unchangedWithoutDeclaration),
];
