"use strict";
// Tenant collaboration, its composer, feed and search, and notifications.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, listeners, document, timers, sandbox, content, button, tick, settle
} = require("../runtime");
const {direct} = require("../registry");

// Keep the real conditional draft transport. The synthetic ledger can hold a response until the user edits again.
async function checkComposerDiscard(run) {
  const hc = run("hc"), state = run("collabState");
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, clearEditorDraft: sandbox.clearEditorDraft};
  const original = {actor: hc.actor, staff: hc.staff, meta: hc.meta, readOnly: hc.readOnly, patient: hc.patient};
  const dialogs = {showModal: Element.prototype.showModal, close: Element.prototype.close};
  const maps = {msgDraftsByActor: state.msgDraftsByActor, taskDraftsByActor: state.taskDraftsByActor};
  const field = (node, name) => node.querySelector('[name="' + name + '"]');
  const edit = (node, value) => {node.value = value; node.dispatchEvent(new StubEvent("input", {bubbles: true}));};
  const version = "a".repeat(64), value = "合成の下書き";
  const cases = ["success", "409", "offline", "unselected", "empty", "automatic", "unavailable", "manual",
    "manualAgain", "editBack", "recipient", "actor", "permission", "directory", "reviewEdit", "reviewRecipient",
    "reviewPermission", "reviewPatient", "reviewCancel", "suggestionFailed", "suggestionLoaded"];
  try {
    Object.assign(state, {msgDraftsByActor: new Map(), taskDraftsByActor: new Map()});
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    for (const test of cases) {
      const message = ["recipient", "reviewRecipient"].includes(test), quick = test.startsWith("suggestion");
      const calls = [], home = {write_level: "nonclinical_write"};
      Object.assign(hc, original, {meta: home});
      let finish, approve, complete, lookup;
      const stream = sandbox.editorDraftTransport({audience: true, live: () => true, status() {}, restored() {},
        request: async body => {
          calls.push(body.op);
          if (body.op === "drop") return new Promise((resolve, reject) => {
            complete = () => {
              if (test === "409") reject({status: 409});
              else if (test === "offline") reject(Error("合成の通信断"));
              else resolve({version, value: null});
            };
          });
          return {version, value: body.op === "save" ? body.value : test === "unselected" ? "以前の原稿" : null};
        }});
      sandbox.api = async kind => {
        if (kind === "hc/patients") return new Promise(resolve => {lookup = () => resolve({items: test === "suggestionLoaded"
          ? [{patient_id: 7, name: "合成 患者", kana: "", status: "active"}] : []});});
        assert.equal(kind, "hc/settings");
        return new Promise(resolve => {finish = () => resolve(test === "unavailable" ? {} :
          {settings: {"core.tasks.default_due_days": {version: 1, value: 4}}});});
      };
      sandbox.reviewAction = () => new Promise(resolve => {approve = () => resolve(test !== "reviewCancel");});
      sandbox.clearEditorDraft = (_form, options) => stream.clear(options);
      const node = run("buildComposer")(message ? "message" : "task", quick ? {preset: {suggestedPatientId: 7}} : {});
      const drafts = message ? state.msgDraftsByActor : state.taskDraftsByActor;
      try {
        if (!quick) {
          document.body.append(node);
          node.open = true;
          node.dispatchEvent(new StubEvent("toggle"));
        }
        const text = field(node, message ? "body" : "title"), date = field(node, "due_date");
        await stream.start();
        edit(text, value);
        if (test === "manualAgain") edit(date, "2030-05-01");
        if (!["empty", "unselected"].includes(test)) {stream.change(value); await stream.flush();}
        const changeRecipient = () => {
          const recipient = field(node, "mentions");
          recipient.checked = true; recipient.onchange();
          recipient.checked = false; recipient.onchange();
        };
        const editBack = () => {edit(text, "別の入力"); edit(text, value);};
        const pending = button(node, quick ? "キャンセル" : "下書きを破棄").onclick();
        if (test === "reviewEdit") editBack();
        if (test === "reviewRecipient") changeRecipient();
        if (test === "reviewPermission") hc.readOnly = true;
        if (test === "reviewPatient") hc.patient = 98;
        approve(); await settle();
        if (["automatic", "unavailable"].includes(test)) {finish(); await settle();}
        if (quick) {lookup(); await settle();}
        if (test === "manual" || test === "manualAgain") edit(date, date.value);
        if (test === "editBack") editBack();
        if (test === "recipient") changeRecipient();
        if (test === "actor") hc.actor = 2;
        if (test === "permission") home.write_level = "read_only";
        if (test === "directory") hc.staff = hc.staff.map(row => ({...row, name: row.name + "変更"}));
        complete?.();
        await pending;
        if (quick) assert.equal(node.open, false, test);
        else assert.equal(text.value, ["success", "empty", "automatic", "unavailable"].includes(test) ? "" : value, test);
        assert.equal(calls.filter(op => op === "drop").length,
          test.startsWith("review") || ["empty", "unselected"].includes(test) ? 0 : 1, test);
      } finally {
        stream.stop();
        node.remove();
        for (const draft of drafts.values()) run("pageDrafts").delete(draft);
        drafts.clear();
      }
    }
    for (const kind of ["message", "task"]) {
      for (const editFirst of [false, true]) {
        for (const escape of [false, true]) {
          const calls = [];
          let reviews = 0, accept = false;
          const stream = sandbox.editorDraftTransport({audience: true, live: () => true, status() {}, restored() {},
            request: async body => {
              calls.push(body.op);
              return {version, value: "以前の原稿"};
            }});
          Object.assign(hc, original, {meta: {write_level: "nonclinical_write"}});
          sandbox.clearEditorDraft = (_form, options) => stream.clear(options);
          sandbox.reviewAction = async () => {reviews++; return accept;};
          sandbox.api = async () => ({settings: {"core.tasks.default_due_days": {version: 1, value: 4}}});
          const node = run("buildComposer")(kind, {preset: {}});
          const cancel = async () => {
            if (escape) node.oncancel(new StubEvent("cancel"));
            else await button(node, "キャンセル").onclick();
            await settle();
          };
          try {
            await stream.start();
            if (editFirst) {
              edit(field(node, kind === "message" ? "body" : "title"), value);
              stream.change(value);
              await cancel();
              assert.equal(node.open, true, "declining discard keeps this input");
            }
            accept = true;
            await cancel();
            assert.equal(node.open, false, "cancel leaves the unselected draft intact");
            assert.equal(reviews, editFirst ? 2 : 0);
            assert.deepEqual(calls, ["read"]);
          } finally {
            stream.stop();
            node.remove();
          }
        }
      }
    }
  } finally {
    Object.assign(hc, original);
    Object.assign(state, maps);
    Object.assign(sandbox, saved);
    Object.assign(Element.prototype, dialogs);
  }
}

