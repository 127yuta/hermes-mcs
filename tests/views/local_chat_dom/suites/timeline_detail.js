"use strict";
// Reply records, post detail, patient context, panels, summary frames and the side status.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, nodes, listeners, document, Option, sandbox, realApi, content, find, button, tick
} = require("../runtime");
const {direct} = require("../registry");

async function checkReplyRecords() {
  sandbox.reply = {project_id: 101, message_id: 3, parent_id: 1};
  vm.runInContext("state.project = reply.project_id", sandbox);
  sandbox.api = async (kind, params) => {
    assert.equal(params.project, 101); assert.equal(params.message, 3);
    return kind === "attachments" ? {items: []} : {message: {...sandbox.reply, patient_context:[{text:"合成の返信の記録",subject:"family",evidence:"合成の家族情報"}]}};
  };
  await vm.runInContext("showMessageInfo(reply, state.detailRequest)", sandbox);
  const text = content(document.getElementById("message-info"));
  assert.match(text, /合成の返信の記録/);
  assert.match(text, /対象: 家族/);
  assert.match(text, /合成の家族情報/);
  const quote = document.getElementById("message-info").querySelector(".context-quote");
  assert.ok(!quote.open);
  assert.match(content(quote), /合成の家族情報/);
  assert.doesNotMatch(content(quote), /対象: 家族/);
}
async function checkOrphanReply() {
  vm.runInContext("state.project = 101", sandbox);
  sandbox.orphan = {project_id: 101, message_id: 7, parent_id: 999, parent_available: false, body_text:"合成の孤立した返信", body_state:"full"};
  sandbox.api = async (kind, params) => {
    assert.equal(params.message, 7, "never request the unavailable parent");
    return kind === "evidence" ? {message: sandbox.orphan} : {items: []};
  };
  await vm.runInContext("openDetail(orphan)", sandbox);
  const text = content(document.getElementById("detail-content"));
  assert.match(text, /元の投稿は未取得/);
  assert.match(text, /合成の孤立した返信/);
}
async function checkReplyDetailSelection() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const row = id => ({project_id: 101, message_id: id, parent_id: 40, body_state: "full", body_complete: true,
    body_text: `合成の返信${id}`, patient_context: [{subject: "family", text: `合成の背景${id}`}], metadata_flags: [`合成の状態${id}`]});
  const root = {...row(40), parent_id: null, body_text: "合成の元の投稿"};
  const pending = new Map();
  sandbox.api = async (kind, {message}) => {
    if (kind === "evidence") {assert.equal(message, 40); return {message: root};}
    if (kind === "thread") return {items: [row(41), row(42)]};
    assert.equal(kind, "attachments");
    if (message === 40) throw new Error("合成の添付取得エラー");
    return new Promise((resolve, reject) => pending.set(message, {resolve, reject}));
  };
  await run("openDetail")({message_id: 40, project_id: 101});
  const detail = byId("detail-content"), info = byId("message-info");
  assert.match(content(info), /投稿 40の添付を取得できませんでした/);
  assert.match(content(info), /合成の状態40[\s\S]*合成の背景40/, "an attachment failure keeps the available record");
  const replies = detail.querySelectorAll(".thread-reply");
  const files = n => button(replies[n], "添付・記録の状態");
  const first = files(0).onclick(), second = files(1).onclick();
  pending.get(42).resolve({items: []});
  await second;
  pending.get(41).resolve({items: [{name: "表示しない合成添付"}]});
  await first;
  assert.equal(files(0)["aria-expanded"], "false");
  assert.equal(files(1)["aria-expanded"], "true");
  assert.ok(replies[1].contains(info));
  assert.match(content(info), /添付 · 返信 42[\s\S]*合成の状態42[\s\S]*合成の背景42/);
  assert.doesNotMatch(content(info), /返信 41|表示しない合成添付/);
  assert.match(content(byId("detail-position")), /返信 42/);
  const abandoned = files(0).onclick();
  run("closeDetail()");
  pending.get(41).reject(new Error("合成の遅延エラー"));
  await abandoned;
  assert.equal(detail.children.length, 0);
  assert.doesNotMatch(content(byId("error")), /合成の遅延エラー/);
  // When the requested reply is older than the first page, it is still visible and only shown once.
  sandbox.api = async (kind, {message, cursor}) => {
    if (kind === "evidence") {assert.equal(message, 40); return {message: root};}
    if (kind === "thread") return cursor ? {items: [row(41), row(42)]} : {items: [row(43)], next_cursor: "older"};
    return {items: []};
  };
  await run("openDetail")(row(41));
  assert.match(content(detail), /選択した返信 41[\s\S]*合成の返信41/);
  const older = button(detail, "以前の返信を表示");
  older.focus();
  const reading = older.onclick();
  document.body.focus(); // A disabled button loses focus in the browser.
  byId("detail").scrollTop += 300;
  await reading;
  assert.equal(document.activeElement, document.body, "do not return to the new replies after a scroll");
  assert.equal(content(detail).split("合成の返信41").length, 2);
  assert.match(content(detail), /合成の返信42[\s\S]*合成の返信43/);
  run("closeDetail()");

  // An earlier page may fail without invalidating the replies already on screen.
  let fail = true;
  sandbox.api = async (kind, {cursor}) => {
    if (kind !== "thread") return {items: []};
    if (!cursor) return {items: [row(43)], next_cursor: "older"};
    if (fail) throw new Error("合成の返信取得エラー");
    return {items: [row(42)]};
  };
  await run("openDetail")(root, {fromEvidence: true});
  const previous = button(detail, "以前の返信を表示");
  previous.focus();
  await previous.onclick();
  const retry = button(detail, "もう一度読み込む");
  assert.equal(document.activeElement, retry);
  assert.match(content(detail), /合成の返信43/);
  fail = false;
  document.body.focus();
  await retry.onclick();
  assert.match(content(document.activeElement), /合成の返信42/);
  assert.equal(document.activeElement.scrollOptions.block, "start");
  run("closeDetail()");

  // A reply can arrive before its root. It must never draw without a matching, still open root.
  const posted = {...root, stored_replies: 1, attachments: []};
  for (const mode of ["wrongRoot", "closed", "wrongRoom", "threadFailed", "ok"]) {
    let release, tries = 0;
    const requests = [];
    sandbox.api = async (kind, params) => {
      requests.push([kind, params.project, params.message]);
      if (kind === "evidence") return new Promise(resolve => {release = resolve;});
      assert.equal(kind, "thread");
      tries++;
      if (mode === "threadFailed" && tries <= 2) throw new Error("合成の返信取得エラー");
      return {project_id: mode === "wrongRoom" ? 102 : 101, items: [row(43)]};
    };
    const opening = run("openDetail")(posted);
    assert.deepEqual(requests, [["evidence", 101, 40], ["thread", 101, 40]]);
    await new Promise(setImmediate);
    assert.doesNotMatch(content(detail), /合成の返信43/);
    if (mode === "closed") run("closeDetail()");
    release({message: mode === "wrongRoot" ? {...posted, message_id: 44} : posted});
    await opening;
    if (mode === "threadFailed") {
      assert.match(content(detail), /合成の元の投稿[\s\S]*返信を取得できませんでした/);
      const firstRetry = button(detail, "もう一度読み込む");
      // A short panel can scroll by itself when the error is replaced with a single line and back.
      const feedback = firstRetry.parentNode.parentNode;
      const replace = feedback.replaceChildren.bind(feedback);
      feedback.replaceChildren = (...nodes) => {
        replace(...nodes);
        byId("detail").scrollTop = feedback.querySelector("button") ? 320 : 200;
      };
      const second = firstRetry.onclick();
      assert.equal(document.activeElement.textContent, "返信");
      assert.equal(document.activeElement.tabIndex, 0, "the modal's Tab order includes the focused heading");
      await second;
      const retry = button(detail, "もう一度読み込む");
      assert.notEqual(retry, firstRetry);
      assert.equal(document.activeElement, retry);
      await retry.onclick();
      assert.equal(tries, 3);
      assert.equal(document.activeElement, detail.querySelector(".thread-reply").firstElementChild);
      assert.equal(document.activeElement.tabIndex, 0);
      const last = document.activeElement;
      await firstRetry.onclick();
      assert.equal(tries, 3, "a replaced retry cannot fetch the same page again");
      assert.equal(document.activeElement, last);
    } else assert.equal(tries, 1);
    if (mode === "ok" || mode === "threadFailed") assert.equal(content(detail).split("合成の返信43").length, 2);
    else assert.doesNotMatch(content(detail), /合成の返信43/);
    if (mode === "wrongRoom") assert.match(content(detail), /返信の投稿先を確認できません/);
    run("closeDetail()");
  }

  // An attachment can move the waiting message after retry. A wheel gesture,
  // even at the edge of the panel, must stop any automatic adjustment.
  const panel = byId("detail"), oldRect = panel.getBoundingClientRect;
  const originalTop = panel.scrollTop, originalHeight = panel.scrollHeight;
  const oldHeight = sandbox.innerHeight;
  panel.getBoundingClientRect = () => ({top: 0, bottom: 600, height: 600});
  sandbox.innerHeight = 600;
  try {
    for (const mode of ["post", "selected", "scrolled", "empty", "both"]) {
      const selected = mode !== "post", scrolled = mode === "scrolled";
      const empty = mode === "empty" || mode === "both";
      let files, replies, tries = 0, fileReads = 0;
      sandbox.api = async kind => {
        if (kind === "evidence") return {message: root};
        if (kind === "attachments") {
          if (++fileReads === 1 && mode === "both") throw new Error("合成の添付取得エラー");
          return new Promise(resolve => {files = resolve;});
        }
        assert.equal(kind, "thread");
        if (++tries === 1) throw new Error("合成の返信取得エラー");
        return new Promise(resolve => {replies = resolve;});
      };
      const opening = run("openDetail")(selected ? row(41) : root);
      await tick();
      const info = byId("message-info");
      const fileRetry = mode === "both" ? button(info, "もう一度読み込む").onclick() : null;
      const retry = button(detail, "もう一度読み込む");
      panel.scrollTop = 100; panel.scrollHeight = 700;
      const retrying = retry.onclick(), waiting = document.activeElement;
      assert.equal(content(waiting).trim(), selected ? "返信を読み込んでいます…" : "返信");
      assert.equal(waiting.tabIndex, 0);
      if (selected) assert.equal(waiting.getAttribute("role"), "status");
      if (scrolled) {
        for (const handler of [...listeners.wheel]) handler({type: "wheel", target: panel});
      }
      waiting.getBoundingClientRect = () => {
        const extra = content(info).includes("合成の添付") ? 180 : 0;
        const top = 400 + extra - panel.scrollTop;
        return {top, bottom: top + 22};
      };
      if (empty) {
        replies({items: [row(41)]});
        await retrying;
        assert.match(content(waiting), /ほかに保存済みの返信はありません/);
      }
      panel.scrollHeight += 180;
      files({items: [{name: "合成の添付", state: "failed", attachment_id: 7}]});
      await Promise.all([opening, fileRetry]);
      assert.equal(fileReads, mode === "both" ? 2 : 1);
      assert.equal(waiting.getBoundingClientRect().top, scrolled ? 480 : 300, "keep the retry in place until the reader scrolls");
      if (!empty) {
        replies({items: [row(41), row(42)]});
        await retrying;
      }
      if (empty) assert.equal(document.activeElement, waiting);
      else if (scrolled) {
        assert.equal(document.activeElement, waiting);
        assert.equal(content(waiting).trim(), "返信の読み込みが終わりました。");
        assert.equal(panel.scrollTop, 100);
      } else assert.equal(document.activeElement.textContent, selected ? "返信 42" : "返信 41");
      run("closeDetail()");
    }
  } finally {
    panel.scrollTop = originalTop;
    panel.scrollHeight = originalHeight;
    if (oldRect) panel.getBoundingClientRect = oldRect;
    else delete panel.getBoundingClientRect;
    sandbox.innerHeight = oldHeight;
  }
}
async function checkDatePagination() {
  vm.runInContext("state.project = 101; state.query = ''", sandbox);
  const row = (id, day) => ({project_id:101, message_id:id, posted_at_ts:day, body_state:"full", body_text:`合成 ${id}`});
  const day = 1793491200;
  const pages = [
    {items:[row(4, day + 40), row(3, day + 30)], next_cursor:"older"},
    {items:[row(2, day + 20), row(1, day + 10)], next_cursor:"oldest"},
    {items:[row(0, day - 86400)], next_cursor:null}
  ];
  sandbox.api = async () => ({project_id: 101, ...pages.shift()});
  await vm.runInContext("loadTimeline()", sandbox);
  document.getElementById("older").focus();
  await document.getElementById("older").onclick();
  assert.match(content(document.activeElement), /合成 2/, "after loading older messages, continue from the new post nearest to the previous range");
  assert.equal(document.activeElement.scrollOptions.block, "start", "show the sender and beginning of a long post");
  const timeline = document.getElementById("timeline");
  assert.equal(timeline.children.filter(node => node.className === "date-divider").length, 1);
  assert.equal(document.getElementById("timeline-status").textContent, "");
  assert.match(content(timeline), /合成 1[\s\S]*合成 2[\s\S]*合成 3[\s\S]*合成 4/);
  const panel = document.getElementById("timeline-panel"), anchor = timeline.querySelector(".post");
  anchor.getBoundingClientRect = () => ({top: 90 * timeline.children.indexOf(anchor) - panel.scrollTop});
  document.getElementById("older").focus();
  const reading = document.getElementById("older").onclick();
  document.body.focus();
  panel.scrollTop += 230;
  const top = anchor.getBoundingClientRect().top;
  await reading;
  assert.equal(anchor.getBoundingClientRect().top, top, "hold the post being read while an earlier page arrives");
  assert.equal(document.activeElement, document.body);
  assert.equal(timeline.children.filter(node => node.className === "date-divider").length, 2);
  assert.equal(document.getElementById("older").hidden, true);
  document.getElementById("jump-latest").click();
  assert.match(content(document.activeElement), /合成 4/);
  const select = new Element("SELECT");
  select.append(new Option("対象全体", ""), new Option("選択", "a"));
  select.options[0].selected = true; select.options[1].selected = false;
  assert.equal(vm.runInContext("dirtyInput", sandbox)(select), false);
  select.options[0].selected = false; select.options[1].selected = true;
  assert.equal(vm.runInContext("dirtyInput", sandbox)(select), true);
}
async function checkPatientContext() {
  const context = text => ({sections:[{label:"病名",items:[{subject:"patient",text,evidence:`根拠 ${text}`,posted_at_ts:1793491200}]}]});
  vm.runInContext("state.project = 101", sandbox);
  sandbox.api = async (kind, params) => {assert.equal(kind, "context"); assert.equal(params.project, 101); return context("合成疾患A");};
  await vm.runInContext("loadPatientContext(101)", sandbox);
  assert.match(content(document.getElementById("patient-context")), /合成疾患A/);
  assert.match(content(document.getElementById("patient-context")), /根拠 合成疾患A/);
  const records = Array.from({length: 65}, (_, i) => ({subject: i % 2 ? "family" : "patient",
    room_kind: i % 2 ? "patient" : "medical", text: "合成記録" + i, evidence: "合成の根拠" + i, posted_at_ts: 1793491200 - i}));
  sandbox.api = async () => ({sections: [{label: "合成の分類", items: records}]});
  await vm.runInContext("loadPatientContext(101)", sandbox);
  const full = document.getElementById("patient-context").querySelector(".context-records");
  assert.ok(full.querySelectorAll(".context-block").length > 1);
  assert.deepEqual(full.querySelectorAll("blockquote").map(node => node.textContent), records.map(row => row.evidence),
    "every record is available before expansion, in source order across block boundaries");
  assert.match(content(full.querySelectorAll(".detail-section")[15]), /患者側[\s\S]*対象: 家族[\s\S]*合成の根拠15/);
  assert.match(content(full.querySelectorAll(".detail-section")[16]), /医療者側[\s\S]*対象: 本人[\s\S]*合成の根拠16/);
  assert.match(content(full.firstChild), /65件/);
  let finishOld;
  sandbox.api = (kind, params) => params.project === 101 ? new Promise(resolve => {finishOld = resolve;}) : Promise.resolve(context("合成疾患B"));
  const old = vm.runInContext("loadPatientContext(101)", sandbox);
  const expand = document.getElementById("board-expand"), field = document.getElementById("message-search");
  const previous = field.value, activeBefore = document.activeElement, pendingContext = finishOld;
  const requests = () => vm.runInContext("JSON.stringify([state.mainRequest, state.contextRequest, state.patientRequest])", sandbox);
  const before = requests();
  field.value = "合成の入力途中";
  for (const [wide, label, name] of [[true, "戻す", "元の表示に戻す"], [false, "広げる", "本文の表示領域を広げる"]]) {
    field.focus();
    expand.click();
    assert.equal(document.body.classList.contains("board-reading"), wide);
    assert.equal(expand.querySelector("span").textContent, label);
    assert.equal(expand.getAttribute("aria-label"), name);
    assert.equal(document.activeElement, expand);
    assert.equal(vm.runInContext("state.project", sandbox), 101);
    assert.equal(requests(), before);
    assert.equal(finishOld, pendingContext, "keep the original context request in flight");
    assert.equal(document.getElementById("message-search").value, "合成の入力途中");
  }
  field.value = previous;
  document.activeElement = activeBefore;
  assert.doesNotMatch(content(document.getElementById("patient-context")), /合成疾患A/);
  vm.runInContext("state.project = 102", sandbox);
  await vm.runInContext("loadPatientContext(102)", sandbox);
  finishOld(context("古い患者の合成記録")); await old;
  assert.match(content(document.getElementById("patient-context")), /合成疾患B/);
  assert.doesNotMatch(content(document.getElementById("patient-context")), /古い患者/);
  sandbox.api = async () => ({sections:[]});
  await vm.runInContext("loadPatientContext(102)", sandbox);
  const jump = document.getElementById("show-context");
  const info = document.getElementById("patient-context").querySelector(".context-records");
  assert.doesNotMatch(content(info), /まだ保存されていません|スナップショット/);
  assert.equal(info.dataset.compact, "1");
  assert.equal(jump.getAttribute("aria-expanded"), "false");
  jump.onclick(); info.ontoggle();
  assert.equal(info.open, true);
  assert.equal(jump.getAttribute("aria-expanded"), "true");
  assert.equal(document.activeElement, info.firstChild);
  info.onkeydown({key: "Escape", preventDefault() {}}); info.ontoggle();
  assert.equal(info.open, false);
  assert.equal(document.activeElement, jump);
  assert.equal(jump.getAttribute("aria-expanded"), "false");
  sandbox.api = async () => {throw new Error("合成の取得失敗");};
  await vm.runInContext("loadPatientContext(102)", sandbox);
  const background = document.getElementById("patient-context");
  assert.match(content(background), /背景情報を取得できません/);
  let complete;
  sandbox.api = () => new Promise(resolve => {complete = resolve;});
  const retry = background.querySelector("button").onclick();
  const waiting = background.querySelector(".context-records");
  assert.equal(waiting.open, true);
  assert.equal(document.activeElement, waiting.firstChild);
  complete({sections: []});
  await retry;
  assert.equal(waiting, background.querySelector(".context-records"));
  assert.equal(document.activeElement, waiting.firstChild);
  assert.doesNotMatch(content(waiting), /読み込んでいます/);
  waiting.onkeydown({key: "Escape", preventDefault() {}});
  vm.runInContext("state.openPatient = {project_id: 102, project_ids: [102, 103]}", sandbox);
  const pending = [], panel = document.getElementById("patient-context"), rail = document.getElementById("side-status");
  sandbox.api = async (kind, params) => {
    pending.push([kind, params.side]);
    return {...context("両室の背景"), project_ids: [102, 103], side: {
      signals: {items: [{text: "合成 右欄"}], more: true}, replies: null}};
  };
  await vm.runInContext("loadSideStatus(loadPatientContext(102, {side:true}))", sandbox);
  assert.deepEqual(pending, [["context", 1]]);
  assert.match(content(panel), /両室の背景/);
  assert.match(content(rail), /合成 右欄[\s\S]*続きは[\s\S]*取得できませんでした/);
  sandbox.api = async () => ({...context("別の組み合わせ"), project_ids: [102, 104],
    panel: {items: [{text: "別の部屋の投稿"}]}, side: {signals: {items: [{text: "別の部屋の投稿"}]}}});
  await vm.runInContext("loadSideStatus(loadPatientContext(102, {side:true}))", sandbox);
  assert.doesNotMatch(content(panel), /別の組み合わせ/);
  assert.match(content(panel), /選んだ患者の部屋と一致しません/);
  assert.doesNotMatch(content(rail), /別の部屋の投稿/);
  assert.match(content(rail), /取得できませんでした/);
  vm.runInContext("state.openPatient = null", sandbox);
  await checkPatientReadCancellation();
}
async function checkPatientReadCancellation() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {api: sandbox.api, AbortController: sandbox.AbortController, setTimeout: sandbox.setTimeout};
  const delays = [], sent = [];
  try {
    sandbox.AbortController = AbortController;
    sandbox.setTimeout = (callback, ms) => {assert.equal(ms, 50); delays.push(callback);};
    sandbox.api = (kind, params, {signal}) => {
      sent.push([kind, params.project]);
      if (kind === "timeline") return new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason));
      });
      return Promise.resolve({project_id: params.project, sections: []});
    };
    run("startPatientReads()");
    const first = run('patientApi("timeline", {project:102})');
    assert.deepEqual(sent, [["timeline", 102]], "a normal click does not wait");
    run("startPatientReads()");
    const superseded = run('patientApi("timeline", {project:103})');
    run("startPatientReads(); state.project = 104");
    const latest = run('patientApi("counts", {project:104})');
    assert.equal(delays.length, 2);
    for (const next of delays.splice(0)) next();
    await assert.rejects(first, {name:"AbortError"});
    await assert.rejects(superseded, {name:"AbortError"});
    await latest;
    assert.deepEqual(sent, [["timeline", 102], ["counts", 104]]);
    const stalled = run("loadPatientContext(104, {firstPosts:new Promise(() => {})})");
    assert.equal(sent.length, 2);
    delays.shift()();
    await stalled;
    assert.deepEqual(sent.at(-1), ["context", 104], "a stalled timeline cannot hide the background");
    const leaving = run("loadPatientContext(104, {firstPosts:new Promise(() => {})})");
    run("stopPatientReads(); state.project = null");
    delays.shift()();
    await leaving;
    assert.equal(sent.length, 3, "leaving the page cancels even a deferred context");
    run("startPatientReads(); state.project = 102");
    await run('loadPatientContext(102, {firstPosts:Promise.reject(new Error("synthetic timeline failure"))})');
    assert.deepEqual(sent.at(-1), ["context", 102]);
  } finally {
    run("stopPatientReads(); state.project = 102");
    Object.assign(sandbox, previous);
  }
}
async function checkPanel() {
  const view = {title:"合成 — 訪問前の確認ノート", head:["見出し"], items:[{group:"新しい報告", quotes:["<b>合成の引用</b>"], source:"11/16 看護師 #1", message_id:5}], notes:["返信を含む全履歴の取得完了は未確認"], page:0, pages:2};
  const pages = [];
  const node = vm.runInContext("renderPanel", sandbox)(view, page => pages.push(page));
  const text = content(node);
  assert.match(text, /新しい報告[\s\S]*<b>合成の引用<\/b>[\s\S]*11\/16 看護師 #1/);
  assert.match(text, /投稿を開く/);
  assert.match(text, /返信を含む全履歴の取得完了は未確認/);
  const notes = vm.runInContext("panelNotes", sandbox);
  assert.ok(notes(["履歴取得: 完了記録あり", "両室とも　履歴取得: 完了記録あり"]).hidden);
  const mixed = notes(["履歴取得: 完了記録あり · 返信未取得 2件", "医療者側　履歴取得: 完了記録あり", "患者側　取得失敗"]);
  assert.equal(mixed.children.length, 3);
  assert.ok(!mixed.hidden);
  const pager = node.children.find(child => child.className === "panel-pager");
  pager.children.find(child => child.textContent === "次のページ").onclick();
  assert.deepEqual(pages, [1]);
  const empty = content(vm.runInContext("renderPanel", sandbox)({title:"合成", items:[], empty:"記録の有無は未確認です"}));
  assert.match(empty, /記録の有無は未確認です/);
  const summary = vm.runInContext("renderPanel", sandbox)({title:"まとめ", body:"■ 未完了タスク: なし\n履歴取得: 未完了"});
  assert.deepEqual(summary.children.slice(1).map(child => child.className), ["panel-group-head", "panel-line"]);
  assert.equal(summary.children[1].tagName, "h3");
  assert.equal(summary.children[1].textContent, "未完了タスク: なし");
  await checkPanelRetry();
}
async function checkStateHistory() {
  const run = code => vm.runInContext(code, sandbox);
  const view = document.getElementById("panel-view"), oldApi = sandbox.api, active = document.activeElement;
  const state = run("state"), hc = run("hc");
  const initial = {project: state.project, lastProject: state.lastProject, panel: state.panel, panelPage: state.panelPage,
    observationReader: state.observationReader, openPatient: state.openPatient, countBox: state.countBox, countNotes: state.countNotes};
  const prior = {actor: hc.actor, scope: hc.scope, assignmentRevision: hc.assignmentRevision, previsitPlace: hc.previsitPlace,
    mode: hc.mode, patient: hc.patient, infoProject: hc.infoProject, patientSection: hc.patientSection};
  const originalHash = run("hashParams()");
  const calls = [];
  const pain = {item: "pain", group: "痛み", history_count: 3, state: "conflicting", state_label: "相反する報告"};
  const reports = [{...pain, message_id: 21, quotes: ["合成の痛みなし"]}, {...pain, message_id: 22, quotes: ["合成の痛みあり"]}];
  const answer = item => {
    const states = item === "overview" ? reports : [...reports, {...pain, message_id: 23, quotes: ["以前の合成報告"]}];
    return {project_id: 101, state_item: item, panel: {title: "患者の状態", items: states, states}};
  };
  try {
    Object.assign(state, {project: 101, panel: "states", panelPage: 0});
    sandbox.api = async (kind, params) => {calls.push([kind, params.state_item]); return answer(params.state_item);};
    await run("loadPanel()");
    assert.deepEqual(calls, [["panel", "overview"]]);
    assert.doesNotMatch(content(view), /以前の合成報告/);
    assert.equal(view.querySelector(".state-comparison").querySelectorAll(".panel-item").length, 2);
    assert.equal(view.querySelectorAll("button").filter(node => node.getAttribute("aria-controls") === "detail").length, 2);
    await button(view, "痛みの経過を見る").onclick();
    assert.match(content(view), /以前の合成報告/);
    await button(view, "患者の状態に戻る").onclick();
    assert.deepEqual(calls, [["panel", "overview"], ["panel", "pain"], ["panel", "overview"]]);
    assert.equal(document.activeElement, button(view, "痛みの経過を見る"));
    const oldOpen = sandbox.openDetail, opened = [];
    try {
      sandbox.openDetail = row => opened.push(row.message_id);
      const post = {project_id: 101, message_id: 21, body_state: "full", source_hash: "same", source_revision: 3};
      sandbox.api = async kind => {assert.equal(kind, "evidence"); return {message: post};};
      const open = run("openPost");
      for (const revision of [1, undefined, 3]) {
        await open(101, 21, {...reports[0], source_revision: revision, content_hash: "same"});
        if (revision !== 3) {
          assert.deepEqual(opened, []);
          assert.match(content(view), /投稿が変わりました/);
        }
      }
      assert.deepEqual(opened, [21]);
      delete post.source_revision;
      await open(101, 21, {...reports[0], source_revision: 3, content_hash: "same"});
      assert.deepEqual(opened, [21]);
    } finally {sandbox.openDetail = oldOpen;}
    sandbox.api = async () => answer("overview");
    await run("loadPanel()");
    let done;
    sandbox.api = () => new Promise(resolve => {done = resolve;});
    const delayed = button(view, "痛みの経過を見る").onclick();
    await tick();
    state.project = 102;
    done(answer("pain"));
    await delayed;
    assert.doesNotMatch(content(view), /合成の痛み|以前の合成報告/);
    for (const change of [{actor: 42}, {scope: "mine"}, {assignmentRevision: 2}]) {
      Object.assign(state, {project: 101, lastProject: 101, panel: "states", panelPage: 0});
      Object.assign(hc, {mode: "patients", patient: 7, actor: 1, scope: "all", assignmentRevision: 1, previsitPlace: {}});
      run('writeScreenHash({patient: 7, project: 101})');
      hc.previsitPlace.valid = run("careScopeGuard()");
      sandbox.api = async (kind, params) => {
        calls.push([kind, params.state_item]);
        const data = answer(params.state_item);
        data.panel.head = ["全3件中 1〜3件目"];
        return data;
      };
      await run('loadPanel(true, null, {item: "pain", page: 0})');
      const back = button(view, "患者の状態に戻る"), n = calls.length;
      assert.match(content(view), /全3件/);
      assert.match(content(view), /以前の合成報告/);
      Object.assign(hc, change);
      run("updateAccountMenu()");
      assert.equal(hc.previsitPlace, null);
      assert.deepEqual([state.project, state.lastProject, hc.patient], [null, null, null]);
      assert.doesNotMatch(run("hashParams().toString()"), /patient=|project=/);
      assert.doesNotMatch(content(view), /全3件|合成報告|患者の状態に戻る/);
      await back.onclick();
      assert.equal(calls.length, n);
    }
  } finally {
    Object.assign(hc, prior);
    run("writeHashParams")(originalHash);
    Object.assign(state, initial);
    sandbox.api = oldApi;
    document.activeElement = active;
  }
}
async function checkPanelRetry() {
  const run = code => vm.runInContext(code, sandbox);
  const view = document.getElementById("panel-view"), active = document.activeElement;
  const calls = [];
  const oldApi = sandbox.api;
  sandbox.api = async (kind, params) => {
    calls.push([kind, params.section, params.page]);
    if (calls.length === 1 || calls.length === 3) throw new Error("合成のエラー");
    return kind === "registered" ? {collection_enabled: true, datasets: []} : {panel: {title: "合成の続き", items: []}};
  };
  run("state.project = 101; state.panel = 'summary'; state.panelPage = 2");
  await run("loadPanel(true)");
  const retry = button(view, "もう一度読み込む");
  assert.equal(document.activeElement, retry);
  await retry.onclick();
  assert.equal(document.activeElement, view.querySelector("h2"));
  assert.equal(document.activeElement.textContent, "合成の続き");
  assert.deepEqual(calls.slice(0, 2), [["panel", "summary", 2], ["panel", "summary", 2]]);
  run("state.panel = 'registered'; state.panelPage = 0");
  const elsewhere = new Element("button");
  elsewhere.focus();
  await run("loadPanel()");
  assert.equal(document.activeElement, elsewhere, "an initial failure keeps the selected tab in control");
  await button(view, "もう一度読み込む").onclick();
  assert.equal(document.activeElement.textContent, "MCS登録データ");
  assert.deepEqual(calls.slice(2), [["registered", undefined, undefined], ["registered", undefined, undefined]]);
  run("state.panel = ''");
  document.activeElement = active;
  sandbox.api = oldApi;
}
async function checkMedsOutOfOrder() {
  // Two presses on one panel: the first answer arriving last must not replace the second.
  vm.runInContext("state.project = 101", sandbox);
  const answers = {};
  sandbox.api = (kind, params) => new Promise(resolve => {answers[params.message] = resolve;});
  const target = new Element("div"), request = vm.runInContext("state.detailRequest", sandbox);
  const showMeds = vm.runInContext("showMeds", sandbox);
  const first = showMeds(target, 1, request), second = showMeds(target, 2, request);
  answers[2]({panel: {title: "返信の薬剤", items: []}}); await second;
  answers[1]({panel: {title: "元の投稿の薬剤", items: []}}); await first;
  assert.match(content(target), /返信の薬剤/);
  assert.doesNotMatch(content(target), /元の投稿の薬剤/);
  assert.equal(document.activeElement, target.querySelector("h2"));
  const third = showMeds(target, 3, request);
  const other = document.getElementById("close-detail");
  other.focus();
  answers[3]({panel: {title: "合成の追加", items: []}}); await third;
  assert.equal(document.activeElement, other, "keep focus when the reader moves elsewhere during loading");
}
function checkStateChips() {
  // Fetch states are chips in the heading; record states are chips in the post footer, none dropped.
  const fetchChips = vm.runInContext("fetchChips", sandbox);
  assert.equal(fetchChips({fetch_state: "complete", history_floor: -1}).length, 0);
  assert.equal(fetchChips({fetch_state: "failed", history_floor: null}).map(chip => chip.textContent).join("|"), "取得失敗|履歴全体の取得は未確認");
  assert.equal(fetchChips({fetch_state: "complete", history_floor: 5}).map(chip => chip.textContent).join("|"), "履歴全体の取得は未確認");
  assert.equal(fetchChips({fetch_state: "pending", history_floor: -1}).map(chip => chip.textContent).join("|"), "未取得");
  const row = {message_id: 9, sender_name: "合成 投稿者", body_text: "合成本文", body_state: "partial", body_complete: false, stamp_line: "スタンプ 未取得", reply_count: 3, stored_replies: 1, attachments: [{count: 2}], parent_id: 4};
  for (const detailed of [false, true]) {
    const node = vm.runInContext("post", sandbox)(row, detailed, null, {searchResult: true});
    const footer = find(node, child => child.className === "post-footer");
    const chips = footer.children.filter(child => child.className.startsWith("chip")).map(child => child.textContent);
    for (const text of ["スタンプ 未取得", "本文は一部未取得です", "未取得の返信があります"]) assert.ok(chips.includes(text), `${text} (detailed=${detailed})`);
    assert.equal(chips.includes("添付 2件"), !detailed);
    assert.equal(chips.includes("返信の検索結果"), !detailed);
    assert.equal(Boolean(button(footer, "詳細・返信 1件")), !detailed);
  }
}
async function checkAttachmentNavigation() {
  const run = code => vm.runInContext(code, sandbox), api = sandbox.api, prior = run("state.project");
  const previousFocus = document.activeElement;
  const source = {project_id: 101, message_id: 12, body_state: "full", body_complete: true, body_text: "合成の本文",
    attachments: [{state: "failed", count: 2}], reply_count: 0, stored_replies: 0, patient_context: []};
  const file = n => ({name: "合成の添付" + n, state: "failed", error: "download_failed", attachment_id: n});
  const detail = document.getElementById("detail"), host = document.createElement("div");
  const body = document.getElementById("detail-content"), parent = body.parentNode;
  detail.append(body);
  document.body.append(host);
  const trigger = row => {
    const post = run("post")(row);
    host.append(post);
    return post.querySelector(".post-attachments");
  };
  const reads = [];
  try {
    run("state.project = 101");
    sandbox.api = async (kind, params) => {
      assert.equal(params.project, 101);
      reads.push([kind, params.message]);
      if (kind === "evidence") return {message: source};
      if (kind === "thread") return {items: []};
      assert.equal(kind, "attachments");
      return params.cursor ? {items: [file(2)]} : {items: [file(1)], next_cursor: "2"};
    };
    assert.equal(trigger({...source, body_state: "deleted"}), null);
    assert.equal(trigger({...source, attachments: null}), null);
    const opener = trigger({...source, parent_id: 12, message_id: 13});
    assert.equal(opener.tagName, "button");
    assert.match(opener.getAttribute("aria-label"), /添付 2件.*取得失敗 2.*13/);
    await opener.onclick();
    assert.ok(reads.some(([kind, id]) => kind === "attachments" && id === 13));
    assert.ok(!reads.some(([kind, id]) => kind === "attachments" && id === 12));
    const info = document.getElementById("message-info");
    assert.equal(opener.getAttribute("aria-expanded"), "true");
    assert.equal(document.activeElement.textContent, "添付 · 返信 13");
    const more = button(info, "添付をさらに表示");
    more.focus();
    await more.onclick();
    assert.equal(document.activeElement.textContent, "合成の添付2");
    assert.equal(more.hidden, true);
    run("closeDetailByReader()");
    assert.ok(document.activeElement === opener);
    assert.equal(opener.getAttribute("aria-expanded"), "false");
    const direct = trigger(source), before = reads.length;
    await trigger({...source, project_id: 999}).onclick();
    assert.equal(reads.length, before, "a different room never enters the attachment reader");
    let done;
    sandbox.api = async kind => kind === "evidence" ? {message: source} : new Promise(resolve => {done = resolve;});
    const loading = direct.onclick();
    await tick();
    assert.equal(document.activeElement.textContent, "添付 · 投稿 12");
    document.getElementById("close-detail").focus();
    detail.scrollTop = 124;
    done({items: [file(3)]});
    await loading;
    assert.notEqual(document.activeElement.textContent, "添付 · 投稿 12", "a late read cannot interrupt scrolling");
    let failing = true;
    sandbox.api = async kind => {
      if (kind === "evidence") return {message: source};
      if (failing) throw new Error("合成の取得失敗");
      return {items: [file(4)]};
    };
    await direct.onclick();
    const retry = button(document.getElementById("message-info"), "もう一度読み込む");
    assert.ok(retry && document.activeElement === retry);
    failing = false;
    await retry.onclick();
    assert.equal(document.activeElement.textContent, "添付 · 投稿 12");
    assert.match(content(document.getElementById("message-info")), /合成の添付4/);
  } finally {
    run("closeDetail()");
    run("state").project = prior;
    sandbox.api = api;
    document.activeElement = previousFocus;
    body.remove();
    parent?.append(body);
    host.remove();
  }
}

async function checkPostNavigation() {
  // 投稿を開く keeps the open detail live until the new post has loaded; a failure leaves it usable.
  vm.runInContext("state.project = 101; document.getElementById('error').textContent = ''", sandbox);
  const open = {project_id: 101, message_id: 1, body_text: "合成の開いている投稿", body_state: "full", body_complete: true};
  sandbox.api = async kind => kind === "evidence" ? {message: open} : kind === "panel" ? {panel: {title: "合成の薬剤", items: []}} : {items: []};
  const loadPost = sandbox.api;
  for (const expandOriginal of [true, false]) {
    sandbox.api = async () => {throw new Error("合成の取得失敗");};
    await vm.runInContext("openDetail", sandbox)(open, {expandOriginal});
    const reader = document.getElementById("detail-content");
    sandbox.api = loadPost;
    await reader.querySelector(".read-problem").querySelector("button").onclick();
    assert.equal(reader.querySelector(".post-original").open, expandOriginal, "retry keeps the requested original disclosure");
  }
  await vm.runInContext("openDetail({message_id: 1})", sandbox);
  const detail = vm.runInContext("state.detailRequest", sandbox);
  const meds = button(document.getElementById("detail-content"), "この投稿の薬剤を表示");
  const panel = vm.runInContext("renderPanel", sandbox)({title: "合成", items: [{text: "合成の項目", message_id: 5}]});
  const go = button(panel, "投稿を開く");
  sandbox.api = async () => {throw new Error("合成の取得失敗");};
  await go.onclick();
  assert.equal(vm.runInContext("state.detailRequest", sandbox), detail, "a failed navigation leaves the open detail's token alone");
  assert.equal(document.getElementById("error").textContent, "合成の取得失敗");
  sandbox.api = async () => ({panel: {title: "合成の薬剤", items: []}});
  meds.onclick(); await tick();
  assert.match(content(document.getElementById("detail-content")), /合成の薬剤/, "the open detail's buttons still work");
  // Late answers: after a close, a patient change or a newer navigation they open nothing.
  const realOpen = sandbox.openDetail, opened = [];
  sandbox.openDetail = message => opened.push(message.message_id);
  const answers = [];
  sandbox.api = () => new Promise(resolve => answers.push(resolve));
  const closed = go.onclick(); vm.runInContext("closeDetail()", sandbox); answers.shift()({message: {project_id: 101, message_id: 5}}); await closed;
  const moved = go.onclick(); vm.runInContext("state.project = 102", sandbox); answers.shift()({message: {project_id: 101, message_id: 5}}); await moved;
  assert.equal(go.getAttribute("aria-busy"), null, "the lookup still releases its own button after a patient change");
  vm.runInContext("state.project = 101", sandbox);
  const other = vm.runInContext("renderPanel", sandbox)({title: "合成", items: [{text: "別の項目", message_id: 6}]});
  const first = go.onclick(), second = button(other, "投稿を開く").onclick();
  const [answerFirst, answerSecond] = answers.splice(0);
  answerSecond({message: {project_id: 101, message_id: 6}}); await second;
  answerFirst({message: {project_id: 101, message_id: 5}}); await first;
  assert.deepEqual(opened, [6]);
  for (const message of [{project_id: 102, message_id: 5}, {project_id: 101, message_id: 6}, {message_id: 5}]) {
    const mismatched = go.onclick();
    answers.shift()({message}); await mismatched;
    assert.deepEqual(opened, [6], "a mismatched or incomplete result cannot replace the detail");
    assert.match(document.getElementById("error").textContent, /患者と投稿を確認できません/);
  }
  sandbox.openDetail = realOpen;
  await checkDetailCancellation();
}
async function checkDetailCancellation() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = {api: sandbox.api, AbortController: sandbox.AbortController};
  const row = {project_id: 101, message_id: 7, body_state: "full", body_text: "合成の本文", reply_count: 0,
    stored_replies: 0, attachments: [], patient_context: []};
  const first = run("openPostButton")(7), second = run("openPostButton")(8), pending = [];
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = (kind, params, {signal}) => new Promise(resolve => pending.push({kind, params, signal, resolve}));
    const earlier = first.onclick(); await first.onclick();
    assert.equal(pending.length, 1, "ignore a second press while verifying the same search result");
    assert.equal(first.getAttribute("aria-busy"), "true");
    const later = second.onclick();
    assert.equal(first.textContent, "投稿を開く");
    assert.equal(first.getAttribute("aria-disabled"), null);
    assert.equal(pending[0].signal.aborted, true);
    pending[0].resolve({message: row}); await earlier;
    assert.equal(second.getAttribute("aria-busy"), "true", "a late response cannot end the newer lookup");
    pending[1].resolve({message: {...row, message_id: 8}}); await later;
    assert.equal(second.getAttribute("aria-expanded"), "true");
    assert.equal(second.textContent, "投稿を開く");
    assert.equal(byId("detail-replies").hidden, true);
    assert.doesNotMatch(content(byId("detail-content")), /保存済みの返信はありません|投稿に記録された情報/);
    assert.equal(pending.length, 2);
    const origin = button(run("post")(row), "詳細・返信");
    const loading = origin.onclick();
    assert.equal(second.getAttribute("aria-expanded"), "false");
    assert.equal(origin.getAttribute("aria-expanded"), "true");
    run("closeDetail()");
    assert.equal(pending[2].signal.aborted, true);
    assert.equal(origin.getAttribute("aria-expanded"), "false");
    pending[2].resolve({message: row}); await loading;
    assert.equal(byId("detail-content").children.length, 0);
    await run("openDetail")({...row, reply_count: 1}, {fromEvidence: true});
    assert.match(content(byId("detail-content")), /未取得の返信があります/);
    assert.equal(byId("detail-replies").hidden, false);
    run("closeDetail()");
    const typing = first.onclick();
    run("stopPostSearch()");
    assert.equal(pending[3].signal.aborted, true);
    pending[3].resolve({message: row}); await typing;
    assert.equal(byId("detail-content").children.length, 0);
  } finally {
    run("closeDetail()");
    Object.assign(sandbox, previous);
  }
}
async function checkDetailPanelReads() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const saved = {api: sandbox.api, AbortController: sandbox.AbortController};
  const root = {project_id: 101, message_id: 51, body_state: "full", body_text: "合成の投稿",
    stored_replies: 1, reply_count: 1, attachments: [], patient_context: []};
  const reply = {project_id: 101, parent_id: 51, message_id: 52, body_state: "full", body_text: "合成の返信"};
  const pending = [];
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = (kind, {message}, {signal}) => kind === "thread" ? {items: [reply]} :
      new Promise((resolve, reject) => pending.push({kind, message, signal, resolve, reject}));
    await run("openDetail")(root, {fromEvidence: true});
    const [postTools, replyTools] = byId("detail-content").querySelectorAll(".message-tools");
    const files = button(replyTools, "添付・記録の状態"), meds = button(replyTools, "この返信の薬剤");
    const first = files.onclick();
    files.onclick(); // Collapse and reopen the same reply before either part has arrived.
    const [oldFile, oldContext] = pending.splice(0);
    assert.ok(oldFile.signal.aborted && oldContext.signal.aborted);
    const next = files.onclick();
    const [file, context] = pending.splice(0);
    const earlier = meds.onclick(), other = button(postTools, "この投稿の薬剤を表示").onclick(), latest = meds.onclick();
    const [oldMeds, postMeds, replyMeds] = pending.splice(0);
    assert.deepEqual([file, context, postMeds, replyMeds].map(r => [r.kind, r.message]),
      [["attachments", 52], ["evidence", 52], ["panel", 51], ["panel", 52]]);
    assert.ok(oldMeds.signal.aborted);
    assert.ok([file, context, postMeds, replyMeds].every(read => !read.signal.aborted));
    replyMeds.resolve({panel: {title: "合成の返信薬", items: []}});
    postMeds.resolve({panel: {title: "合成の投稿薬", items: []}});
    file.resolve({items: [{name: "合成の新しい添付", state: "failed"}]});
    context.resolve({message: {...reply, patient_context: [{text: "合成の新しい背景"}]}});
    await Promise.all([next, latest, other]);
    oldMeds.reject(new Error("合成の遅延エラー"));
    oldFile.resolve({items: [{name: "合成の古い添付"}]});
    oldContext.reject(new Error("合成の遅延エラー"));
    await Promise.all([first, earlier]);
    assert.match(content(postTools), /合成の投稿薬/);
    assert.match(content(replyTools), /合成の返信薬[\s\S]*合成の新しい添付[\s\S]*合成の新しい背景/);
    assert.doesNotMatch(content(replyTools), /合成の古い添付|取得できませんでした/);
    assert.equal(document.activeElement, replyTools.querySelector("h2"));
    const closing = meds.onclick();
    const [last] = pending;
    run("closeDetail()");
    assert.ok(last.signal.aborted);
    last.resolve({panel: {title: "合成の閉じた薬剤", items: []}});
    await closing;
    assert.doesNotMatch(content(replyTools), /合成の閉じた薬剤/);
  } finally {
    run("closeDetail()");
    Object.assign(sandbox, saved);
  }
}
async function checkSearchSteps() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const state = run("state"), api = sandbox.api, saved = {project: state.project, openPatient: state.openPatient, search: state.search};
  const bar = byId("detail-hits"), prev = byId("hit-previous"), next = byId("hit-next"), position = byId("hit-position");
  const first = {source: "chat", message_id: 11, project_id: 101, text: "合成の本文"};
  const attachment = {source: "attachment_ocr", message_id: 12, project_id: 102, artifact_id: 6,
    page: 1, source_span: [0, 2], excerpt: ["", "合成", "の添付"]};
  const row = {project_id: 101, message_id: 11, body_text: "合成の本文", body_state: "full", stored_replies: 0,
    reply_count: 0, patient_context: [], attachments: []};
  const reads = [];
  let respond;
  try {
    state.project = 101;
    state.openPatient = {project_id: 101, project_ids: [101, 102]};
    const search = state.search = run("searchResults")("合成");
    sandbox.api = async (kind, {project, message}) => {
      if (kind === "attachments") return {items: [{message_id: 12, state: "downloaded", attachment_id: 1,
        ocr: {state: "complete", artifact_id: 6, pages: [1, 2].map(page => ({page, text: "合成" + page}))}}]};
      assert.equal(kind, "evidence");
      reads.push([project, message]);
      return respond ? new Promise(resolve => {respond = resolve;}) : {message: {...row, project_id: project, message_id: message}};
    };
    const page = items => run("addSourceResults")(search, {state: "searched", items, notes: []});
    page([first, {text: "参照先なし"}]);
    const open = button(search.list, "投稿を開く");
    await open.onclick();
    assert.equal(bar.hidden, true);
    page([attachment, {...attachment, page: 2}]);
    assert.equal(bar.hidden, false);
    assert.equal(position.textContent, "検索結果 1 / 3");
    assert.equal(prev.disabled, true);
    assert.deepEqual(reads, [[101, 11]], "paging and highlighting do not prefetch evidence");
    respond = true;
    const load = next.onclick();
    await next.onclick();
    assert.deepEqual(reads, [[101, 11], [102, 12]], "one lookup of the actual linked room");
    respond({message: {...row, message_id: 12}});
    await load;
    assert.match(position.textContent, /照合できません/);
    assert.equal(open.getAttribute("aria-expanded"), "true");
    assert.match(content(byId("detail-content")), /合成の本文/);
    respond = null;
    await next.onclick();
    assert.match(content(byId("detail-position")), /MCS ID 102[\s\S]*添付 1ページ/);
    assert.equal(open.getAttribute("aria-expanded"), "false");
    await next.onclick();
    assert.match(content(byId("detail-position")), /添付 2ページ/);
    assert.equal(position.textContent, "検索結果 3 / 3");
    assert.equal(next.disabled, true);
    await prev.onclick();
    assert.equal(position.textContent, "検索結果 2 / 3");
    const selected = state.detailOpener, stale = next.onclick;
    respond = true;
    const closing = prev.onclick();
    run("closeDetailByReader()");
    assert.equal(selected.scrollOptions.block, "nearest");
    respond({message: row});
    await closing;
    assert.equal(bar.hidden, true);
    assert.equal(byId("detail-content").children.length, 0);
    const count = reads.length;
    run("stopPostSearch()");
    await stale();
    assert.equal(reads.length, count);
  } finally {
    run("closeDetail()");
    Object.assign(state, saved);
    sandbox.api = api;
  }
}
async function checkSideStatus() {
  // いまの状況: up to five items per card, a short failure line, and nothing drawn for a patient no longer selected.
  const rail = document.getElementById("side-status");
  const answers = {};
  sandbox.api = (kind, params) => new Promise((resolve, reject) => {assert.equal(kind, "panel"); answers[`${params.project}:${params.section}`] = {resolve, reject};});
  vm.runInContext("state.project = 101", sandbox);
  const stale = vm.runInContext("loadSideStatus()", sandbox);
  vm.runInContext("state.project = 102", sandbox);
  answers["101:signals"].resolve({panel: {items: [{text: "古い患者の合成シグナル"}]}});
  answers["101:replies"].reject(new Error("old"));
  await stale;
  assert.doesNotMatch(content(rail), /古い患者|取得できませんでした/);
  const fresh = vm.runInContext("loadSideStatus()", sandbox);
  const items = Array.from({length: 7}, (_, index) => ({text: `合成シグナル${index + 1}`, source: "11/16 看護師 #1"}));
  answers["102:signals"].resolve({panel: {items, notes: ["判定完了は未確認です。判定済みの分を表示しています。"]}});
  answers["102:replies"].reject(new Error("合成の失敗"));
  await fresh;
  const text = content(rail);
  assert.match(text, /いまの状況/);
  assert.match(text, /合成シグナル5/);
  assert.doesNotMatch(text, /合成シグナル6/);
  assert.match(text, /続きは「すべて見る」/);
  assert.match(text, /判定完了は未確認です。判定済みの分を表示しています。/);
  assert.match(text, /連絡・返答の確認[\s\S]*取得できませんでした/);
  sandbox.api = () => new Promise(() => {});
  button(rail, "すべて見る").onclick();
  assert.equal(vm.runInContext("state.panel", sandbox), "signals");
  vm.runInContext("state.panel = ''; state.project = null", sandbox);
  await vm.runInContext("loadSideStatus()", sandbox);
  assert.equal(rail.children.length, 0, "no patient, no rail");
}
async function checkReviewFixes() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  // Stamp tone: every non-complete wording of stamp_format is amber; actor names such as 氏名不明 are not.
  const tone = line => run("post")({message_id: 1, body_state: "full", body_complete: true, stamp_line: line}).children[1].children.find(node => node.className === "post-footer").children.find(node => node.textContent === line).className;
  for (const line of ["スタンプ 未取得", "スタンプ 未取得・再取得失敗", "スタンプ 👍2 · 押した人 取得失敗", "スタンプ 👍2 · 押した人 古い情報", "押した人（取得状態不明）: なし", "スタンプ 👍1 · 11-18 10:00時点・再取得失敗"]) assert.equal(tone(line), "chip chip-warn", line);
  for (const line of ["スタンプ なし · 11-18 10:00時点", "スタンプ 👍1 氏名不明 · 11-18 10:00時点", "スタンプ 👍1 · 投稿時点"]) assert.equal(tone(line), "chip chip-muted", line);
  // On phones the page scrolls, not the main column: the newest post is scrolled to on the page.
  const page = new Element("html"); page.scrollHeight = 900; document.scrollingElement = page;
  sandbox.getComputedStyle = node => ({overflowY: node === byId("timeline-panel") ? "visible" : "auto"});
  run("state.project = 101; state.panel = ''; state.query = ''");
  byId("timeline").hidden = false;
  sandbox.api = async () => ({project_id: 101, items: [{project_id: 101, message_id: 1, posted_at_ts: 1793491200, body_state: "full", body_text: "合成"}], next_cursor: null});
  await run("loadTimeline()");
  assert.equal(page.scrollTop, 900);
  // A long latest post starts under the sticky patient name. Header updates
  // must leave older content alone when the reader has already moved away.
  const entries = byId("timeline"), last = entries.lastElementChild, head = byId("page-head");
  let gap = 0;
  page.clientHeight = 300;
  head.getBoundingClientRect = () => ({height: 100});
  last.getBoundingClientRect = () => ({top: 560 + gap - page.scrollTop});
  entries.getBoundingClientRect = () => ({top: 120 + gap - page.scrollTop});
  run("showLatestPost()");
  assert.equal(page.scrollTop, 460);
  // A separate switcher is sticky only when the visible reading area is tall enough.
  const controls = byId("view-bar"), panel = byId("timeline-panel");
  // Keep the whole multiline field visible when the browser only scrolls to its caret.
  const reveals = [];
  for (const tag of ["textarea", "button", "input"]) {
    const field = new Element(tag);
    field.scrollIntoView = opts => reveals.push([tag, opts.block, opts.inline]);
    panel.listeners.focusin({target: field});
  }
  assert.deepEqual(reveals, [["textarea", "nearest", "nearest"]]);
  controls.offsetHeight = 56;
  run("keepReadingPosition")(() => controls.classList.add("pinned"));
  assert.equal(page.scrollTop, 404);
  panel.getBoundingClientRect = () => ({top: 380 - page.scrollTop});
  run("showPanelStart()");
  assert.equal(page.scrollTop, 224);
  // A short panel must start below the site toolbar as well as the name and tabs.
  const site = byId("site-header");
  site.offsetHeight = 52;
  document.body.classList.add("pin-site");
  run("showPanelStart()");
  assert.equal(page.scrollTop, 172);
  run("showLatestPost()");
  assert.equal(page.scrollTop, 352);
  document.body.classList.remove("pin-site");
  delete site.offsetHeight;
  controls.classList.remove("pinned");
  run("showPanelStart()");
  assert.equal(page.scrollTop, 280);
  delete panel.getBoundingClientRect;
  delete controls.offsetHeight;
  run("showLatestPost()");
  assert.equal(page.scrollTop, 460);
  page.scrollTop -= 125;
  run("keepReadingPosition")(() => {gap = 80;});
  assert.equal(page.scrollTop, 415);
  assert.equal(last.getBoundingClientRect().top, 225);
  // A rotation wraps the preceding posts before the resize listener runs.
  // Follow the same paragraph even when the visible post also changes height.
  const active = document.activeElement, article = new Element("article");
  article.className = "post";
  article.isConnected = true;
  article.getClientRects = () => [article.getBoundingClientRect()];
  entries.prepend(article);
  let height = 200, origin = 450;
  article.getBoundingClientRect = () => ({top: origin - page.scrollTop, height});
  document.activeElement = document.body;
  document.elementFromPoint = () => article;
  document.querySelector = () => null;
  page.scrollTop = 450;
  const marker = run("readingAnchor()"), restore = () => run("restoreReadingAnchor")(marker);
  origin = 320; height = 140;
  restore();
  assert.equal(page.scrollTop, 290);
  page.scrollTop = 330;
  const field = new Element("textarea");
  panel.append(field);
  document.activeElement = field;
  field.scrollIntoView = opts => reveals.push(["editor", opts.block, opts.inline]);
  restore(); assert.equal(page.scrollTop, 330, "keep an active editor visible");
  assert.deepEqual(reveals.pop(), ["editor", "nearest", "nearest"]);
  const editor = new Element("form");
  panel.append(editor);
  editor.append(field);
  // A named form control can appear as a property on the form.
  editor.managesReadingFocus = field;
  restore();
  assert.deepEqual(reveals.pop(), ["editor", "nearest", "nearest"]);
  editor.remove();
  const order = new Element("button");
  order.setAttribute("data-reading-row", "true");
  panel.append(order);
  document.activeElement = order;
  order.scrollIntoView = opts => reveals.push(["row", opts.block, opts.inline]);
  restore();
  assert.deepEqual(reveals.pop(), ["row", "nearest", "nearest"]);
  document.querySelector = () => new Element("dialog");
  restore();
  assert.equal(reveals.some(([kind]) => kind === "row"), false);
  order.remove();
  document.activeElement = document.body;
  document.querySelector = () => new Element("dialog");
  restore(); assert.equal(page.scrollTop, 330, "leave an open dialog in control");
  document.querySelector = () => null;
  article.isConnected = false;
  restore(); assert.equal(page.scrollTop, 330, "ignore the previous tab");
  article.isConnected = true;
  run("++state.mainRequest");
  restore(); assert.equal(page.scrollTop, 330, "ignore the previous patient");
  article.remove();
  delete document.elementFromPoint; delete document.querySelector;
  document.activeElement = active;
  delete head.getBoundingClientRect; delete entries.getBoundingClientRect; delete last.getBoundingClientRect;
  sandbox.api = async () => ({panel: {title: "合成", items: []}});
  run("state.panel = 'summary'"); await run("loadPanel()");
  assert.equal(page.scrollTop, 0);
  delete sandbox.getComputedStyle; run("state.panel = ''");
  // The chosen record keeps keyboard focus across the rebuild of the index beside it.
  run("state.sections = [['', 'タイムライン'], ['summary', 'まとめ']]; viewTabs()");
  sandbox.api = () => new Promise(() => {});
  const index = byId("record-index"), records = () => index.querySelectorAll(".ledger-link");
  for (const rail of [true, false]) {
    index.classList.toggle("rail", rail);
    index.open = true;
    run("state.panel = ''; viewTabs()");
    const summary = records()[1];
    summary.focus(); summary.onclick();
    assert.notEqual(records()[1], summary);
    assert.equal(records()[1]["aria-current"], "true");
    assert.equal(document.activeElement, rail ? records()[1] : index.querySelector("summary"));
    assert.equal(index.open, rail, "the index over the record closes after a choice");
    assert.match(content(index.querySelector("summary")), /まとめ/);
  }
  run("state.panel = ''");
  // Esc closes the open detail and focus returns to the opener; with the sheet open, Esc closes the sheet first.
  const opener = new Element("button"); opener.focus();
  sandbox.api = async kind => kind === "evidence" ? {message: {project_id: 101, message_id: 1, body_state: "full", body_complete: true}} : {items: []};
  await run("openDetail({message_id: 1})");
  assert.equal(document.activeElement, byId("close-detail"));
  byId("detail").append(byId("close-detail")); byId("close-detail").focus();
  byId("detail").classList.add("open");
  run("shell.openList(true)");
  assert.equal(document.activeElement, byId("close-list"), "do not summon a keyboard just to open the drawer");
  assert.equal(byId("workspace").inert, true);
  assert.equal(byId("site-header").inert, true);
  assert.equal(byId("sidebar").role, "dialog");
  assert.equal(byId("sidebar")["aria-modal"], "true");
  byId("patient-search").focus();
  assert.ok(listeners.pointerdown?.length, "the drawer listens for an outside press");
  listeners.pointerdown.forEach(handler => handler({target: byId("workspace")}));
  assert.equal(document.body.classList.contains("list-open"), false, "an outside press closes the drawer");
  assert.equal(document.activeElement, byId("close-detail"), "the outside press restores the drawer's opener");
  run("shell.openList(true)");
  byId("patient-search").focus();
  const exitList = {key: "Escape", target: byId("patient-search"), preventDefault() {this.defaultPrevented = true;}};
  listeners.keydown.forEach(handler => handler({...exitList, keyCode: 229}));
  assert.equal(document.body.classList.contains("list-open"), true, "do not close under an IME");
  listeners.keydown.forEach(handler => handler(exitList));
  assert.equal(exitList.defaultPrevented, true, "a native search field must not clear on the same Escape");
  assert.equal(document.body.classList.contains("list-open"), false); assert.equal(byId("workspace").inert, false);
  assert.equal(byId("site-header").inert, false);
  assert.equal(byId("sidebar").role, undefined);
  assert.equal(byId("sidebar")["aria-modal"], undefined);
  assert.equal(byId("patients-toggle")["aria-expanded"], "false");
  assert.equal(document.activeElement, byId("close-detail"), "the sheet hands focus back to its opener");
  const insideDialog = {key: "Escape", target: {closest: selector => selector === "dialog[open]"}};
  listeners.keydown.forEach(handler => handler(insideDialog));
  assert.equal(byId("detail").classList.contains("open"), true, "Escape closes only the dialog above a detail");
  listeners.keydown.forEach(handler => handler({key: "Escape"}));
  assert.equal(byId("detail").classList.contains("open"), false);
  assert.equal(document.activeElement, opener, "the detail hands focus back to its opener");
  // A touch can leave a previous input focused until the drawer opens.
  const currentRow = new Element("button");
  currentRow.className = "patient selected";
  byId("patients").append(currentRow);
  byId("message-search").focus();
  byId("patients-toggle").click();
  assert.equal(document.activeElement, currentRow, "focus the active MCS row without editing");
  byId("close-list").click();
  assert.equal(document.activeElement, byId("patients-toggle"), "do not reopen the keyboard behind the drawer");
  currentRow.remove();
  // Context preview: the post date beside the label, the scope note on its own line.
  run("state.project = 101");
  sandbox.api = async () => ({sections: [{label: "アレルギー", items: [{subject: "patient", text: "合成", posted_at_ts: null, scope_note: "続きあり・分類範囲は未確認"}]}]});
  await run("loadPatientContext(101)");
  const brief = find(byId("patient-context"), node => node.className === "context-brief");
  assert.match(content(brief), /日付未取得/);
  assert.equal(brief.children.find(node => node.className === "context-scope").textContent, "続きあり・分類範囲は未確認");
  // The rail shows each item's kind.
  sandbox.api = async (kind, params) => ({panel: {items: params.section === "signals" ? [{group: "合成の種類", text: "合成の未解消"}] : []}});
  await run("loadSideStatus()");
  assert.match(content(byId("side-status")), /合成の種類[\s\S]*合成の未解消/);
}
function checkTabRow() {
  // The shared tab strip of the prescription, visit and profile screens: arrow keys move focus, a press chooses.
  const run = code => vm.runInContext(code, sandbox), box = new Element("div");
  const strip = run("tabs")([["", "一覧"], ["a", "合成A"], ["b", "合成B"], ["c", "合成C"]], "",
    () => assert.fail("moving focus never opens a section"), {controls: "synthetic-panel"});
  box.append(strip);
  assert.equal(strip.role, "tablist");
  assert.ok(strip.children.every(tab => tab.role === "tab" && tab["aria-controls"] === "synthetic-panel"));
  assert.deepEqual(strip.children.map(tab => tab.tabIndex), [0, -1, -1, -1]);
  const key = (index, key) => {
    let handled = false;
    strip.onkeydown({key, target: strip.children[index], preventDefault() {handled = true;}});
    assert.ok(handled);
    return strip.children.indexOf(document.activeElement);
  };
  const rowClass = box.className;
  box.className = "pinned";
  assert.equal(key(0, "ArrowLeft"), 3);
  assert.equal(strip.children[3].scrollOptions, undefined, "a pinned tab must not move the page");
  box.className = rowClass;
  assert.equal(key(3, "ArrowRight"), 0);
  assert.equal(strip.children[0].scrollOptions.inline, "nearest");
  assert.equal(key(0, "End"), 3);
  assert.equal(key(3, "Home"), 0);
  assert.equal(key(0, "ArrowRight"), 1);
  assert.deepEqual(strip.children.map(tab => tab.tabIndex), [-1, 0, -1, -1]);
  assert.equal(strip.children[0]["aria-selected"], "true");
  strip.listeners.focusout({relatedTarget: document.body});
  assert.deepEqual(strip.children.map(tab => tab.tabIndex), [0, -1, -1, -1]);
  Object.assign(strip, {clientWidth: 200, scrollLeft: 0});
  // revealTab brings the chosen tab in with room around it, from either side.
  const tab = {offsetLeft: 400, offsetWidth: 100};
  strip.scrollLeft = 0; run("revealTab")(strip, tab, 40); assert.equal(strip.scrollLeft, 340);
  strip.scrollLeft = 450; run("revealTab")(strip, tab, 40); assert.equal(strip.scrollLeft, 360);
}
// Every kind of record stays reachable: from the server's list, the requests, a search and the registered data.
async function checkRecordIndex() {
  const run = code => vm.runInContext(code, sandbox), state = run("state"), home = run("hc");
  const index = document.getElementById("record-index"), links = () => index.querySelectorAll(".ledger-link");
  const before = {sections: state.sections, panel: state.panel, query: state.query, project: state.project, onSelect: state.onSelect};
  const old = {...home}, api = sandbox.api, opened = [];
  try {
    sandbox.api = async kind => {
      if (kind === "sections") return {items: [{key: "states", label: "患者の状態"}, {key: "synthetic-kind", label: "合成の新しい記録"}]};
      throw Error("合成の取得失敗");
    };
    Object.assign(state, {project: 101, panel: "", query: ""});
    Object.assign(home, {resident: true, readOnly: false, user: {staff_id: 7}});
    await run("loadSections()");
    const keys = () => links().map(node => node.dataset.view);
    assert.deepEqual(keys(), ["", "@requests", "states", "synthetic-kind", "registered"]);
    assert.equal(index.querySelector("[role=tablist], [role=tab], select"), null);
    assert.equal(document.getElementById("view-content").role, "region");
    state.query = "合成";
    run("viewTabs()");
    assert.deepEqual(keys(), ["", "@search", "@requests", "states", "synthetic-kind", "registered"]);
    assert.deepEqual(links().filter(node => node["aria-current"]).map(node => node.dataset.view), ["@search"]);
    Object.assign(state, {query: ""});
    home.readOnly = true;
    run("viewTabs()");
    assert.deepEqual(keys(), ["", "states", "synthetic-kind", "registered"], "a viewer is not offered the requests");
    // The patient's sheet opens any of them at once, in the room linked to that patient.
    const room = {project_id: 101, kind: "patient_room"}, nav = run("hcNav"), openRoom = nav.openPatientRoom;
    nav.openPatientRoom = async (patient, link, key) => {opened.push([patient, link.project_id, key]);};
    try {
      let current = true;
      const card = run("mcsCard")(room, () => current, 4, {project: 101, result: Promise.resolve(null)});
      const entries = card.querySelectorAll(".ledger-link");
      assert.deepEqual(entries.map(node => node.dataset.view), ["states", "synthetic-kind", "registered"]);
      for (const entry of entries) await entry.onclick();
      assert.deepEqual(opened.splice(0), [[4, 101, "states"], [4, 101, "synthetic-kind"], [4, 101, "registered"]]);
      current = false;
      entries[0].onclick();
      assert.deepEqual(opened, [], "an entry of the previous patient does nothing");
    } finally {nav.openPatientRoom = openRoom;}
    const linked = {patient: 4, target: "synthetic-kind", ...room};
    await run("selectPatient")({...room, patient_name: "合成 花子", message_count: 0}, {linked});
    assert.equal(state.panel, "synthetic-kind", "the room opens on the record chosen on the sheet");
    assert.deepEqual(links().filter(node => node["aria-current"]).map(node => node.dataset.view), ["synthetic-kind"]);
  } finally {
    run("stopPatientReads()");
    sandbox.api = api;
    for (const key of Object.keys(home)) if (!Object.hasOwn(old, key)) delete home[key];
    Object.assign(home, old);
    Object.assign(state, before);
    run("viewTabs()");
  }
}
// The sheet can be drawn before the list of records arrives, or after that read failed.
async function checkSheetRecordEntries() {
  const run = code => vm.runInContext(code, sandbox), state = run("state"), home = run("hc"), nav = run("hcNav");
  const before = {sections: state.sections, sectionsFailed: state.sectionsFailed, project: state.project};
  const old = {page: home.page, readOnly: home.readOnly, enabled: home.enabled, resident: home.resident};
  const api = sandbox.api, openRoom = nav.openPatientRoom, banner = document.getElementById("error");
  const shown = [banner.hidden, banner.textContent], opened = [], waiting = [];
  const list = {items: [{key: "states", label: "患者の状態"}]};
  let patient = 4;
  const sheet = id => {
    const card = run("mcsCard")({project_id: 100 + id, kind: "patient_room", ...(id === 5 ? {patient_name: "合成 花子"} : {})}, () => patient === id, id,
      {project: 100 + id, result: Promise.resolve(null)});
    home.page = sandbox.el("div", null, "hc-page", card);
    document.body.append(home.page);
    return card;
  };
  const keys = card => card.querySelectorAll(".ledger-link").map(node => node.dataset.view);
  const settleRead = async (index, error) => {
    if (error) waiting[index].reject(error); else waiting[index].resolve(list);
    for (let i = 0; i < 5; i++) await tick();
  };
  try {
    sandbox.api = kind => kind === "sections" ? new Promise((resolve, reject) => waiting.push({resolve, reject}))
      : Promise.reject(Error("合成の取得失敗"));
    nav.openPatientRoom = async (id, link, key) => {opened.push([id, link.project_id, key]);};
    Object.assign(home, {readOnly: true, enabled: false, resident: false});
    Object.assign(state, {sections: [["", "タイムライン"]], sectionsFailed: false, project: null});
    // The patient's sheet comes first.
    run("loadSections()");
    const first = sheet(4);
    assert.equal(first.querySelector(".ledger-links").getAttribute("aria-label"), "名称を確認できない部屋の記録");
    assert.deepEqual(keys(first), []);
    await settleRead(0);
    assert.deepEqual(keys(first), ["states", "registered"], "the entries follow the list");
    await first.querySelectorAll(".ledger-link")[0].onclick();
    assert.deepEqual(opened.splice(0), [[4, 104, "states"]]);
    // A failed read says so and can be tried again in place.
    home.page.remove();
    state.sections = [["", "タイムライン"]];
    run("loadSections()");
    const failed = sheet(4);
    await settleRead(1, Error("合成の取得失敗"));
    assert.match(content(failed), /記録の一覧を読み込めませんでした/);
    const again = failed.querySelector(".sheet-records").querySelector(".read-problem").querySelector("button");
    again.onclick();
    await settleRead(2);
    assert.deepEqual(keys(failed), ["states", "registered"]);
    assert.equal(failed.querySelector(".sheet-records").querySelector(".read-problem"), null);
    assert.equal(banner.hidden, true, "the page no longer reports the failed read");
    // The list arrives after another patient was opened: each card keeps its own room.
    home.page.remove();
    state.sections = [["", "タイムライン"]];
    run("loadSections()");
    const left = sheet(4);
    home.page.remove();
    patient = 5;
    const next = sheet(5);
    await settleRead(3);
    assert.equal(next.querySelector(".ledger-links").getAttribute("aria-label"), "合成 花子の記録");
    assert.deepEqual(keys(left), [], "the previous patient's card is not drawn again");
    await next.querySelectorAll(".ledger-link")[0].onclick();
    assert.deepEqual(opened, [[5, 105, "states"]]);
    // A card still on the page whose turn has ended stays as it is.
    state.sections = [["", "タイムライン"]];
    run("loadSections()");
    patient = 4;
    await settleRead(4);
    assert.deepEqual(next.querySelectorAll(".ledger-link").length, 2);
    next.querySelectorAll(".ledger-link")[0].onclick();
    assert.equal(opened.length, 1);
  } finally {
    home.page?.remove();
    sandbox.api = api;
    nav.openPatientRoom = openRoom;
    Object.assign(home, old);
    Object.assign(state, before);
    [banner.hidden, banner.textContent] = shown;
    run("viewTabs()");
  }
}
// Beside the record the index shows no name to press. Closing it there would leave no way to open it again.
async function checkRecordIndexEscape() {
  const run = code => vm.runInContext(code, sandbox), index = document.getElementById("record-index");
  const before = {open: index.open, rail: index.classList.contains("rail"), body: document.body.className};
  const press = () => {
    const event = Object.assign(new sandbox.Event("keydown", {bubbles: true, cancelable: true}), {key: "Escape"});
    index.querySelector(".ledger-link").dispatchEvent(event);
    if (!event.propagationStopped) for (const handler of listeners.keydown) handler(event);
    return event;
  };
  try {
    run("viewTabs()");
    for (const rail of [true, false]) {
      index.classList.toggle("rail", rail);
      index.open = true;
      document.body.classList.add("list-open");
      const event = press();
      assert.equal(index.open, rail);
      assert.equal(event.propagationStopped, !rail, "the page handles Escape unless the index used it");
      assert.equal(document.body.classList.contains("list-open"), !rail);
      if (!rail) assert.ok(document.activeElement === index.querySelector("summary"));
    }
  } finally {
    run("shell").openList(false);
    index.classList.toggle("rail", before.rail);
    index.open = before.open;
    document.body.className = before.body;
  }
}
async function checkDisplayGaps() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  // F1: a complete post with no text has no body; only an incomplete one is 未取得.
  const body = row => run("postBody")(row).textContent;
  assert.equal(body({body_state: "full", body_text: ""}), "本文なし");
  assert.equal(body({body_state: "full", body_text: null}), "本文なし");
  assert.equal(body({body_state: "snippet", body_text: ""}), "本文未取得");
  assert.equal(body({body_state: "unknown", body_text: null}), "本文未取得");
  assert.equal(body({body_state: "deleted", body_text: null}), "削除された投稿");
  assert.equal(body({body_state: "snippet", body_text: "合成の一部"}), "合成の一部");
  // F2: the attachment chip says what is missing and turns amber.
  const files = groups => {const node = run("attachmentChip")(groups); return node && `${node.className}|${node.textContent}`;};
  assert.equal(files([]), null);
  assert.equal(files([{state: "downloaded", count: 2}, {state: "pruned", count: 1}]), "chip chip-muted|添付 3件");
  assert.equal(files([{state: "downloaded", count: 1}, {state: "failed", count: 1}, {state: "pending", count: 2}]), "chip chip-warn|添付 4件（取得失敗 1・未取得 2）");
  // F2: every attachment state, reason, size, OCR state, page and finding is shown.
  const entry = file => content(run("attachmentEntry")(file));
  const failed = entry({attachment_id: 1, name: "合成.pdf", state: "failed", bytes: 0, error: "download_failed", ocr: {state: "unavailable", page_count: 0}});
  assert.match(failed, /ファイル: 取得失敗/); assert.match(failed, /理由: ダウンロードに失敗/); assert.match(failed, /原本を取得できていないため作成できません/);
  assert.doesNotMatch(failed, /0 B/);
  assert.match(entry({attachment_id: 2, state: "downloaded", bytes: 2048, error: "not_recorded", ocr: {state: "failed"}}), /文字記録: 作成に失敗[\s\S]*2 KB/);
  assert.match(entry({attachment_id: 3, state: "downloaded", bytes: 10, ocr: {state: "unsupported"}}), /対応していない形式/);
  const unknownError = entry({attachment_id: 4, state: "failed", error: "something_new", ocr: {}});
  assert.match(unknownError, /文字記録: 状態を確認できません/); assert.match(unknownError, /理由: 理由を判別できません/); assert.doesNotMatch(unknownError, /something_new/);
  assert.match(entry({attachment_id: 8, state: "failed", error: "http_404", ocr: {}}), /理由: MCS サーバーのエラー（HTTP 404）/);
  assert.match(entry({attachment_id: 9, state: "pending", error: "rate_limited", ocr: {}}), /理由: MCS サーバーから時間をおくよう求められました/);
  const rejected = run("attachmentEntry")({attachment_id: 5, state: "downloaded", bytes: 10, ocr: {state: "rejected_by_policy", original_project_url: "https://example.invalid/project/101"}});
  const link = find(rejected, node => node.tagName === "a");
  assert.equal(link.href, "https://example.invalid/project/101"); assert.equal(link.rel, "noreferrer noopener");
  assert.match(content(rejected), /表の読み取りが不確かなため除外/);
  const unsafe = run("attachmentEntry")({attachment_id: 6, state: "downloaded", ocr: {state: "rejected_by_policy", original_project_url: "file:///Users/synthetic/a.pdf"}});
  assert.equal(find(unsafe, node => node.tagName === "a"), null, "never a link to a local file");
  const read = run("attachmentEntry")({attachment_id: 7, state: "pruned", bytes: 3145728, ocr: {state: "complete", original_available: false,
    pages: [{page: 1, text: "合成の1ページ目"}, {page: 2, text: ""}, {page: 3, text: null}],
    medical: {sections: [{heading: "傷病名"}, {heading: "傷病名"}, {heading: null}], pump_candidates: [{page: 1, label: "持続量", raw_value: "1mL/h", status: "needs_review"}]}}});
  const readText = content(read);
  assert.match(readText, /3\.0 MB/); assert.match(readText, /保持期間を過ぎています/);
  assert.match(readText, /1ページ[\s\S]*合成の1ページ目[\s\S]*2ページ[\s\S]*（文字なし）[\s\S]*3ページ[\s\S]*記録されていません/);
  assert.match(readText, /文書の見出し: 傷病名\n/); assert.match(readText, /1ページ 持続量: 1mL\/h[\s\S]*要確認/);
  // An empty document whose only table could not be read is not shown as having nothing in it.
  const tables = content(run("attachmentEntry")({attachment_id: 10, state: "downloaded", bytes: 10, ocr: {state: "empty", tables_unrecovered: 2,
    pages: [{page: 1, text: "", tables_unrecovered: 2}]}}));
  assert.match(tables, /読み取れなかった表が 2件あり、文字記録に含まれていません。原本を確認してください。/);
  assert.match(tables, /1ページ[\s\S]*（文字なし）[\s\S]*このページの表 2件は読み取れなかったため含まれていません/);
  assert.doesNotMatch(content(run("attachmentEntry")({attachment_id: 11, state: "downloaded", ocr: {state: "complete", pages: [{page: 1, text: "合成"}]}})), /読み取れなかった表/);
  // F3: physicians' 見ました is 未観測 (never 未読); unknown says so, with the reason in the detail.
  const viewed = (value, detailed = false) => {const node = run("physicianChip")(value, detailed); return node && node.textContent;};
  assert.equal(viewed(null), null);
  assert.equal(viewed({state: "known", physicians: 2, viewed_observed: 1, not_observed: 1}), "医師 見ました未観測 1/2");
  assert.equal(viewed({state: "known", physicians: 0, not_observed: 0}), null);
  assert.equal(viewed({state: "unknown", reason: "care_team_not_current"}), "医師 見ました 確認できません");
  assert.equal(viewed({state: "unknown", reason: "care_team_not_current"}, true), "医師 見ました 確認できません（ケアチーム情報が最新ではありません）");
  const own = run("post")({message_id: 1, body_state: "full", body_complete: true, body_text: "合成", physician_viewed: {state: "known", physicians: 3, not_observed: 2}});
  assert.match(content(own), /医師 見ました未観測 2\/3/); assert.doesNotMatch(content(own), /未読/);
  // F3: the year appears when it is not the current one.
  assert.match(run("postTime")(1700000000), /2023/);
  assert.doesNotMatch(run("postTime")(run("Date.now()") / 1000), new RegExp(String(new Date(Date.UTC(2026, 11, 31)).getUTCFullYear())));
  // F3: browser errors are worded for the reader.
  const previousFetch = sandbox.fetch;
  sandbox.api = realApi;
  sandbox.fetch = async () => {throw new TypeError("Failed to fetch");};
  await assert.rejects(run("api")("timeline"), error => error.code === "connection_failed" &&
    error.message === "通信できませんでした。電波やネットワークの状態を確かめてください。");
  const recovery = run("connection.recovery");
  assert.ok(recovery);
  sandbox.fetch = async () => ({ok: true, json: async () => {throw new SyntaxError("Unexpected token <");}});
  await assert.rejects(run("api")("timeline"), /応答を読み取れませんでした/);
  assert.equal(run("connection.recovery"), recovery, "a malformed response cannot finish recovery");
  // F3: dates and routine coverage notes live in the background, not above and below each timeline.
  run("state.generation = null");
  sandbox.fetch = async () => ({ok: true, json: async () => ({snapshot: {generation_id: "g", generated_at: run("Date.now()") / 1000 - 600}, warnings: ["history_completeness_unverified", "synthetic_new_warning"], items: []})});
  await run("api")("timeline");
  assert.equal(byId("refresh").classList.contains("stale"), false);
  assert.equal(byId("refresh").getAttribute("aria-description"), null);
  const dataNote = new Element("p"), background = new Element("details");
  dataNote.className = "context-data-time"; background.className = "context-records";
  background.append(dataNote);
  byId("patient-context").replaceChildren(background);
  run("snapshotNote()");
  // This check renders the response directly. Complete the same read as the page,
  // so its deferred recovery cannot reload a later suite's unrelated screen.
  run("screenReadSucceeded")(recovery);
  assert.equal(run("connection.recovery"), null);
  assert.equal(dataNote.textContent, "");
  background.open = true;
  run("snapshotNote()");
  assert.match(dataNote.textContent, /表示データ.* JST（10分前）[\s\S]*すべて取得できたかは確認できていません[\s\S]*synthetic_new_warning/);
  assert.doesNotMatch(dataNote.textContent, /スナップショット/);
  const oldView = document.body.dataset.view;
  document.body.dataset.view = "mcs";
  run("state.snapshotAt -= 1800; snapshotNote()");
  assert.equal(byId("refresh").classList.contains("stale"), true);
  assert.match(byId("refresh").getAttribute("aria-description"), /40分前/);
  document.body.dataset.view = oldView;
  const refreshNode = nodes.get("refresh");
  nodes.set("refresh", null);
  try {assert.doesNotThrow(() => run("snapshotNote()"), "a discarded document leaves no refresh control");}
  finally {nodes.set("refresh", refreshNode);}
  // Never replace a detail under the reader. A pending generation must not
  // mask a second replacement, or trigger any patient read from the timer.
  let probes = 0;
  sandbox.fetch = async (url, init) => {
    assert.equal(url, "api/generation?");
    assert.equal(init.headers["If-None-Match"], '"g"');
    const generation_id = "next" + ++probes;
    return {ok: true, json: async () => ({generation_id, generated_at: 1797000000})};
  };
  byId("detail").classList.add("open");
  await run("checkSnapshotGeneration()");
  assert.equal(byId("snapshot-update").hidden, false);
  assert.equal(byId("refresh-label").hidden, true);
  assert.equal(run("state.generation"), "g");
  await run("checkSnapshotGeneration()");
  assert.equal(probes, 2);
  assert.equal(run("state.generation"), "g");
  byId("detail").classList.remove("open");
  run("usePendingSnapshot()");
  assert.equal(run("state.generation"), "next2");
  assert.doesNotMatch(dataNote.textContent, /synthetic_new_warning/);
  assert.equal(byId("snapshot-update").hidden, true);
  assert.equal(byId("refresh-label").hidden, false);
  // The pipeline line appears only for trouble: healthy collection and analysis show nothing.
  assert.equal(run("state.pipeline = null; pipelineWarnings()").length, 0);
  run('state.pipeline = {collection_state: "ok", analysis_state: "busy", analysis_pending: 3, analysis_oldest_age_s: 600}');
  assert.equal(run("pipelineWarnings()").length, 0, "a backlog inside two hours is normal processing");
  run('state.pipeline = {collection_state: "failed", collected_at: 1797000000, analysis_state: "ok", analysis_pending: 0}');
  const failedLine = run("pipelineWarnings()");
  assert.equal(failedLine.length, 1);
  assert.match(failedLine[0], /MCSの取得に失敗しています（最終取得 /);
  run('state.pipeline = {collection_state: "ok", analysis_state: "busy", analysis_pending: 5, analysis_oldest_age_s: 3 * 3600}');
  assert.match(run("pipelineWarnings()")[0], /要約などの処理が滞留しています/);
  run('state.pipeline = {collection_state: "ok", analysis_state: "disabled", analysis_pending: 5, analysis_oldest_age_s: 3 * 3600}');
  assert.equal(run("pipelineWarnings()").length, 0, "items left waiting when the analysis was turned off are no stall");
  run('state.pipeline = {collection_state: "partial", incomplete_rooms: 2, analysis_state: "attention", analysis_failed: 1}');
  const partialLines = run("pipelineWarnings()");
  assert.equal(partialLines.length, 2);
  assert.match(partialLines[0], /一部の部屋を取得できていません/);
  assert.match(partialLines[1], /失敗または状態不明のものがあります/);
  assert.doesNotMatch(JSON.stringify(run("pipelineWarnings()")), /合成|患者/, "the line carries no patient or post content");
  run('state.pipeline = {collection_state: "rechecking", missing_rooms: 1, analysis_state: "ok"}');
  const recheckLines = run("pipelineWarnings()");
  assert.equal(recheckLines.length, 1);
  assert.match(recheckLines[0], /MCSの一覧から外れた部屋が1件あり、再確認しています。ほかの部屋は取得できています。/);
  assert.doesNotMatch(recheckLines[0], /取得できていません/);
  run('snapshotNote(); dismissPipelineBand(); state.pipeline.missing_rooms = 12; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, true, "a changed count alone is not another kind of warning");
  run('state.pipeline.review_rooms = 2; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, false);
  assert.match(byId("pipeline-band-text").textContent, /未取得の部屋が2件/);
  assert.doesNotMatch(byId("pipeline-band-text").textContent, /ほかの部屋は取得できています/);
  run('state.pipeline = {collection_state: "ok", review_rooms: 1}; snapshotNote()');
  assert.match(byId("pipeline-band-text").textContent, /未取得の部屋が1件.*参加状況/);
  run('state.pipeline = {collection_state: "rechecking", missing_rooms: 12}; snapshotNote(); dismissPipelineBand()');
  run('state.pipeline = null; snapshotNote(); state.pipeline = {collection_state: "rechecking", missing_rooms: 2}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, true, "an outstanding status read is not a recovery");
  run('state.pipeline = {collection_state: "ok", analysis_state: "ok"}; snapshotNote()');
  run('state.pipeline = {collection_state: "rechecking", missing_rooms: 2}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, false, "trouble after a confirmed recovery is announced again");
  // The snapshot-wide line lives in the workspace itself, so it remains visible when a phone
  // chat column hides the sidebar. The age-only bands of the list and today screen stay separate.
  run('state.pipeline = {collection_state: "failed", collected_at: 1797000000, analysis_state: "ok"}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, false);
  assert.match(byId("pipeline-band-text").textContent, /MCSの取得に失敗しています/);
  const markup = fs.readFileSync(require("node:path").join(require("node:path").dirname(process.argv[2]), "index.html"), "utf8");
  assert.match(markup, /<div id="pipeline-band"[^>]*hidden><p id="pipeline-band-text" role="status">/);
  assert.match(markup, /<p id="reader-age" class="stale-band" role="status" hidden><\/p>/);
  assert.match(markup, /<button type="button" id="pipeline-band-close"[^>]*aria-label="この警告を閉じる"/);
  // The reader may close the band: it stays closed while the same kinds of trouble only change their
  // times, and returns for a new kind of trouble or after a day.
  run("pipelineDismissed = null; dismissPipelineBand()");
  assert.equal(byId("pipeline-band").hidden, true, "closing hides the band");
  run('state.pipeline = {collection_state: "failed", collected_at: 1797000600, analysis_state: "ok"}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, true, "a newer time of the same trouble keeps it closed");
  run('state.pipeline = {collection_state: "failed", collected_at: 1797000600, analysis_state: "attention", analysis_failed: 1}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, false, "another kind of trouble shows the band again");
  // Back to the closed combination after the band reappeared: the earlier close no longer applies.
  run('state.pipeline = {collection_state: "failed", collected_at: 1797000600, analysis_state: "ok"}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, false, "a close is spent once the band has reappeared");
  run("dismissPipelineBand(); pipelineDismissed.at -= 25 * 3600 * 1000; snapshotNote()");
  assert.equal(byId("pipeline-band").hidden, false, "a closed band returns after a day");
  assert.doesNotMatch(JSON.stringify(run("pipelineDismissed")), /合成|患者|最終取得/, "only the kinds of trouble are kept");
  run('pipelineDismissed = null; state.pipeline = {collection_state: "failed", collected_at: 1797000000, analysis_state: "ok"}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, false);
  assert.doesNotMatch(byId("directory-tools").querySelector(".stale-band")?.textContent || "", /MCSの取得に失敗/);
  run('state.pipeline = {collection_state: "ok", analysis_state: "ok"}; snapshotNote()');
  assert.equal(byId("pipeline-band").hidden, true);
  assert.equal(byId("pipeline-band-text").textContent, "");
  // Adopting a new generation forgets the freshness facts of the reads before it.
  run('state.pipeline = {collection_state: "failed"}; pendingSnapshotGeneration = {generation_id: "g2", generated_at: 1797000000}; usePendingSnapshot()');
  assert.equal(run("state.pipeline"), null);
  run('state.generation = "g"; pendingSnapshotGeneration = null; state.snapshotAt = 1797000000');
  // A failed collection publishes no new generation: the probe of the shown generation carries the
  // newer status line and its validator. Only the band follows; nothing is adopted or re-read.
  {
    const probed = [];
    sandbox.fetch = async (url, init) => {
      probed.push([url, init?.headers?.["If-None-Match"]]);
      return {ok: true, status: 200, headers: {get: name => name === "ETag" ? '"g.synthetic"' : null},
        json: async () => ({generation_id: "g", generated_at: 1797000000,
          pipeline: {collection_state: "failed", collected_at: 1797000000, analysis_state: "ok"}})};
    };
    run('state.pipeline = {collection_state: "ok", analysis_state: "ok"}; snapshotNote()');
    assert.equal(byId("pipeline-band").hidden, true);
    await run("checkSnapshotGeneration()");
    assert.equal(run("state.generation"), "g", "the same generation stays shown");
    assert.equal(run("pendingSnapshotGeneration"), null, "nothing waits to be adopted");
    assert.equal(byId("pipeline-band").hidden, false, "the band shows the failure without a new generation");
    assert.match(byId("pipeline-band-text").textContent, /MCSの取得に失敗しています/);
    await run("checkSnapshotGeneration()");
    assert.deepEqual(probed.map(([url]) => url), ["api/generation?", "api/generation?"], "only the probe was read");
    assert.equal(probed[1][1], '"g.synthetic"', "the next probe sends the shown generation's validator");
    run("state.pipeline = null; shownGenerationTag = null; snapshotNote()");
  }
  // A newer generation held back while the reader is in older posts: a later failed collection still
  // reaches the band, and the shown generation and its data times stay as they are.
  {
    sandbox.fetch = async () => ({ok: true, status: 200, headers: {get: () => null},
      json: async () => ({generation_id: "g3", generated_at: 1797000600,
        pipeline: {collection_state: "failed", run_state: "failed", run_at: 1797000700,
                   collected_at: 1797000500, analysis_state: "ok"}})});
    run('state.pipeline = {collection_state: "ok", collected_at: 1797000000, analysis_state: "ok"}; snapshotNote()');
    await run("generationProbe()");
    assert.equal(run("state.generation"), "g", "the held-back generation is not adopted");
    assert.equal(byId("pipeline-band").hidden, false, "the failure reaches the band over a held-back generation");
    assert.match(byId("pipeline-band-text").textContent, /MCSの取得に失敗しています/);
    assert.equal(run("state.pipeline.collected_at"), 1797000000, "the shown data's times stay those of the shown generation");
    sandbox.fetch = async () => ({ok: true, status: 200, headers: {get: () => null},
      json: async () => ({generation_id: "g4", generated_at: 1797000800,
        pipeline: {collection_state: "rechecking", missing_rooms: 3, review_rooms: 1, collected_at: 1797000750}})});
    await run("generationProbe()");
    assert.match(byId("pipeline-band-text").textContent, /部屋が3件あり、再確認/);
    assert.match(byId("pipeline-band-text").textContent, /未取得の部屋が1件/);
    assert.equal(run("state.pipeline.collected_at"), 1797000000);
    sandbox.fetch = async () => ({ok: true, status: 200, headers: {get: () => null},
      json: async () => ({generation_id: "g5", generated_at: 1797000900,
        pipeline: {collection_state: "ok", review_rooms: 0, collected_at: 1797000850}})});
    await run("generationProbe()");
    assert.equal(byId("pipeline-band").hidden, true, "a resolved recheck clears while the reader holds an older page");
    assert.equal(run("state.pipeline.collected_at"), 1797000000);
    assert.equal(run("state.generation"), "g");
    run("state.pipeline = null; shownGenerationTag = null; snapshotNote()");
  }
  // #1243: read both successful lists. An older run_at must preserve the failure and a newer one must clear it.
  try {
    const order = [], snapshot = {generation_id: "g", generated_at: 1797000000};
    const collectedAt = 1796999700;
    const last = run("fmt")(collectedAt, {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"});
    const assertWarning = phase => {
      const note = byId("pipeline-band-text");
      assert.equal(byId("pipeline-band").hidden, false, phase);
      assert.ok(!note.hidden, phase);
      assert.match(note.textContent, /MCSの取得に失敗しています/, phase);
      assert.ok(note.textContent.includes("最終取得 " + last), phase);
    };
    const list = run_at => ({ok: true, status: 200, headers: {get: () => null}, json: async () => {
      order.push("json");
      return {snapshot, items: [],
        pipeline: {collection_state: "ok", collected_at: collectedAt, run_state: "ok", run_at, analysis_state: "ok"}};
    }});
    const observation = pipeline => [pipeline.collection_state, pipeline.run_state, pipeline.run_at, pipeline.collected_at];
    const readList = async at => {
      const answer = await run('api("patients")');
      order.push("received");
      assert.ok(Array.isArray(answer?.items), "expected a successful patients list");
      assert.equal(answer.snapshot?.generation_id, "g");
      assert.deepEqual(observation(answer.pipeline), ["ok", "ok", at, collectedAt]);
    };
    const shown = () => [run("state.generation"), run("pendingSnapshotGeneration"), ...observation(run("state.pipeline"))];
    const failed = ["g", null, "failed", "failed", 1797000600, collectedAt];
    let releaseList;
    const gate = new Promise(resolve => {releaseList = resolve;});
    sandbox.fetch = async url => {
      order.push(url.split("?")[0]);
      if (url.startsWith("api/generation")) return {ok: true, status: 200, headers: {get: () => null},
        json: async () => ({...snapshot,
          pipeline: {collection_state: "failed", collected_at: collectedAt, run_state: "failed", run_at: 1797000600, analysis_state: "ok"}})};
      await gate;
      return list(1797000000);
    };
    run("state").pipeline = {collection_state: "ok", collected_at: collectedAt, run_state: "ok", run_at: 1797000000, analysis_state: "ok"};
    run("snapshotNote()");
    const listRead = readList(1797000000);
    await run("checkSnapshotGeneration()");
    assert.deepEqual(shown(), failed, "the probe reports the failed collection");
    assertWarning("the probe shows the failure");
    order.push("release");
    releaseList();
    await listRead;
    assert.deepEqual(shown(), failed, "a stale list answer does not erase the failure");
    assertWarning("the band stays after the stale answer");
    // A newer answer (the collection recovered before it was generated) is still adopted.
    sandbox.fetch = async url => {order.push(url.split("?")[0]); return list(1797000900);};
    await readList(1797000900);
    assert.deepEqual(order, ["api/patients", "api/generation", "release", "json", "received", "api/patients", "json", "received"]);
    assert.deepEqual(shown(), ["g", null, "ok", "ok", 1797000900, collectedAt], "a newer answer is adopted");
    assert.equal(byId("pipeline-band").hidden, true, "recovery clears the band");
  } finally {
    sandbox.fetch = previousFetch;
    run("state.pipeline = null; shownGenerationTag = null; snapshotNote()");
  }
  // F4: a context item opens the full record at its group, by keyboard or touch.
  run("state.project = 101");
  sandbox.api = async () => ({sections: [{label: "合成の分類", items: [{subject: "patient", text: "合成の長い記録", posted_at_ts: 1793491200}]}]});
  await run("loadPatientContext(101)");
  const panel = byId("patient-context"), brief = find(panel, node => node.className === "context-brief");
  assert.equal(brief.tagName, "button");
  const details = find(panel, node => node.className === "context-records");
  const style = {};
  details.style = {setProperty(name, value) { style[name] = value; }};
  Object.defineProperty(details.firstChild, "offsetHeight", {get: () => details.open ? 86 : 0});
  brief.onclick();
  assert.equal(details.open, true);
  assert.equal(style["--context-summary-height"], "86px");
  assert.match(content(details.firstChild), /背景・根拠をすべて表示 · 1件/);
  assert.match(content(document.activeElement), /合成の分類[\s\S]*合成の長い記録/);
  details.onkeydown({key: "Escape", preventDefault() {}});
  assert.equal(details.open, false); assert.equal(document.activeElement, brief);
  sandbox.api = async () => ({sections: [], analysis_incomplete: true, karte_summary: {state: "present", failed_at: 100}});
  await run("loadPatientContext(101)");
  const status = find(panel, node => node.tagName === "summary");
  assert.doesNotMatch(content(status), /分類別の記録|背景情報の解析未完了|反映時点不明/);
  assert.match(content(status), /連携サマリーの取得に失敗[\s\S]*背景・取得状況/);
  assert.equal(status.parentNode.dataset.compact, undefined);
  assert.equal(byId("show-context").getAttribute("aria-expanded"), null);
  assert.match(content(panel.querySelector(".context-status")), /最新の取得に失敗[\s\S]*背景情報の解析未完了/);
  assert.equal(find(panel, node => node.className === "context-completeness"), null);
  const long = run("contextPreview")({label: "確認", items: [{subject: "family", text: "長い合成の記録".repeat(8)}]});
  assert.match(content(long), /家族.*記録を開く/);
  assert.doesNotMatch(content(long), /長い合成/, "no partial sentence in a narrow preview");
  assert.match(run("contextState")({analysis_incomplete: true, karte_summary: {state: "present", failed_at: 100}}), /最新の取得に失敗.*背景情報の解析未完了/);
}

function checkPostSummaryFrame() {
  // The same summary leads both timelines. Missing text, stamps and state chips are never folded.
  const row = {message_id: 10, sender_name: "合成 看護師", profession: "看護師", organization: "合成事業所", posted_at_ts: 1759270800, body_text: "合成本文", body_state: "full", body_complete: true, summary_lines: ["合成要約A", "合成要約B"], summary_state: "done", summary_state_label: "要約済", stamp_line: "スタンプ 👍1"};
  const node = vm.runInContext("post", sandbox)(row, false);
  const contentBox = find(node, child => child.className === "post-content");
  const summary = find(contentBox, child => child.className === "post-summary");
  const footer = find(contentBox, child => child.className === "post-footer");
  assert.equal(contentBox.children[0].className, "post-heading");
  assert.match(content(contentBox.children[0]), /合成 看護師/);
  assert.equal(contentBox.children[1], summary);
  assert.equal(summary.tagName, "div");
  assert.deepEqual(summary.children.map(child => [child.tagName, child.textContent]), [["p", "合成要約A"], ["p", "合成要約B"]]);
  assert.equal(contentBox.children[2], footer);
  const original = footer.children[0];
  assert.equal(original.tagName, "details");
  assert.equal(original.open, false);
  assert.equal(original.children[0].textContent, "原文");
  assert.equal(original.children[0].title, "原文（4字）");
  assert.equal(content(original.children[1]), "合成本文");
  assert.equal(footer.children[1].className, "reply-link");
  // A direct activation can happen right above the mobile toolbar. Wait for
  // the browser to open the text, and do not scroll a post that has gone away.
  original.firstElementChild.onclick();
  assert.equal(original.scrollOptions, undefined);
  original.open = true;
  original.listeners.toggle();
  assert.equal(original.scrollOptions.block, "nearest");
  original.open = false;
  original.scrollOptions = null;
  original.firstElementChild.onclick();
  original.open = true;
  original.isConnected = false;
  original.listeners.toggle();
  assert.equal(original.scrollOptions, null);
  const render = vm.runInContext("post", sandbox);
  assert.equal(render(row, false, {project_id: 1}).querySelector(".post-original").open, false);
  assert.equal(render(row, false, null, {expandOriginal: true}).querySelector(".post-original").open, true);
  const detail = render(row, true).querySelector(".post-content");
  assert.equal(detail.children[2].className, "post-original");
  assert.equal(detail.children[2].open, false);
  assert.match(render({...row, body_text: "🙂合成"}).querySelector(".post-original").children[0].title, /原文（3字）/);
  assert.equal(original.querySelector(".post-fold"), null);
  for (const body_text of ["🙂".repeat(200), "合成\n\n一行目\r\n　\n二行目\n三行目\n四行目\n五行目"]) {
    const card = render({...row, body_text, body_complete: true, summary_state: "pending", summary_lines: []});
    const source = card.querySelector(".post-original"), toggle = source.firstElementChild;
    assert.equal(source.querySelector(".post-length").textContent, Array.from(body_text).length + "字");
    assert.equal(source.querySelector(".post-body").textContent, body_text);
    if (body_text.includes("\n")) assert.equal(card.querySelector(".post-preview-text").textContent, "合成\n一行目\n二行目…");
    source.open = true;
    const fold = button(source, "原文を閉じる");
    assert.equal(fold.type, "button");
    fold.onclick();
    assert.equal(source.open, false);
    assert.equal(document.activeElement, toggle);
    assert.equal(source.scrollOptions.block, "nearest");
  }
  for (const status of ["pending", "failed", "attention", "unknown"]) {
    const pending = render({...row, summary_state: status, summary_state_label: null, summary_lines: []});
    assert.equal(pending.querySelector(".post-original").open, false);
    assert.equal(pending.querySelector(".post-original").children[0].textContent, "要約なし・原文");
    assert.match(content(pending), /合成本文/);
  }
  const absent = render({...row, body_text: null, body_state: "unknown", body_complete: false});
  assert.ok(!absent.querySelector(".post-original"));
  assert.match(content(absent), /本文未取得/);
  const partial = render({...row, body_complete: false, body_state: "partial"});
  assert.match(content(partial.querySelector(".post-footer")), /一部未取得/);
  assert.doesNotMatch(content(partial.querySelector(".post-original")), /一部未取得/);
  assert.match(content(render({...row, body_text: ""})), /本文なし/);
  const removed = render({...row, body_state: "deleted"});
  assert.match(content(removed), /削除された投稿/);
  assert.doesNotMatch(content(removed), /合成本文|合成要約/);
  assert.match(content(footer), /要約済/);
  assert.match(content(footer), /スタンプ 👍1/);
}
function checkPostSummaryZones() {
  // A quoted item opens just its own post and highlights the repeated UTF-16 span.
  const text = "🙂合成本文。咳がある。体温は37.1℃。";
  const at = quote => [text.indexOf(quote), text.indexOf(quote) + quote.length];
  const row = {message_id: 11, sender_name: "合成 看護師", posted_at_ts: 1759270800, body_text: text, body_state: "full", body_complete: true,
    summary_lines: ["合成の概要", "🌡 測定: 体温 37.1℃", "🩺 状態: 咳"], summary_state: "done",
    summary_zones: [{key: "headline", label: "", more: 0, items: [{text: "合成の概要", inline: false, spans: []}]},
      {key: "measurements", label: "🌡 測定", more: 0, items: [{text: "体温 37.1℃", inline: true, spans: [at("37.1℃")]}]},
      {key: "others", label: "👪 ご家族・ほかの方", more: 2, items: [{text: "咳", inline: true, spans: [at("咳がある")]}]},
      {key: "unverified", label: "🔎 本文で確認が必要", more: 0, total: 3,
       items: [{text: "ほか: 介護・受診/検査・訪問の記載 3件", inline: false, spans: []}]}]};
  const node = vm.runInContext("post", sandbox)(row, false);
  const summary = node.querySelector(".post-summary"), original = node.querySelector(".post-original");
  const body = original.querySelector(".post-body");
  assert.equal(original.open, false);
  assert.equal(summary.getAttribute("aria-label"), "要約");
  assert.equal(summary.querySelectorAll(".zone-count").length, 0, "omit duplicate counts above the same lines");
  assert.match(content(summary), /ほか: 介護・受診.*3件/);
  assert.deepEqual(summary.querySelectorAll(".zone").map(child => child.className),
    ["zone zone-head", "zone zone-change", "zone zone-aside", "zone zone-aside"]);
  assert.equal(summary.querySelectorAll(".summary-rule").length, 1);
  // what to check in the post itself is folded; its heading counts every item it holds
  const fold = summary.querySelector(".zone-fold");
  assert.ok(!fold.open);
  assert.equal(content(fold.querySelector("summary")), "🔎 本文で確認が必要（3件）");
  assert.equal(fold.querySelectorAll(".zone").length, 1);
  assert.equal(fold.querySelector(".zone").querySelector(".zone-label"), null);
  assert.match(content(summary), /ほか2件/);
  assert.equal(summary.querySelectorAll(".zone-source").length, 2);   // the headline quotes nothing, so it is not a button
  const [reading, cough] = summary.querySelectorAll(".zone-source");
  reading.onclick();
  assert.equal(original.open, true);
  assert.deepEqual(body.children.map(child => [child.tagName, child.textContent]), [["#text", "🙂合成本文。咳がある。体温は"], ["mark", "37.1℃"], ["#text", "。"]]);
  cough.onclick();
  assert.deepEqual(body.querySelectorAll("mark").map(child => child.textContent), ["咳がある"]);
  original.open = false;
  original.ontoggle();
  assert.equal(body.querySelectorAll("mark").length, 0);
  cough.onclick();
  assert.equal(original.open, true);
  assert.equal(body.querySelectorAll("mark").length, 1);
  cough.onclick();                                       // pressing the marked item again clears the marks
  assert.deepEqual(body.children.map(child => [child.tagName, child.textContent]), [["#text", text]]);
}

function checkVocabularyFallbacks() {
  // A pre-restart server sends no vocabulary; the fallback labels must be the Python table.
  const vocabulary = JSON.parse(process.env.MCS_LOCAL_CHAT_VOCABULARY || "null");
  if (vocabulary === null) return;
  vm.runInContext("hc.vocabulary = {}", sandbox);
  for (const [fn, fallback, table] of [["followupKindLabel", "followupKindFallback", vocabulary.followup_kinds], ["itemKindLabel", "ITEM_KIND_LABELS", vocabulary.item_kinds], ["acquisitionLabel", "acquisitionFallback", vocabulary.acquisition_states], ["requestStatusLabel", "requestStatusFallback", vocabulary.request_statuses]]) {
    const label = vm.runInContext(fn, sandbox);
    for (const [key, expected] of Object.entries(table)) assert.equal(label(key), expected, `${fn}(${key})`);
    // no fallback label the Python table lacks (objects from the vm realm compare as JSON)
    assert.deepEqual(JSON.parse(vm.runInContext(`JSON.stringify(${fallback})`, sandbox)), table, fallback);
  }
  vm.runInContext("hc.vocabulary = undefined", sandbox);
}

// A newer list, background or timeline read aborts the one it replaces, and the aborted read never shows as an error.
async function checkSupersededReadsAbort() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id), previousApi = sandbox.api;
  const reads = [], of = kind => reads.filter(read => read.kind === kind);
  const previous = run("JSON.stringify({project: state.project, patients: state.patients, enabled: hc.enabled, scope: hc.scope})");
  sandbox.AbortController = AbortController;
  sandbox.api = (kind, params, {signal = null} = {}) => new Promise((resolve, reject) => {
    reads.push({kind, signal, resolve});
    signal?.addEventListener("abort", () => reject(Object.assign(new Error("合成の中断"), {name: "AbortError"})));
  });
  try {
    run('hc.enabled = false; hc.scope = "all"; state.project = 101; state.patients = []; state.patientListError = null');
    const lists = [run("loadPatients()"), run("loadPatients()")];
    assert.equal(of("patients")[0].signal?.aborted, true, "a newer list read aborts the one in flight");
    assert.equal(of("patients")[1].signal?.aborted, false);
    of("patients")[1].resolve({items: [{project_id: 101, heading: "合成 百一", message_count: 1}], next_cursor: null});
    await Promise.all(lists); await tick();
    assert.equal(run("state.patientListError"), null, "an aborted read is not an error");
    assert.match(content(byId("patients")), /合成 百一/);
    const contexts = [run("loadPatientContext(101)"), run("loadPatientContext(101)")];
    assert.equal(of("context")[0].signal?.aborted, true, "a newer patient context read aborts the one in flight");
    of("context")[1].resolve({sections: []});
    await Promise.all(contexts); await tick();
    assert.doesNotMatch(content(byId("patient-context")), /背景情報を取得できませんでした/);
    const timeline = run("loadTimeline()");
    run("clearTimeline()");
    assert.equal(of("timeline")[0].signal?.aborted, true, "leaving the timeline aborts its read");
    await timeline; await tick();
    assert.doesNotMatch(content(byId("timeline-status")), /取得できませんでした/);
  } finally {
    sandbox.api = previousApi;
    delete sandbox.AbortController;
    byId("patients").replaceChildren();
    run(`({project: state.project, patients: state.patients, enabled: hc.enabled, scope: hc.scope} = ${previous})`);
  }
}

module.exports = [
  direct(checkVocabularyFallbacks),
  direct(checkReplyRecords),
  direct(checkOrphanReply),
  direct(checkReplyDetailSelection),
  direct(checkAttachmentNavigation),
  direct(checkDatePagination),
  direct(checkPatientContext),
  direct(checkSupersededReadsAbort),
  direct(checkPanel),
  direct(checkStateHistory),
  direct(checkMedsOutOfOrder),
  direct(checkStateChips),
  direct(checkPostSummaryFrame),
  direct(checkPostSummaryZones),
  direct(checkPostNavigation),
  direct(checkDetailPanelReads),
  direct(checkSearchSteps),
  direct(checkSideStatus),
  direct(checkReviewFixes),
  direct(checkTabRow),
  direct(checkRecordIndex),
  direct(checkSheetRecordEntries),
  direct(checkRecordIndexEscape),
  direct(checkDisplayGaps),
];
