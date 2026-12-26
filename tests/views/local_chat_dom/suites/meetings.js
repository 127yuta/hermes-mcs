"use strict";
// The items a module declares for its own kinds of meetings (meta.meeting_forms), in the form and in the list.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, find, button, settle} = require("../runtime");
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
    const fixed = /会議の種類は変更できません/, gone = /この種類は現在選べません。画面を読み直してください。/;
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

module.exports = [
  collected("a module's meeting items are drawn and sent for their own kind", drawsDeclaredItems),
  collected("meeting items nobody entered are left out", leavesUntouchedItemsOut),
  collected("stored meeting items are kept, cleared only by hand and never blanked when unread", keepsStoredItems),
  collected("stored meeting items are listed", listsStoredItems),
  collected("a refused meeting kind says whether it was changed", namesWhyAKindIsRefused),
  collected("the notice of unsaved meeting items is hidden while empty", hidesTheEmptyNotice),
  collected("a meeting of a disabled module says why it cannot be edited", explainsADisabledKind),
  collected("the meeting form without a declaration is unchanged", unchangedWithoutDeclaration),
];