async function checkTaskDueSettings(run) {
  const home = run("hc"), state = run("collabState"), build = run("buildComposer");
  const saved = {page: home.page, mode: home.mode, resident: home.resident, staff: home.staff, view: home.view};
  const handlers = {hcMain: sandbox.hcMain, api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const oldShow = Element.prototype.showModal, host = document.createElement("div");
  const key = "core.tasks.default_due_days", today = run("siteToday()"), after = n => run("shiftDay")(today, n);
  const meta = {module: "core", label: "作業の既定の期限(日)", type: "int", value: 7, default: 7, version: 0, min: 1, max: 90};
  const snapshot = () => ({settings: {[key]: {...meta}}});
  const reviews = [], posts = [];
  let read = snapshot, accepted = true;
  const field = (task, name) => task.querySelector('[name="' + name + '"]');
  const enter = (node, value) => {node.value = value; node.dispatchEvent(new StubEvent("input", {bubbles: true}));};
  const toggle = (node, open) => {node.open = open; node.dispatchEvent(new StubEvent("toggle"));};
  const submit = node => node.querySelector("form").onsubmit({preventDefault() {}});
  try {
    document.body.append(host);
    Object.assign(home, {page: host, resident: false, mode: "office", staff: [{staff_id: 1, active: true, name: "合成", admin: true}]});
    sandbox.hcMain = (...nodes) => host.replaceChildren(...nodes);
    let finishHistory;
    sandbox.api = async kind => kind === "hc/settings" ? read() :
      new Promise(resolve => {finishHistory = () => resolve({items: [{key, before: 7, after: 7, before_version: 0}], more: false});});
    sandbox.reviewAction = async review => {reviews.push(review); return accepted && "合成理由";};
    sandbox.hcPost = async (op, body) => {posts.push({op, body}); throw Error("合成の保存失敗");};
    await run("showOfficeSettings()");
    const settings = host.querySelector(".settings-form"), days = field(settings, key);
    assert.equal(days.value, "");
    assert.ok(!days.required);
    assert.match(content(settings), /未設定の場合は作成日/);
    assert.ok(host.querySelector(".settings-history").querySelector(".is-loading"));
    enter(days, "7");
    days.focus();
    finishHistory(); await settle();
    assert.match(content(host.querySelector(".settings-history")), /未設定（当日）/);
    assert.equal(host.querySelector(".settings-form"), settings);
    assert.equal(days.value, "7");
    assert.equal(document.activeElement, days);
    assert.equal(button(settings, "変更を確認して保存").disabled, false);
    button(settings, "入力を元に戻す").onclick();
    assert.equal(days.value, "");
    enter(days, "7");
    await settings.onsubmit({preventDefault() {}}); await settle();
    assert.equal(reviews.at(-1).fields[0][1], "未設定 → 7");
    assert.equal(posts[0].op, "settings.update");
    assert.equal(posts[0].body.reason, "合成理由");
    assert.deepEqual({...posts[0].body.changes[0]}, {key, value: 7, expected_version: 0});
    const task = build("task", {}), date = field(task, "due_date"), title = field(task, "title");
    host.append(task);
    toggle(task, true); await settle();
    assert.equal(date.value, today);
    toggle(task, false);
    Object.assign(meta, {version: 1, value: 4});
    toggle(task, true); await settle();
    assert.equal(date.value, after(4), "reopening gets a change made on another screen");
    enter(title, "合成");
    const discard = () => button(task, "下書きを破棄").onclick();
    let release;
    read = () => new Promise(resolve => {release = resolve;});
    await discard();
    enter(title, "合成再作成");
    const pending = submit(task);
    assert.equal(posts.length, 1, "creation waits for the read started by discard");
    accepted = false;
    release(snapshot()); await pending;
    assert.equal(date.value, after(4));
    assert.equal(reviews.at(-1).fields[1][1], after(4));
    assert.equal(posts.length, 1, "a late date change can be declined");
    accepted = true;
    await submit(task);
    assert.equal(posts.at(-1).body.values.due_date, after(4));
    await discard();
    enter(date, after(1)); enter(date, today);
    release(snapshot()); await settle();
    assert.equal(date.value, today, "an explicit choice of today wins over the late default");
    await discard();
    enter(date, ""); release(snapshot()); await settle();
    assert.equal(date.value, "", "no deadline is valid");
    read = () => {throw Error("合成障害");};
    await discard(); await settle();
    assert.match(content(task), /期限設定を取得できません/);
    enter(title, "確認失敗");
    accepted = false;
    await submit(task);
    assert.equal(posts.length, 2);
    assert.equal(reviews.at(-1).fields[1][1], today);
    accepted = true;
    await submit(task);
    assert.equal(posts.at(-1).body.values.due_date, today);
    Element.prototype.showModal = function() {this.open = true;};
    const quick = build("task", {preset: {dueDate: after(3), dueTime: "15:30"}});
    await settle();
    assert.equal(field(quick, "due_date").value, after(3));
    assert.equal(field(quick, "due_date").getAttribute("data-draft-clock"), null, "a visit date identifies its draft");
    assert.doesNotMatch(content(quick), /期限設定を取得できません/);
    quick.remove();

    read = snapshot;
    task.remove();
    run("pageDrafts.delete(collabState.taskDraftsByActor.get(hc.actor))");
    state.taskDraftsByActor.delete(home.actor);
    const original = build("task", {});
    host.append(original);
    toggle(original, true); await settle();
    const assign = (node, value) => {
      const select = field(node, "assignee");
      select.value = value;
      select.onchange();
    };
    assign(original, "1");
    original.remove();
    const returned = build("task", {});
    host.append(returned);
    assign(returned, "");
    enter(field(returned, "detail"), "合成の追記");
    const automatic = field(returned, "due_date");
    assert.equal(automatic.value, after(4));
    assert.equal(automatic.draftChanged(), false, "returning from a tab must not persist the automatic date");
    assert.notEqual(automatic.getAttribute("data-draft-clock"), null, "setting arrival must not change the draft key");
    enter(automatic, after(4));
    returned.remove();
    const manual = build("task", {});
    host.append(manual);
    assert.equal(field(manual, "due_date").draftChanged(), true, "explicitly choosing the same day survives a tab switch");
    const suggested = build("task", {preset: {sourceMessageId: 17}});
    await settle();
    assert.notEqual(field(suggested, "due_date").getAttribute("data-draft-clock"), null);
    suggested.remove();
  } finally {
    run("trackEditor(hc.page.querySelector('.settings-form'), false); pageDrafts.delete(collabState.taskDraftsByActor.get(hc.actor))");
    state.taskDraftsByActor.clear();
    host.remove();
    Object.assign(home, saved);
    Object.assign(sandbox, handlers);
    Element.prototype.showModal = oldShow;
  }
}

async function checkVisitTaskNotices(run) {
  const api = sandbox.api, post = sandbox.hcPost, oldShow = Element.prototype.showModal, oldClose = Element.prototype.close;
  const visit = {visit_id: 41, patient_id: 13, patient_name: "合成 同名", status: "cancelled",
    visit_date: run("shiftDay(siteToday(), 3)"), start_time: "10:00"};
  const item = {recipient_staff_id: 1, notification_id: 8, category: "task_updated", entity_type: "tenant_task",
    entity_id: 4, title: "合成の依頼", summary: "合成の担当変更", visit, patient_id: 13,
    quick_task: {task_id: 4, version: 2, status: "open", assignee_staff_id: 2, checklist_total: 0}};
  const actions = attrs => content(sandbox.buildNotificationCard({...item, ...attrs}).querySelector(".notif-item-actions"));
  assert.match(actions({dedupe_key: "task_unassigned:4:v1"}), /着手[\s\S]*完了/);
  assert.doesNotMatch(actions({dedupe_key: "task_unassign:4:v2:1"}), /着手|完了/);
  assert.doesNotMatch(actions({dismissed_at: 1}), /着手|完了/);
  assert.doesNotMatch(actions({entity_type: "tenant_message", dismissed_at: 1, can_ack: true}), /確認/);
  assert.match(content(sandbox.buildNotificationCard(item)), /訪問番号 41[\s\S]*中止/);
  const task = {...item.quick_task, title: "合成の確認", status: "cancelled", visit, comments: [], checklist: [], priority: "normal"};
  const card = sandbox.buildTaskCard(task, {staffName: () => "合成職員"});
  assert.match(content(card.querySelector(".chips")), /取消[\s\S]*訪問番号 41[\s\S]*中止/);
  const lines = sandbox.feedRowContent(task, true, () => "合成職員");
  assert.match(lines.map(line => content(line)).join(" "), /取消[\s\S]*訪問番号 41[\s\S]*中止/);
  const writes = [];
  let dialog;
  try {
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.api = async () => ({settings: {}});
    sandbox.hcPost = async (op, data) => {
      writes.push({op, ...data.values});
      throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
    };
    for (const [id, status, label] of [[41, "cancelled", "中止"], [42, "planned", "予定"]]) {
      const create = sandbox.visitQuickTaskButton({...visit, visit_id: id, status, duplicate_patient: true});
      assert.match(create.getAttribute("aria-label"), /^タスク作成.*合成 同名（患者ID 13）.*10:00.*訪問番号 /);
      assert.ok(create.getAttribute("aria-label").endsWith("訪問番号 " + id));
      create.onclick();
      dialog = document.body.querySelector(".compose-dialog");
      const header = content(dialog.querySelector(".review-header"));
      assert.ok(header.includes("訪問番号 " + id) && header.includes(label) && header.includes("10:00"));
      // #2043 訪問起点だけ「返答を確認」の定型があり、選ぶと期限は翌暦日・時刻は空になる。
      const menu = dialog.querySelector(".compose-templates");
      const labels = [...menu.options].map(o => o.textContent);
      const replyIndex = labels.findIndex(text => text.startsWith("返答を確認（期限は翌日 "));
      assert.ok(replyIndex > 0, "返答を確認の定型がある");
      const date = dialog.querySelector('[name="due_date"]'), time = dialog.querySelector('[name="due_time"]');
      assert.equal(date.value, visit.visit_date);
      assert.equal(time.value, "10:00");
      menu.value = String(replyIndex - 1);
      menu.onchange();
      assert.equal(date.value, run("shiftDay(siteToday(), 1)"), "期限は翌暦日");
      assert.equal(time.value, "", "訪問開始時刻は引き継がない");
      assert.equal(dialog.querySelector('[name="title"]').value, "返答を確認");
      // 以降の従来の送信検証を変えないため、期限は元の訪問日へ人が直した状態に戻す。
      date.value = visit.visit_date;
      time.value = "10:00";
      const title = dialog.querySelector('[name="title"]');
      title.value = "合成の依頼"; title.listeners.input({});
      await dialog.querySelector("form").onsubmit({preventDefault() {}});
      const write = writes.at(-1);
      assert.deepEqual([write.op, write.visit_id, write.patient_id, write.due_date], ["task.create", id, 13, visit.visit_date]);
      dialog.close(); dialog.remove();
    }
    assert.equal(writes.length, 2);
  } finally {
    dialog?.remove();
    sandbox.api = api; sandbox.hcPost = post;
    Element.prototype.showModal = oldShow; Element.prototype.close = oldClose;
  }
}

// Filtering and reviewing the roster must not change the submitted IDs or activate the send button.
function checkComposerRecipients(run) {
  const home = run("hc"), saved = home.staff, focused = document.activeElement;
  const draft = {...run("freshMessageDraft()"), channel: "direct", body: "合成の連絡", mentions: [2, 71]};
  let editor;
  try {
    home.staff = [...saved, {staff_id: 71, active: false, name: "在籍外の例"},
      ...Array.from({length: 54}, (_, i) => ({staff_id: i + 3, name: i ? "合成の例" + i : "合成 花子",
        active: true, kana: i ? "レイ" : "ゴウセイ ハナコ"}))];
    editor = run("messageEditor")(draft, null, () => editor.hints());
    document.body.append(editor.fields);
    const recipients = editor.fields.querySelector(".compose-recipients");
    const choices = recipients.querySelector(".collab-mention-picks"), search = recipients.querySelector(".search-input");
    const review = recipients.querySelector(".recipient-review");
    const input = id => choices.querySelectorAll("input").find(field => field.value === String(id));
    const visible = () => [...choices.children].filter(row => !row.hidden).map(row => Number(row.firstChild.value));
    const enter = target => Object.assign(new StubEvent("keydown", {cancelable: true}), {key: "Enter", target});
    const select = (id, on) => {const field = input(id); field.checked = on; field.onchange();};
    const type = value => {search.value = value; search.oninput({});};
    const ids = () => Array.from(editor.values(editor.read()).mentions);
    assert.equal(input(1), undefined);
    search.dispatchEvent(new StubEvent("compositionstart"));
    type("ごうせい ﾊﾅｺ");
    assert.equal(visible().length, 56);
    search.dispatchEvent(new StubEvent("compositionend"));
    assert.deepEqual(visible(), [2, 3]);
    assert.match(content(input(3).parentNode), /職員ID 3/);
    const first = enter(search);
    recipients.onkeydown(first);
    assert.ok(first.defaultPrevented);
    assert.equal(document.activeElement, input(2));
    const again = enter(input(2));
    choices.onkeydown(again);
    assert.ok(again.defaultPrevented, "Enter on a candidate cannot implicitly submit the form");
    type("職員ＩＤ３");
    assert.deepEqual(visible(), [3]);
    select(3, true);
    assert.deepEqual(ids(), [2, 3, 71]);
    const [stale, hint] = editor.problem(editor.read());
    assert.equal(stale, input(71));
    assert.match(hint, /在籍/);
    assert.deepEqual(visible(), [2, 3, 71]);
    select(71, false);
    assert.equal(document.activeElement, input(3));
    review.click();
    assert.equal(search.value, "職員ＩＤ３");
    assert.deepEqual(visible(), [3]);
    type("該当なし");
    assert.equal(visible().length, 0);
    assert.deepEqual(ids(), [2, 3]);
    review.click();
    assert.deepEqual(visible(), [2, 3]);
    select(2, false); select(3, false);
    assert.equal(document.activeElement, review);
    assert.equal(editor.problem(editor.read())[0], search);
    assert.equal(search.parentNode.hidden, false);
    recipients.querySelector(".search-clear").click();
    assert.equal(search.value, "");
    assert.equal(editor.read().body, draft.body);
    editor.fill({...draft, mentions: Array.from({length: 51}, (_, i) => i + 2)});
    assert.match(editor.problem(editor.read())[1], /50人/);
    assert.equal(visible().length, 51);
    select(4, false);
    assert.equal(editor.problem(editor.read()), undefined);
    assert.equal(ids().length, 50);
    editor.fill({...draft, channel: "general", mentions: [3]});
    assert.match(editor.fields.querySelector(".compose-audience").textContent, /事業所全体/);
    assert.equal(search.value, "");
    assert.equal(visible().length, 56);
  } finally {
    home.staff = saved;
    editor?.fields.remove();
    document.activeElement = focused;
  }
}

async function checkCollabComposer(run) {
  const api = sandbox.api, post = sandbox.hcPost, oldScope = run("hc.scope");
  const fit = sandbox.fitReviewViewport, watched = new Set();
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close;
  const input = (composer, name) => composer.querySelector('[name="' + name + '"]');
  const fill = (node, value) => {node.value = value; node.listeners.input({});};
  const submit = composer => composer.querySelector("form").onsubmit({preventDefault() {}});
  const build = run("buildComposer");
  const searches = [], sends = [];
  const row = id => ({name: "合成 同名", kana: "ゴウセイ ドウメイ", patient_id: id, status: "active"});
  try {
    run('hc.scope = "mine"');
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.api = async (route, params) => {
      if (route === "hc/settings") return {settings: {"core.tasks.default_due_days": {value: 7, version: 0}}};
      assert.equal(route, "hc/patients");
      searches.push({...params});
      if (params.id) return {items: [row(12)], more: false};
      if (params.offset) return {items: [row(13)], more: false};
      return {items: [row(12)], more: true};
    };
    sandbox.hcPost = async (op, data, options) => {
      sends.push({op, ...data});
      assert.equal(options.verify({ok: true}), false, "a missing record is not a receipt");
      assert.equal(options.verify({record: {task_id: 91}}), true);
      throw Object.assign(new Error(), {code: "outcome_unknown"});
    };
    run("installQuickCreate(); installQuickCreate(); updateAccountMenu()");
    const create = document.getElementById("hc-create");
    const quick = () => document.body.querySelectorAll("dialog").filter(node => node.open);
    assert.equal(create.hidden, false);
    sandbox.fitReviewViewport = dialog => {
      watched.add(dialog);
      return {abort: () => watched.delete(dialog)};
    };
    for (const [id, field] of [["create-message", "body"], ["create-task", "title"]]) {
      create.open = true;
      document.getElementById(id).click();
      const dialogs = quick();
      assert.equal(create.open, false, "the creation menu closes before editing");
      assert.equal(dialogs.length, 1, "one choice opens just one editor");
      assert.equal(document.activeElement, input(dialogs[0], field));
      assert.equal(input(dialogs[0], field).value, "");
      assert.ok(watched.has(dialogs[0]));
      // Model the browser missing its return target when the trigger didn't
      // receive pointer focus or is hidden after a resize.
      document.body.focus();
      dialogs[0].close();
      assert.equal(document.activeElement, create.querySelector("summary"), "return to the visible creation control");
      assert.equal(watched.size, 0);
    }
    const hiddenTrigger = {focus() {}};
    const widened = build("message", {preset: {opener: hiddenTrigger}});
    document.body.focus();
    widened.close();
    assert.equal(document.activeElement, document.getElementById("notif-bell"));
    const moved = build("task", {preset: {opener: hiddenTrigger}});
    const elsewhere = document.getElementById("open-search-all");
    elsewhere.focus();
    moved.close();
    assert.equal(document.activeElement, elsewhere, "a later focus choice wins over the fallback");
    assert.equal(sends.length, 0, "opening and closing blank editors does not post");
    const draftDialog = build("message", {preset: {}});
    assert.equal(draftDialog.getAttribute("aria-label"), "事業所内で連絡");
    assert.match(content(draftDialog), /MCSには送信しません/);
    const target = draftDialog.querySelector(".compose-channel"), address = input(draftDialog, "channel");
    assert.equal(target.textContent, "事業所全体");
    address.value = "direct"; address.onchange();
    const body = input(draftDialog, "body");
    fill(body, "> @全員 合成の引用");
    assert.equal(target.textContent, "個別連絡");
    fill(body, "@全員 合成の連絡");
    assert.equal(target.textContent, "個別連絡・@全員");
    fill(body, "＠当番 合成の連絡");
    assert.equal(target.textContent, "個別連絡・@当番");
    address.value = "patient"; address.onchange();
    assert.equal(target.textContent, "患者連絡（全体）");
    draftDialog.close();
    assert.equal(watched.size, 0);
    create.open = true;
    run("hc.readOnly = true; updateAccountMenu()");
    assert.equal(create.hidden, true);
    assert.equal(create.open, false);
    document.getElementById("create-message").click();
    assert.equal(quick().length, 0);
    run("hc.readOnly = false; updateAccountMenu()");
    run('collabState.taskDraftsByActor.set(hc.actor, {...freshTaskDraft(), dueDate: "2000-01-01"})');
    const message = build("message", {}), task = build("task", {});
    assert.equal(content(message).split("MCSには送信しません").length, 2);
    assert.doesNotMatch(content(task), /MCSには送信しません/);
    assert.equal(input(task, "due_date").value, run("siteToday()"));
    assert.equal(searches.length, 0, "opening either form never fetches a patient roster");
    message.open = true;
    const channel = input(message, "channel");
    const inlineAudience = message.firstChild.querySelector(".compose-channel");
    assert.equal(inlineAudience.textContent, "事業所全体");
    channel.value = "patient"; channel.onchange();
    assert.equal(inlineAudience.textContent, "患者連絡（全体）");
    fill(input(message, "body"), "合成の連絡");
    await submit(message);
    assert.match(content(message), /関連患者を選んでください/);
    assert.equal(sends.length, 0);
    task.open = true;
    fill(input(task, "title"), "合成の手順");
    assert.equal(run("pageDrafts.has(collabState.taskDraftsByActor.get(hc.actor))"), true);
    assert.equal(run("pageDrafts.has(collabState.msgDraftsByActor.get(hc.actor))"), true);
    let prevented = false;
    run("guardPageLeave")({preventDefault() {prevented = true;}});
    assert.ok(prevented);
    fill(input(task, "checklist"), "先に書いた手順");
    const template = task.querySelector(".compose-templates");
    template.value = "0"; template.onchange();
    assert.match(input(task, "checklist").value, /^先に書いた手順\n./);
    task.querySelector(".compose-pick").click(); await tick();
    const list = task.querySelector(".lookup-list");
    assert.ok(watched.has(task.querySelector(".patient-lookup")));
    list.lastElementChild.click(); await tick();
    assert.deepEqual(searches.map(p => [p.choices, p.scope, p.actor, p.offset]), [[1, "mine", 1, 0], [1, "mine", 1, 1]]);
    list.lastElementChild.click();
    assert.equal(watched.size, 0, "a choice releases the viewport listener");
    assert.match(content(task.querySelector(".compose-pick")), /患者ID 13/);
    await submit(task);
    assert.equal(sends.length, 1);
    assert.equal(sends[0].values.patient_id, 13);
    assert.equal(sends[0].values.checklist[0], "先に書いた手順");
    assert.match(content(task), /作成結果を確認できません/);
    fill(input(task, "title"), "合成の手順  ");
    await submit(task);
    assert.equal(sends.length, 1, "trailing spaces do not permit an unknown write to be replayed");
    // A keyed uncertain send owns the draft until the same key resolves it (covered in
    // checkCollabWriteSafety); the patient verification below is independent of that state.
    run(`const d = collabState.taskDraftsByActor.get(hc.actor);
      d.uncertain = null; d.uncertainKey = null; d.uncertainAt = null;`);
    fill(input(task, "title"), "合成の手順  ");
    run("hc.actor = 2");
    assert.equal(input(build("task", {}), "title").value, "");
    assert.equal(input(build("message", {}), "body").value, "");
    run("hc.actor = 1");
    const back = build("task", {});
    await tick();
    assert.equal(input(back, "title").value, "合成の手順  ");
    assert.equal(searches.length, 3);
    assert.equal(searches[2].id, 13);
    assert.match(content(back.querySelector(".compose-pick")), /患者ID 13 を確認できません/);
    fill(input(back, "title"), "別件");
    await submit(back);
    assert.match(content(back), /関連患者を確認してください/);
    assert.equal(sends.length, 1, "a mismatch must block submission");
  } finally {
    sandbox.fitReviewViewport = fit;
    sandbox.api = api; sandbox.hcPost = post;
    Element.prototype.showModal = oldShow; Element.prototype.close = oldClose;
    run("hc").scope = oldScope;
    run("hc.actor = 1; pageDrafts.clear(); collabState.taskDraftsByActor.clear(); collabState.msgDraftsByActor.clear(); getActorMessageDraft()");
  }
}

// The patient lookup shows only the answer to the words typed now, and nothing once it is closed.
async function checkComposerPatientLookup(run) {
  const api = sandbox.api, controller = sandbox.AbortController;
  const host = document.createElement("div"), reads = [], chosen = [];
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close;
  const answer = (read, id, name) => read.resolve({items: [{name, kana: "", patient_id: id, status: "active"}], more: false});
  try {
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.AbortController = AbortController;
    sandbox.api = (route, params, {signal}) =>
      new Promise((resolve, reject) => reads.push({q: params.q, signal, resolve, reject}));
    document.body.append(host);
    run("openComposerPatients")(host, null, row => chosen.push(row.patient_id));
    const dialog = host.querySelector(".patient-lookup"), search = dialog.querySelector("input");
    const list = dialog.querySelector(".lookup-list");
    const type = text => {
      search.value = text; search.dispatchEvent(new StubEvent("input"));
      search.onkeydown({key: "Enter", preventDefault() {}});
    };
    search.dispatchEvent(new StubEvent("compositionstart"));
    search.onkeydown({key: "Enter", preventDefault() {assert.fail("IME is committing text");}});
    search.dispatchEvent(new StubEvent("compositionend"));
    search.onkeydown({key: "ArrowDown", keyCode: 229, preventDefault() {assert.fail("IME owns this arrow");}});
    type("合成甲"); type("合成乙");
    assert.deepEqual(reads.map(read => read.q), ["", "合成甲", "合成乙"]);
    assert.deepEqual(reads.map(read => read.signal.aborted), [true, true, false], "only the latest read keeps running");
    answer(reads[2], 22, "合成乙"); await tick();
    assert.match(content(list), /患者ID 22/);
    assert.ok(document.activeElement === list.firstElementChild, "Enter during loading moves to the first result without selecting it");
    assert.deepEqual(chosen, []);
    answer(reads[1], 21, "合成甲"); reads[0].reject(new Error("合成の失敗")); await tick();
    assert.match(content(list), /患者ID 22/);
    assert.doesNotMatch(content(dialog), /患者ID 21|再試行|取得できませんでした/, "late answers and failures are dropped");
    list.onkeydown({key: "Home", target: list.firstElementChild, preventDefault() {}});
    assert.ok(document.activeElement === search);
    dialog.querySelector(".search-clear").click();
    assert.equal(search.value, "");
    assert.equal(reads[3].q, "");
    assert.ok(dialog.querySelector(".search-clear").hidden);
    reads[3].resolve({items: [31, 32].map(patient_id => ({name: "合成同名", kana: "", patient_id, status: "active"})), more: true});
    await tick();
    assert.ok(document.activeElement === search, "clearing the query keeps the keyboard in the search field");
    search.onkeydown({key: "ArrowDown", preventDefault() {}});
    list.onkeydown({key: "End", target: list.firstElementChild, preventDefault() {}});
    const more = list.lastElementChild;
    assert.ok(document.activeElement === more);
    more.click(); search.focus();
    answer(reads[4], 33, "合成同名"); await tick();
    assert.ok(document.activeElement === search, "loading a later page cannot interrupt a new search");
    assert.equal(list.querySelectorAll(".lookup-row").length, 3);
    type("合成丙"); dialog.close();
    assert.ok(reads[5].signal.aborted, "closing stops the read");
    answer(reads[5], 23, "合成丙"); await tick();
    assert.doesNotMatch(content(list), /患者ID 23/, "an answer after closing is dropped");
    assert.deepEqual(chosen, []);
  } finally {
    host.remove();
    sandbox.api = api; sandbox.AbortController = controller;
    Element.prototype.showModal = oldShow; Element.prototype.close = oldClose;
  }
}

async function checkCollabWriteSafety(run) {
  const api = sandbox.api, post = sandbox.hcPost, changed = sandbox.collabChanged, review = sandbox.reviewAction;
  const host = document.createElement("div");
  document.body.append(host);
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const staffName = (id, name) => name || "合成職員";
  try {
    sandbox.collabChanged = () => {};
    // Completing a write requests a badge refresh. Let it settle before the separate poll-cursor checks.
    sandbox.api = async (path, ...args) => path === "hc/notifications.poll" ?
      {latest_id: 0, new_items: [], unread_total: 0, unread_urgent: 0} : api(path, ...args);
    // The harness context has no WebCrypto; keyed writes need a deterministic stand-in.
    let keyCounter = 0;
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-" + String(++keyCounter).padStart(12, "0")};
    run(`hc.meta = {...(hc.meta || {}), request_key_ops: ["message.create", "task.comment", "task.create"]}`);

    // A restored @name cannot silently follow a replacement. A post must wait for its draft to retire.
    {
      const {bindEditorDraft, retireEditorDraft, hcPost, draftDigest} = sandbox;
      sandbox.draftDigest = async value => require("node:crypto").createHash("sha256").update(value).digest("hex");
      const staff = run("hc.staff"), bindings = [], posted = [];
      let release;
      sandbox.bindEditorDraft = (form, key, permitted) => {
        form.dataset.draftBound = "true";
        bindings.push({key, permitted});
      };
      sandbox.retireEditorDraft = form => new Promise(resolve => {
        release = ok => {
          if (ok) delete form.dataset.draftBound;
          resolve(ok);
        };
      });
      sandbox.hcPost = async (op, data) => {
        posted.push(data);
        throw Object.assign(new Error(), {code: "outcome_unknown"});
      };
      try {
        run('hc.staff = [...hc.staff, {staff_id: 711, name: "合成係", active: true}]');
        const composer = run("buildComposer")("message", {});
        host.append(composer);
        composer.open = true;
        const body = composer.querySelector('[name="body"]');
        const channel = composer.querySelector('[name="channel"]');
        channel.value = "direct";
        channel.onchange();
        body.value = "@合成係 合成の連絡";
        body.listeners.input({});
        const submit = () => composer.querySelector("form").onsubmit({preventDefault() {}});
        const bound = bindings.at(-1);
        assert.equal(bound.permitted(), true);
        run("hc.staff.at(-1).staff_id = 712");
        assert.equal(bound.permitted(), false);
        const other = run("buildComposer")("message", {});
        assert.notEqual(JSON.stringify(bindings.at(-1).key), JSON.stringify(bound.key));
        other.remove();
        run("hc.staff.at(-1).staff_id = 711");
        const failed = submit();
        release(false);
        await failed;
        assert.equal(posted.length, 0);
        assert.match(content(composer), /送信していません/);
        assert.equal(body.value, "@合成係 合成の連絡");
        const changed = submit();
        body.value += "追記";
        body.listeners.input({});
        release(true);
        await changed;
        assert.equal(posted.length, 0);
        const uncertain = submit();
        assert.equal(posted.length, 0);
        release(true);
        await uncertain;
        assert.equal(posted.length, 1);
        const before = bindings.length;
        body.value += "続き";
        body.listeners.input({});
        assert.equal(bindings.length, before, "an unknown result must not restart recovery without its key");
        await composer.querySelectorAll("button").find(b => content(b).trim() === "同じ内容で再送").onclick();
        assert.equal(posted.length, 2);
        assert.ok(posted[0].request_key);
        assert.match(posted[0].draft_directory, /^[a-f0-9]{64}$/);
        assert.deepEqual(posted[1], posted[0]);
        composer.remove();

        // Restored message and reply edits check the same audience again before committing.
        for (const reply of [false, true]) {
          const row = id => ({message_id: id, title: "合成の連絡", body: "合成の本文",
            author_staff_id: run("hc.actor"), channel: "general", priority: "normal", version: 1, mentions: []});
          const card = run("buildMessageCard")({...row(31), replies: [{...row(32), parent_id: 31}]}, {staffName});
          host.append(card);
          const where = card.querySelector(reply ? ".collab-reply-actions" : ".collab-message-extras");
          where.querySelectorAll("button").find(b => content(b).trim() === "編集").onclick();
          const form = card.querySelector(".collab-edit-form"), input = form.querySelector("textarea");
          input.value = "@合成係 編集";
          const save = () => form.onsubmit({preventDefault() {}});
          const replaced = save();
          run("hc.staff.at(-1).staff_id = 712");
          release(true);
          await replaced;
          assert.equal(posted.length, 2);
          assert.equal(input.value, "@合成係 編集");
          assert.match(content(card), /保存していません/);
          run("hc.staff.at(-1).staff_id = 711");
          const failed = save();
          release(false);
          await failed;
          assert.equal(posted.length, 2);
          assert.equal(input.value, "@合成係 編集");
          card.remove();
        }

        // A changed patient or an unconfirmed drop must also stop replies and task notes.
        for (const kind of ["message", "task"]) {
          const form = document.createElement("form"), input = document.createElement("textarea");
          const submit = document.createElement("button"), retry = document.createElement("button");
          form.append(input, submit, retry);
          host.append(form);
          const parent = {[kind + "_id"]: 871, version: 1};
          run("bindCollabReply")({form, input, submit, retry, kind, parent, onSaved() {}});
          input.value = "合成の追記";
          const send = () => form.onsubmit({preventDefault() {}});
          const rejected = send();
          release(false);
          await rejected;
          assert.equal(posted.length, 2);
          assert.equal(input.value, "合成の追記");
          assert.equal(submit.disabled, false);
          const patient = run("hc.patient");
          try {
            const switching = send();
            run("hc.patient = 7001");
            release(true);
            await switching;
            assert.equal(posted.length, 2);
            assert.equal(submit.disabled, false);
          } finally {
            run("hc").patient = patient;
            form.remove();
          }
        }
      } finally {
        Object.assign(sandbox, {bindEditorDraft, retireEditorDraft, hcPost, draftDigest});
        run("hc").staff = staff;
        run("pageDrafts.clear(); collabState.msgDraftsByActor.clear(); getActorMessageDraft()");
      }
    }

    // A confirmed retry sends the original exactly once and preserves a subsequent edit.
    {
      const composer = run("buildComposer")("message", {});
      host.append(composer);
      composer.open = true;
      const body = composer.querySelector('[name="body"]'), sent = [];
      sandbox.hcPost = async (op, data) => {
        sent.push(data);
        if (sent.length !== 2) throw Object.assign(new Error(), {code: "outcome_unknown"});
        return {record: {message_id: 991}};
      };
      const submit = () => composer.querySelector("form").onsubmit({preventDefault() {}});
      const retry = () => composer.querySelectorAll("button").find(b => content(b).trim() === "同じ内容で再送").onclick();
      body.value = "合成の送信分";
      body.listeners.input({});
      await submit();
      body.value = "続きの下書き";
      body.listeners.input({});
      await retry();
      assert.equal(sent[1].values.body, "合成の送信分");
      assert.equal(sent[1].request_key, sent[0].request_key);
      assert.equal(body.value, "続きの下書き");
      assert.equal(composer.open, true);
      await submit();
      run("getActorMessageDraft().uncertainAt = 1");
      await retry();
      composer.remove();
      const restored = run("buildComposer")("message", {});
      host.append(restored);
      await restored.querySelector("form").onsubmit({preventDefault() {}});
      assert.equal(sent.length, 3, "reopening cannot bypass the expired retry window");
      assert.match(content(restored), /時間がたった/);
      restored.remove();
      run("pageDrafts.clear(); collabState.msgDraftsByActor.clear(); getActorMessageDraft()");
    }

    // ---- Reply form: no double submit in flight, keyed uncertain owns the form ----
    const msg = {
      message_id: 77, channel: "general", priority: "normal", body: "合成本文",
      author_staff_id: 2, author_name: "合成花子", created_at: 1793491200, mentions: [], replies: [],
    };
    const msgCard = run("buildMessageCard")(msg, {staffName, onRefreshSingle: () => {}});
    host.append(msgCard);
    const replyInput = msgCard.querySelector("textarea");
    const replyForm = msgCard.querySelector("form");
    assert.ok(replyForm, "the reply form is reachable");
    const buttons = msgCard.querySelectorAll("button");
    const replySubmit = buttons.find(b => content(b).trim() === "返信を送信");
    const replyResend = buttons.find(b => content(b).trim() === "同じ内容で再送");
    assert.ok(replySubmit && replyResend, "reply form controls exist");
    assert.equal(replyResend.hidden, true);

    let rejectFirst, calls = [];
    sandbox.hcPost = (op, body) => {
      calls.push({op, body});
      if (calls.length === 1) return new Promise((resolve, reject) => {rejectFirst = reject;});
      return Promise.resolve({record: {message_id: 991}});
    };
    replyInput.value = "返信1";
    replyInput.listeners.input({});
    const firstSend = replyForm.onsubmit({preventDefault() {}});
    await flush();
    assert.equal(calls.length, 1, "the first reply is in flight");
    assert.equal(replySubmit.disabled, true, "submit stays busy in flight");
    replyInput.value = "返信1追記";
    replyInput.listeners.input({});
    assert.equal(replySubmit.disabled, true, "typing must not re-enable submit in flight");
    await replyForm.onsubmit({preventDefault() {}});
    assert.equal(calls.length, 1, "no second send while the first is unanswered");
    rejectFirst(Object.assign(new Error("lost"), {code: "outcome_unknown"}));
    await firstSend.catch(() => {});
    await flush();
    assert.equal(replySubmit.disabled, true, "a keyed uncertain send owns the form");
    assert.equal(replyResend.hidden, false, "the resend stays visible for changed input");
    replyInput.value = "別の返信";
    replyInput.listeners.input({});
    await replyForm.onsubmit({preventDefault() {}});
    assert.equal(calls.length, 1, "different content cannot be sent before resolving");
    assert.equal(replyResend.hidden, false, "resend remains offered even when input differs");
    const firstKey = calls[0].body.request_key;
    assert.ok(firstKey, "the first send carried a request key");
    msgCard.remove();
    const reopened = run("buildMessageCard")(msg, {staffName, preserveReplyDraft: "別の返信", onRefreshSingle: () => {}});
    host.append(reopened);
    const retry = reopened.querySelectorAll("button").find(b => content(b).trim() === "同じ内容で再送");
    assert.equal(retry.hidden, false);
    retry.onclick();
    await flush();
    assert.equal(reopened.querySelector("textarea").value, "別の返信");
    reopened.remove();
    assert.equal(calls.length, 2, "the resend goes out");
    assert.equal(calls[1].body.request_key, firstKey, "the resend reuses the same key");
    assert.equal(calls[1].body.values.body, "返信1", "the resend sends the original body, not the edited input");
    await flush();
    msgCard.remove();

    // ---- Checklist: a clear rejection cancels only queued toggles; retry works ----
    const task = {
      task_id: 88, title: "合成タスク", version: 1, priority: "normal", status: "in_progress",
      assignee_staff_id: 1, checklist: [
        {id: 1, text: "手順A", done: true},
        {id: 2, text: "手順B", done: true},
      ], checklist_done: 2, checklist_total: 2, comments: [],
    };
    const patches = [];
    const buildTask = run("buildTaskCard");
    // The task note, like the reply above, owns a single request even across remounts.
    {
      const pending = run("collabState.pendingReplies"), notes = [], patched = [];
      const lost = () => Object.assign(Error("interrupted"), {code: "outcome_unknown"});
      let lose, firstAt;
      sandbox.hcPost = async (op, body) => {
        assert.equal(op, "task.comment");
        notes.push(body);
        if (notes.length === 1) return new Promise((_, reject) => {lose = reject;});
        if (notes.length !== 3) throw lost();
        return {ok: true};
      };
      const editor = (id, value) => {
        const card = buildTask({...task, task_id: id}, {staffName, preserveCommentDraft: value,
          onRecordPatched: (id, record, options) => patched.push([id, options.sentCommentText])});
        host.append(card);
        const form = card.querySelector(".collab-reply-form");
        const control = text => form.querySelectorAll("button").find(b => content(b).trim() === text);
        return {card, form, input: form.querySelector("textarea"), submit: () => form.onsubmit({preventDefault() {}}),
          send: control("メモを追加"), retry: control("同じ内容で再送")};
      };
      const a = editor(88, "合成の追記");
      const sending = a.submit();
      await flush();
      assert.equal(notes.length, 1);
      a.card.remove();
      const other = editor(89, "");
      assert.equal(other.send.disabled, false);
      other.card.remove();
      const again = editor(88, "次の下書き");
      assert.ok(again.send.disabled && again.retry.hidden);
      await again.submit(); await again.retry.onclick();
      assert.equal(notes.length, 1);
      lose(lost());
      await sending;
      assert.equal(again.retry.hidden, false);
      const slot = run("hc.actor") + "/task/88";
      firstAt = pending.get(slot).at;
      run("hc.actor = 2");
      const another = editor(88, "");
      assert.ok(!another.send.disabled && another.retry.hidden);
      await again.retry.onclick();
      assert.equal(notes.length, 1);
      another.card.remove();
      run("hc.actor = 1");
      await again.retry.onclick();
      assert.equal(notes.length, 2);
      assert.equal(pending.get(slot).at, firstAt, "failed retry must not extend the retention window");
      again.card.remove();
      const restored = editor(88, "次の下書き");
      await restored.retry.onclick();
      assert.ok(notes[0].request_key);
      assert.deepEqual(notes[1], notes[0]);
      assert.deepEqual(notes[2], notes[0]);
      assert.equal(restored.input.value, "次の下書き");
      assert.ok(!restored.send.disabled && restored.retry.hidden);
      assert.deepEqual(patched, [[88, "合成の追記"]]);
      await restored.submit();
      pending.get(slot).at = 1;
      await restored.retry.onclick();
      assert.match(content(restored.card.querySelector(".collab-reply-form")), /再送の期限が切れました/);
      assert.equal(restored.send.hidden, true);
      restored.card.remove();
      const expired = editor(88, "次の下書き");
      await expired.submit(); await expired.retry.onclick();
      assert.ok(expired.send.disabled && expired.retry.hidden);
      assert.equal(notes.length, 4, "reopening cannot bypass the expired key");
      pending.delete(slot);
      expired.card.remove();
    }
    const record = (version, aDone, bDone) => ({
      ...task, version, checklist: [
        {id: 1, text: "手順A", done: aDone},
        {id: 2, text: "手順B", done: bDone},
      ], checklist_done: (aDone ? 1 : 0) + (bDone ? 1 : 0), checklist_total: 2,
    });
    let plan = [];
    sandbox.hcPost = (op, body) => {
      calls.push({op, body});
      const step = plan.shift();
      if (!step) return Promise.resolve({record: null});
      if (step instanceof Error) return Promise.reject(step);
      return Promise.resolve(step);
    };
    const taskCard = buildTask(task, {staffName, onRecordPatched: (id, rec) => patches.push(rec)});
    host.append(taskCard);
    const rowsOf = node => node.querySelector(".collab-checklist").querySelectorAll(".collab-check-item").map(row => row.querySelector("input"));
    const checkboxes = rowsOf(taskCard);
    assert.equal(checkboxes.length, 2);
    plan = [Object.assign(new Error("保存できませんでした"), {})];
    checkboxes[0].checked = false;
    checkboxes[0].onchange();
    await flush(); await flush();
    assert.equal(checkboxes[0].checked, true, "a rejected toggle reverts");
    assert.equal(checkboxes[0].disabled, false, "a clearly rejected toggle is operable again");
    plan = [{record: record(2, false, true)}];
    checkboxes[0].checked = false;
    checkboxes[0].onchange();
    await flush(); await flush();
    const toggles = calls.filter(c => c.op === "task.toggle-check");
    assert.equal(toggles.length, 2, "a clear failure does not dead-end the checklist");
    assert.equal(toggles[1].body.done, false);
    assert.deepEqual(patches.map(r => r && r.version), [2], "the success record patches the card");
    taskCard.remove();
    patches.length = 0;

    // ---- Checklist: an uncertain toggle re-fetches instead of rebuilding from a stale record ----
    calls = [];
    const task2 = {...task, version: 1};
    const taskCard2 = buildTask(task2, {staffName, onRecordPatched: (id, rec) => patches.push(rec === null ? "refetch" : rec)});
    host.append(taskCard2);
    const boxes2 = rowsOf(taskCard2);
    plan = [{record: record(2, false, true)}, Object.assign(new Error("lost"), {code: "outcome_unknown"})];
    boxes2[0].checked = false;
    boxes2[0].onchange();
    boxes2[1].checked = false;
    boxes2[1].onchange();
    await flush(); await flush(); await flush();
    assert.deepEqual(patches, ["refetch"], "an uncertain outcome re-fetches rather than reusing the pre-unknown record");
    const posts2 = calls.filter(c => c.op === "task.toggle-check");
    assert.equal(posts2.length, 2, "the second toggle was attempted before its answer was lost");
    boxes2[0].checked = true;
    boxes2[0].onchange();
    await flush();
    assert.equal(calls.filter(c => c.op === "task.toggle-check").length, 2, "a blocked section never sends again");

    // ---- Completion waits for the checklist save and judges with the live state ----
    calls = [];
    patches.length = 0;
    let reviewSeen = null;
    sandbox.reviewAction = async options => {reviewSeen = options; return {note: ""};};
    const task3 = {...task, version: 1};
    const taskCard3 = buildTask(task3, {staffName, onRecordPatched: () => {}});
    host.append(taskCard3);
    const boxes3 = rowsOf(taskCard3);
    let releaseToggle;
    sandbox.hcPost = (op, body) => {
      calls.push({op, body});
      if (op === "task.toggle-check") return new Promise(resolve => {releaseToggle = resolve;});
      return Promise.resolve({record: {...task3, version: body.values.version + 1, status: body.values.status || "in_progress"}});
    };
    boxes3[0].checked = false;
    boxes3[0].onchange();
    await flush();
    const doneBtn = taskCard3.querySelectorAll("button").find(b => content(b).trim() === "完了にする");
    const completion = doneBtn.onclick();
    await flush();
    assert.equal(calls.some(c => c.op === "task.update"), false, "completion waits for the toggle save");
    assert.match(content(taskCard3), /手順の保存を確認しています/);
    releaseToggle({record: record(2, false, true)});
    await flush(); await flush(); await flush();
    assert.ok(reviewSeen, "the confirmation appears once saving settles");
    assert.match(JSON.stringify(reviewSeen.fields), /1件/, "the live unchecked count rules the confirmation");
    await completion;
    const doneWrites = calls.filter(c => c.op === "task.update" && c.body.values.status === "done");
    assert.equal(doneWrites.length, 1, "completion is written after the checklist settles");
    assert.equal(doneWrites[0].body.values.version, 2, "completion uses the version the toggle advanced");
    taskCard3.remove();

    // ---- Edit mode locks the checklist; cancel restores it ----
    calls = [];
    const task4 = {...task, version: 3};
    const taskCard4 = buildTask(task4, {staffName, onRecordPatched: () => {}});
    host.append(taskCard4);
    const boxes4 = rowsOf(taskCard4);
    const editBtn = taskCard4.querySelectorAll("button").find(b => content(b).trim() === "編集");
    await editBtn.onclick();
    await flush();
    assert.ok(taskCard4.querySelector(".collab-edit-form"), "the edit form opens");
    assert.equal(boxes4[0].disabled, true, "checklist is locked while editing");
    boxes4[0].checked = false;
    boxes4[0].onchange();
    await flush();
    assert.equal(calls.filter(c => c.op === "task.toggle-check").length, 0, "locked toggles never write");
    const cancelBtn = taskCard4.querySelectorAll("button").find(b => content(b).trim() === "キャンセル");
    if (cancelBtn) {
      cancelBtn.onclick();
      await flush();
      assert.equal(boxes4[0].disabled, false, "cancelling the edit unlocks the checklist");
    }
    taskCard4.remove();
  } finally {
    host.remove();
    sandbox.api = api;
    sandbox.hcPost = post;
    sandbox.collabChanged = changed;
    delete sandbox.crypto;
    if (review) sandbox.reviewAction = review;
    else delete sandbox.reviewAction;
  }
}

function checkTaskFilterCombinations(run) {
  const state = run("collabState"), previous = {...state};
  try {
    run("resetTaskFilters()");
    const feed = run("feedControls")(true, document.createElement("div"), () => {});
    const choose = label => feed.bar.querySelector(".feed-filters").querySelectorAll("button")
      .find(b => content(b).trim().startsWith(label)).onclick();
    const select = (label, value) => {
      const control = feed.bar.querySelectorAll("select").find(s => s["aria-label"] === label);
      control.value = value;
      control.onchange();
    };
    const query = () => run("feedQuery(true)");
    select("優先度で絞り込む", "high");
    select("担当者で絞り込む", "unassigned");
    assert.equal(query().view, "all");
    choose("自分の担当");
    assert.equal(query().assignee, null);
    select("担当者で絞り込む", "2");
    choose("未割当");
    assert.equal(query().assignee, null);
    select("期限で絞り込む", "none");
    choose("期限超過");
    assert.equal(query().due_bucket, null);
    assert.equal(feed.bar.querySelector(".feed-applied").textContent, "優先度: 高");
    select("期限で絞り込む", "today");
    assert.equal(query().view, "all");
    select("タスクの状態", "done");
    assert.equal(query().due_bucket, null);
    select("期限で絞り込む", "this_week");
    assert.equal(query().status, "active");
    select("タスクの状態", "open");
    choose("本日締切");
    assert.equal(query().status, "open");
    assert.equal(query().due_bucket, "this_week");
    select("期限で絞り込む", "none");
    assert.equal(query().view, "all");
    select("タスクの状態", "cancelled");
    assert.equal(query().due_bucket, "none");
    assert.equal(query().priority, "high", "compatible details stay applied");
    choose("本日締切");
    assert.equal(query().status, "active");
    assert.equal(query().due_bucket, null);
    const patientFeed = run("feedControls")(true, document.createElement("div"), () => {}, () => true, {patient_id: 7});
    patientFeed.bar.querySelector(".feed-reset").onclick();
    assert.equal(query().view, "all", "clearing a patient's filters restores that patient's original task view");
    assert.equal(patientFeed.bar.querySelector(".feed-reset").hidden, true);
    assert.equal(query().status, "active");
  } finally {
    Object.assign(state, previous);
  }
}

async function checkCollabSearchConsistency(run) {
  const api = sandbox.api, post = sandbox.hcPost, changed = sandbox.collabChanged;
  const state = run("collabState"), previous = {...state};
  const model = run("hc"), previousScope = {scope: model.scope, scopeResolved: model.scopeResolved};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    sandbox.collabChanged = () => {};
    run("resetTaskFilters(); resetMessageFilters()");
    for (const section of ["tasks", "messages"]) {
      Object.assign(state, {tab: section, focusId: null});
      let complete = false;
      sandbox.api = async () => complete ? {items: [], counts: {}} : {counts: {}};
      await run("mountCollabFeed")(host, section);
      assert.doesNotMatch(content(host), /該当する.+はありません/);
      assert.match(content(host.querySelector(".feed-notice")), /再読み込み/);
      complete = true;
      await host.querySelector(".feed-notice").querySelector("button").onclick();
      assert.match(content(host), /該当する.+はありません/);
      const form = host.querySelector(".collab-search-form"), input = form.querySelector("input");
      const tasks = section === "tasks";
      const option = host.querySelector(".feed-options").querySelectorAll("button")
        .find(b => content(b).trim() === "しおり");
      option.onclick();
      await tick();
      assert.equal(host.querySelector(".feed-applied").textContent, "しおり");
      input.value = "合成の未該当語";
      input.listeners.compositionstart();
      form.onsubmit({preventDefault() {}});
      assert.equal(run(tasks ? "collabState.taskQuery" : "collabState.msgQuery"), "");
      const serve = sandbox.api, Abort = sandbox.AbortController, reads = [];
      try {
        sandbox.AbortController = AbortController;
        sandbox.api = (path, params, {signal}) => {
          assert.equal(path, "hc/" + section);
          return new Promise((answer, fail) => reads.push({params, signal, answer, fail}));
        };
        input.listeners.compositionend();
        timers.pop()();  // The debounce fired just before Enter.
        assert.equal(reads.length, 1);
        form.onsubmit({preventDefault() {}});
        assert.equal(reads.length, 1, section + ": reuse the pending search");
        assert.equal(reads[0].signal.aborted, false);
        input.value += " 追加";
        input.listeners.input({});
        form.onsubmit({preventDefault() {}});
        assert.equal(reads.length, 2);
        assert.equal(reads[1].params.q, input.value);
        assert.equal(reads[0].signal.aborted, true);
        reads[0].answer({items: []});
        await tick();
        form.onsubmit({preventDefault() {}});
        assert.equal(reads.length, 2, "finishing an old read leaves the latest search pending");
        reads[1].fail(new Error("合成の読込失敗"));
        await tick();
        assert.match(content(host.querySelector(".feed-notice")), /合成の読込失敗/);
        form.onsubmit({preventDefault() {}});
        assert.equal(reads.length, 3, "the same terms can be retried after a failure");
        reads[2].answer({items: [], counts: {}});
      } finally {
        Object.assign(sandbox, {api: serve, AbortController: Abort});
      }
      await tick();
      assert.equal(host.querySelector(".feed-result").textContent, "0件");
      assert.doesNotMatch(content(host.querySelector(".feed-applied")), /合成の未該当語/);
      const clear = host.querySelector(".feed-empty").querySelector("button");
      assert.equal(clear.textContent, "検索語を消す");
      clear.onclick();
      await tick();
      assert.equal(input.value, "");
      assert.equal(document.activeElement, input);
      assert.equal(run("feedQuery")(tasks).bookmarked, "1");
      assert.equal(run("feedQuery")(tasks).q, "");
      host.querySelector(".feed-empty").querySelector("button").onclick();
      assert.equal(host.querySelector(".board-options").open, true);
      assert.equal(document.activeElement, host.querySelector(".board-options").querySelector("summary"));
      host.querySelector(".feed-reset").onclick();
      await tick();
      assert.equal(host.querySelector(".feed-result").textContent, "");
    }

    const task = {task_id: 88, title: "合成", detail: "本文", patient_id: 12, status: "in_progress",
      priority: "normal", assignee_staff_id: 1, version: 1, comments: [], checklist: []};
    const fitsTask = run("taskMatchesActiveFilters"), fitsMessage = run("messageMatchesActiveFilters");
    state.taskQuery = state.msgQuery = "合成 本文";
    assert.equal(fitsMessage({title: "合成", body: "本文"}), false);
    assert.equal(fitsTask(task), false);
    assert.equal(fitsTask({...task, checklist: [{text: "合成"}, {text: "本文"}]}), false);
    state.taskQuery = state.msgQuery = "a_50%\\";
    assert.ok(fitsMessage({body: "合成 A_50%\\"}));
    assert.ok(fitsTask({...task, checklist: [{text: "A_50%\\"}]}));
    assert.equal(fitsTask({...task, title: "AX500"}), false);
    assert.ok(fitsMessage({body: "合成", replies: [{body: "別件"}, {body: "合成 A_50%\\"}]}));
    assert.equal(fitsMessage({body: "合成", replies: [{body: "AX500\\"}]}), false);
    state.msgQuery = "Ä";
    assert.equal(fitsMessage({title: "ä"}), false);

    Object.assign(model, {scope: "person:12", scopeResolved: {patients: [12], projects: []}});
    Object.assign(state, {tab: "tasks", focusId: null, taskScopeOnly: true, taskQuery: "合成"});
    for (const [scoped, label] of [[false, "全体"], [true, "範囲内"]]) {
      state.taskScopeOnly = scoped;
      sandbox.api = async (path, params) => {
        assert.equal(Boolean(params.scope), scoped);
        return {items: [], counts: {overdue: 2}};
      };
      await run("mountCollabFeed")(host, "tasks");
      assert.equal(host.querySelector(".feed-deadlines").textContent, label + "の未完了　期限超過 2");
    }
    const calls = [];
    sandbox.api = async (path, params) => {
      calls.push(params);
      return params.overview ? {counts: {total_open: params.scope ? 0 : 9}} : {items: [task], counts: {total_open: 1, due_today: 1}};
    };
    sandbox.hcPost = async () => ({record: {...task, version: 2, status: "done"}});
    await run("mountCollabFeed")(host, "tasks", {patient_id: 12, name: "合成患者"});
    assert.equal(host.querySelector(".feed-deadlines").textContent, "この患者の未完了　本日締切 1");
    const scope = host.querySelector(".feed-groups").querySelector(".feed-applied-scope");
    assert.ok(scope && !scope.hidden && scope.textContent);
    assert.equal(host.querySelector(".board-options").contains(host.querySelector(".feed-filters")), true);
    assert.ok(host.querySelector(".feed-current-view").textContent);
    await host.querySelectorAll("button").find(b => content(b).trim() === "完了にする").onclick();
    assert.equal(calls.length, 2);
    assert.ok(calls[1].overview);
    assert.ok(calls.every(params => params.scope === "person:12" && params.patient === 12));
    assert.equal(host.querySelectorAll(".feed-count").at(-1).textContent, "0");
  } finally {
    host.remove();
    sandbox.api = api; sandbox.hcPost = post; sandbox.collabChanged = changed;
    Object.assign(state, previous);
    Object.assign(model, previousScope);
  }
}

async function checkFeedDetailNavigation(run) {
  const originalApi = sandbox.api, previousFocus = document.activeElement;
  const state = run("collabState"), previous = {...state};
  const host = document.createElement("div");
  document.body.append(host);
  const get = name => host.querySelector(".feed-" + name);
  const escape = (target, extra) => {
    const e = {key: "Escape", target, preventDefault() {this.defaultPrevented = true;}, stopPropagation() {}, ...extra};
    get("detail").listeners.keydown(e);
    return !!e.defaultPrevented;
  };
  try {
    for (const section of ["tasks", "messages"]) {
      const task = section === "tasks";
      run("resetMessageFilters(); resetTaskFilters()");
      Object.assign(state, {tab: section, focusId: null, entryDrafts: new Map()});
      const row = id => ({title: "合成の項目" + id, version: 1, priority: "normal", ...(task
        ? {task_id: id, status: "open", assignee_staff_id: 1, checklist: [], comments: []}
        : {message_id: id, author_staff_id: 2, channel: "general", body: "合成本文", created_at: 1793491200})});
      let finish, requests = 0, offline = true;
      sandbox.api = async (kind, params) => {
        if (!params.before) return {items: [row(81)], next_before: "more"};
        if (offline) throw new Error("合成の通信エラー");
        requests++;
        return new Promise(resolve => {finish = resolve;});
      };
      await run("mountCollabFeed")(host, section);
      get("row").onclick();
      const memo = () => host.querySelector(".collab-reply-form").querySelector("textarea");
      const input = memo();
      input.value = "ここまで入力";
      assert.equal(get("next").disabled, false);
      assert.equal(escape(input), false, "Esc in an editor must not leave the item");
      assert.equal(escape(get("detail"), {isComposing: true}), false);
      const next = get("next");
      next.focus();
      await next.onclick();
      assert.equal(state.focusId, 81);
      assert.equal(memo().value, "ここまで入力");
      assert.ok(get("detail").contains(get("more-notice")));
      assert.match(content(get("more-notice")), /合成の通信エラー/);
      offline = false;
      const opening = get("more-notice").querySelector("button").onclick();
      assert.equal(next.disabled, true);
      await next.onclick();
      assert.equal(requests, 1, "one page read at a time");
      finish({items: [row(82)], next_before: "last"});
      await opening;
      assert.equal(state.focusId, 82);
      assert.match(content(get("card")), /合成の項目82/);
      get("prev").onclick();
      assert.equal(memo().value, "ここまで入力");
      next.onclick();
      next.focus();
      const pending = next.onclick();
      assert.equal(document.activeElement, get("detail"), "a disabled Next keeps Esc in the detail");
      assert.equal(escape(document.activeElement), true);
      const selected = host.querySelectorAll(".feed-row")[1];
      assert.equal(document.activeElement, selected);
      finish({items: [row(83)]});
      await pending;
      assert.equal(document.activeElement, selected, "a late page must not take focus after going back");
      assert.equal(state.focusId, null);
      assert.equal(host.querySelectorAll(".feed-row").length, 3);
      const last = host.querySelectorAll(".feed-row")[2];
      last.onclick();
      assert.equal(next.disabled, true, "no more pages");
      const edit = document.createElement("form");
      edit.className = "collab-edit-form";
      edit.append(document.createElement("textarea"));
      get("card").append(edit);
      get("back").onclick();
      assert.equal(state.focusId, 83, "an edit must not be hidden by the list");
      assert.equal(document.activeElement, edit.querySelector("textarea"));
      assert.match(content(edit.querySelector(".feed-edit-hint")), /保存.*キャンセル/);
      edit.remove();
      get("back").onclick();
      assert.equal(document.activeElement, last);
    }
  } finally {
    host.remove();
    sandbox.api = originalApi;
    document.activeElement = previousFocus;
    Object.assign(state, previous);
  }
}

async function checkCollabCardEditing(run) {
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    collabChanged: sandbox.collabChanged};
  const state = run("collabState"), before = {...state};
  const host = document.createElement("div");
  const button = (node, label) => node.querySelectorAll("button").find(b => content(b).trim() === label);
  const submit = form => form.onsubmit({preventDefault() {}});
  document.body.append(host);
  try {
    sandbox.collabChanged = () => {};
    for (const kind of ["message", "reply", "task"]) {
      const task = kind === "task", section = task ? "tasks" : "messages";
      const reply = id => ({message_id: id, parent_id: id === 77 ? null : 77, author_staff_id: 1, body: "合成返信" + id,
        version: 1, created_at: 1793491200});
      const row = {title: "合成の記録", version: 1, priority: "normal", ...(task
        ? {task_id: 88, status: "in_progress", assignee_staff_id: 1, detail: "合成詳細", comments: [],
          checklist: [{id: 1, text: "合成手順", done: false}], checklist_total: 1, checklist_done: 0}
        : {...reply(77), channel: "general", body: "合成本文", replies: [reply(78), reply(79)]})};
      Object.assign(state, {tab: section, focusId: null});
      run("resetMessageFilters(); resetTaskFilters()");
      const writes = [], reviews = [];
      let readBack, finish, reads = 0, discard = false;
      sandbox.reviewAction = async options => {reviews.push(options.title); return discard;};
      sandbox.api = async path => {
        if (path === "hc/" + section) return {items: [row], counts: {}};
        if (path === "hc/" + (task ? "task" : "message")) {
          if (++reads === 1) await new Promise(resolve => {readBack = resolve;});
          return {record: {...row, bookmarked: true}};
        }
        return {};
      };
      sandbox.hcPost = (op, body, options) => {
        writes.push(op);
        if (op === "bookmark.toggle") return Promise.resolve({bookmarked: true});
        return new Promise((resolve, reject) => {finish = {op, body, resolve, reject, options};});
      };
      await run("mountCollabFeed")(host, section);
      const card = () => host.querySelector(".feed-card");
      const editor = () => card().querySelector(".collab-edit-form");
      const edit = () => button(kind === "reply" ? card().querySelector(".collab-reply-actions")
        : task ? card() : card().querySelector(".collab-message-extras"), "編集").onclick();
      const change = async () => {
        await edit();
        const form = editor();
        const text = form.querySelector("textarea");
        text.value = "合成の変更";
        text.dispatchEvent(new StubEvent("input", {bubbles: true}));
        return form;
      };
      // A bookmark read can return during a later edit. Only an accepted cancel may apply it.
      const pending = button(card(), "しおり").onclick();
      await tick();
      const original = await change();
      readBack();
      await pending;
      assert.equal(editor(), original);
      await button(original, "キャンセル").onclick();
      assert.equal(editor(), original);
      assert.equal(original.querySelector("textarea").value, "合成の変更");
      discard = true;
      await button(original, "キャンセル").onclick();
      assert.equal(editor(), null);
      assert.deepEqual(reviews, ["未保存の入力があります", "未保存の入力があります"]);
      assert.ok(button(card(), "しおり解除"));
      assert.equal(reads, 1, "cancelling reuses the latest record");
      const form = await change();
      await button(card(), "しおり解除").onclick();
      assert.equal(editor(), form);
      assert.match(content(form.querySelector(".feed-edit-hint")), /保存.*キャンセル/);
      if (kind === "reply") {
        button(card().querySelectorAll(".collab-reply-actions")[1], "編集").onclick();
        assert.equal(card().querySelectorAll(".collab-edit-form").length, 1);
        assert.equal(editor(), form);
      }
      assert.deepEqual(writes, ["bookmark.toggle"]);
      const controls = form.querySelectorAll("input, textarea, select, button");
      const locked = controls.map(field => Boolean(field.disabled));
      const first = submit(form);
      assert.ok(controls.every(field => field.disabled));
      assert.equal(form.getAttribute("aria-busy"), "true");
      submit(form);
      assert.deepEqual(writes, ["bookmark.toggle", task ? "task.update" : "message.update"]);
      finish.reject(new Error("合成の保存失敗"));
      await first;
      assert.equal(editor(), form);
      assert.equal(form.querySelector("textarea").value, "合成の変更");
      assert.deepEqual(controls.map(field => Boolean(field.disabled)), locked);
      assert.ok(sandbox.hasEditors(form));
      assert.notEqual(form.getAttribute("aria-busy"), "true");
      const second = submit(form);
      assert.equal(finish.op, task ? "task.update" : "message.update");
      assert.equal(finish.body.values[task ? "detail" : "body"], "合成の変更");
      // The first reply shown is the newest one.
      const record = {...(kind === "reply" ? row.replies.at(-1) : row), ...finish.body.values, version: 2, bookmarked: true};
      if (finish.options.verify) assert.ok(finish.options.verify({record}));
      finish.resolve({record});
      await second;
      assert.equal(editor(), null);
      assert.ok(!sandbox.hasEditors(form));
      await edit();
      const next = editor();
      assert.equal(next.querySelector("textarea").value, "合成の変更");
      assert.equal(reads, 1, "the confirmed edit needs no second detail read");
      if (kind !== "reply") assert.match(content(host.querySelector(".feed-row")), /合成の変更/);
      const again = submit(next);
      assert.equal(finish.body.values.version, 2, "re-editing uses the returned version");
      finish.reject(new Error("合成の保存失敗"));
      await again;
      await button(next, "キャンセル").onclick();
      if (task) {
        // Adding a step and saving a title must never overwrite the newly saved step.
        const add = card().querySelector(".collab-check-add");
        add.querySelector("input").value = "追加手順";
        const adding = submit(add);
        await tick();
        const opening = edit();
        assert.equal(editor(), null, "editing waits for a pending step");
        const toggle = card().querySelector(".collab-check-item").querySelector("input");
        toggle.checked = true;
        const toggling = toggle.onchange();
        await tick();
        assert.equal(finish.op, "task.update", "toggling waits for the step add receipt");
        assert.equal(finish.body.values.version, 2);
        const added = {...record, version: 3, checklist_total: 2,
          checklist: [...record.checklist, {id: 2, text: "追加手順", done: false}]};
        finish.resolve({record: added});
        await adding;
        await tick();
        assert.equal(editor(), null);
        assert.equal(finish.op, "task.toggle-check");
        assert.equal(finish.body.version, 3);
        const checked = {...added, version: 4, checklist_done: 1,
          checklist: [{...added.checklist[0], done: true}, added.checklist[1]]};
        finish.resolve({record: checked});
        await toggling;
        await opening;
        if (!editor()) await edit();
        const current = editor();
        current.querySelector('[name="title"]').value = "変更後の件名";
        const saving = submit(current);
        assert.equal(finish.body.values.version, 4);
        assert.deepEqual(Array.from(finish.body.values.checklist, step => [step.text, step.done]),
          [["合成手順", true], ["追加手順", false]]);
        finish.resolve({record: {...checked, title: "変更後の件名", version: 5}});
        await saving;
        await edit();
        const steps = () => editor().querySelectorAll(".collab-edit-check-row");
        const stepTexts = () => steps().map(step => step.querySelector("input").value);
        button(steps()[0], "↓").onclick();
        assert.deepEqual(stepTexts(), ["追加手順", "合成手順"]);
        assert.ok(steps()[1].contains(document.activeElement), "focus follows the moved step");
        button(steps()[1], "↑").onclick();
        assert.deepEqual(stepTexts(), ["合成手順", "追加手順"]);
        assert.ok(steps()[0].contains(document.activeElement));
        button(steps()[0], "削除").onclick();
        assert.deepEqual(stepTexts(), ["追加手順"]);
        assert.ok(steps()[0].contains(document.activeElement), "deleting keeps focus in this checklist");
        button(steps()[0], "削除").onclick();
        assert.equal(document.activeElement, button(editor(), "＋ 手順を追加"));
        document.activeElement.onclick();
        assert.equal(document.activeElement, steps()[0].querySelector("input"));
        assert.ok(sandbox.hasEditors(editor()));
      }
    }
  } finally {
    host.remove();
    Object.assign(state, before);
    Object.assign(sandbox, previous);
  }
}

async function checkCollabPinDuringEdit(run) {
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    collabChanged: sandbox.collabChanged};
  const state = run("collabState"), before = {...state};
  const host = document.createElement("div");
  const action = (node, label) => node.querySelectorAll("button").find(b => content(b).trim() === label);
  document.body.append(host);
  try {
    sandbox.collabChanged = () => {};
    sandbox.reviewAction = async () => true;
    for (const [save, duringRead] of [[false, false], [true, false], [false, true]]) {
      Object.assign(state, {tab: "messages", focusId: null});
      run("resetMessageFilters()");
      const row = id => ({message_id: id, title: "合成の連絡" + id, body: "合成本文", author_staff_id: 1, channel: "general",
        replies: [], priority: "normal", version: 1, created_at: 1793491200});
      const target = row(52);
      let finish, current = row(51), pinned = false, reads = 0;
      sandbox.api = async path => {
        if (path !== "hc/messages") return {};
        if (++reads === 2 && duringRead) await new Promise(resolve => {finish = resolve;});
        return {items: pinned ? [{...target, pinned: true, version: 2}, current] : [current, target]};
      };
      sandbox.hcPost = async (op, body) => {
        if (op === "message.pin") {
          if (!duringRead) await new Promise(resolve => {finish = resolve;});
          pinned = true;
          return {record: {message_id: 52, pinned: true, version: 2}};
        }
        assert.equal(op, "message.update");
        current = {...current, ...body.values, version: 2};
        return {record: current};
      };
      await run("mountCollabFeed")(host, "messages");
      const rows = () => host.querySelectorAll(".feed-row");
      rows()[1].onclick();
      const operation = action(host, "ピン留め").onclick();
      await tick();
      rows()[0].onclick();
      action(host, "編集").onclick();
      const form = host.querySelector(".collab-edit-form");
      const input = form.querySelector("textarea");
      input.value = "入力を保護";
      input.dispatchEvent(new StubEvent("input", {bubbles: true}));
      finish();
      await operation;
      assert.equal(host.querySelector(".collab-edit-form"), form);
      assert.equal(input.value, "入力を保護");
      const beforeClose = duringRead ? 2 : 1;
      assert.equal(reads, beforeClose);
      if (save) await form.onsubmit({preventDefault() {}});
      else await action(form, "キャンセル").onclick();
      await tick();
      assert.equal(reads, beforeClose + 1, "refresh the order once after the edit ends");
      assert.match(content(rows()[0]), /合成の連絡52/);
      assert.equal(host.querySelector(".collab-msg-card").dataset.messageId, "51");
      if (save) assert.match(content(rows()[1]), /入力を保護/);
      rows()[0].onclick();
      assert.ok(action(host, "ピン解除"));
    }
  } finally {
    host.remove();
    Object.assign(state, before);
    Object.assign(sandbox, previous);
  }
}

async function checkTaskStepRefresh(run) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost};
  const state = run("collabState"), previous = {...state}, active = document.activeElement;
  const host = document.createElement("div");
  document.body.append(host);
  try {
    Object.assign(state, {tab: "tasks", focusId: null});
    run("resetTaskFilters()");
    const task = {task_id: 88, status: "in_progress", assignee_staff_id: 1, version: 1, title: "合成タスク",
      checklist: [{id: 1, text: "合成手順", done: false}], checklist_total: 1, checklist_done: 0, comments: []};
    const checked = {...task, version: 2, checklist: [{...task.checklist[0], done: true}], checklist_done: 1};
    const note = () => host.querySelector(".collab-completion-note");
    for (const refreshed of [null, 2, 3]) {
      state.focusId = null;
      let current = task, finish;
      sandbox.api = async () => ({items: [current, {...task, task_id: 89}], counts: {}});
      sandbox.hcPost = () => new Promise(resolve => {finish = resolve;});
      await run("mountCollabFeed")(host, "tasks");
      const check = host.querySelector(".collab-check-item").querySelector("input");
      check.checked = true;
      const pending = check.onchange();
      await tick();
      if (refreshed) {
        current = {...checked, version: refreshed, bookmarked: true};
        await state.reloadList();
      }
      note().value = "保存中に入力した完了メモ";
      note().focus();
      finish({record: checked});
      await pending;
      assert.match(content(host.querySelector(".feed-row")), /手順 1\/1/);
      if (refreshed) assert.match(content(host.querySelector(".feed-card")), /しおり解除/, "a late checklist receipt cannot undo the bookmark");
      assert.equal(note().value, "保存中に入力した完了メモ");
      assert.equal(document.activeElement, note());
      host.querySelectorAll(".feed-row")[1].onclick();
      assert.equal(note().value, "", "a different task never inherits the memo");
    }
  } finally {
    host.remove();
    Object.assign(state, previous);
    Object.assign(sandbox, saved);
    document.activeElement = active;
  }
}

async function checkFeedWriteOrder(run) {
  const api = sandbox.api, post = sandbox.hcPost, changed = sandbox.collabChanged;
  const state = run("collabState"), previous = {...state};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    sandbox.collabChanged = () => {};
    for (const [section, reset] of [["tasks", false], ["tasks", true], ["messages", false]]) {
      const task = section === "tasks";
      const row = {title: "合成の記録", version: 1, priority: "normal", ...(task
        ? {task_id: 88, status: "in_progress", assignee_staff_id: 1, checklist: [], comments: []}
        : {message_id: 77, author_staff_id: 1, channel: "general", body: "合成本文", created_at: 1793491200})};
      Object.assign(state, {tab: section, focusId: null, msgChannel: "", msgQuery: ""});
      run("resetTaskFilters()");
      if (!reset) {
        const model = run("hc"), actor = model.actor;
        const slot = actor + (task ? "/task/88" : "/message/77");
        state.entryDrafts = new Map();
        state.pendingReplies = new Map();
        sandbox.api = async () => ({items: [row], counts: {}});
        const form = () => host.querySelector(".collab-reply-form");
        const field = () => form().querySelector("textarea");
        const submit = () => form().onsubmit({preventDefault() {}});
        const button = label => form().querySelectorAll("button").find(b => content(b).trim() === label);
        for (const edited of [false, true]) {
          await run("mountCollabFeed")(host, section);
          let done;
          sandbox.hcPost = () => new Promise(resolve => {done = resolve;});
          field().value = "合成追記";
          field().listeners.input({});
          const writing = submit();
          if (edited) {field().value = "編集中"; field().listeners.input({});}
          model.actor = 2;
          await run("mountCollabFeed")(host, section);
          field().value = "合成追記"; field().listeners.input({});
          done({ok: true}); await writing;
          assert.equal(state.entryDrafts.get(slot.replace(/^1/, "2")), "合成追記");
          model.actor = actor;
          await run("mountCollabFeed")(host, section);
          assert.equal(field().value, edited ? "編集中" : "");
        }
        for (const expired of [false, true]) {
          let count = 0;
          if (expired) sandbox.crypto = {randomUUID: () => "synthetic-request-key-0001"};
          sandbox.hcPost = async (_, body) => {
            count++;
            assert.equal(Boolean(body.request_key), expired);
            throw Object.assign(Error("lost"), {code: "outcome_unknown"});
          };
          await submit();
          if (expired) {
            state.pendingReplies.get(slot).at = 1;
            await button("同じ内容で再送").onclick();
            delete sandbox.crypto;
          }
          await state.reloadList({background: true});
          await submit();
          assert.equal(count, 1);
          assert.ok(button("同じ内容で再送").hidden);
          assert.ok(button(task ? "メモを追加" : "返信を送信").hidden);
          assert.equal(button("記録を再読み込み").hidden, false);
          assert.match(content(form().querySelector(".state-note")), expired ? /再送の期限/ : /結果が不明/);
          await button("記録を再読み込み").onclick();
          assert.equal(button(task ? "メモを追加" : "返信を送信").hidden, false);
          assert.equal(field().value, "編集中");
          assert.equal(button(task ? "メモを追加" : "返信を送信").disabled, false);
          field().value = "新しい追記"; field().listeners.input({});
          sandbox.hcPost = async (_, body) => {
            assert.equal(task ? body.body : body.values.body, "新しい追記");
            count++;
            return {ok: true};
          };
          const saved = submit();
          model.actor = 2;
          await saved;
          model.actor = actor;
          assert.equal(count, 2);
          field().value = "編集中"; field().listeners.input({});
        }
        state.entryDrafts.clear();
      }
      const views = [];
      let saved = false, releaseWrite, releaseRead;
      sandbox.hcPost = async (op, body, options) => {
        assert.equal(op, task ? "task.update" : "message.archive");
        await new Promise(resolve => {releaseWrite = resolve;});
        saved = true;
        const result = {record: {...row, version: 2, status: "done"}};
        if (task) assert.ok(options.verify(result));
        return result;
      };
      sandbox.api = async (path, params) => {
        if (path !== "hc/" + section || params.overview) return {items: [], counts: {}};
        views.push(params.view);
        const items = saved ? [{...row, task_id: 89, title: "切り替え後の合成タスク"}] : [row];
        // Resolve the pre-write snapshot last even if its signal has been aborted.
        if (views.length === 2) await new Promise(resolve => {releaseRead = resolve;});
        return {items, counts: {total_open: items.length}};
      };
      await run("mountCollabFeed")(host, section);
      const label = task ? "完了にする" : "アーカイブ";
      const write = host.querySelectorAll("button").find(b => content(b).trim() === label).onclick();
      if (reset) {
        const filters = host.querySelector(".feed-filters").querySelectorAll("button");
        filters.find(b => content(b).trim().startsWith("すべて")).onclick();
        assert.equal(host.querySelector(".feed-current-view").textContent, "すべて");
      } else state.reloadList({background: true});
      assert.equal(typeof releaseRead, "function");
      releaseWrite();
      await write;
      if (!task) timers.pop()(); // archive exit animation
      releaseRead();
      await new Promise(resolve => setImmediate(resolve));
      assert.doesNotMatch(content(host), /合成の記録/, "a delayed read must not restore a completed or archived row");
      if (reset) {
        assert.deepEqual(views, ["mine", "all", "all"]);
        assert.match(content(host), /切り替え後の合成タスク/);
      } else {
        assert.equal(views.length, 2, "an in-place update needs no extra list read");
        assert.match(content(host), /該当する.+はありません/);
      }
    }
  } finally {
    host.remove();
    sandbox.api = api; sandbox.hcPost = post; sandbox.collabChanged = changed;
    Object.assign(state, previous);
  }
}

async function checkNoticeActions(run) {
  const clock = run("Date"), now = clock.now;
  const post = sandbox.hcPost, changed = sandbox.collabChanged, previousFocus = document.activeElement;
  const build = run("buildNotificationCard"), replace = run("replaceNotifications");
  const list = document.createElement("div");
  document.body.append(list);
  const office = {recipient_staff_id: 1, entity_type: "tenant_message", entity_id: 23, category: "mention",
    title: "【テナント内連絡】合成の件名", summary: "合成本文", severity: "important", can_ack: true};
  const card = (id, attrs = {}, hooks = {}) => build({...office, notification_id: id, ...attrs}, hooks);
  const ack = node => node.querySelector(".notif-primary").querySelector("button");
  const read = node => node.querySelector(".notif-secondary").querySelector("button");
  const open = node => node.querySelector(".notif-open");
  const heading = attrs => card(7, attrs).querySelector(".notif-item-title").textContent;
  const timerStart = timers.length;
  try {
    assert.equal(heading({}), "合成の件名");
    assert.match(content(card(7).querySelector(".notif-item-head")), /重要・事業所内のメンション/);
    assert.equal(heading({title: "返信: 【要返答】【テナント内連絡】合成"}), "返信: 【要返答】合成");
    for (const title of ["【個別】合成", "合成【テナント内連絡】", "【テナント内連絡】"]) {
      assert.equal(heading({title}), title);
    }
    assert.equal(heading({category: "mcs_post", entity_type: "mcs_message"}), office.title);
    assert.equal(heading({title: "【合成患者】合成", patient_name: "合成患者"}), "合成");
    assert.equal(ack(card(7, {can_ack: false})), null);
    assert.equal(ack(card(7, {summary: ""})), null);
    const writes = [];
    sandbox.collabChanged = () => {};
    sandbox.hcPost = async (type, body) => {
      writes.push(type);
      return type === "message.ack" ? {record: {staff_id: 1, message_id: body.message_id, acked_at: 1}} : {updated: 1, read_at: 1};
    };
    const a = card(7), b = card(8), c = card(9);
    list.append(a, b, c);
    assert.equal(content(ack(a)).trim(), "確認を伝える");
    await ack(a).onclick();
    read(b).focus();
    await read(b).onclick();
    assert.deepEqual(writes, ["message.ack", "notification.read"]);
    assert.ok(document.activeElement === open(b));
    replace(list, [card(7), card(9)]);
    assert.ok(document.activeElement === open(list.lastElementChild), "a disappearing notice moves to the next title");
    replace(list, [card(7)]);
    assert.ok(document.activeElement === open(list.firstElementChild), "the last notice moves to its predecessor");
    const empty = document.createElement("p");
    empty.className = "empty";
    replace(list, [empty]);
    assert.ok(document.activeElement === empty);

    const pending = card(12, {}, {onRemovedFromFilter: () => {}}), next = card(13);
    list.replaceChildren(pending, next);
    read(pending).focus();
    await read(pending).onclick();
    timers.pop()();
    assert.ok(document.activeElement === open(next), "after the exit animation the next notice is focused");
    let complete;
    sandbox.hcPost = () => new Promise(resolve => {complete = resolve;});
    const later = card(14);
    list.append(later);
    read(next).focus();
    const saving = read(next).onclick();
    assert.ok(document.activeElement === next);
    open(later).focus();
    complete({updated: 1, read_at: 1});
    await saving;
    assert.ok(document.activeElement === open(later), "a late result cannot steal focus");
    sandbox.hcPost = async () => {throw Object.assign(new Error("保存結果を確認できません。"), {code: "outcome_unknown"});};
    read(later).focus();
    await read(later).onclick();
    assert.ok(read(later).disabled);
    assert.ok(document.activeElement === later.querySelector(".notif-item-status").querySelector("button"));

    // A picker left open across 16:50 JST must not silently turn today's 17:00 into two hours.
    const cutoff = Date.parse("2028-02-29T16:50:00+09:00"), effects = [];
    clock.now = () => cutoff - 1;
    sandbox.hcPost = async (op, body) => {effects.push([op, {...body}]);};
    sandbox.collabChanged = () => {effects.push("sync");};
    const reveals = [], guidance = "17時は選べません。選び直してください。";
    const picker = id => {
      const row = card(id, {}, {onChanged: () => effects.push("changed")});
      const status = row.querySelector(".notif-item-status");
      status.scrollIntoView = options => reveals.push([id, content(status).trim(), {...options}]);
      list.append(row);
      return row.querySelector(".notif-snooze-select");
    };
    const choose = (select, label) => {
      select.value = [...select.options].find(option => option.textContent === label).value;
      return select.onchange();
    };
    const valid = picker(15), stale = picker(16), unfocused = picker(17);
    const delayed = picker(18), blurred = picker(19);
    valid.focus();
    await choose(valid, "今日の夕方（17:00）");
    assert.deepEqual(effects.splice(0), [["notification.snooze", {
      notification_id: 15, until_ts: Date.parse("2028-02-29T17:00:00+09:00") / 1000,
    }], "sync", "changed"]);

    stale.focus();
    const row = stale.closest(".notif-item"), revision = list.notificationRevision;
    clock.now = () => cutoff;
    const refused = choose(stale, "今日の夕方（17:00）");
    assert.deepEqual(reveals.splice(0), [[16, guidance, {block: "nearest", inline: "nearest"}]]);
    await refused;
    assert.deepEqual(effects, []);
    assert.equal(list.notificationRevision, revision);
    assert.ok(row.parentNode === list && row.querySelector(".notif-snooze-select") === stale);
    assert.ok(document.activeElement === stale && !stale.disabled);
    assert.equal(stale.value, "");
    assert.equal(content(row.querySelector(".notif-item-status")).trim(), guidance);
    assert.doesNotMatch(content(stale), /17:00/);
    await choose(stale, "2時間後");
    assert.deepEqual(effects.splice(0), [["notification.snooze", {notification_id: 16, minutes: 120}], "sync", "changed"]);
    assert.equal(content(row.querySelector(".notif-item-status")).trim(), "");

    unfocused.focus();
    unfocused.onfocus();
    assert.match(content(unfocused), /2時間後/);
    assert.doesNotMatch(content(unfocused), /17:00/);
    assert.equal(unfocused.value, "");
    assert.deepEqual(reveals, []);

    // A late change must not scroll away from the row the user moved to.
    await choose(delayed, "今日の夕方（17:00）");
    assert.ok(document.activeElement === unfocused);
    assert.deepEqual(reveals, []);
    document.body.focus();
    await choose(blurred, "今日の夕方（17:00）");
    assert.deepEqual(reveals, [[19, guidance, {block: "nearest", inline: "nearest"}]]);
    assert.deepEqual(effects, []);
  } finally {
    clock.now = now;
    timers.splice(timerStart);
    sandbox.hcPost = post;
    sandbox.collabChanged = changed;
    document.activeElement = previousFocus;
    list.remove();
  }
}

async function checkNotificationDrawerFocus(drawer, notice, field) {
  const bell = document.getElementById("notif-bell"), previous = document.activeElement;
  const close = sandbox.closeNotifDrawer, hasFocus = document.hasFocus;
  const events = ["focusin", "pointerdown", "touchstart", "wheel", "keydown", "visibilitychange"];
  const watched = () => events.map(type => listeners[type]?.length || 0);
  const prior = watched();
  const focusSubject = async (opener = bell) => {
    sandbox.openNotifDrawer(opener);
    await tick();
    const subject = drawer.querySelector(".notif-open");
    subject.focus();
    return subject;
  };
  try {
    const subject = await focusSubject();
    const opening = subject.onclick();
    assert.ok(document.activeElement === bell, "the bell regains keyboard focus when the subject has no destination");
    await opening;
    assert.equal(drawer.hidden, true);
    assert.deepEqual(watched(), prior);

    // Keep the real close, but let another action run before its result is handled.
    sandbox.closeNotifDrawer = async (...args) => close(...args);
    for (const moved of [null, "focusin", "pointerdown", "external", "wheel", "keydown", "outside", "reopen"]) {
      const button = await focusSubject();
      const pending = moved === "external" ? sandbox.openNotificationTarget(notice) : button.onclick();
      if (moved === "focusin") field.focus();
      if (moved === "reopen") sandbox.openNotifDrawer(bell);
      document.hasFocus = () => moved !== "outside";
      if (events.includes(moved)) {
        for (const listener of listeners[moved] || []) listener({type: moved, target: field});
      }
      // Removing the focused element returns focus to body in a browser.
      document.activeElement = document.body;
      await pending;
      assert.ok(document.activeElement === (moved ? document.body : bell),
        "only an uninterrupted drawer action may return to the bell");
      assert.deepEqual(watched(), prior, "closing the drawer releases all focus listeners");
      if (moved === "reopen") sandbox.dismissNotifDrawer();
    }
    await checkNotificationReturnTargets(bell, focusSubject);
    sandbox.closeNotifDrawer = async () => false;
    const refused = await focusSubject();
    await refused.onclick();
    assert.ok(document.activeElement === refused && !drawer.hidden);
    assert.deepEqual(watched(), prior);
  } finally {
    sandbox.dismissNotifDrawer();
    document.hasFocus = hasFocus;
    sandbox.closeNotifDrawer = close;
    document.activeElement = previous;
  }
}

async function checkNotificationReturnTargets(bell, focusSubject) {
  const heading = document.getElementById("patient-name"), panel = document.getElementById("timeline-panel");
  const skip = document.getElementById("skip-main"), viewport = sandbox.visualViewport;
  const saved = [bell, heading, panel, skip].map(node => [node, node.getBoundingClientRect, node.scrollOptions]);
  const box = (left, top, width, height) => () => ({left, top, width, height, right: left + width, bottom: top + height});
  const select = async (expected, opener = bell) => {
    const button = await focusSubject(opener);
    const pending = button.onclick();
    document.activeElement = document.body;
    await pending;
    assert.ok(document.activeElement === expected, "use the original control or the nearest remaining reading position");
  };
  try {
    sandbox.visualViewport = {offsetLeft: 50, offsetTop: 60, width: 160, height: 200};
    bell.getBoundingClientRect = box(20, 80, 44, 44);
    await select(bell);
    assert.deepEqual({...bell.scrollOptions}, {block: "nearest", inline: "start"});
    bell.getBoundingClientRect = box(0, 0, 0, 0);
    const other = Object.assign(document.createElement("button"), {getBoundingClientRect: bell.getBoundingClientRect});
    heading.getBoundingClientRect = box(50, 60, 100, 24);
    await select(document.body, other);
    await select(heading);

    // A sliver of the main area is enough. Don't scroll its posts or activate the skip button.
    heading.getBoundingClientRect = box(0, 0, 0, 0);
    panel.getBoundingClientRect = box(0, 259, 320, 400);
    panel.scrollOptions = null;
    await select(panel);
    assert.equal(panel.scrollOptions, null);
    panel.getBoundingClientRect = box(0, 260, 320, 400);
    skip.getBoundingClientRect = box(12, 8, 182, 44);
    await select(skip);
    assert.deepEqual({...skip.scrollOptions}, {block: "nearest", inline: "center"});
  } finally {
    sandbox.visualViewport = viewport;
    for (const [node, bounds, scroll] of saved) {
      node.getBoundingClientRect = bounds;
      node.scrollOptions = scroll;
    }
  }
}

async function checkNotificationPrefsDraft(run, findBtn) {
  const state = run("collabState"), before = state.notifShowPrefs;
  const handlers = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    broadcastNotifSync: sandbox.broadcastNotifSync, pollNotifications: sandbox.pollNotifications, AbortController: sandbox.AbortController};
  const drawer = document.getElementById("notif-drawer"), host = document.createElement("div");
  const prefs = node => node.querySelector(".notif-prefs-form");
  const submit = form => form.onsubmit({preventDefault() {}});
  const change = (field, value) => {
    field.checked = value;
    field.dispatchEvent(new StubEvent("change", {bubbles: true}));
  };
  const decisions = [], writes = [], notices = [];
  let discard = false, saved = 0, finish;
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = async route => route === "hc/notification-prefs" ?
      {mcs_urgent: true, tasks: true, quiet_start: "21:00", quiet_end: "07:00"} : {items: notices, unread_total: notices.length};
    sandbox.pollNotifications = async () => {};
    sandbox.broadcastNotifSync = () => {};
    sandbox.reviewAction = async review => {decisions.push(review.title); return discard;};
    sandbox.hcPost = async (op, {values}) => {
      writes.push(values);
      assert.equal(op, "notification-prefs.update");
      if (writes.length === 1) return new Promise(resolve => {finish = resolve;});
      if (writes.length > 2) throw new Error("合成の設定保存失敗");
    };
    document.body.append(host);
    host.append(sandbox.buildNotificationPrefsForm({onSaved: () => {saved++;}}));
    await tick();
    const form = prefs(host), urgent = form.querySelector('[name="mcs_urgent"]');
    const tasks = form.querySelector('[name="tasks"]');
    change(tasks, false);
    const saving = submit(form);
    assert.equal(writes[0].mcs_urgent, true);
    change(tasks, true);
    await sandbox.leaveNotificationPrefs(host, () => assert.fail("must keep the edit made during the request"));
    assert.deepEqual(decisions, ["保存結果を確認しています"]);
    change(tasks, false);
    change(urgent, false);
    await submit(form);
    assert.equal(writes.length, 1);
    finish();
    await saving;
    assert.equal(urgent.checked, false);
    assert.ok(sandbox.hasEditors(form));
    assert.match(content(host), /未保存/);
    assert.equal(saved, 0);
    let finishPoll;
    sandbox.pollNotifications = () => new Promise(resolve => {finishPoll = resolve;});
    const retry = submit(form);
    await tick();
    assert.equal(writes[1].mcs_urgent, false);
    assert.equal(writes[1].tasks, false);
    assert.equal(sandbox.hasEditors(form), false);
    change(urgent, true);
    assert.match(content(host), /未保存/);
    change(urgent, false);
    assert.doesNotMatch(content(host), /未保存/);
    assert.equal(sandbox.hasEditors(form), false);
    finishPoll();
    await retry;
    assert.equal(saved, 1);
    sandbox.pollNotifications = async () => {};

    run("openNotifDrawer()");
    findBtn(drawer, "設定").onclick();
    await tick();
    const drawerForm = prefs(drawer);
    findBtn(drawerForm, "クリア").onclick();
    assert.ok(sandbox.hasEditors(drawerForm));
    await submit(drawerForm);
    assert.match(content(drawer), /合成の設定保存失敗/);
    for (const label of ["一覧へ", "閉じる"]) {
      await findBtn(drawer, label).onclick();
      assert.equal(prefs(drawer), drawerForm);
      assert.equal(drawerForm.querySelector('[name="quiet_start"]').value, "");
      assert.equal(run("notifState.open"), true);
    }
    assert.deepEqual(decisions.slice(1), ["未保存の入力があります", "未保存の入力があります"]);
    const initialWrites = writes.length;
    run('showNotifToast({recipient_staff_id:hc.actor, category:"message", severity:"urgent", title:"合成の再通知"})');
    const alert = drawer.querySelector(".notif-toast");
    await alert.querySelector(".notif-toast-body").onclick();
    assert.equal(decisions.at(-1), "未保存の入力があります");
    assert.ok(prefs(drawer) === drawerForm && sandbox.hasEditors(drawerForm));
    assert.ok(drawer.contains(alert) && !alert.classList.contains("leaving"), "returning to settings retains the alert");
    assert.equal(writes.length, initialWrites);
    const closed = alert.querySelector(".notif-toast-close"), prompts = decisions.length;
    closed.focus();
    closed.onclick();
    await alert.querySelector(".notif-toast-body").onclick();
    assert.equal(decisions.length, prompts, "a fading alert cannot reopen the leave prompt");
    assert.ok(alert.inert && document.activeElement === document.getElementById("notif-drawer-title"));
    alert.remove();
    discard = true;
    await findBtn(drawer, "一覧へ").onclick();
    assert.equal(prefs(drawer), null);
    run("closeNotifDrawer()");
    discard = false;
    const notice = {notification_id: 71, recipient_staff_id: run("hc.actor"), category: "system_alert",
      entity_type: "system", entity_id: 0, title: "合成の運用警告", severity: "urgent", read: false};
    notices.push(notice);
    state.notifShowPrefs = false;
    run('showCollab({section: "notifications", openPreferences: true})');
    assert.equal(state.notifShowPrefs, true);
    await tick();
    const page = run("hc.page"), inline = prefs(page);
    const toggle = page.querySelectorAll("button").find(node => node.title === "通知設定");
    const field = inline.querySelector('[name="tasks"]');
    const start = decisions.length, sent = writes.length;
    change(field, false);
    discard = true;
    await page.querySelector(".notif-open").onclick();
    assert.equal(decisions.length, start, "no destination must not discard a page edit");
    assert.ok(sandbox.hasEditors(inline));

    await checkNotificationDrawerFocus(drawer, notice, field);
    assert.equal(decisions.length, start);
    assert.ok(sandbox.hasEditors(inline));
    assert.equal(field.checked, false);

    discard = false;
    button(document.getElementById("heading-actions"), "事業所内連絡").onclick();
    await tick();
    assert.deepEqual(decisions.slice(start), ["未保存の入力があります"]);
    assert.equal(prefs(page), inline);
    assert.equal(field.checked, false);
    await sandbox.openNotificationTarget({...notice, category: "system_notice"});
    assert.equal(decisions.length, start + 2, "release news has a destination even with entity_id zero");

    // A browser notification can be opened while both settings forms have edits.
    run("openNotifDrawer()");
    findBtn(drawer, "設定").onclick();
    await tick();
    change(prefs(drawer).querySelector('[name="tasks"]'), false);
    discard = true;
    await sandbox.openNotificationTarget({...notice, recipient_staff_id: notice.recipient_staff_id + 1});
    assert.equal(run("notifState.open"), true);
    assert.equal(decisions.length, start + 2);
    await sandbox.openNotificationTarget(notice);
    assert.equal(run("notifState.open"), false);
    assert.equal(decisions.length, start + 3, "only the drawer is closing");
    assert.ok(sandbox.hasEditors(inline));
    assert.equal(writes.length, sent);

    discard = false;
    await submit(inline);
    await toggle.onclick();
    assert.equal(prefs(page), inline);
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.match(content(page), /合成の設定保存失敗/);
    discard = true;
    await toggle.onclick();
    assert.equal(prefs(page), null);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
  } finally {
    run("dismissNotifDrawer()");
    host.remove();
    state.notifShowPrefs = before;
    Object.assign(sandbox, handlers);
  }
}

async function checkCollabTabReads(run) {
  const api = sandbox.api, controller = sandbox.AbortController, reads = [];
  const state = run("collabState"), actor = run("hc.actor"), slot = actor + "/task/942";
  const saved = {notifQuery: state.notifQuery, notifShowPrefs: state.notifShowPrefs, msgQuery: state.msgQuery};
  const draft = "合成の未送信メモ", pending = {notice: "送信結果の確認待ち"};
  const heading = document.getElementById("heading-actions"), page = document.getElementById("panel-view");
  const next = kind => {
    const read = reads.shift();
    assert.equal(read.kind, kind);
    assert.equal(read.signal.aborted, false);
    return read;
  };
  const notices = {items: [{notification_id: 71, recipient_staff_id: actor,
    title: "合成の通知", category: "message", severity: "normal"}], next_before: 70};
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = (kind, params, {signal} = {}) => new Promise(resolve => reads.push({kind, params, signal, resolve}));
    Object.assign(state, {notifQuery: "合成", notifShowPrefs: true, msgQuery: "返信"});
    state.entryDrafts.set(slot, draft);
    state.pendingReplies.set(slot, pending);
    run('showCollab({section: "notifications"})');
    const prefs = next("hc/notification-prefs");
    next("hc/notifications").resolve(notices);
    await tick();
    assert.equal(state.notifItems.length, 1);
    assert.equal(state.notifNextBefore, 70);
    const browse = button(page, "MCSチャットで投稿を見る");
    const open = sandbox.openMenuScreen;
    try {
      let target;
      sandbox.openMenuScreen = (key, options) => {target = [key, options.showFeed];};
      browse.onclick();
      assert.deepEqual(target, ["chats", true]);
      assert.equal(state.notifItems.length, 1);
    } finally {sandbox.openMenuScreen = open;}
    const refreshing = state.reloadList(), oldList = next("hc/notifications");
    button(heading, "事業所内連絡").onclick();
    const messages = next("hc/messages");
    assert.ok(oldList.signal.aborted && prefs.signal.aborted, "the local tab switch stops both panel reads");
    assert.equal(messages.params.q, "返信");
    oldList.resolve(notices); prefs.resolve({});
    await refreshing;
    assert.equal(state.notifItems.length, 0);
    assert.equal(state.notifNextBefore, null);
    assert.equal(state.notifQuery, "合成");
    let opened = false;
    const opening = run("showCollab")({section: "tasks", id: 942, onOpened: () => {opened = true;},
      patientFilter: {patient_id: 52, name: "合成対象患者"}});
    assert.ok(messages.signal.aborted);
    messages.resolve({items: []});
    const tasks = next("hc/tasks"), abandoned = state.reloadList;
    assert.equal(tasks.params.patient, 52);
    assert.match(content(page), /合成対象患者/);
    // The shell starts the next screen before replacing the old DOM.
    run("hcScreen()");
    assert.ok(tasks.signal.aborted);
    assert.equal(state.reloadList, null);
    assert.equal(state.focusId, null);
    tasks.resolve({items: [], counts: {}});
    await opening;
    await abandoned();
    assert.equal(opened, false);
    assert.equal(reads.length, 0);
    assert.equal(state.entryDrafts.get(slot), draft);
    assert.equal(state.pendingReplies.get(slot), pending);
    assert.equal(state.msgQuery, "返信");
  } finally {
    sandbox.api = api; sandbox.AbortController = controller;
    state.entryDrafts.delete(slot); state.pendingReplies.delete(slot);
    Object.assign(state, saved);
  }
}

// A handler can turn an exception into feedback. Keep assertions outside it and sample
// verify while the request and its closed-over task still describe this operation.
async function checkCollabAction(action, {
  op, body, receipt, invalid = [], outcome = "saved", after = [], poll = false, checkView,
} = {}) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, csrfPost: sandbox.csrfPost,
    showNotice: sandbox.showNotice, navBadgesStale: sandbox.navBadgesStale};
  const writes = [], sent = [], effects = [], polls = [], notices = [];
  let committed = false;
  try {
    sandbox.api = (kind, params, options) => {
      // A poll may finish on either side of a single-card read.
      if (kind === "hc/notifications.poll") polls.push([params?.actor, committed]);
      else effects.push([kind, params?.actor, params?.id]);
      return saved.api(kind, params, options);
    };
    // Keep the navigation counters outside these card and notification reads.
    sandbox.navBadgesStale = () => {};
    sandbox.showNotice = (text, tone = "warn") => {effects.push(["notice", tone]); notices.push(text);};
    sandbox.csrfPost = async (path, payload) => {
      const request = {path};
      sent.push(request);
      request.body = structuredClone(payload);
      if (outcome === "timeout") return {ok: false, unknown: true, status: 0, data: {}};
      return {ok: true, unknown: false, status: 200, data: structuredClone(receipt)};
    };
    sandbox.hcPost = async (name, payload, options) => {
      const call = {op: name, results: []};
      writes.push(call);
      call.body = structuredClone(payload);
      const verify = data => {
        call.receipt = structuredClone(data);
        try {
          const valid = options.verify(data);
          call.results.push(valid);
          for (const wrong of invalid) call.results.push(options.verify(structuredClone(wrong)));
          return valid;
        } catch (error) {
          call.results.push(error.name);
          throw error;
        }
      };
      try {
        const hasVerify = typeof options?.verify === "function";
        if (!hasVerify) call.results.push("missing verify");
        // A timeout has no reply. Also test which receipts that request would accept.
        else if (outcome === "timeout") verify(structuredClone(receipt));
        const result = await saved.hcPost(name, payload, hasVerify ? {...options, verify} : options);
        committed = true;
        effects.push("saved");
        return result;
      } catch (error) {
        effects.push(error.code || error.name);
        throw error;
      }
    };
    const results = [outcome !== "rejected", ...invalid.map(() => false)];
    function checkCompletion() {
      assert.deepEqual(writes, op ? [{op, body, receipt, results}] : []);
      assert.deepEqual(sent, op ? [{path: "api/hc/" + op, body: {...body, actor: 1}}] : []);
      assert.deepEqual(effects, op ? [outcome === "saved" ? "saved" : "outcome_unknown", ...after] : []);
      for (const notice of notices) assert.match(notice, /保存結果を確認できません/);
      checkView?.();
    }
    await action();
    checkCompletion(); // The handler must finish its own work before returning control.
    await tick(); // Also catch delayed duplicates and count polls without fixing their completion order.
    checkCompletion();
    assert.deepEqual(polls, poll ? [[1, true]] : []);
  } finally {
    Object.assign(sandbox, saved);
  }
}

async function checkTaskComment(run, panelView, priorComments) {
  const saved = {api: sandbox.api, csrfPost: sandbox.csrfPost, navBadgesStale: sandbox.navBadgesStale};
  try {
    const taskComments = [];
    const taskReads = [], taskWrites = [], taskPolls = [];
    const activeTask = () => ({
      task_id: 888, title: "自分担当の進行中合成タスク", status: "in_progress", priority: "normal",
      assignee_staff_id: 1, assignee_name: "合成太郎", created_by: 2, creator_name: "合成花子",
      checklist: [], checklist_done: 0, checklist_total: 0, comments: structuredClone([...priorComments, ...taskComments]), version: 1,
    });
    let showActive = false, finishComment;
    const commentSaved = new Promise(resolve => {finishComment = resolve;});
    sandbox.navBadgesStale = () => {};
    sandbox.csrfPost = (path, body) => {
      const write = {path};
      taskWrites.push(write);
      write.body = structuredClone(body);
      return commentSaved;
    };
    sandbox.api = async (kind, params) => {
      if (kind === "hc/notifications.poll") {
        taskPolls.push([params?.actor, taskComments.length]);
        return {latest_id: 0, unread_total: 0, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, new_items: []};
      }
      taskReads.push([kind, params?.actor, params?.id, taskComments.length]);
      if (kind === "hc/tasks") return {items: showActive ? [activeTask()] : [],
        counts: {mine_open: 1, unassigned_open: 0, overdue: 0, due_today: 0}};
      if (kind === "hc/task" && params.id === 888) return {record: activeTask()};
      if (kind === "hc/task" && params.id === 999) return {record: {
        task_id: 999, title: "他職員が完了した合成タスク", status: "done", priority: "normal",
        assignee_staff_id: 2, assignee_name: "合成花子", created_by: 1, creator_name: "合成太郎",
        checklist: [], checklist_done: 0, checklist_total: 0, comments: [], version: 2,
      }};
      throw Error("Unexpected task read: " + kind);
    };
    // Visit the excluded task just once, before the first-comment case.
    if (!priorComments.length) {
      await run('setScreen("collab", {section: "tasks", id: 999})');
      await tick();
      assert.deepEqual(taskReads.splice(0), [["hc/tasks", 1, undefined, 0], ["hc/task", 1, 999, 0]]);
      assert.deepEqual(taskWrites, []);
      assert.deepEqual(taskPolls, []);
      assert.match(content(panelView), /他職員が完了した合成タスク/);
    }

    // Commenting on an active mine task keeps the card mounted and renders the newly added comment.
    showActive = true;
    await run('setScreen("collab", {section: "tasks"})');
    await tick();
    assert.deepEqual(taskReads.splice(0), [["hc/tasks", 1, undefined, 0]]);
    assert.deepEqual(taskWrites, []);
    assert.deepEqual(taskPolls, []);
    const activeTaskCard = panelView.querySelector(".collab-task-card");
    assert.ok(activeTaskCard, "active task card is rendered");
    assert.equal(activeTaskCard.dataset.taskId, "888");
    const thread = activeTaskCard.querySelector(".collab-thread");
    const initialIds = [...thread.querySelectorAll(".collab-reply-item")].map(item => item.dataset.replyId);
    assert.deepEqual(initialIds, priorComments.map(item => String(item.comment_id)));
    thread.open = true;
    const commentForm = activeTaskCard.querySelector(".collab-reply-form");
    const commentTextarea = commentForm.querySelector("textarea");
    commentTextarea.value = "合成の経過メモ追記";
    const savingComment = commentForm.onsubmit({preventDefault() {}});
    thread.open = false; // Saving must reopen the comments even if collapsed during the write.
    let settled = false;
    const markSettled = () => {settled = true;};
    Promise.resolve(savingComment).then(markSettled, markSettled);
    await tick(); // The write is still pending. No card or list can be read yet.
    assert.equal(settled, false, "submitting a comment must wait for its receipt");
    const added = [{path: "api/hc/task.comment", body: {task_id: 888, actor: 1, body: "合成の経過メモ追記"}}];
    assert.deepEqual(taskWrites, added);
    assert.deepEqual(taskReads, []);
    assert.deepEqual(taskPolls, []);
    const comment = {comment_id: 77, task_id: 888, author_staff_id: 1, author_name: "合成太郎",
      body: "合成の経過メモ追記", created_at: 1800000500};
    taskComments.push(comment);
    function checkSavedComment() {
      assert.deepEqual(taskWrites, added);
      assert.deepEqual(taskReads, [["hc/task", 1, 888, 1]], "only the saved task is re-read after a comment");
      const card = panelView.querySelector(".collab-task-card");
      assert.ok(card, "task card remains mounted after adding a comment");
      assert.equal(card.dataset.taskId, "888");
      assert.match(content(card), /担当: 合成太郎/);
      const comments = card.querySelector(".collab-thread");
      assert.equal(comments.open, true);
      const memos = comments.querySelectorAll(".collab-reply-item");
      const expected = [...priorComments, comment];
      assert.equal(memos.length, expected.length);
      const counter = panelView.querySelector(".feed-row").querySelector(".feed-replies");
      assert.equal(counter?.textContent, "メモ " + expected.length);
      for (const {comment_id, author_name, body} of expected) {
        const memo = memos.find(item => item.dataset.replyId === String(comment_id));
        assert.ok(memo, "expected comment " + comment_id);
        assert.equal(memo.querySelector(".collab-reply-author").querySelector("strong").textContent, author_name);
        assert.equal(content(memo.querySelector(".collab-rich-text")).trim(), body);
      }
    }
    finishComment({ok: true, unknown: false, status: 200, data: {record: {...comment}}});
    await savingComment;
    checkSavedComment(); // The submit promise includes the card refresh, independently of the poll.
    await tick();
    checkSavedComment();
    assert.deepEqual(taskPolls, [[1, 1]], "poll separately after saving, in either order with the task read");
    return activeTask().comments;
  } finally {
    Object.assign(sandbox, saved);
  }
}

async function checkTenantCollabAndNotifications() {
  const run = code => vm.runInContext(code, sandbox);
  const prevApi = sandbox.api, prevHcPost = sandbox.hcPost;
  try {
    run(`hc.enabled = true; hc.readOnly = false; hc.actor = 1;
      hc.staff = [
        {staff_id: 1, name: "合成太郎", kana: "ゴウセイタロウ", active: true},
        {staff_id: 2, name: "合成花子", kana: "ゴウセイハナコ", active: true}
      ];
      collabState.taskDraftsByActor = new Map();`);

    await checkTaskDueSettings(run);
    await checkComposerDiscard(run);
    await checkVisitTaskNotices(run);
    await checkCollabComposer(run);
    checkComposerRecipients(run);
    await checkComposerPatientLookup(run);
    await checkCollabWriteSafety(run);
    await checkCollabCardEditing(run);
    await checkCollabPinDuringEdit(run);
    await checkFeedWriteOrder(run);
    await checkTaskStepRefresh(run);
    checkTaskFilterCombinations(run);
    await checkCollabSearchConsistency(run);
    await checkFeedDetailNavigation(run);
    await checkNoticeActions(run);

    // The notification count has its own poll. Do not wait for the task counters or reuse another actor's unread.
    const saves = run("({page:hc.page, actor:notifState.actor, unread:notifState.unreadTotal})");
    let finish;
    sandbox.api = (route, params) => {
      assert.equal(route, "hc/handover");
      assert.equal(params.overview, 1);
      return new Promise(resolve => {finish = resolve;});
    };
    const slot = run(`hc.page = el("div"); notifState.actor = 1; notifState.unreadTotal = 0;
      attachTodayCollabStrip(hc.page); hc.page.querySelector(".today-collab-slot")`);
    assert.equal(slot.hidden, true);
    run("notifState.unreadTotal = 12; updateBellBadge()");
    assert.equal(slot.hidden, false);
    assert.match(content(slot), /未読通知\s*12件/);
    assert.equal(run('navBadge("collab").dataset.count'), "12");
    finish({counts: {open_tasks: 4, overdue_tasks: 1, unacked_messages: 2}});
    await new Promise(setImmediate);
    assert.match(content(slot), /期限超過タスク\s*1件[\s\S]*未完了タスク\s*4件[\s\S]*未確認の連絡\s*2件/);
    const screen = sandbox.setScreen, previousFilters = {...run("collabState")}, links = [];
    try {
      sandbox.setScreen = (key, options) => links.push([key, options.section, options.focusTab]);
      for (const jump of slot.querySelectorAll(".today-metric")) jump.click();
      slot.querySelector(".text-button").click();
      assert.deepEqual(links, ["notifications", "tasks", "tasks", "messages", "handover"].map(key => ["collab", key, true]));
    } finally {
      Object.assign(run("collabState"), previousFilters);
      sandbox.setScreen = screen;
    }
    run("notifState.unreadTotal = 142; updateBellBadge()");
    const unread = run('navButton(hcScreens.items.collab)');
    assert.equal(unread.querySelector(".nav-label").textContent.replace(/\u200b/g, ""), "連絡・タスク");
    assert.equal(unread.querySelector(".nav-badge").dataset.count, "99+");
    assert.equal(unread.querySelector(".nav-badge").getAttribute("aria-label"), "未読 142件");
    assert.equal(document.getElementById("notif-badge").textContent, "99+");
    assert.match(document.getElementById("notif-bell").getAttribute("aria-label"), /未読 142件/);
    run("notifState.unreadTotal = 0; updateBellBadge()");
    assert.equal(slot.querySelector(".today-metric").hidden, true);
    assert.equal(slot.hidden, false);
    run("notifState.unreadTotal = 15; hc.actor = 2");
    const stale = slot.refreshActor();
    const late = finish;
    assert.equal(run('navBadge("collab")'), null);
    run("hc.actor = null");
    await slot.refreshActor();
    late({counts: {open_tasks: 99}});
    await stale;
    assert.equal(slot.children.length, 0);
    Object.assign(run("notifState"), {actor: saves.actor, unreadTotal: saves.unread});
    Object.assign(run("hc"), {page: saves.page, actor: 1});

    // 1. Skeleton & rich message body (zero innerHTML, quote block + @mention pills)
    const skel = run('buildLoadingSkeleton(2, {compact: true})');
    assert.equal(skel.getAttribute("role"), "status");
    assert.equal(skel.getAttribute("aria-busy"), "true");
    assert.equal(skel.querySelectorAll(".skel-card").length, 2);

    const rich = run('renderRichMessageBody("> 合成の引用\\n@当番 @合成花子 ご確認ください")');
    const quote = rich.querySelector(".collab-quote-block");
    assert.equal(quote?.tagName, "blockquote");
    assert.match(content(quote), /合成の引用/);
    const pills = rich.querySelectorAll(".collab-mention-pill");
    assert.equal(pills.length, 2);
    assert.equal(pills[0].textContent, "@当番");
    assert.equal(pills[1].textContent, "@合成花子");

    // A duplicate name in the roster or its compact spelling needs an explicit ID.
    const staff = run("hc.staff");
    staff.push({staff_id: 3, name: "合成 花子", active: true});
    try {
      const options = run('buildMentionCandidates("合成花子")');
      assert.equal(options[0].token, "@合成花子（職員ID 2）");
      assert.equal(options[1].token, "@合成 花子（職員ID 3）");
      assert.match(content(run('mentionQuickBar(el("textarea"))')), /@合成 花子（職員ID 3）/);
      const direct = run("buildMessageCard")({
        message_id: 702, channel: "direct", body: "合成本文", author_staff_id: 1, author_name: "合成太郎",
        mentions: [{staff_id: 2, name: "合成花子"}], created_at: 1793491200,
        replies: [{message_id: 703, author_staff_id: 1, author_name: "合成太郎", body: "合成返信", created_at: 1793491201}],
      }, {staffName: run("collabStaffNames()")});
      const quick = direct.querySelector(".collab-quick-tokens");
      assert.equal(quick.querySelectorAll("button").length, 1);
      assert.match(content(quick), /職員ID 2/);
      const edit = direct.querySelector(".collab-reply-actions").querySelectorAll("button").find(b => content(b) === "編集");
      edit.onclick();
      const editor = direct.querySelector(".collab-edit-form").querySelector("textarea");
      editor.value = "編集中 @";
      edit.onclick();
      assert.equal(direct.querySelector(".collab-edit-form").querySelector("textarea"), editor);
      assert.equal(editor.value, "編集中 @");
      editor.selectionStart = editor.selectionEnd = editor.value.length;
      editor.listeners.input({});
      const suggestions = direct.querySelectorAll(".mention-suggest-item");
      assert.equal(suggestions.length, 1);
      const choice = suggestions[0];
      choice.listeners.pointerdown({pointerType: "touch", preventDefault() {}});
      assert.equal(editor.value, "編集中 @");
      choice.onclick({preventDefault() {}});
      assert.equal(editor.value, "編集中 @合成花子（職員ID 2） ");
      assert.equal(run('buildMentionCandidates("", new Set()).length'), 0);
      const examine = run("line => textMentions(line, buildMentionMatcher())");
      assert.equal(examine("＠合成花子様。")[0].ambiguous, true);
      assert.equal(examine("@合成花子（職員ID 2）")[0].ambiguous, false);
      assert.equal(examine("@合成花子（職員ID 9）")[0].ambiguous, true);
      assert.equal(examine("@全員 旧名（職員ID 9）")[0].ambiguous, true);
      assert.equal(examine("@全員 旧名！（職員ID 9）")[0].ambiguous, true);
      assert.equal(examine("@合成花子 元。担当（職員ID 9）")[0].ambiguous, true);
      assert.equal(examine("＠合成 花子 旧名（職員ID 9）")[0].ambiguous, true);
      assert.equal(examine("@当番 に連絡。合成 花子（職員ID 3）を参照。")[0].ambiguous, false);
      assert.equal(examine("  ＞ @全員 @当番").length, 0);
      assert.equal(examine("user@all @alliance @全員で").length, 0);
      assert.equal(examine("＠ALL、@合成花子（職員ID 2）")[0].all, true);
      const message = run("renderRichMessageBody")("  > @当番\n@合成 花子（職員ID 3）さん、確認");
      const recipients = message.querySelectorAll(".collab-mention-pill");
      assert.equal(recipients.length, 1);
      assert.equal(recipients[0].textContent, "@合成 花子（職員ID 3）");
    } finally {staff.pop();}

    // 2. @mention autocomplete popup on textarea
    const ta = document.createElement("textarea");
    const acWrap = run("attachMentionAutocomplete")(ta);
    ta.value = "連絡 @当";
    ta.selectionStart = ta.selectionEnd = ta.value.length;
    ta.listeners.input({});
    const popup = acWrap.querySelector(".mention-suggest");
    assert.equal(popup.hidden, false);
    assert.match(content(popup), /@当番/);
    ta.listeners.keydown({key: "Enter", preventDefault() {}});
    assert.equal(popup.hidden, true);
    assert.match(ta.value, /@当番 /);
    assert.equal(ta.getAttribute("aria-controls"), popup.id);
    assert.ok(!ta.getAttribute("aria-activedescendant"));
    const typeMention = value => {
      ta.value = value;
      ta.selectionStart = ta.selectionEnd = value.length;
      ta.listeners.input({});
    };
    typeMention("相談 ＠");
    const [duty, everyone] = popup.children;
    assert.equal(ta.getAttribute("aria-activedescendant"), duty.id);
    ta.listeners.keydown({key: "ArrowDown", preventDefault() {}});
    assert.equal(popup.children[1], everyone);
    assert.equal(ta.getAttribute("aria-activedescendant"), everyone.id);
    assert.equal(duty.getAttribute("aria-selected"), "false");
    assert.equal(everyone.getAttribute("aria-selected"), "true");
    const passThrough = () => assert.fail("Leave text editing and IME shortcuts to the browser");
    ta.listeners.keydown({key: "Enter", keyCode: 229, preventDefault: passThrough});
    ta.listeners.keydown({key: "Enter", shiftKey: true, preventDefault: passThrough});
    ta.listeners.keydown({key: "Tab", shiftKey: true, preventDefault: passThrough});
    assert.equal(ta.value, "相談 ＠");
    ta.listeners.compositionstart();
    typeMention("相談 ＠当");
    assert.equal(popup.hidden, true);
    ta.listeners.compositionend();
    assert.match(content(popup), /@当番/);
    everyone.onclick({preventDefault() {}});
    assert.equal(ta.value, "相談 ＠当");
    ta.value = "相談 ＠全";
    ta.listeners.keydown({key: "Enter", preventDefault: passThrough});
    assert.equal(ta.value, "相談 ＠全");
    assert.equal(popup.hidden, true);
    typeMention("相談 ＠全");
    ta.selectionStart--;
    ta.listeners.keydown({key: "Tab", preventDefault: passThrough});
    assert.equal(ta.value, "相談 ＠全");
    assert.equal(popup.hidden, true);
    typeMention("相談 ＠全");
    ta.listeners.keydown({key: "Tab", preventDefault() {}});
    assert.equal(ta.value, "相談 @全員 ");
    assert.equal(popup.hidden, true);
    assert.ok(!ta.getAttribute("aria-activedescendant"));
    typeMention("相談 @");
    ta.listeners.keydown({key: "Escape", preventDefault() {}});
    ta.listeners.select();
    assert.equal(popup.hidden, true);
    typeMention("相談 @");
    ta.selectionStart = --ta.selectionEnd;
    ta.listeners.selectionchange();
    assert.equal(popup.hidden, true);

    // 3. Messages tab: zero-GET reaction update, quote-reply, and single-card in-place ack refresh
    let listCalls = 0, singleCalls = 0;
    const baseMsg = {
      message_id: 501, channel: "general", priority: "important", pinned: false,
      needs_resolution: true, resolved: false, title: "合成の相談連絡",
      body: "@合成花子 訪問時刻の調整をお願いします", author_staff_id: 2, author_name: "合成花子",
      created_at: 1793491200, updated_at: 1793491200, version: 1,
      mentions: [{staff_id: 2, name: "合成花子"}], acks: [], ack_count: 0,
      acked_by_me: false, mentioned_me: false, bookmarked: false,
      reactions: [], linked_tasks: [], replies: [],
    };
    sandbox.api = async (kind, params) => {
      if (kind === "hc/messages") {
        listCalls += 1;
        return {items: [{...baseMsg}], next_before: 450, active_staff_count: 2};
      }
      if (kind === "hc/message") {
        singleCalls += 1;
        return {record: {...baseMsg, acked_by_me: true, ack_count: 1, acks: [{staff_id: 1, name: "合成太郎"}]}};
      }
      if (kind === "hc/notifications.poll") {
        return {latest_id: 1, unread_total: 0, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, new_items: []};
      }
      return {items: []};
    };
    const stamp = active => {
      const receipt = {message_id: 501, staff_id: 1, version: 1, reaction: "understood", added: active,
        reactions: active ? [{kind: "understood", label: "承知", count: 1, mine: true, actors: ["合成太郎"]}] : []};
      return {
        op: "message.react", body: {message_id: 501, version: 1, reaction: "understood", active}, receipt,
        invalid: [{message_id: 502}, {staff_id: 2}, {version: 2}, {added: !active}, {reaction: "checked"},
          {reactions: [null]}, {reactions: [{kind: "understood", count: 1, actors: []}]}]
          .map(wrong => ({...receipt, ...wrong})),
      };
    };

    await run('setScreen("collab", {section: "messages"})');
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));

    const panelView = document.getElementById("panel-view");
    const findBtn = (root, label) => root.querySelectorAll("button").find(b => content(b).replace(/\s+/g, " ").trim() === label);
    assert.equal(listCalls, 1);
    assert.match(content(panelView), /合成の相談連絡/);
    assert.ok(findBtn(panelView, "過去の連絡をさらに表示"));

    // Preserve composer draft across single-card updates
    const composerInputs = panelView.querySelector(".collab-composer").querySelectorAll("textarea");
    composerInputs[0].value = "書きかけの下書き";
    composerInputs[0].listeners.input({});

    const messageCard = panelView.querySelector(".collab-msg-card");
    const moreActions = findBtn(messageCard, "その他");
    const extras = messageCard.querySelector(".collab-message-extras");
    assert.doesNotMatch(content(messageCard), /確認済み 0名/);
    assert.equal(moreActions.getAttribute("aria-controls"), extras.id);
    assert.equal(moreActions.getAttribute("aria-expanded"), "false");
    assert.equal(extras.hidden, true);
    for (const label of ["引用返信", "タスク化", "確認しました"]) {
      assert.ok(findBtn(messageCard, label));
      assert.equal(findBtn(extras, label), undefined);
    }
    moreActions.onclick();
    assert.equal(moreActions.getAttribute("aria-expanded"), "true");
    assert.equal(extras.hidden, false);
    assert.ok(findBtn(extras, "ピン留め"));
    assert.ok(findBtn(extras, "しおり"));
    assert.equal(findBtn(extras, "編集"), undefined);
    moreActions.onclick();
    assert.equal(extras.hidden, true);
    assert.equal(moreActions.getAttribute("aria-expanded"), "false");
    assert.equal(listCalls, 1);
    assert.equal(singleCalls, 0);

    // Zero-GET reaction stamp update
    const stampBtn = findBtn(panelView, "承知");
    assert.equal(stampBtn.parentNode.querySelector(".collab-reaction-people"), null);
    const replyReactions = run("buildReactionBar")({parent_id: 501, reactions: [
      {kind: "thanks", count: 2, mine: false, actors: ["合成花子", "合成次郎"]},
      {kind: "working", count: 1, mine: false, actors: ["合成花子"]},
    ]});
    const people = replyReactions.querySelector(".collab-reaction-people");
    assert.equal(people.tagName, "details");
    assert.equal(people.open, false);
    assert.match(content(people.querySelector("summary")), /押した人.*合成花子.*ほか2件/s);
    assert.match(content(people.querySelector("dl")), /感謝 2.*合成花子、合成次郎.*対応中 1.*合成花子/s);
    const incomplete = run("buildReactionBar")({reactions: [{kind: "checked", count: 2, actors: ["合成花子"]}]});
    assert.match(content(incomplete.querySelector(".collab-reaction-people")), /未取得/);
    assert.equal(incomplete.querySelector(".stamp-people-preview"), null);
    assert.doesNotMatch(content(incomplete), /合成花子/);
    await checkCollabAction(() => {
      const first = stampBtn.onclick();
      assert.equal(stampBtn.parentNode.getAttribute("aria-busy"), "true");
      return Promise.all([first, stampBtn.onclick()]);
    }, {
      ...stamp(true),
      checkView() {
        assert.equal(listCalls, 1, "reaction stamp must not refetch the full message list");
        assert.equal(singleCalls, 0, "reaction stamp updates directly from POST receipt");
        const button = findBtn(panelView, "承知 1");
        assert.equal(button?.getAttribute("aria-pressed"), "true");
        assert.match(content(button.parentNode.querySelector(".help-bubble")), /承知.*合成太郎/);
        const people = button.parentNode.querySelector(".collab-reaction-people");
        assert.match(content(people.querySelector("summary")), /押した人.*合成太郎/s);
      },
    });
    const stamped = findBtn(panelView, "承知 1");
    const stampPeople = stamped.parentNode.querySelector(".collab-reaction-people");
    await checkCollabAction(() => stamped.onclick(), {
      ...stamp(false), outcome: "timeout",
      checkView() {
        assert.equal(stamped.disabled, true);
        assert.match(content(stampPeople.querySelector("summary")), /押した人（更新前）/);
        assert.equal(stamped.parentNode.querySelector(".stamp-people-preview"), null);
        assert.ok(findBtn(stamped.parentNode, "再読み込み"));
        assert.match(content(stamped.parentNode.querySelector(".reaction-feedback")), /保存結果を確認できません/);
      },
    });
    await checkCollabAction(() => stamped.onclick()); // Never toggle an uncertain result again.

    // Quote reply populates thread reply box
    const quoteReplyBtn = findBtn(panelView, "引用返信");
    quoteReplyBtn.onclick();
    const cardNode = panelView.querySelector(".collab-msg-card");
    const replyBox = cardNode.querySelector(".collab-reply-textarea");
    assert.equal(cardNode.querySelector(".collab-thread").open, true);
    const quotedDraft = replyBox.value;
    assert.match(quotedDraft, /^> 合成花子:/);

    // Single-card in-place ack preserves open thread, reply draft, and composer draft without full list reload
    const ackBtn = findBtn(cardNode, "確認しました");
    const ack = {message_id: 501, staff_id: 1, acked_at: 1793491200};
    await checkCollabAction(() => ackBtn.onclick(), {
      op: "message.ack", body: {message_id: 501, note: "", notification_id: undefined}, receipt: {record: ack},
      invalid: [{message_id: 502}, {staff_id: 2}, {acked_at: 0}, {acked_at: null}].map(wrong => ({record: {...ack, ...wrong}})),
      after: [["hc/message", 1, 501]], poll: true,
      checkView() {
        assert.equal(listCalls, 1, "acknowledging a card must patch in place without reloading all cards");
        assert.equal(singleCalls, 1);
        const card = panelView.querySelector(".collab-msg-card");
        assert.equal(card.dataset.messageId, "501");
        assert.match(content(card), /確認済み 1名（合成太郎）/);
        assert.equal(card.querySelector(".collab-thread").open, true);
        assert.equal(card.querySelector(".collab-reply-textarea").value, quotedDraft);
        assert.equal(collabState_draftBody(run), "書きかけの下書き");
      },
    });

    // The index and detail operate on the same record even with matching patient names.
    // A stale notification must never select another patient's first visible record.
    const {api: messageAPI} = sandbox;
    const previews = [
      {...baseMsg, message_id: 510, title: "合成の連絡1", patient_name: "同名", patient_id: 31,
        reactions: [
          {kind: "thanks", count: 1, mine: true, actors: ["合成太郎"]},
          {kind: "working", count: 1, mine: true, actors: ["合成太郎"]},
        ]},
      {...baseMsg, message_id: 511, title: "合成の連絡2", patient_name: "同名", patient_id: 32},
    ];
    sandbox.api = async (kind, params) => {
      if (kind === "hc/messages") return {items: previews, active_staff_count: 2};
      if (kind === "hc/message" && params.id === 599) throw new Error("not_found");
      return messageAPI(kind, params);
    };
    // The quote put into the reply reaches the page as input, so the reply is an unsaved edit: leaving asks first.
    const askLeave = sandbox.reviewAction, leaveAsked = [];
    sandbox.reviewAction = async options => {leaveAsked.push(options.title); return true;};
    try {await run('setScreen("collab", {section: "messages", id: 599})');} finally {sandbox.reviewAction = askLeave;}
    assert.deepEqual(leaveAsked, ["未保存の入力があります"], "leaving with the quoted reply asks once");
    await new Promise(r => setImmediate(r));
    assert.match(content(panelView), /指定の事業所内連絡を開けません/);
    assert.equal(panelView.querySelector(".collab-msg-card"), null);
    let indexRows = panelView.querySelectorAll(".feed-row");
    assert.equal(indexRows.length, 2);
    assert.match(content(indexRows[1]), /患者ID 32/);
    indexRows[0].onclick();
    assert.equal(panelView.querySelectorAll(".collab-msg-card").length, 1);
    assert.match(content(panelView.querySelector(".feed-context")), /患者ID 31/);
    {
      const {api: savedApi, hcPost: savedPost} = sandbox;
      const details = () => panelView.querySelector(".collab-reaction-people");
      const toggle = (node, open) => {
        node.open = open;
        node.dispatchEvent(new sandbox.Event("toggle"));
      };
      let loads = 0, complete;
      sandbox.api = (kind, params) => {
        if (kind !== "hc/messages") return savedApi(kind, params);
        loads++;
        return new Promise(resolve => {complete = resolve;});
      };
      try {
        const opened = details();
        toggle(opened, true);
        run("refreshVisibleNotifViews(); refreshVisibleNotifViews()");
        assert.equal(loads, 0, "poll updates must not reload the list while reading reaction names");
        assert.equal(details(), opened);
        assert.equal(opened.open, true);
        toggle(opened, false);
        assert.equal(loads, 1, "closing reaction names replays the deferred updates once");
        complete({items: [{...previews[0], reactions: [
          {kind: "thanks", count: 1, mine: false, actors: ["合成次郎"]},
        ]}, previews[1]]});
        await new Promise(r => setImmediate(r));
        assert.match(content(details()), /合成次郎/);
        toggle(details(), true);
        toggle(details(), false);
        assert.equal(loads, 1, "closing without a pending update must not reload");

        // The details can also open while a background request is already in flight.
        run("refreshVisibleNotifViews()");
        assert.equal(loads, 2);
        const duringLoad = details();
        toggle(duringLoad, true);
        complete({items: previews});
        await new Promise(r => setImmediate(r));
        assert.equal(details(), duringLoad, "the background response must leave open reaction names in place");
        toggle(duringLoad, false);
        assert.equal(loads, 3, "closing also retries a response held back while reading");
        complete({items: previews});
        await new Promise(r => setImmediate(r));

        const removeReaction = (label, reaction, reactions, expected) => checkCollabAction(
          () => findBtn(panelView, label).onclick(), {
            op: "message.react", body: {message_id: 510, version: 1, reaction, active: false},
            receipt: {message_id: 510, version: 1, reaction, staff_id: 1, added: false, reactions},
            ...expected,
          });
        toggle(details(), true);
        run("refreshVisibleNotifViews(); refreshVisibleNotifViews()");
        await removeReaction("感謝 1", "thanks", [{kind: "working", count: 1, mine: true, actors: ["合成太郎"]}], {
          checkView() {
            assert.equal(details()?.open, true, "removing one reaction keeps the remaining names open");
            const remaining = details().querySelector("dl");
            assert.deepEqual([...remaining.querySelectorAll("dt")].map(node => node.textContent), ["対応中 1"]);
            assert.equal(remaining.querySelector("dd").textContent, "合成太郎");
            assert.equal(findBtn(panelView, "感謝").getAttribute("aria-pressed"), "false");
            assert.equal(findBtn(panelView, "対応中 1").getAttribute("aria-pressed"), "true");
            assert.equal(loads, 3, "the refresh stays deferred while reaction names remain open");
          },
        });
        await removeReaction("対応中 1", "working", [], {
          after: [["hc/messages", 1, undefined]],
          checkView() {
            assert.equal(details(), null, "removing the last reaction removes the details");
            assert.equal(loads, 4, "removing the last open reaction replays the deferred refresh once");
          },
        });
        complete({items: [{...previews[0], reactions: [], title: "更新された合成の連絡1"}, previews[1]]});
        await tick();
        assert.equal(loads, 4);
        assert.match(content(panelView.querySelector(".collab-msg-card")), /更新された合成の連絡1/);
        // A refresh released from page two must keep the surrounding rows, while using only fresh
        // results and the new continuation cursor. A failed second read must not replace half the list.
        const older = [512, 513].map(id => ({...previews[0], message_id: id, title: "合成の過去の連絡" + id,
          reactions: [{kind: "thanks", count: 1, mine: false, actors: ["合成花子"]}]}));
        const newest = {...previews[0], message_id: 514, title: "合成の新着"};
        let changed = false, inserted = false, failNext = false;
        const pages = [];
        sandbox.api = async (kind, params) => {
          if (kind !== "hc/messages") return savedApi(kind, params);
          pages.push(params.before);
          if (!params.before) return changed ? {items: [newest, previews[0]], next_before: "fresh"}
            : {items: previews, next_before: "old"};
          if (failNext) throw new Error("次のページを読み込めません");
          if (inserted) {
            if (params.before === "fresh") {
              assert.equal(params.limit, 3);
              return {items: [previews[1], {...newest, message_id: 515}, older[0]], next_before: "displaced"};
            }
            if (params.before === "displaced") {
              assert.equal(params.limit, 1);
              return {items: [older[1]], next_before: "following"};
            }
            assert.equal(params.before, "following");
            return {items: [{...newest, message_id: 516, title: "追加の連絡"}]};
          }
          return {items: changed ? [previews[1], ...older] : older};
        };
        await run("collabState.reloadList()");
        await panelView.querySelector(".feed-index").querySelector(".load-more").onclick();
        panelView.querySelectorAll(".feed-row")[2].onclick();
        toggle(details(), true);
        changed = true;
        run("refreshVisibleNotifViews()");
        toggle(details(), false);
        await new Promise(r => setImmediate(r));
        assert.deepEqual(pages, [undefined, "old", undefined, "fresh"]);
        const loaded = panelView.querySelectorAll(".feed-row");
        assert.equal(loaded.length, 5);
        assert.match(content(loaded[0]), /合成の新着/);
        assert.match(content(loaded[4]), /合成の過去の連絡513/);
        assert.equal(loaded[3].getAttribute("aria-current"), "true");
        failNext = true;
        await run("collabState.reloadList({background: true})");
        assert.equal(panelView.querySelectorAll(".feed-row")[3], loaded[3]);
        assert.match(content(panelView.querySelector(".feed-notice")), /再読み込み/);
        failNext = false;
        inserted = true;
        loaded[4].onclick();
        await run("collabState.reloadList({background: true})");
        const refreshed = panelView.querySelectorAll(".feed-row");
        assert.equal(refreshed.length, 6);
        assert.equal(refreshed[5].getAttribute("aria-current"), "true");
        assert.match(content(refreshed[5]), /合成の過去の連絡513/);
        await panelView.querySelector(".feed-index").querySelector(".load-more").onclick();
        assert.match(content(panelView.querySelectorAll(".feed-row")[6]), /追加の連絡/);
        // The notification target shown first is also the last item on the next
        // page. Once loaded normally it remains in range after choosing a neighbour.
        const history = [...previews, ...older, newest];
        sandbox.api = async (kind, params) => {
          if (kind === "hc/message" && params.id === 513) return {record: older[1]};
          if (kind !== "hc/messages") return savedApi(kind, params);
          const start = Number(params.before || 0), end = start + Math.min(params.limit, 2);
          return {items: history.slice(start, end), next_before: end < history.length ? String(end) : null};
        };
        await run("collabState.reloadList({reset:true})");
        assert.match(content(panelView.querySelectorAll(".feed-row")[0]), /合成の過去の連絡513/);
        const more = () => panelView.querySelector(".feed-index").querySelector(".load-more").onclick();
        await more();
        assert.equal(panelView.querySelectorAll(".feed-row").length, 4);
        panelView.querySelectorAll(".feed-row")[3].onclick();
        await run("collabState.reloadList({background:true})");
        const linked = panelView.querySelectorAll(".feed-row");
        assert.equal(linked.length, 4);
        assert.match(content(linked[3]), /合成の過去の連絡513/);
        assert.equal(linked[2].getAttribute("aria-current"), "true");
        await more();
        assert.match(content(panelView.querySelectorAll(".feed-row")[4]), /合成の新着/);
        linked[0].onclick();
        // The old tail moves to the front while an insertion pushes the third row
        // beyond the previous length. Seeing the old tail no longer completes the range.
        await run("collabState.reloadList({reset:true})");
        await more();
        assert.equal(panelView.querySelectorAll(".feed-row").length, 4);
        history.splice(0, history.length, older[1], previews[0], newest, previews[1], older[0], {...newest, message_id: 516});
        await run("collabState.reloadList({background:true})");
        const reordered = panelView.querySelectorAll(".feed-row");
        assert.equal(reordered.length, 5);
        assert.match(content(reordered[0]), /合成の過去の連絡513/);
        assert.match(content(reordered[4]), /合成の過去の連絡512/);
        sandbox.api = savedApi;
        await run("collabState.reloadList()");
      } finally {
        sandbox.api = savedApi;
        sandbox.hcPost = savedPost;
      }
    }
    indexRows = panelView.querySelectorAll(".feed-row");
    {
      const savedApi = sandbox.api, savedPost = sandbox.hcPost;
      let finish, calls = 0;
      sandbox.hcPost = () => {
        calls++;
        return new Promise(resolve => {finish = resolve;});
      };
      sandbox.api = async () => ({record: previews[0]});
      const form = () => panelView.querySelector(".collab-reply-form");
      const input = () => form().querySelector("textarea");
      input().value = "合成返信";
      input().listeners.input({});
      const sending = form().onsubmit({preventDefault() {}});
      indexRows[1].onclick();
      indexRows[0].onclick();
      assert.equal(findBtn(form(), "返信を送信").disabled, true);
      await form().onsubmit({preventDefault() {}});
      assert.equal(calls, 1);
      finish({record: {message_id: 901}});
      await sending;
      assert.equal(input().value, "");
      let complete;
      sandbox.api = () => new Promise(resolve => {complete = resolve;});
      const refreshing = run("collabState.reloadList({background: true})");
      indexRows[1].onclick();
      complete({items: [previews[0]]});
      await refreshing;
      assert.equal(panelView.querySelector(".collab-msg-card").dataset.messageId, "511");
      assert.equal(run("collabState.focusId"), 511);
      indexRows[0].onclick();
      sandbox.api = savedApi;
      sandbox.hcPost = savedPost;
    }
    const draftText = panelView.querySelector(".collab-reply-textarea");
    draftText.value = "台帳31だけの返信下書き";
    draftText.listeners.input({});
    indexRows[0].onkeydown({key: "ArrowDown", preventDefault() {}});
    assert.equal(document.activeElement, indexRows[1]);
    indexRows[1].onclick();
    assert.equal(panelView.querySelector(".collab-msg-card").dataset.messageId, "511");
    assert.match(content(panelView.querySelector(".feed-context")), /患者ID 32/);
    assert.equal(panelView.querySelector(".collab-reply-textarea").value, "");
    panelView.querySelector(".feed-prev").onclick();
    assert.equal(panelView.querySelector(".collab-reply-textarea").value, "台帳31だけの返信下書き");
    panelView.querySelector(".feed-back").onclick();
    assert.equal(document.activeElement, indexRows[0]);
    assert.equal(run("collabState.focusId"), null);
    assert.equal(singleCalls, 1, "selecting and navigating visible rows needs no extra GET");
    sandbox.api = messageAPI;

    // 4. Navigating to a targeted task excluded from active/mine filter still fetches and renders it via hc/task,
    //    and adding a comment (which returns a comment record, not a task) re-fetches hc/task instead of dropping the card.
    await checkTaskComment(run, panelView, []);
    const taskComments = await checkTaskComment(run, panelView, [
      {comment_id: 76, task_id: 888, author_staff_id: 2, author_name: "合成花子",
        body: "合成の先行メモ", created_at: 1800000400},
    ]);

    // Task list pagination appends page 2 via next_before cursor, and cross-tab BroadcastChannel poll-sync refreshes open collab feed
    let taskListCursorSeen = null;
    let taskListLoads = 0;
    sandbox.api = async (kind, params) => {
      if (kind === "hc/tasks") {
        taskListLoads += 1;
        taskListCursorSeen = params?.before || null;
        if (params?.before) {
          return {
            items: [{
              task_id: 777, title: "2ページ目の追加合成タスク", status: "open", priority: "normal",
              assignee_staff_id: 1, assignee_name: "合成太郎", created_by: 2, creator_name: "合成花子",
              checklist: [], checklist_done: 0, checklist_total: 0, comments: [], version: 1,
            }],
            next_before: null,
            counts: {mine_open: 2, unassigned_open: 0, overdue: 0, due_today: 0},
          };
        }
        return {
          items: [{
            task_id: 888, title: "自分担当の進行中合成タスク", status: "in_progress", priority: "normal",
            assignee_staff_id: 1, assignee_name: "合成太郎", created_by: 2, creator_name: "合成花子",
            checklist: [], checklist_done: 0, checklist_total: 0, comments: taskComments, version: 1,
          }],
          next_before: "4:9999-12-31:1800000000.0:888",
          counts: {mine_open: 2, unassigned_open: 0, overdue: 0, due_today: 0},
        };
      }
      if (kind === "hc/notifications.poll") {
        return {latest_id: 10, unread_total: 0, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, new_items: []};
      }
      return {items: []};
    };
    await run('setScreen("collab", {section: "tasks"})');
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    const page1Card = panelView.querySelector(".collab-task-card");
    const page1Details = page1Card.querySelector("details");
    if (page1Details) page1Details.open = true;
    const page1MemoBox = page1Card.querySelector(".collab-reply-form").querySelector("textarea");
    page1MemoBox.value = "訪問先に再確認する";
    const moreTasksBtn = findBtn(panelView, "残りのタスクをさらに表示");
    assert.ok(moreTasksBtn, "task list renders load-more button when next_before is returned");
    await moreTasksBtn.onclick();
    await new Promise(r => setImmediate(r));
    assert.equal(taskListCursorSeen, "4:9999-12-31:1800000000.0:888");
    assert.match(content(panelView), /自分担当の進行中合成タスク/);
    assert.match(content(panelView), /2ページ目の追加合成タスク/);
    assert.equal(panelView.querySelector(".collab-task-card"), page1Card, "existing page-1 task card node is preserved on append");
    if (page1Details) assert.equal(page1Details.open, true, "existing task card open state is preserved on append");
    assert.equal(page1Card.querySelector(".collab-reply-form").querySelector("textarea").value, "訪問先に再確認する", "unsent progress memo is preserved on append");
    assert.equal(findBtn(panelView, "残りのタスクをさらに表示"), undefined);

    const prevBC = sandbox.BroadcastChannel;
    try {
      sandbox.BroadcastChannel = class {
        constructor(name) { this.name = name; this.onmessage = null; }
        postMessage() {}
      };
      run("notifState.channel = null; notifState.initialized = true; notifState.latestId = 10; startNotificationCenter();");
      await new Promise(r => setImmediate(r));
      const loadsBeforeBroadcast = taskListLoads;
      run('notifState.channel.onmessage({data: {kind: "poll-sync", actor: 1, hasNewAlerts: false, summary: {latest_id: 11, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0}}})');
      await new Promise(r => setImmediate(r));
      assert.equal(taskListLoads, loadsBeforeBroadcast, "background cross-tab refresh defers while unsent memo draft is non-empty");
      page1MemoBox.value = "";
      run('notifState.channel.onmessage({data: {kind: "poll-sync", actor: 1, hasNewAlerts: false, summary: {latest_id: 12, unread_total: 2, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0}}})');
      await new Promise(r => setImmediate(r));
      assert.equal(taskListLoads, loadsBeforeBroadcast + 1, "visible collab tab refreshes automatically when sibling tab advances latest_id");
    } finally {
      sandbox.BroadcastChannel = prevBC;
      run("notifState.channel = null;");
    }

    // A last page of one task can become two when a new deadline lands just above it.
    {
      const savedApi = sandbox.api;
      const task = id => ({task_id: id, title: "合成の期限順タスク" + id, status: "open", priority: "normal",
        assignee_staff_id: 1, created_by: 2, checklist: [], comments: [], version: 1});
      const tasks = [21, 22, 23].map(task);
      const reads = [];
      sandbox.api = async (kind, params) => {
        if (kind !== "hc/tasks") return savedApi(kind, params);
        const start = Number(params.before || 0), end = start + (params.limit || 2);
        reads.push(start);
        return {items: tasks.slice(start, end), next_before: end < tasks.length ? String(end) : null};
      };
      try {
        await run("collabState.reloadList({reset: true})");
        await findBtn(panelView, "残りのタスクをさらに表示").onclick();
        const rows = () => panelView.querySelectorAll(".feed-row");
        assert.equal(rows().length, 3);
        rows()[2].focus();
        tasks.splice(2, 0, task(24));
        await run("collabState.reloadList({background: true})");
        assert.equal(rows().length, 4);
        assert.match(content(rows()[3]), /合成の期限順タスク23/);
        assert.equal(document.activeElement, rows()[3]);
        assert.equal(findBtn(panelView, "残りのタスクをさらに表示"), undefined);

        // An absent task must not cause the whole backlog to load.
        tasks.splice(3, 1, ...Array.from({length: 20}, (_, i) => task(30 + i)));
        reads.length = 0;
        await run("collabState.reloadList({background: true})");
        assert.doesNotMatch(content(panelView), /合成の期限順タスク23/);
        assert.ok(reads.length <= 4);
        assert.ok(findBtn(panelView, "残りのタスクをさらに表示"));
      } finally {
        sandbox.api = savedApi;
      }
    }

    // Refreshing a filtered notifications tab must NOT advance the poll delivery cursor (`notifState.latestId`),
    // so an unread alert excluded from that filter is still delivered on the next poll.
    let pollAfterIdSeen = null;
    sandbox.api = async (kind, params) => {
      if (kind === "hc/notifications") {
        return {
          items: [], next_before: null,
          unread_total: 1, unread_urgent: 1, snoozed_total: 0, bookmarked_total: 0, latest_id: 55,
        };
      }
      if (kind === "hc/notifications.poll") {
        pollAfterIdSeen = Number(params.after_id);
        return {
          latest_id: 55, unread_total: 1, unread_urgent: 1, snoozed_total: 0, bookmarked_total: 0,
          new_items: [{notification_id: 55, category: "mention", severity: "urgent", title: "未配信だった緊急メンション"}],
        };
      }
      return {items: []};
    };
    run("notifState.initialized = true; notifState.latestId = 10; notifState.listLatestId = 10; collabState.notifCategory = 'task_assigned';");
    await run('setScreen("collab", {section: "notifications"})');
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(run("notifState.latestId"), 10, "filtered notification list refresh preserves poll delivery cursor");
    assert.equal(run("notifState.listLatestId"), 55, "listLatestId tracks list snapshot separately for bulk read-all");
    await run("pollNotifications({force: true})");
    assert.equal(pollAfterIdSeen, 10, "next poll still requests from the last delivered poll cursor");
    assert.equal(run("notifState.latestId"), 55);

    // 4+ new items deliver urgent OS notifications beyond the 3-toast cap,
    // hidden polls mark pendingViewRefresh and refresh the open collab feed when visibility returns,
    // and starting an unclaimed task from a notification card claims `assignee_staff_id = hc.actor`.
    const osAlertsSeen = [];
    let collabTaskRefreshes = 0;
    const prevHidden2 = document.hidden;
    const prevNotif2 = sandbox.Notification;
    try {
      sandbox.Notification = class {
        static permission = "granted";
        constructor(title, opts) { osAlertsSeen.push({title, tag: opts?.tag}); }
        close() {}
      };
      sandbox.api = async (kind, params) => {
        if (kind === "hc/tasks") {
          collabTaskRefreshes += 1;
          return {items: [], next_before: null, counts: {mine_open: 0, unassigned_open: 0, overdue: 0, due_today: 0}};
        }
        if (kind === "hc/task") {
          return {record: {task_id: 321, title: "未割当の高優先タスク", status: "open", assignee_staff_id: null, version: 1}};
        }
        if (kind === "hc/notifications.poll") {
          if (Number(params?.after_id) >= 60) {
            return {
              latest_id: 60, unread_total: 4, unread_urgent: 1, snoozed_total: 0, bookmarked_total: 0,
              browser_notify: true, new_items: [],
            };
          }
          return {
            latest_id: 60, unread_total: 4, unread_urgent: 1, snoozed_total: 0, bookmarked_total: 0,
            browser_notify: true,
            new_items: [
              {notification_id: 56, category: "message", severity: "normal", title: "連絡1", os_title: "通常1"},
              {notification_id: 57, category: "message", severity: "normal", title: "連絡2", os_title: "通常2"},
              {notification_id: 58, category: "message", severity: "normal", title: "連絡3", os_title: "通常3"},
              {notification_id: 59, category: "mcs_urgent", severity: "urgent", title: "緊急4", os_title: "緊急4"},
            ],
          };
        }
        return {items: []};
      };
      await run('setScreen("collab", {section: "tasks"})');
      await new Promise(r => setImmediate(r));
      await new Promise(r => setImmediate(r));
      const beforeHiddenRefreshes = collabTaskRefreshes;
      document.hidden = true;
      run("notifState.initialized = true; notifState.actor = 1; notifState.latestId = 55; notifState.browserNotify = true; notifState.lastSyncedAt = 0;");
      await run("pollNotifications({force: true})");
      assert.deepEqual(
        osAlertsSeen.map(a => a.title),
        ["緊急4", "通常1", "通常2", "通常3"],
        "4th urgent item is never dropped from browser notifications",
      );
      assert.equal(collabTaskRefreshes, beforeHiddenRefreshes, "hidden poll defers collab DOM refresh");
      assert.equal(run("notifState.pendingViewRefresh"), true);
      document.hidden = false;
      for (const fn of [...listeners.visibilitychange]) fn({type: "visibilitychange", target: document});
      await new Promise(r => setImmediate(r));
      assert.equal(collabTaskRefreshes, beforeHiddenRefreshes + 1, "returning to visible refreshes the open collab tab");

      const stack = document.getElementById("notif-toasts");
      const arrivals = Array.from({length: 4}, (_, index) => ({
        notification_id: index + 61, severity: "urgent", title: "緊急" + (index + 1), category: "mcs_urgent",
        snoozed_due: true, snoozed_until: 1800000000,
      }));
      const old = {api: sandbox.api, hcPost: sandbox.hcPost, openNotifDrawer: sandbox.openNotifDrawer,
        refreshVisibleNotifViews: sandbox.refreshVisibleNotifViews};
      const previousDrawer = run("notifState"), savedDrawer = {...previousDrawer};
      const receipts = [];
      let opened = 0;
      try {
        sandbox.api = async kind => kind === "hc/notifications.poll"
          ? {latest_id: 64, unread_total: 4, unread_urgent: 4, new_items: arrivals}
          : {items: [], counts: {}};
        sandbox.hcPost = async (op, body) => {receipts.push([op, Array.from(body.notification_ids)]);};
        sandbox.openNotifDrawer = () => {opened++;};
        sandbox.refreshVisibleNotifViews = () => {};
        await run("pollNotifications({force: true})");
        assert.deepEqual(receipts, [["notification.snooze-ack", [61, 62, 63, 64]]]);
        assert.equal(stack.children.length, 3);
        assert.doesNotMatch(content(stack), /緊急4/);
        const more = findBtn(stack, "ほか1件・すべての通知へ");
        assert.ok(more);
        Object.assign(previousDrawer, {drawerFilter: "bookmarked", query: "合成の検索"});
        more.onclick();
        assert.equal(opened, 1);
        assert.equal(previousDrawer.drawerFilter, "all");
        assert.equal(previousDrawer.query, "");
        assert.equal(receipts.length, 1, "the overview never marks individual notifications as read");
        stack.replaceChildren();
        sandbox.api = async () => ({latest_id: 68, unread_total: 4, unread_urgent: 3, quiet_active: true,
          new_items: arrivals.map((item, index) => ({...item, notification_id: index + 65,
            severity: index === 3 ? "normal" : "urgent"}))});
        await run("pollNotifications({force: true})");
        assert.equal(stack.children.length, 3);
        assert.doesNotMatch(content(stack), /ほか1件|緊急4/, "quiet notifications stay out of the count");
      } finally {
        Object.assign(sandbox, old);
        Object.assign(previousDrawer, savedDrawer);
        stack.replaceChildren();
      }
      const claimed = {task_id: 321, status: "in_progress", version: 2, assignee_staff_id: 1};
      for (const wrong of [null, {task_id: 999}, {status: "open"}, {version: 1}, {assignee_staff_id: 3}]) {
        let updates = 0;
        const quickCard = run("buildNotificationCard")({notification_id: 70, recipient_staff_id: 1,
          category: "task_assigned", severity: "important", title: "未割当タスク", entity_type: "tenant_task",
          entity_id: 321, quick_task: {task_id: 321, version: 1, status: "open", assignee_staff_id: null,
          checklist_total: 0}, read: false}, {onChanged: () => {updates++;}});
        panelView.append(quickCard);
        const quickStartBtn = findBtn(quickCard, "着手");
        try {
          run("hc.actor = 2");
          await checkCollabAction(() => quickStartBtn.onclick());
          assert.equal(updates, 0, "an earlier operator's visible button is inert");
          run("hc.actor = 1");
          await checkCollabAction(() => quickStartBtn.onclick(), {
            op: "task.update", body: {task_id: 321, notification_id: 70,
              values: {status: "in_progress", version: 1, assignee_staff_id: 1}},
            receipt: {record: {...claimed, ...wrong}}, outcome: wrong ? "rejected" : "saved", poll: !wrong,
            checkView() {
              assert.equal(updates, wrong ? 0 : 1);
              const status = quickCard.querySelector(".notif-item-status");
              if (wrong) {
                assert.match(content(status), /保存結果を確認できません/);
                assert.ok(findBtn(status, "再読み込み"));
                assert.equal(quickStartBtn.disabled, true);
              } else assert.equal(content(status).trim(), "");
            },
          });
          if (wrong) {
            await checkCollabAction(() => quickStartBtn.onclick());
            assert.equal(updates, 0);
          }
        } finally {
          run("hc.actor = 1");
          quickCard.remove();
        }
      }

      const checklistCard = run(`buildNotificationCard({notification_id: 71, recipient_staff_id: 1,
        category: "task_assigned", title: "手順あり", entity_type: "tenant_task", entity_id: 322,
        quick_task: {task_id: 322, version: 4, status: "in_progress", checklist_total: 1}})`);
      assert.equal(findBtn(checklistCard, "完了"), undefined);
      assert.ok(findBtn(checklistCard, "手順 1件"));
      assert.throws(() => run('notificationRows({items:[{notification_id:1, recipient_staff_id:2}]}, 1)'), /宛先/);
      const alertLabel = (category, severity) => content(run("buildNotificationCard")({
        notification_id: 86, recipient_staff_id: 1, category, severity, title: "合成のお知らせ", read: true,
      }).querySelector(".notif-item-head"));
      assert.match(alertLabel("message", "urgent"), /緊急・事業所内の連絡/);
      assert.match(alertLabel("task_assigned", "important"), /重要・タスク割当/);
      assert.equal((alertLabel("mcs_urgent", "urgent").match(/緊急/g) || []).length, 1);
      assert.equal(run('emptyNotificationMessage("unread", true)'), "条件に合う通知はありません。");
      for (const [receipt, accepted] of [
        [{updated: 1, read_at: 1800000000}, true], [{updated: 0, read_at: 1800000000}, true],
        [{updated: 1}, false], [{updated: 1, read_at: 0}, false], [{updated: -1, read_at: 1800000000}, false],
      ]) {
        let narrowed = false, refreshed = 0;
        const bulk = run("notificationReadAllButton")(() => {refreshed++;}, () => narrowed);
        panelView.append(bulk);
        try {
          await checkCollabAction(() => {
            bulk.bindPage("all", "mention", {latest_id: 90, unread_by_category: {mention: 1},
              items: [{recipient_staff_id: 1, category: "mention", notification_id: 72}]});
            run("notifState.latestId=95; notifState.listLatestId=99;");
            narrowed = true;
            return bulk.onclick();
          });
          assert.equal(refreshed, 0, "narrowing after binding disables read-all immediately");
          narrowed = false;
          await checkCollabAction(() => bulk.onclick(), {
            op: "notification.read-all", body: {up_to_id: 72, category: "mention"}, receipt,
            outcome: accepted ? "saved" : "rejected", poll: accepted, after: accepted ? [] : [["notice", "warn"]],
            checkView() {
              assert.equal(refreshed, 1, "the page is refreshed even when the receipt is rejected");
              assert.equal(bulk.disabled, true);
            },
          });
          await checkCollabAction(() => bulk.onclick());
          assert.equal(refreshed, 1, "never resend a completed or uncertain write");
          await checkCollabAction(() => {
            bulk.bindPage("all", "mention", {unread_by_category: {mention: 3}, items: []});
            return bulk.onclick();
          });
          assert.equal(refreshed, 1, "an empty page cannot mark unshown notices read");
        } finally {
          bulk.remove();
        }
      }
      {
        const summary = {latest_id: 60, unread_total: 2}, apply = run("applyPollSummary"), saved = {...run("notifState")};
        apply(1, summary);
        assert.equal(apply(1, {...summary, unread_urgent: 1}), true);
        assert.equal(apply(1, {...summary, unread_urgent: 1, bookmarked_total: 1}), true);
        assert.equal(apply(1, {...summary, unread_urgent: 1, bookmarked_total: 1}), false);
        const withdrawn = {...summary, unread_urgent: 1, bookmarked_total: 1, dismissal_revision: "withdrawn"};
        assert.equal(apply(1, withdrawn), true, "withdrawal refreshes the inbox even with unchanged counts and latest ID");
        assert.equal(apply(1, withdrawn), false, "unchanged withdrawal state does not reload the inbox");
        Object.assign(run("notifState"), saved);
        run("updateBellBadge()");
      }
      run("notifState.latestId=60; notifState.listLatestId=55;");
    } finally {
      document.hidden = prevHidden2;
      sandbox.Notification = prevNotif2;
    }

    // Bookmarking/patching a task card preserves an unsent comment draft,
    // and switching operators refreshes `patientCollabCard` and drops previous operator's private titles.
    let bmState = false;
    sandbox.hcPost = async (op) => {
      if (op === "bookmark.toggle") {
        bmState = !bmState;
        return {bookmarked: bmState};
      }
      return {ok: true};
    };
    sandbox.api = async (kind, params) => {
      if (kind === "hc/tasks" || kind === "hc/task") {
        const rec = {
          task_id: 888, title: "しおり操作対象タスク", status: "in_progress", priority: "normal",
          assignee_staff_id: 1, assignee_name: "合成太郎", created_by: 2, creator_name: "合成花子",
          checklist: [], checklist_done: 0, checklist_total: 0, comments: [], bookmarked: bmState, version: 1,
        };
        return kind === "hc/task" ? {record: rec} : {items: [rec], next_before: null, counts: {mine_open: 1, unassigned_open: 0, overdue: 0, due_today: 0}};
      }
      if (kind === "hc/patient-collab") {
        if (Number(params.actor) === 1) {
          return {patient_id: 77, tasks: [], messages: [{patient_id: 77, message_id: 901, channel: "direct",
            title: "職員1だけの秘密の個別連絡", body: "本文", author_name: "合成花子", author_staff_id: 2,
            created_at: 1800000000, acked_by_me: false, reply_count: 0}]};
        }
        return {patient_id: 77, tasks: [], messages: []};
      }
      return {items: []};
    };
    await run('setScreen("collab", {section: "tasks"})');
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    const tCardBefore = panelView.querySelector(".collab-task-card");
    tCardBefore.querySelector(".collab-reply-form").querySelector("textarea").value = "しおり前後で保持される経過メモ";
    const bmBtn = findBtn(tCardBefore, "しおり");
    await bmBtn.onclick();
    await new Promise(r => setImmediate(r));
    const tCardAfter = panelView.querySelector(".collab-task-card");
    assert.equal(
      tCardAfter.querySelector(".collab-reply-form").querySelector("textarea").value,
      "しおり前後で保持される経過メモ",
      "replacing a task card preserves unsent progress comment draft",
    );

    // Typing a second task comment draft while the first comment POST is still in-flight preserves the newer draft
    let resolveCommentPost = null;
    sandbox.hcPost = (op) => {
      if (op === "task.comment") {
        return new Promise(resolve => { resolveCommentPost = () => resolve({record: {comment_id: 91}}); });
      }
      return Promise.resolve({ok: true});
    };
    const pendingCommentForm = tCardAfter.querySelector(".collab-reply-form");
    const pendingCommentTa = pendingCommentForm.querySelector("textarea");
    pendingCommentTa.value = "送信する1件目のメモ";
    const submitPromise = pendingCommentForm.onsubmit({preventDefault() {}});
    pendingCommentTa.value = "送信待ち中に書き始めた2件目のメモ";
    resolveCommentPost();
    await submitPromise;
    assert.equal(
      panelView.querySelector(".collab-task-card").querySelector(".collab-reply-form").querySelector("textarea").value,
      "送信待ち中に書き始めた2件目のメモ",
      "newer draft typed while task.comment POST was pending is preserved",
    );

    // A bulk change is confirmed on the list of tasks it covers, with the tasks whose steps are not done counted and a
    // required check for them (the server completes them regardless). Assignee and due date changes are confirmed too.
    // After the change the list is read again and focus returns next to the last changed row.
    {
      const bulkTask = (task_id, title, done, total) => ({task_id, title, status: "open", priority: "normal",
        assignee_staff_id: 1, assignee_name: "合成太郎", created_by: 2, creator_name: "合成花子",
        checklist: [], checklist_done: done, checklist_total: total, comments: [], version: 1});
      let bulkRows = [bulkTask(31, "合成の手順残りタスク", 1, 3), bulkTask(32, "合成の手順なしタスク", 0, 0),
        bulkTask(33, "合成の次のタスク", 0, 0), bulkTask(34, "合成の手順不明", null, null)];
      const posted = [], reviews = [];
      const savedReview = sandbox.reviewAction, savedPost = sandbox.hcPost, savedApi = sandbox.api;
      const savedChanged = sandbox.collabChanged;
      sandbox.api = async kind => kind === "hc/tasks"
        ? {items: bulkRows, bulk_limit: 2, next_before: null, counts: {mine_open: bulkRows.length, unassigned_open: 0, overdue: 0, due_today: 0}}
        : {items: []};
      sandbox.hcPost = async (op, body) => {posted.push([op, body]); return {ok: true};};
      try {
        await run('setScreen("collab", {section: "tasks"})');
        await tick(); await tick();
        const pick = title => {
          const box = panelView.querySelectorAll(".feed-row-check").find(node => node["aria-label"] === `一括操作で選択: ${title}`);
          box.checked = true; box.onchange();
          return box;
        };
        pick("合成の手順残りタスク"); pick("合成の手順なしタスク");
        const choices = panelView.querySelectorAll(".feed-row-check");
        const options = panelView.querySelector(".feed-bulk-options");
        assert.ok(!options.open && choices[2].disabled && choices[3].disabled);
        assert.equal(findBtn(options, "読み込んだ4件を選択").hidden, true);
        assert.match(content(options), /2件選択中.*上限/s);
        panelView.querySelector(".feed-row").focus();
        await run("collabState.reloadList({background: true})");
        assert.equal(panelView.querySelector(".feed-row-check"), choices[0], "a background refresh must preserve the selection");
        assert.ok(choices[0].checked && choices[1].checked);
        choices[2].checked = true;
        choices[2].onchange();
        assert.equal(choices[2].checked, false);
        await run("collabState.reloadList({background: true})");
        findBtn(panelView, "選択解除").onclick();
        await tick();
        const refreshed = panelView.querySelectorAll(".feed-row-check");
        assert.notEqual(refreshed[0], choices[0], "clearing the selection replays the pending refresh");
        assert.ok(refreshed.every(box => !box.checked && !box.disabled));
        assert.equal(document.activeElement, refreshed[0]);
        pick("合成の手順残りタスク");
        sandbox.reviewAction = async options => {reviews.push(options); return false;};
        const unavailable = pick("合成の手順不明");
        assert.match(content(panelView), /手順を読めないタスクが1件/);
        assert.equal(findBtn(panelView, "まとめて完了").disabled, true);
        await findBtn(panelView, "まとめて完了").onclick();
        assert.equal(reviews.length, 0);
        assert.equal(posted.length, 0);
        panelView.querySelectorAll(".feed-row").find(row => content(row).includes("合成の手順不明")).onclick();
        const badCard = panelView.querySelector(".collab-task-card");
        assert.match(content(badCard), /手順を読み込めませんでした/);
        assert.ok(findBtn(badCard, "もう一度読み込む") && findBtn(badCard, "着手する"));
        assert.ok(!findBtn(badCard, "完了にする") && !badCard.querySelector(".collab-check-add"));
        const taskApi = sandbox.api;
        const retry = findBtn(badCard, "もう一度読み込む");
        sandbox.api = async () => {throw new Error("合成の通信エラー");};
        await retry.onclick();
        assert.match(content(badCard), /手順を再取得できません/);
        assert.ok(document.activeElement === retry);
        let releaseRead;
        sandbox.api = () => new Promise(resolve => {releaseRead = resolve;});
        const waiting = retry.onclick();
        const otherControl = findBtn(badCard, "編集");
        otherControl.focus();
        const recovered = {record: bulkTask(34, "合成の手順不明", 0, 0)};
        releaseRead(recovered);
        await waiting;
        assert.ok(document.activeElement === otherControl && badCard.isConnected);
        sandbox.api = async () => recovered;
        await retry.onclick();
        assert.match(content(document.activeElement), /手順は登録されていません/);
        assert.ok(findBtn(panelView.querySelector(".collab-task-card"), "完了にする"));
        assert.equal(findBtn(panelView, "まとめて完了").disabled, false);
        sandbox.api = taskApi;
        panelView.querySelector(".feed-back").onclick();
        unavailable.checked = false; unavailable.onchange();
        assert.equal(findBtn(panelView, "まとめて完了").disabled, false);
        pick("合成の手順なしタスク");
        await findBtn(panelView, "まとめて完了").onclick();
        let review = reviews.at(-1);
        assert.match(JSON.stringify(review.fields), /対象.*2件.*手順が未完了のタスク.*1件/);
        assert.match(content(review.controls[0]), /合成の手順残りタスク　担当: 合成太郎[\s\S]*合成の手順なしタスク/);
        const check = review.controls.at(-1);
        assert.match(content(check), /手順が終わっていないタスクも完了にすること/);
        assert.equal(check.children[0].required, true, "completing unfinished steps needs an explicit check");
        assert.equal(posted.length, 0, "a cancelled review sends nothing");
        const due = panelView.querySelectorAll("input").find(node => node["aria-label"] === "選択したタスクの期限日を一括変更");
        due.value = "2026-12-24"; due.oninput();
        await findBtn(panelView, "期限を変更").onclick();
        review = reviews.at(-1);
        assert.match(JSON.stringify(review.fields), /対象.*2件.*変更後の期限/);
        assert.match(content(review.controls[0]), /合成の手順残りタスク/);
        assert.equal(review.controls.length, 1, "a due date change has no step check");
        const who = panelView.querySelectorAll("select").find(node => node["aria-label"] === "選択したタスクの担当を一括変更");
        who.value = "none"; who.onchange();
        await findBtn(panelView, "担当を適用").onclick();
        assert.match(JSON.stringify(reviews.at(-1).fields), /変更後の担当.*未割当/);
        assert.equal(posted.length, 0);
        sandbox.reviewAction = async options => {reviews.push(options); return true;};
        // the list read after the change no longer has the two completed tasks
        sandbox.hcPost = async (op, body) => {posted.push([op, body]); bulkRows = [bulkRows[2]]; return {ok: true};};
        await findBtn(panelView, "まとめて完了").onclick();
        await tick(); await tick();
        assert.deepEqual(JSON.parse(JSON.stringify(posted.at(-1))),
          ["task.bulk-update", {items: [{task_id: 31, version: 1}, {task_id: 32, version: 1}], values: {status: "done"}}]);
        assert.match(content(document.activeElement), /合成の次のタスク/, "focus returns to the row after the last changed one");

        let finishBulk, changes = 0;
        sandbox.collabChanged = () => {changes++;};
        sandbox.hcPost = () => new Promise(resolve => {finishBulk = resolve;});
        pick("合成の次のタスク");
        const pendingBulk = findBtn(panelView, "まとめて完了").onclick();
        await tick();
        await run('setScreen("collab", {section: "messages"})');
        const messagesFeed = panelView.querySelector(".collab-list");
        assert.ok(messagesFeed && !panelView.querySelector(".feed-row-check"));
        assert.equal(changes, 0, "a pending bulk update does not signal a change");
        finishBulk({ok: true});
        await pendingBulk;
        assert.equal(changes, 1, "a successful bulk update signals a change after leaving the task list");
        assert.equal(panelView.querySelector(".collab-list"), messagesFeed, "the old response leaves the new feed mounted");

        // Finishing a checked item from its detail card can also clear the selection.
        bulkRows = [bulkTask(34, "合成の個別完了", 0, 0), bulkTask(35, "合成の次の個別完了", 0, 0),
          bulkTask(36, "合成の未処理", 0, 0)];
        const listApi = sandbox.api;
        let backgroundReads = 0;
        sandbox.api = async (kind, params) => {
          if (kind === "hc/tasks" && !params.overview) backgroundReads++;
          return listApi(kind, params);
        };
        await run('setScreen("collab", {section: "tasks"})');
        await tick();
        backgroundReads = 0;
        pick("合成の個別完了");
        pick("合成の次の個別完了");
        await run("collabState.reloadList({background: true})");
        assert.equal(backgroundReads, 0);
        sandbox.hcPost = async (op, body) => {
          assert.equal(op, "task.update");
          assert.equal(body.task_id, bulkRows[0].task_id);
          assert.equal(body.values.status, "done");
          const completed = bulkRows.shift();
          if (completed.task_id === 34) bulkRows.push(bulkTask(37, "合成の新着", 0, 0));
          return {record: {...completed, status: "done", version: 2}};
        };
        await findBtn(panelView.querySelector(".collab-task-card"), "完了にする").onclick();
        await tick();
        assert.equal(backgroundReads, 0, "another checked item still defers list updates");
        assert.ok(panelView.querySelector(".feed-row-check").checked);
        await findBtn(panelView.querySelector(".collab-task-card"), "完了にする").onclick();
        await tick();
        assert.ok(panelView.querySelector(".collab-bulk-bar").hidden);
        assert.equal(backgroundReads, 1, "removing the last checked row replays a deferred refresh once");
        assert.match(content(panelView.querySelector(".collab-list")), /合成の新着/);
      } finally {
        sandbox.reviewAction = savedReview; sandbox.hcPost = savedPost; sandbox.api = savedApi;
        sandbox.collabChanged = savedChanged;
      }
    }

    const pWidget = run('patientCollabCard({patient_id: 77, name: "合成患者"}, () => true)');
    await new Promise(r => setImmediate(r));
    assert.ok(pWidget.classList.contains("actor-restricted"));
    assert.match(content(pWidget), /職員1だけの秘密の個別連絡/);
    run("hc.actor = 2");
    pWidget.refreshActor();
    assert.doesNotMatch(content(pWidget), /職員1だけの秘密の個別連絡/, "previous operator contents clear immediately on switch");
    await new Promise(r => setImmediate(r));
    assert.match(content(pWidget), /事業所内連絡・未完了タスクなし/);
    run("hc.actor = 1");

    // A mismatched patient must never appear in either summary or scoped feed.
    const previousBriefAPI = sandbox.api;
    const previousBriefPost = sandbox.hcPost;
    let badPatient = true, posted = 0;
    const sample = {...baseMsg, patient_id: 77, patient_name: "同名", author_staff_id: 2, message_id: 991};
    const checked = {task_id: 497, patient_id: 77, title: "手順を確認", status: "open",
      priority: "normal", version: 1, checklist_total: 2, assignee_staff_id: 1, assignee_name: "合成太郎"};
    let listPatient;
    sandbox.api = async (route, params) => {
      if (route === "hc/patient-collab") return {patient_id: 77, more_tasks: true, tasks: [checked],
        messages: [badPatient ? {...sample, patient_id: 78} : sample]};
      if (route === "hc/messages") {
        listPatient = params.patient;
        return {items: [badPatient ? {...sample, patient_id: 78} : sample], active_staff_count: 2};
      }
      return previousBriefAPI(route, params);
    };
    sandbox.hcPost = async (op, body, options) => {
      posted++;
      assert.equal(op, "message.ack");
      const record = {message_id: 991, staff_id: 1, acked_at: 1800000000};
      assert.equal(body.message_id, record.message_id);
      assert.ok(options.verify({record}));
      for (const wrong of [{message_id: 992}, {staff_id: 2}, {acked_at: null}]) {
        assert.equal(options.verify({record: {...record, ...wrong}}), false);
      }
      throw Object.assign(new Error("保存結果が不明です"), {code: "outcome_unknown"});
    };
    pWidget.refreshActor();
    await new Promise(r => setImmediate(r));
    assert.ok(pWidget.querySelector(".read-problem"));
    assert.equal(pWidget.querySelector(".brief-row"), null);
    badPatient = false;
    pWidget.refreshActor();
    await new Promise(r => setImmediate(r));
    const summaryRows = pWidget.querySelectorAll(".brief-row");
    assert.equal(summaryRows.length, 2);
    assert.match(content(pWidget), /手順 2件/);
    assert.doesNotMatch(content(pWidget), /undefined/);
    assert.equal(summaryRows[1].querySelector(".brief-action"), null, "a checklist opens before completion");
    const confirmBtn = summaryRows[0].querySelector(".brief-action");
    await confirmBtn.onclick();
    await confirmBtn.onclick();
    assert.equal(posted, 1, "an unknown result requires a read instead of another write");
    assert.equal(confirmBtn.disabled, true);
    assert.match(content(summaryRows[0]), /保存結果が不明です[\s\S]*再読み込み/);
    badPatient = true;
    await summaryRows[0].querySelector(".feed-row").onclick();
    await new Promise(r => setImmediate(r));
    assert.equal(listPatient, 77);
    assert.ok(panelView.querySelector(".feed-scope"));
    assert.equal(panelView.querySelector(".feed-row"), null);
    assert.match(content(panelView), /一覧の患者を照合できませんでした/);
    badPatient = false;
    await panelView.querySelector(".feed-notice").querySelector("button").onclick();
    await new Promise(r => setImmediate(r));
    assert.ok(panelView.querySelector(".feed-row"));
    panelView.querySelector(".feed-scope").onclick();
    await new Promise(r => setImmediate(r));
    assert.equal(listPatient, undefined);
    assert.equal(panelView.querySelector(".feed-scope"), null);
    assert.equal(document.activeElement.getAttribute("role"), "tab", "removing the patient filter keeps a keyboard stop");
    assert.equal(document.activeElement.getAttribute("aria-selected"), "true");
    sandbox.api = previousBriefAPI;
    sandbox.hcPost = previousBriefPost;

    // An initial-load poll-sync from a newly opened sibling tab (`isInitial: true`) must NOT advance
    // an already-initialized tab's delivery cursor, and instead triggers delivery from the existing cursor.
    const prevBC2 = sandbox.BroadcastChannel;
    let forcedAfterId = null;
    try {
      sandbox.BroadcastChannel = class {
        constructor(name) { this.name = name; this.onmessage = null; }
        postMessage() {}
      };
      sandbox.api = async (kind, params) => {
        if (kind === "hc/notifications.poll") {
          forcedAfterId = Number(params.after_id);
          return {
            latest_id: 75, unread_total: 1, unread_urgent: 1, snoozed_total: 0, bookmarked_total: 0,
            new_items: forcedAfterId === 70
              ? [{notification_id: 75, category: "mention", severity: "urgent", title: "新タブ起動中に届いた緊急通知"}]
              : [],
          };
        }
        return {items: []};
      };
      run("notifState.channel = null; notifState.initialized = true; notifState.actor = 1; notifState.latestId = 70; startNotificationCenter();");
      await new Promise(r => setImmediate(r));
      // Reset cursor back to 70 after startNotificationCenter's own initial force-poll, then simulate sibling's initial broadcast
      run("notifState.latestId = 70;");
      forcedAfterId = null;
      run('notifState.channel.onmessage({data: {kind: "poll-sync", actor: 1, isInitial: true, hasNewAlerts: false, summary: {latest_id: 75, unread_total: 1, unread_urgent: 1, snoozed_total: 0, bookmarked_total: 0}}})');
      await new Promise(r => setImmediate(r));
      assert.equal(forcedAfterId, 70, "initialized tab keeps cursor 70 and delivers unseen notification 75");
      assert.equal(run("notifState.latestId"), 75);

      // 1) Newer composer text typed while message.create POST is pending is preserved,
      // 2) Pinning/reordering messages preserves unsent reply drafts across list rebuilds,
      // 3) Clearing the last visible unread notification card while `next_before` exists reloads the remaining unread page.
      let resolveMsgCreate = null;
      let pinnedFlag = false;
      sandbox.hcPost = (op) => {
        if (op === "message.create") {
          return new Promise(resolve => {
            resolveMsgCreate = () => resolve({record: {message_id: 702, channel: "general", title: "送信済み", body: "1通目"}});
          });
        }
        if (op === "message.pin") {
          pinnedFlag = true;
          return Promise.resolve({message_id: 701, pinned: true});
        }
        if (op === "notification.read") {
          return Promise.resolve({ok: true});
        }
        return Promise.resolve({ok: true});
      };
      let unreadPageCalls = 0;
      const stampedReply = id => ({...baseMsg, message_id: id, parent_id: 701,
        reactions: [{kind: "thanks", count: 1, mine: false, actors: ["合成花子"]}]});
      const replies = [stampedReply(703)];
      sandbox.api = async (kind) => {
        if (kind === "hc/messages") {
          return {
            items: [{
              ...baseMsg, message_id: 701, pinned: pinnedFlag,
              title: "ピン留め並び替え対象連絡", body: "本文", replies,
            }],
            next_before: null, active_staff_count: 2,
          };
        }
        if (kind === "hc/notifications") {
          unreadPageCalls += 1;
          if (unreadPageCalls === 1) {
            return {
              items: [{notification_id: 81, recipient_staff_id: 1, category: "message", severity: "normal", title: "1ページ目最後の未読", read: false}],
              next_before: 80, unread_total: 2, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, latest_id: 81,
            };
          }
          return {
            items: [{notification_id: 79, recipient_staff_id: 1, category: "message", severity: "normal", title: "次ページから補充された未読", read: false}],
            next_before: null, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, latest_id: 81,
          };
        }
        if (kind === "hc/notifications.poll") {
          return {latest_id: 81, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, new_items: []};
        }
        return {items: []};
      };
      await run('setScreen("collab", {section: "messages"})');
      await new Promise(r => setImmediate(r));
      await new Promise(r => setImmediate(r));
      const msgComp = panelView.querySelector(".collab-composer");
      msgComp.open = true;
      const msgCompForm = msgComp.querySelector("form");
      const msgCompBody = msgComp.querySelector("textarea");
      msgCompBody.value = "送信中の1通目";
      msgCompBody.listeners.input({});
      const pendingMsgSend = msgCompForm.onsubmit({preventDefault() {}});
      msgCompBody.value = "送信待ち中に書き始めた次の連絡";
      msgCompBody.listeners.input({});
      resolveMsgCreate();
      await pendingMsgSend;
      await new Promise(r => setImmediate(r));
      assert.equal(msgCompBody.value, "送信待ち中に書き始めた次の連絡", "newer composer draft typed during pending POST is preserved");
      assert.equal(collabState_draftBody(run), "送信待ち中に書き始めた次の連絡");

      const stampLists = () => panelView.querySelectorAll(".collab-reaction-people");
      stampLists()[0].open = true;
      stampLists()[0].querySelector("summary").focus();
      // A newer reply is listed first and moves the open one down.
      replies.push(stampedReply(704));
      await run("collabState.reloadList()");
      assert.deepEqual(stampLists().map(people => people.open), [false, true]);
      assert.equal(document.activeElement, stampLists()[1].querySelector("summary"));
      replies.push(stampedReply(705));
      await run("collabState.reloadList({background: true})");
      assert.equal(stampLists().length, 2, "keep names stable while reading a reply");
      const thread = panelView.querySelector(".collab-thread");
      thread.open = false;
      thread.dispatchEvent(new sandbox.Event("toggle"));
      await new Promise(resolve => setImmediate(resolve));
      assert.deepEqual(stampLists().map(people => people.open), [false, false, true]);
      assert.equal(panelView.querySelector(".collab-thread").open, false);
      const msgCardForPin = panelView.querySelector(".collab-msg-card");
      msgCardForPin.querySelector(".collab-reply-textarea").value = "ピン留め前後で保持される返信下書き";
      const pinBtn = findBtn(msgCardForPin, "ピン留め");
      await pinBtn.onclick();
      await new Promise(r => setImmediate(r));
      assert.equal(
        panelView.querySelector(".collab-msg-card").querySelector(".collab-reply-textarea").value,
        "ピン留め前後で保持される返信下書き",
        "pin reorder reload preserves unsent reply draft",
      );

      run("collabState.notifFilter = 'unread'; collabState.notifCategory = '';");
      await run('setScreen("collab", {section: "notifications"})');
      await new Promise(r => setImmediate(r));
      await new Promise(r => setImmediate(r));
      assert.match(content(panelView), /1ページ目最後の未読/);
      const markReadBtn = findBtn(panelView.querySelector(".notif-item"), "既読");
      await markReadBtn.onclick();
      timers.pop()?.();
      await new Promise(r => setImmediate(r));
      await new Promise(r => setImmediate(r));
      assert.match(content(panelView), /次ページから補充された未読/, "clearing page 1 loads remaining unread page instead of empty state");

      // Quick dialogs lock fields while submitting and keep newer edits if mutated before POST resolves
      let resolveQuickMsg = null;
      sandbox.hcPost = (op) => {
        if (op === "message.create") {
          return new Promise(resolve => { resolveQuickMsg = () => resolve({ok: true}); });
        }
        return Promise.resolve({ok: true});
      };
      const prevShowModal = Element.prototype.showModal;
      const prevClose = Element.prototype.close;
      Element.prototype.showModal = function() { this.open = true; };
      Element.prototype.close = function() { this.closed = true; this.open = false; this.onclose?.(); };
      try {
        run("openQuickMessageDialog({channel: 'general'})");
        const qDlg = document.body.querySelectorAll("dialog").slice(-1)[0];
        assert.ok(qDlg, "quick message dialog opened");
        const qForm = qDlg.querySelector("form");
        const qBody = qDlg.querySelector("textarea");
        qBody.value = "クイック連絡1通目";
        const qSubmit = qForm.onsubmit({preventDefault() {}});
        assert.equal(qBody.disabled, true, "quick dialog locks form fields while POST is pending");
        qBody.value = "送信中に変更された2通目の下書き";
        resolveQuickMsg();
        await qSubmit;
        assert.notEqual(qDlg.closed, true, "quick dialog stays open when newer edits exist");
        assert.equal(qBody.disabled, false);
        assert.equal(qBody.value, "送信中に変更された2通目の下書き");
        qDlg.remove();
      } finally {
        Element.prototype.showModal = prevShowModal;
        Element.prototype.close = prevClose;
      }

      // Same-ID initial sync that released a due snooze (`hasNewAlerts: true`, `latest_id === 75`) while this tab is hidden
      // marks `pendingViewRefresh` so returning to this tab refreshes the open collaboration list.
      let snoozeRefreshLoads = 0;
      const prevHidden3 = document.hidden;
      try {
        sandbox.api = async (kind) => {
          if (kind === "hc/notifications") {
            snoozeRefreshLoads += 1;
            return {items: [], next_before: null, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, latest_id: 75};
          }
          if (kind === "hc/notifications.poll") {
            return {latest_id: 75, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0, new_items: []};
          }
          return {items: []};
        };
        await run('setScreen("collab", {section: "notifications"})');
        await new Promise(r => setImmediate(r));
        await new Promise(r => setImmediate(r));
        const beforeSnoozeSync = snoozeRefreshLoads;
        document.hidden = true;
        run("notifState.pendingViewRefresh = false; notifState.latestId = 75;");
        run('notifState.channel.onmessage({data: {kind: "poll-sync", actor: 1, isInitial: true, hasNewAlerts: true, summary: {latest_id: 75, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0}}})');
        assert.equal(run("notifState.pendingViewRefresh"), true);
        document.hidden = false;
        for (const fn of [...listeners.visibilitychange]) fn({type: "visibilitychange", target: document});
        await new Promise(r => setImmediate(r));
        assert.equal(snoozeRefreshLoads, beforeSnoozeSync + 1, "returning to tab refreshes open list after sibling initial snooze release");
      } finally {
        document.hidden = prevHidden3;
      }
    } finally {
      sandbox.BroadcastChannel = prevBC2;
      run("notifState.channel = null;");
    }

    // Composer stays bound to the active operator's draft after sending the first message, and isolates drafts across operators
    await run('setScreen("collab", {section: "messages"})');
    await new Promise(r => setImmediate(r));
    sandbox.hcPost = async (op, {values}) => {
      assert.equal(op, "message.create");
      return {record: {message_id: 703, ...values}};
    };
    const comp2 = panelView.querySelector(".collab-composer");
    comp2.open = true;
    const compForm = comp2.querySelector("form");
    const compBody = comp2.querySelector("textarea");
    compBody.value = "1通目の連絡";
    compBody.listeners.input({});
    await compForm.onsubmit({preventDefault() {}});
    assert.equal(compBody.value, "", "a successful send clears the first draft");
    comp2.open = true;
    compBody.value = "2通目の下書き";
    compBody.listeners.input({});
    assert.equal(collabState_draftBody(run), "2通目の下書き", "second draft after send stays bound to collabState.msgDraft");
    run("hc.actor = 2");
    await run('setScreen("collab", {section: "messages"})');
    await new Promise(r => setImmediate(r));
    assert.equal(collabState_draftBody(run), "", "switching operator does not leak previous operator's draft");
    run("hc.actor = 1");
    await run('setScreen("collab", {section: "messages"})');
    await new Promise(r => setImmediate(r));
    assert.equal(collabState_draftBody(run), "2通目の下書き", "returning to original operator restores their draft");

    // 5. Background polling respects browserNotify + Notification.permission, and loopback mode still polls when navigator.onLine === false
    let bgPolls = 0;
    sandbox.api = async (kind) => {
      if (kind === "hc/notifications.poll") {
        bgPolls += 1;
        return {latest_id: 1, unread_total: 1, unread_urgent: 0, snoozed_total: 0, bookmarked_total: 0,
          browser_notify: true, new_items: []};
      }
      return {items: []};
    };
    const prevHidden = document.hidden;
    const prevNotif = sandbox.Notification;
    const prevNav = sandbox.navigator;
    try {
      document.hidden = true;
      sandbox.Notification = {permission: "denied"};
      run("notifState.initialized = true; notifState.actor = 1; notifState.lastSyncedAt = 0; notifState.browserNotify = false;");
      await run("pollNotifications()");
      assert.equal(bgPolls, 0, "hidden tab without OS notifications skips polling to save battery");
      run("notifState.browserNotify = true; notifState.lastSyncedAt = 0;");
      await run("pollNotifications()");
      assert.equal(bgPolls, 0, "hidden tab with OS permission denied does not swallow due snoozes");
      {
        const saved = {api: sandbox.api, hcPost: sandbox.hcPost, showNotifToast: sandbox.showNotifToast};
        const polls = [], alerts = [], acknowledgments = [];
        try {
          sandbox.showNotifToast = item => alerts.push(item.notification_id);
          sandbox.hcPost = async (op, body) => acknowledgments.push([op, ...body.notification_ids]);
          sandbox.api = async (kind, params) => {
            if (kind !== "hc/notifications.poll") return {items: []};
            polls.push({...params});
            return {latest_id: 42, unread_total: 2, unread_urgent: 1, browser_notify: true,
              new_items: params.initial || params.after_id >= 42 ? [] : [{notification_id: 42, severity: "urgent"},
                {notification_id: 30, severity: "normal", snoozed_due: true, snoozed_until: 100}]};
          };
          run("notifState.latestId = 41");
          await run("pollNotifications({bgBadge: true})");
          assert.deepEqual(polls, [{actor: 1, after_id: 41, bg: "1", initial: "1"}]);
          assert.equal(run("notifState.latestId"), 41);
          assert.equal(run("notifState.unreadTotal"), 2);
          assert.equal(run("notifState.unreadUrgent"), 1);
          assert.deepEqual(alerts, []);
          assert.deepEqual(acknowledgments, []);
          document.hidden = false;
          await run("pollNotifications({force: true})");
          assert.deepEqual(polls[1], {actor: 1, after_id: 41});
          assert.deepEqual(alerts, [42, 30]);
          assert.deepEqual(acknowledgments, [["notification.snooze-ack", 30]]);
          assert.equal(run("notifState.latestId"), 42);
          document.hidden = true;
          sandbox.Notification = {permission: "granted"};
          await run("pollNotifications({force: true, bgBadge: true})");
          assert.deepEqual(polls[2], {actor: 1, after_id: 42}, "OS alerts still request new items");
        } finally {
          Object.assign(sandbox, saved);
          run("notifState.lastSyncedAt = 0");
        }
      }
      sandbox.Notification = {permission: "granted"};
      await run("pollNotifications()");
      assert.equal(bgPolls, 1, "hidden tab with OS notifications granted keeps polling");
      document.hidden = false;
      sandbox.navigator = {onLine: false};
      run("hc.resident = false; notifState.lastSyncedAt = 0;");
      await run("pollNotifications()");
      assert.equal(bgPolls, 2, "local loopback mode continues polling even when browser reports offline");
    } finally {
      document.hidden = prevHidden;
      sandbox.Notification = prevNotif;
      sandbox.navigator = prevNav;
    }

    // The inbox must retire its page before the debounced search starts, including during IME input.
    const queries = [], writes = [];
    sandbox.hcPost = async op => {writes.push(op);};
    sandbox.api = async (kind, params) => {
      if (kind !== "hc/notifications") return {new_items: []};
      queries.push([params.actor, params.q]);
      return {items: [{notification_id: 85, recipient_staff_id: params.actor, category: "message",
        severity: "normal", title: "合成の通知", read: false}], next_before: 84, unread_total: 2};
    };
    await run('setScreen("collab", {section: "notifications"})');
    await tick();
    const search = panelView.querySelector(".collab-search-form").querySelector("input");
    const readAll = panelView.querySelector(".notif-bulk");
    assert.equal(readAll.disabled, false);
    search.value = "合成";
    search.listeners.input({});
    await readAll.onclick();
    assert.deepEqual(writes, []);
    assert.equal(readAll.disabled, true);
    assert.equal(panelView.querySelector(".notif-item"), null);
    assert.equal(panelView.querySelector(".load-more"), null);
    run("collabState.reloadList()");
    assert.equal(queries.length, 1);
    search.value = "";
    search.listeners.input({});
    await tick();
    assert.equal(readAll.disabled, false);
    search.listeners.compositionstart();
    search.value = "合成患者";
    search.listeners.input({isComposing: true});
    assert.equal(readAll.disabled, true);
    search.listeners.compositionend();
    timers.pop()();
    search.closest("form").onsubmit({preventDefault() {}});
    await tick();
    assert.deepEqual(queries.at(-1), [1, "合成患者"]);
    const filtersInUse = panelView.querySelector(".collab-active-filters");
    assert.match(content(filtersInUse), /検索中.*1件以上/s);
    assert.doesNotMatch(content(filtersInUse), /合成患者/);
    assert.ok(readAll.hidden && readAll.disabled);
    const toolbar = panelView.querySelector(".inbox-toolbar");
    const sort = toolbar.querySelectorAll("select").find(field => field["aria-label"] === "通知の並び替え");
    sort.value = "oldest";
    sort.onchange();
    await tick();
    assert.match(content(filtersInUse), /古い順/);
    assert.match(content(panelView.querySelector(".load-more")), /続きの通知を表示/);
    findBtn(filtersInUse, "絞り込みを解除").onclick();
    await tick();
    assert.ok(filtersInUse.hidden && !readAll.hidden && !readAll.disabled);
    assert.equal(document.activeElement, search);
    search.value = "合成患者";
    search.closest("form").onsubmit({preventDefault() {}});
    await tick();
    // A polling restart preserves the operator's choices. Their successor starts with visible notifications.
    const noticeFilters = () => Array.from(run(`[collabState.notifFilter, collabState.notifCategory,
      collabState.notifSeverity, collabState.notifQuery, collabState.notifSort, notifState.drawerFilter,
      notifState.category, notifState.severity, notifState.query, notifState.sort, collabState.notifShowPrefs]`));
    run(`Object.assign(collabState, {notifShowPrefs: true, notifFilter: "dismissed", notifCategory: "task_assigned",
      notifSeverity: "urgent", notifSort: "oldest"});
      Object.assign(notifState, {drawerFilter: "bookmarked", severity: "important", query: "合成", sort: "severity"});`);
    const beforeRestart = noticeFilters();
    run("hc.readOnly = true; startNotificationCenter(); hc.readOnly = false; startNotificationCenter()");
    assert.deepEqual(noticeFilters(), beforeRestart);
    run("hc.actor = 2; startNotificationCenter()");
    assert.deepEqual(noticeFilters(), ["all", "", "", "", "newest", "unread", "", "", "", "newest", false]);
    await run('setScreen("collab", {section: "notifications"})');
    await tick();
    assert.deepEqual(queries.at(-1), [2, undefined]);
    assert.equal(panelView.querySelector(".collab-search-form").querySelector("input").value, "");

    // A poll while the IME temporarily clears the search must not restore an unfiltered read-all.
    {
      const drawer = document.getElementById("notif-drawer");
      run("notifState.open = true; notifState.query = '合成'; renderNotifDrawer()");
      await tick();
      const input = drawer.querySelector(".notif-drawer-search"), start = queries.length;
      const tools = drawer.querySelector(".notif-filter-tools");
      assert.ok(!tools.open);
      assert.match(content(tools.querySelector("summary")), /検索中/);
      tools.open = true;
      input.listeners.compositionstart?.();
      input.value = "";
      input.listeners.input({isComposing: true});
      await run("loadNotifDrawer()");
      assert.equal(queries.length, start, "a poll never reads unfinished text");
      assert.equal(drawer.querySelector(".notif-bulk").disabled, true);
      input.value = "合成確定";
      input.listeners.compositionend();
      timers.pop()?.(); await tick();
      assert.deepEqual(queries.at(-1), [2, "合成確定"]);
      const beforeClear = run("notifState.drawerFilter");
      findBtn(tools, "条件を解除").onclick();
      await tick();
      assert.equal(run("notifState.drawerFilter"), beforeClear);
      assert.equal(input.value, "");
      assert.equal(tools.open, false);
      assert.equal(document.activeElement, tools.querySelector("summary"));
      run("closeNotifDrawer()");
    }
    // The drawer owns one read. Even a server that answers after cancellation cannot replace a newer list.
    {
      const previousApi = sandbox.api, controller = sandbox.AbortController;
      const drawer = document.getElementById("notif-drawer"), reads = [];
      const page = id => ({items: [{notification_id: id, recipient_staff_id: 2, category: "message",
        severity: "normal", title: "合成の通知" + id, read: false}], next_before: id - 1, unread_total: 2});
      const next = (kind = "hc/notifications") => {
        const read = reads.shift();
        assert.equal(read.kind, kind);
        assert.equal(read.signal.aborted, false);
        return read;
      };
      try {
        sandbox.AbortController = AbortController;
        sandbox.api = (kind, params, {signal} = {}) => new Promise((resolve, reject) =>
          reads.push({kind, params, signal, resolve, reject}));
        run("openNotifDrawer()");
        const first = next(), input = drawer.querySelector(".notif-drawer-search");
        input.listeners.compositionstart();
        assert.ok(first.signal.aborted, "cancel immediately, before the next query");
        assert.equal(reads.length, 0);
        input.listeners.compositionend();
        const stale = next();
        const reload = run("loadNotifDrawer()");
        assert.ok(stale.signal.aborted);
        next().resolve(page(75));
        await reload;
        first.reject(new Error("合成の失敗"));
        stale.resolve(page(76));
        await tick();
        assert.equal(drawer.querySelector(".notif-item").dataset.notificationId, "75");
        const more = drawer.querySelector(".load-more"), watchers = listeners.focusin?.length || 0;
        more.focus();
        const loading = more.onclick(), append = next();
        assert.equal(append.params.before, 74);
        append.signal.addEventListener("abort", () => append.reject(append.signal.reason), {once: true});
        run("closeNotifDrawer()");
        assert.ok(append.signal.aborted);
        await loading;
        assert.equal(listeners.focusin.length, watchers, "the abandoned continuation releases its focus watcher");
        const stack = document.getElementById("notif-toasts");
        run('showActionToast("合成の変更", "元に戻す", () => {}, {expires: 0})');
        const undo = stack.firstChild;
        run("openNotifDrawer()");
        assert.ok(drawer.contains(stack) && !stack.inert, "visible toast actions belong to the open dialog");
        const oldList = next();
        let undone = 0;
        sandbox.showActionToast("合成の変更", "取り消し", () => {undone++;});
        const fading = stack.firstChild;
        fading.querySelector(".notif-toast-close").onclick();
        await findBtn(fading, "取り消し").onclick();
        assert.equal(undone, 0, "dismissed actions cannot run during their exit transition");
        assert.ok(fading.inert);
        fading.remove();
        findBtn(drawer, "設定").onclick();
        assert.ok(oldList.signal.aborted);
        assert.ok(stack.firstChild === undo && drawer.contains(undo));
        const prefs = next("hc/notification-prefs");
        findBtn(drawer, "一覧へ").onclick();
        assert.ok(prefs.signal.aborted);
        const reopened = next();
        run("closeNotifDrawer()");
        assert.ok(!drawer.contains(stack) && document.body.contains(undo));
        assert.equal(stack.firstChild, undo, "closing returns the same action without restarting its timer");
        undo.remove();
        assert.ok(reopened.signal.aborted);
        oldList.resolve(page(73)); prefs.resolve({}); reopened.resolve(page(72));
        await tick();
        assert.equal(run("notifState.items.length"), 0);
        assert.equal(drawer.children.length, 0);
        assert.equal(reads.length, 0);
      } finally {
        run("closeNotifDrawer()");
        sandbox.api = previousApi; sandbox.AbortController = controller;
      }
    }
    // A refresh retires the old cursor immediately, even while keeping the cards visible.
    {
      const oldMore = panelView.querySelector(".load-more");
      assert.ok(oldMore);
      const updating = run("collabState.reloadList()");
      assert.equal(panelView.querySelector(".load-more"), null);
      await updating;
      assert.ok(panelView.querySelector(".load-more"));
    }
    // Polling an expanded list must reload the range behind its new first page. Both
    // surfaces keep their own cursor and reject a mismatched recipient on a later page.
    {
      const previousApi = sandbox.api;
      const fresh = id => ({notification_id: id, recipient_staff_id: 2, category: "message",
        severity: "normal", title: "合成の通知" + id, read: false});
      // A one-row continuation may contain only a new, lower-priority notice.
      // Continue to the previous boundary without scanning older informational items.
      {
        const previous = [{...fresh(90), severity: "urgent"}, {...fresh(89), severity: "important"}, fresh(88)];
        const older = Array.from({length: 12}, (_, i) => ({...fresh(80 - i), severity: "info"}));
        const request = run("notificationPage");
        const load = async items => {
          let requests = 0;
          sandbox.api = async (path, {before, limit}) => {
            requests++;
            const start = Number(before || 0), end = start + limit;
            return {items: items.slice(start, end), next_before: end < items.length ? String(end) : null};
          };
          const page = await request({notificationExpanded: true}, {actor: 2, mode: "all", sort: "severity",
            previous, current: () => true, query: "", limit: 2});
          return [Array.from(page.items, item => item.notification_id), requests];
        };
        const first = [...previous.slice(0, 2), fresh(99)];
        const [ids, requests] = await load([...first, previous[2], ...older]);
        assert.deepEqual(ids, [90, 89, 99, 88]);
        assert.equal(requests, 3);
        const [removed, reads] = await load([...first, ...older]);
        assert.deepEqual(removed, [90, 89, 99, 80]);
        assert.equal(reads, 3, "a removed tail must not load the entire history");
        const burst = Array.from({length: 35}, (_, i) => fresh(150 - i));
        const [expanded, length] = await load([...previous.slice(0, 2), ...burst, previous[2], ...older]);
        assert.equal(expanded.indexOf(88), 37);
        assert.ok(length < 10, "a burst should not require one request per new notice");
        await assert.rejects(load([previous[1], previous[0], previous[2]]), /並び順/);
      }
      for (const drawer of [false, true]) {
        const notices = [85, 84, 83, 82, 81, 80, 79].map(fresh);
        let invalid = false;
        sandbox.api = async (path, params) => {
          if (path !== "hc/notifications") return previousApi(path, params);
          assert.equal(params.actor, 2);
          const start = Number(params.before || 0), end = start + Math.min(params.limit, 2);
          const page = notices.slice(start, end);
          if (start && invalid) page[0] = {...page[0], recipient_staff_id: 1};
          return {items: page, next_before: end < notices.length ? String(end) : null, unread_total: 5};
        };
        const root = drawer ? document.getElementById("notif-drawer") : panelView;
        const reload = () => run(drawer ? "loadNotifDrawer()" : "collabState.reloadList()");
        if (drawer) {
          run("notifState.open = true; renderNotifDrawer()");
          await tick();
        } else await reload();
        const cards = () => root.querySelectorAll(".notif-item");
        await root.querySelector(".load-more").onclick();
        assert.equal(cards().length, 4);
        const original = cards()[3].querySelector(".notif-open");
        original.focus();
        notices.unshift(...[91, 90, 89, 88, 87, 86].map(fresh));
        await reload();
        assert.deepEqual(cards().map(card => card.dataset.notificationId), notices.slice(0, 10).map(item => String(item.notification_id)));
        assert.equal(document.activeElement, cards()[9].querySelector(".notif-open"));
        notices.splice(9, 1); // Delete the old tail (82) while older history is still available.
        await reload();
        assert.deepEqual(cards().map(card => card.dataset.notificationId), notices.slice(0, 10).map(item => String(item.notification_id)));
        await root.querySelector(".load-more").onclick();
        assert.equal(cards().length, 12);
        assert.equal(cards()[11].dataset.notificationId, "79");
        invalid = true;
        await reload();
        assert.equal(cards().length, 0);
        assert.ok(root.querySelector(".read-problem"));
        assert.ok(root.querySelector(".notif-bulk").disabled);
        invalid = false;
        await reload();
        assert.equal(cards().length, 12);
        if (drawer) run("closeNotifDrawer()");
        else {
          const modes = root.querySelector(".inbox-toolbar");
          findBtn(modes, "未読のみ").onclick();
          await tick();
          assert.equal(cards().length, 2, "changing filters retires the expanded range");
          findBtn(modes, "すべて").onclick();
          await tick();
          assert.equal(cards().length, 2);
        }
      }
      // The refill boundary follows the active sort, which is not always descending by ID.
      const page = run("notificationPage");
      for (const [sort, rows] of [
        ["oldest", [1, 2, 3, 4, 5, 7, 8, 9, 10, 11].map(fresh)],
        ["severity", [4, 3, 2, 1].map(id => ({...fresh(id), severity: "urgent"}))
          .concat([13, 12, 11, 10, 9, 8].map(fresh))],
      ]) {
        const previous = sort === "oldest" ? [5, 6].map(fresh) : [13, 12].map(fresh);
        let reads = 0;
        sandbox.api = async (path, params) => {
          assert.equal(path, "hc/notifications");
          assert.equal(params.sort, sort);
          reads++;
          const start = Number(params.before || 0), end = start + params.limit;
          return {items: rows.slice(start, end), next_before: end < rows.length ? String(end) : null};
        };
        const result = await page({notificationExpanded: true}, {
          actor: 2, query: "", sort, limit: 2, previous, current: () => true,
        });
        assert.deepEqual(Array.from(result.items.slice(0, 6), item => item.notification_id),
          rows.slice(0, 6).map(item => item.notification_id), "refresh reaches the prior range");
        assert.equal(reads, 3, "refresh stops on the page that reaches or passes the prior tail");
        assert.equal(result.cursor, String(result.items.length), "older history remains available");
      }
      sandbox.api = previousApi;
      await run("collabState.reloadList()");
    }
    // A list response started before marking a notice read cannot revive that notice's controls.
    {
      const previousPost = sandbox.hcPost;
      let done;
      sandbox.hcPost = () => new Promise(resolve => {done = resolve;});
      const refreshing = run("collabState.reloadList()");
      const original = panelView.querySelector(".notif-item");
      const writing = findBtn(original, "既読").onclick();
      await refreshing;
      assert.equal(panelView.querySelector(".notif-item") === original, true, "keep a pending action on its card");
      done({updated: 1, read_at: 1800000000});
      await writing;
      sandbox.hcPost = previousPost;
      await tick();
    }
    // Use the account menu's change handler. A late result and an old query belong to the first operator.
    const choose = async (id, expected = id) => {
      const select = document.getElementById("hc-actor");
      select.value = String(id);
      await select.onchange();
      await tick();
      assert.equal(run("hc.actor"), expected);
      assert.equal(String(select.value), String(expected));
    };
    const previousReview = sandbox.reviewAction;
    try {
      for (const [section, actor, next] of [["messages", 2, 1], ["tasks", 1, 2]]) {
        const row = {title: "合成の記録", priority: "normal", version: 1, ...(section === "messages"
          ? {message_id: 80, channel: "general", author_staff_id: actor, body: "合成本文", created_at: 1793491200}
          : {task_id: 81, status: "open", assignee_staff_id: actor, checklist: [], comments: []})};
        sandbox.api = async (kind, params) => ({items: kind === "hc/" + section && params.actor === actor ? [row] : [],
          counts: {}, new_items: [], next_before: null});
        await run('setScreen("collab", {section: "' + section + '"})');
        await tick();
        const card = panelView.querySelector(".feed-card");
        await findBtn(card, "編集").onclick();
        const input = card.querySelector(".collab-edit-form").querySelector("textarea");
        input.value = "合成の未保存入力";
        input.dispatchEvent(new StubEvent("input", {bubbles: true}));
        let discard = false;
        const decisions = [];
        sandbox.reviewAction = async options => {decisions.push(options.title); return discard;};
        await choose(next, actor);
        assert.equal(panelView.querySelector(".collab-edit-form").querySelector("textarea"), input);
        assert.equal(input.value, "合成の未保存入力");
        discard = true;
        await choose(next);
        assert.deepEqual(decisions, ["未保存の入力があります", "未保存の入力があります"]);
        assert.ok(!panelView.querySelectorAll("textarea").includes(input));
        assert.equal(panelView.querySelector(".collab-edit-form"), null);
      }
    } finally {
      sandbox.reviewAction = previousReview;
    }
    const feedSearchInput = () => panelView.querySelector(".collab-search-form").querySelector("input");
    const lookups = [];
    let release;
    sandbox.api = async (kind, params) => {
      if (kind === "hc/messages" || kind === "hc/tasks") {
        lookups.push([kind, params.actor, params.q, params.assignee]);
        if (params.actor === 1 && params.q === "合成の連絡") return new Promise(resolve => {release = resolve;});
      }
      return {items: [], new_items: [], next_before: null};
    };
    await choose(1);
    for (const [section, text] of [["tasks", "合成のタスク"], ["messages", "合成の連絡"]]) {
      await run('setScreen("collab", {section: "' + section + '"})');
      await tick();
      const tools = panelView.querySelector(".board-options"), badge = tools.querySelector(".board-tools-state");
      assert.equal(Boolean(tools.open), false);
      assert.equal(badge.hidden, true);
      tools.open = true;
      if (section === "tasks") {
        const assigned = panelView.querySelectorAll("select").find(node => node["aria-label"] === "担当者で絞り込む");
        assigned.value = "1";
        assigned.onchange();
      }
      const input = feedSearchInput();
      input.value = text;
      input.closest("form").onsubmit({preventDefault() {}});
      await tick();
      assert.equal(badge.hidden, false);
      assert.equal(badge.textContent, "適用中");
      tools.listeners.keydown({key: "Escape", isComposing: true});
      assert.equal(tools.open, true);
      let prevented = false, stopped = false;
      tools.listeners.keydown({key: "Escape", preventDefault() {prevented = true;}, stopPropagation() {stopped = true;}});
      assert.ok(prevented && stopped);
      assert.equal(tools.open, false);
      assert.equal(document.activeElement, tools.querySelector("summary"));
      assert.equal(tools.querySelector("summary").contains(badge), true);
      assert.equal(feedSearchInput().value, text);
    }
    assert.equal(typeof release, "function");
    run('hc.readOnly = true; startNotificationCenter(); hc.readOnly = false; startNotificationCenter()');
    assert.equal(run("collabState.msgQuery"), "合成の連絡");
    assert.equal(run("collabState.taskQuery"), "合成のタスク");
    assert.equal(run("collabState.taskAssignee"), "1");
    run('showNotifToast({title:"合成の個別通知", severity:"urgent", category:"message", created_at:1800000000})');
    const stack = document.getElementById("notif-toasts");
    assert.match(content(stack), /合成の個別通知/);
    await choose(2);
    release({items: [{message_id: 951, channel: "direct", title: "合成の旧職員宛", body: "合成の本文",
      author_staff_id: 1, author_name: "合成職員", replies: [], created_at: 1800000000}]});
    await tick();
    assert.doesNotMatch(content(panelView), /合成の旧職員宛/);
    assert.equal(feedSearchInput().value, "");
    assert.doesNotMatch(content(stack), /合成の個別通知/);
    assert.equal(panelView.querySelector(".collab-composer").querySelector("textarea").value, "");
    assert.deepEqual(lookups.at(-1), ["hc/messages", 2, "", undefined]);
    await checkNotificationPrefsDraft(run, findBtn);
    await checkCollabTabReads(run);
    await run('setScreen("collab", {section: "tasks"})');
    await tick();
    assert.equal(feedSearchInput().value, "");
    assert.deepEqual(lookups.at(-1), ["hc/tasks", 2, "", null]);
  } finally {
    sandbox.api = prevApi;
    sandbox.hcPost = prevHcPost;
  }
}
function collabState_draftBody(run) {return run("collabState.msgDraft.body");}

async function checkFeedRefillAfterBurst() {
  const refill = vm.runInContext("refillLoadedRange", sandbox);
  for (const next of [[1, 2], [7, 6]]) {
    const page = [9, 8], seen = [];
    const cursor = await refill(page, "older", [1, 2], item => item, async (before, limit) => {
      seen.push([before, limit]);
      return {items: next, next_before: "rest"};
    });
    assert.deepEqual(page, [9, 8, ...next]);
    assert.deepEqual(seen, [["older", 2]], "one extra page even if every old item was removed");
    assert.equal(cursor, "rest");
  }
  const stale = await refill([9, 8], "older", [1, 2], item => item, async () => null);
  assert.equal(stale, null);
}

async function checkNotificationPaginationFocus() {
  const makeMoreButton = vm.runInContext("notificationMoreButton", sandbox);
  const busy = vm.runInContext("setButtonBusy", sandbox);
  const save = document.createElement("button");
  save.textContent = "保存";
  busy(save, true, "保存中…");
  assert.equal(save.textContent, "保存中…");
  assert.equal(save.getAttribute("aria-busy"), "true");
  assert.equal(save.children.length, 0, "the shared loading style already draws the indicator");
  busy(save, false);
  assert.equal(save.textContent, "保存");
  assert.equal(save.getAttribute("aria-busy"), null);
  const previousFocus = document.activeElement;
  const other = document.createElement("button");
  try {
    for (const moved of [null, "focusin", "pointerdown"]) {
      const watched = () => ["focusin", "pointerdown"].map(type => listeners[type]?.length || 0);
      const prior = watched();
      const next = document.createElement("button");
      let finish;
      const more = makeMoreButton("newest", () => new Promise(resolve => {finish = resolve;}));
      more.focus();
      const loading = more.onclick();
      assert.match(content(more), /読み込み中/);
      if (moved) {
        if (moved === "focusin") other.focus();
        for (const listener of listeners[moved] || []) listener({type: moved, target: other});
      }
      // The browser falls back to body when the focused control disappears.
      document.activeElement = document.body;
      finish(next);
      await loading;
      assert.match(content(more), /過去の通知をさらに表示/);
      assert.deepEqual(watched(), prior, "listeners are released after each request");
      assert.ok(document.activeElement === (moved ? document.body : next),
        moved ? "a transient focus move cancels the handoff" : "focus moves to the first added item");
    }
  } finally {
    document.activeElement = previousFocus;
  }
}

function checkBriefReadingPlace() {
  const earlier = document.activeElement, root = new Element("div");
  const section = ids => sandbox.briefSection("tasks", {tasks: ids.map(task_id => ({
    task_id, status: "open", title: "合成タスク " + task_id, checklist_total: 0, version: 1,
  }))}, {staffName: () => "合成 担当"});
  const row = id => root.querySelectorAll(".brief-row").find(item => Number(item.dataset.itemId) === id);
  try {
    root.append(section([1, 2, 3, 4]));
    assert.equal(row(2).querySelector(".brief-action").getAttribute("aria-label"), "完了にする　合成タスク 2");
    row(2).focus();
    sandbox.replaceBrief(root, section([9, 1, 3, 4]));
    assert.equal(document.activeElement, row(3).querySelector(".feed-row"), "resume at a title, not at the write beside it");
    sandbox.replaceBrief(root, section([9, 3, 1, 4]));
    assert.equal(document.activeElement, row(3).querySelector(".feed-row"), "another refresh keeps the same item");
    row(4).focus();
    sandbox.replaceBrief(root, section([9, 3, 1]));
    assert.equal(document.activeElement, row(1).querySelector(".feed-row"), "the last task returns to its predecessor");
    const elsewhere = new Element("button");
    elsewhere.focus();
    sandbox.replaceBrief(root, section([9]));
    assert.equal(document.activeElement, elsewhere, "a later move outside the panel wins");
  } finally {document.activeElement = earlier;}
}

module.exports = [
  direct(checkBriefReadingPlace),
  direct(checkFeedRefillAfterBurst),
  direct(checkNotificationPaginationFocus),
  direct(checkTenantCollabAndNotifications),
];
