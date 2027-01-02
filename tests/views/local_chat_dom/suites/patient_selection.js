"use strict";
// MCS data, the patient list and search, opening a patient, and the screen registry with its hash.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, realApi, content, find, findAll, button, pharmacyLoaded} = require("../runtime");
const {direct, collected} = require("../registry");

async function checkMcsData() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const texts = nodes => nodes.map(node => node.textContent).join("|");
  // 1. Post row: urgency with reasons, summary state, self/own station, latest reply, observed flags and changes.
  const row = {message_id: 11, body_state: "full", body_complete: true, body_text: "合成", sender_name: "合成 看護", sender_self: true, sender_own_station: true,
    urgency: {level: "high", label: "至急", qc_note: "？", reasons: ["合成の根拠"], review_label: "要確認"}, summary_state_label: "要約 作成失敗", summary_state: "failed",
    last_reply: {posted_at_ts: 1793491200, sender_name: "合成 薬剤", profession: "薬剤師", organization: "合成薬局",
      snippet: "合成の\n返信", body_state: "full", complete: false},
    flags: {mention_self: {value: true}, pinned: {value: null, state: "not_fetched"}, bookmarked: {value: false}},
    change_observed_at: 1793491200, deleted_observed_at: null,
    stamps: {state: "observed", self: "👍", counts: [{emoji: "👍", count: 1}], actors: {state: "stale", items: [{emoji: "👍", name: "合成 医師", self: false}], observed_at: 1793491200}}};
  const plain = content(run("post")(row)), detailed = content(run("post")(row, true));
  assert.match(plain, /合成 看護（自分）/); assert.doesNotMatch(plain, /自事業所/, "self is not repeated as own station");
  assert.match(plain, /至急？/); assert.match(plain, /要確認/); assert.doesNotMatch(plain, /AI|判定/);
  assert.match(detailed, /緊急度の根拠: 「合成の根拠」/);
  assert.match(plain, /要約 作成失敗/); assert.doesNotMatch(plain, /要約なし/);
  assert.match(plain, /取得済みの返信.*合成 薬剤・薬剤師・合成薬局.*合成の 返信.*（返信総数不明）/s);
  assert.doesNotMatch(detailed, /取得済みの返信/, "the detail lists the replies themselves");
  const replyText = (total, complete) => content(run("post")({...row, reply_count: total, stored_replies: 2,
    last_reply: {...row.last_reply, complete}}));
  assert.match(replyText(2, true), /最新の返信.*合成 薬剤・薬剤師・合成薬局/s);
  assert.match(replyText(2, false), /時刻不明の返信あり/);
  assert.doesNotMatch(replyText(2, false), /最新の返信|未取得の返信/);
  assert.match(replyText(3, false), /取得済みの返信.*合成 薬剤・薬剤師・合成薬局.*（未取得の返信あり）/s);
  assert.equal(replyText(3, false).split("未取得の返信").length, 2);
  assert.match(plain, /@自分宛て/); assert.doesNotMatch(plain, /ピン留め|ブックマーク/);
  assert.match(plain, /変更を検知（取得側の観測 /); assert.doesNotMatch(plain, /削除を観測/);
  const changeNotes = run("observedChanges")({...row, deleted_observed_at: 1793491260});
  assert.equal(changeNotes.length, 2);
  for (const item of changeNotes) {
    assert.match(item.title, /変更・削除を検知した時刻.*投稿者/);
    assert.match(item.title, /照合のためだけに同じ台帳に一時保管.*再表示や外部送信はしません/);
    assert.match(item.title, /照合の成功.*投稿の削除.*24時間.*最も早い時点.*消去.*バックアップの保管期間は従来どおり/);
    assert.doesNotMatch(item.title, /以前の本文は保存していません/);
  }
  assert.match(plain, /自分のスタンプ\s+いいね/);
  assert.match(detailed, /押した人（古い情報）[\s\S]*いいね[\s\S]*合成 医師/);
  assert.equal(texts(run("urgencyChips")({level: "low", label: null, review_label: null})), "");
  const complete = run("post")({...row, stamp_line: "スタンプ 👍1",
    stamps: {...row.stamps, actors: {...row.stamps.actors, state: "complete"}}}, true);
  const names = complete.querySelector(".stamp-actors");
  assert.ok(!names.open);
  assert.match(content(names), /押した人[\s\S]*いいね[\s\S]*合成 医師/);
  assert.equal(content(names.querySelector(".stamp-people-label")), "押した人");
  assert.equal(content(names.querySelector(".stamp-people-preview")).trim(), "合成 医師");
  const withPeople = (items, own = false, extra = {}) => run("post")({...row, sender_self: own,
    stamps: {...row.stamps, counts: [{emoji: "👍", count: items.filter(item => !own || !item.self).length}],
      actors: {...row.stamps.actors, state: "complete", items}, ...extra}}).querySelector(".stamp-actors");
  const me = {emoji: "👍", name: "合成 本人", self: true}, person = row.stamps.actors.items[0];
  const together = withPeople([me, person]);
  assert.match(content(together.querySelector(".stamp-people-preview")), /合成 医師[\s\S]*ほか1件/);
  assert.doesNotMatch(content(withPeople([me, person], true)), /本人|ほか1件/);
  assert.equal(content(withPeople([me]).querySelector(".stamp-people-preview")).trim(), "自分");
  assert.equal(content(withPeople([{...person, name: null}]).querySelector(".stamp-people-preview")).trim(), "氏名不明");
  assert.equal(withPeople([person], false, {refresh_failed: true}).querySelector(".stamp-people-preview"), null);
  const many = withPeople(Array.from({length: 16}, (_, i) => ({...person, name: "合成 " + i})));
  assert.ok(!many.open && !many.querySelector(".stamp-names"));
  many.open = true;
  many.ontoggle();
  assert.equal(many.querySelectorAll(".stamp-person").length, 16);
  assert.equal(many.ontoggle, null);
  for (const detail of [true, false]) {
    const stale = run("post")({...row, stamp_line: "スタンプ 👍1 合成 医師 · 押した人 古い情報",
      stamps: {...row.stamps, refresh_failed: true}}, detail);
    const people = stale.querySelector(".stamp-actors"), status = content(stale.querySelector(".post-footer"));
    assert.ok(people && !people.open);
    assert.equal(people.querySelector(".stamp-people-preview"), null);
    assert.match(content(people), /合成 医師/);
    assert.doesNotMatch(status, /合成 医師/);
    assert.match(status, /押した人 古い情報/);
    assert.doesNotMatch(status, /スタンプ 再取得失敗/);
    const reason = stale.querySelector(".stamp-read-problem");
    assert.match(content(reason.querySelector("summary")), /スタンプ 再取得失敗・送信不可/);
    assert.ok(!reason.open);
  }
  for (const detailed of [false, true]) {
    for (const counts of [[], [{emoji: "🙏", count: 1}]]) {
      const mixed = run("post")({...row, sender_self: false, stamps: {...row.stamps, counts, observed_at: 1793491200,
        actors: {...row.stamps.actors, observed_at: 1793498400, state: "complete", count_mismatch: true}}}, detailed);
      const list = mixed.querySelector(".stamp-actors");
      assert.ok(list && !list.open);
      assert.equal(list.querySelector(".stamp-people-preview"), null);
      assert.match(content(mixed.querySelector(".post-footer")), /内訳と記録が一致しません/);
      assert.match(content(list), /件数の取得[\s\S]*09:00[\s\S]*押した人[\s\S]*11:00[\s\S]*合成 医師/);
      assert.equal(list.querySelector("summary").querySelectorAll(".stamp-image").length, counts.length);
      if (!counts.length) assert.match(content(list.querySelector("summary")), /スタンプなし/);
    }
    const missing = run("post")({...row, stamps: {...row.stamps, self: "", actors: {state: "not_fetched"},
      observed_at: 1793491200}}, detailed);
    const footer = missing.querySelector(".post-footer");
    assert.ok(footer.querySelector(".stamp-good"));
    const countsOnly = footer.querySelector(".stamp-actors");
    assert.equal(countsOnly.querySelector(".stamp-people-preview"), null);
    assert.ok(!countsOnly.open && countsOnly.classList.contains("post-primary"));
    assert.doesNotMatch(content(countsOnly.querySelector("summary")), /09:00/);
    assert.match(content(countsOnly.querySelector("summary")), /スタンプの取得時刻[\s\S]*いいね/);
    assert.match(content(footer), /押した人 未取得[\s\S]*いいね[\s\S]*09:00/);
  }
  const sourcePost = run("post")(row);
  const disclosure = sourcePost.querySelector(".chip-urgent"), reason = sourcePost.querySelector(".urgency-reasons");
  assert.equal(disclosure.tagName, "button"); assert.equal(reason.hidden, true);
  disclosure.click(); assert.equal(disclosure["aria-expanded"], "true"); assert.equal(reason.hidden, false);
  assert.match(content(reason), /合成の根拠/);
  disclosure.click(); assert.equal(reason.hidden, true);
  assert.equal(run("post")(row, true).querySelector(".urgency-reasons"), null, "detail already has the full reason");
  const other = content(run("post")({message_id: 12, body_state: "full", body_complete: true, body_text: "合成", sender_name: "合成 事務", sender_own_station: true, deleted_observed_at: 1793491200}));
  assert.match(other, /自事業所/); assert.match(other, /削除を観測（取得側の観測 /);
  const latest = run("lastReplyLine")({posted_at_ts: 1793491200, sender_name: "合成", body_state: "full", complete: true});
  assert.equal(latest.className, "post-latest-reply");
  assert.equal(latest.querySelector(".post-latest-reply-text"), null, "no opening text, no empty slot");
  assert.equal(latest.querySelector(".state-note"), null, "a reply without text is not called unfetched");
  const replyNotes = state => content(run("lastReplyLine")({posted_at_ts: 1793491200, sender_name: "合成", complete: true, ...state}));
  assert.match(replyNotes({body_state: "snippet"}), /本文は未取得/);
  assert.match(replyNotes({body_state: "snippet", snippet: "合成の冒頭"}), /合成の冒頭\n（本文は一部未取得）/);
  assert.equal(run("post")(row).querySelector(".post-footer").nextElementSibling.className, "post-latest-reply",
    "the post's own text and actions come first");
  assert.equal(run("lastReplyLine")(null), null);
  // Attachment tiles: a stored image the server offered is shown scaled down, anything else in words.
  const fileRows = [{attachment_id: 7, name: "合成.png", state: "downloaded", bytes: 9, preview: "api/mcs-attachment-preview?id=7&project=1"},
    {attachment_id: 8, name: "合成.pdf", state: "failed", bytes: 0}, {attachment_id: 9, name: null, state: "pending", bytes: null}];
  const filed = run("post")({...row, attachments: [{state: "downloaded", count: 4}, {state: "failed", count: 1}, {state: "pending", count: 1}],
    attachment_files: fileRows});
  const tiles = filed.querySelectorAll(".post-file");
  assert.equal(tiles.length, 4, "three files and the count of the rest");
  assert.equal(filed.querySelector(".post-files").nextElementSibling.className.includes("post-footer"), true, "tiles sit under the text");
  const image = tiles[0].querySelector(".post-file-image");
  assert.equal(image.src, "api/mcs-attachment-preview?id=7&project=1");
  assert.equal(tiles[0].querySelector(".post-file-kind"), null, "a shown image needs no kind label");
  assert.match(content(tiles[1]), /PDF\n取得失敗\n合成\.pdf/);
  assert.match(content(tiles[2]), /ファイル\n未取得\n添付 9/);
  assert.match(content(tiles[3]), /ほか 3件/);
  for (const tile of tiles) {
    assert.equal(tile.type, "button");
    assert.equal(tile.getAttribute("aria-controls"), "detail");
    assert.equal(typeof tile.onclick, "function");
  }
  assert.match(tiles[1].getAttribute("aria-label"), /添付「合成\.pdf」（取得失敗）を開く/);
  // An image that can no longer be shown, such as after the page's grant ended, falls back to its kind.
  image.onerror();
  assert.equal(tiles[0].querySelector(".post-file-image"), null);
  assert.equal(content(tiles[0].querySelector(".post-file-kind")), "画像");
  assert.ok(filed.querySelector(".post-attachments"), "a count with something unfetched stays beside the tiles");
  const stored = run("post")({...row, attachments: [{state: "downloaded", count: 1}], attachment_files: fileRows.slice(0, 1)});
  assert.equal(stored.querySelectorAll(".post-file").length, 1);
  assert.equal(stored.querySelector(".post-attachments"), null, "the tiles already say what a plain count would");
  assert.equal(run("post")({...row, body_state: "deleted", attachment_files: fileRows}).querySelector(".post-files"), null);
  assert.equal(run("post")({...row, attachment_files: fileRows}, true).querySelector(".post-files"), null, "the detail lists each file itself");
  assert.equal(run("post")(row).querySelector(".post-files"), null);
  assert.deepEqual(["a.JPG", "a.heic", "a.pdf", "a.docx", "a", null].map(run("attachmentKind")), ["画像", "画像", "PDF", "DOCX", "ファイル", "ファイル"]);
  const entry = run("attachmentEntry")({...fileRows[0], ocr: {}}, 1, 11);
  assert.equal(entry.querySelector(".attachment-preview").src, fileRows[0].preview);
  assert.equal(run("attachmentEntry")({...fileRows[1], ocr: {}}, 1, 11).querySelector(".attachment-preview"), null);
  // 2. Stamps: each actor-list state is said in the detail.
  const actors = state => texts(run("stampDetail")({state: "observed", counts: [{emoji: "👍", count: 1}], actors: {state}}));
  assert.equal(actors("not_fetched"), "押した人: 未取得"); assert.equal(actors("failed"), "押した人: 取得失敗");
  assert.equal(texts(run("stampDetail")({state: "invalid"})), "スタンプの記録を読み取れませんでした。");
  // 3/4. Identity and freshness on the heading and list.
  assert.equal(run("patientTitle")({heading: "合成 花子（合成施設）", patient_name: "合成 花子", project_id: 1}), "合成 花子（合成施設）");
  assert.equal(run("placeNames")({heading: "合成 花子（合成施設）", station_name: "合成施設", group_name: "合成グループ"}).join("|"), "合成グループ");
  const fetch = patient => texts(run("fetchChips")({history_floor: -1, ...patient}));
  assert.equal(fetch({fetch_state: "complete"}), "");
  assert.equal(fetch({fetch_state: "incomplete", fetch_reason_label: "通信エラー"}), "一部未取得（通信エラー）");
  assert.equal(fetch({fetch_state: "forbidden"}), "閲覧権限なし");
  assert.equal(fetch({fetch_state: "complete", initial_import: "capturing"}), "初回取込中");
  assert.equal(fetch({fetch_state: "complete", initial_import: "held"}), "初回取込 保留");
  assert.equal(fetch({fetch_state: "complete", initial_import: "unknown"}), "初回取込 状態不明");
  assert.equal(fetch({fetch_state: "complete", history_floor: 5}), "履歴全体の取得は未確認");
  assert.match(run("fetchChips")({fetch_state: "failed", history_floor: -1, last_complete_fetch: null})[0].title, /完了した取得の記録なし/);
  // The same note is shown in the patient background for touch readers.
  assert.equal(run("fetchStateNote")({fetch_state: "failed", history_floor: 5, last_complete_fetch: null}), "取得状態: 取得失敗・履歴全体の取得は未確認 · 完了した取得の記録なし");
  assert.equal(run("fetchStateNote")({fetch_state: "complete", history_floor: -1}), "");
  {
    const savedProject = run("state.project"), savedPatient = run("state.openPatient");
    run("state.project = 77; state.openPatient = {project_id: 77, fetch_state: 'partial', history_floor: -1, last_complete_fetch: null}");
    const background = run("contextDisclosure")(() => true);
    background.show({sections: [], karte_summary: null, as_of: null});
    const line = find(background.details, node => node.className === "context-fetch-state");
    assert.equal(line?.textContent, "取得状態: 一部取得 · 完了した取得の記録なし");
    run("state").project = savedProject;
    run("state").openPatient = savedPatient;
  }
  assert.equal(run("mcsRoomLink")("https://example.invalid/projects/1")[0].rel, "noreferrer noopener");
  assert.equal(run("mcsRoomLink")("https://example.invalid/projects/1")[0].target, "_blank");
  assert.equal(run("mcsRoomLink")("file:///synthetic").length, 0); assert.equal(run("mcsRoomLink")("http://example.invalid").length, 0);
  // 5. Counts: partial is never 0件, failed is 取得できません; list badges likewise.
  const counts = data => texts(run("countChips")(data));
  assert.equal(counts({open_signals: {state: "confirmed", count: 2}, replies: {state: "observed", requests: 3, not_found: 1, unknown: 1}}), "未解消シグナル 2|依頼 3（返信記録なし 1・確認できない 1）");
  assert.equal(counts({open_signals: {state: "partial", count: 0}, replies: {state: "failed"}}), "未解消シグナル 判定途中の投稿あり|依頼 取得失敗");
  assert.equal(counts({open_signals: {state: "partial", count: 2}, replies: {state: "observed", requests: 0}}), "未解消シグナル 2以上（判定途中の投稿あり）|依頼 0");
  assert.equal(counts({open_signals: {state: "failed", count: null}, replies: {}}), "未解消シグナル 取得失敗|依頼 取得失敗");
  // Server values added in parallel: partial replies and the partial-signal reason; an unknown state is never read as confirmed.
  assert.equal(counts({open_signals: {state: "partial", count: 0, reason: "unreadable"}, replies: {state: "partial", requests: 2, not_found: 1}}), "未解消シグナル 一部読み取れません|依頼 2以上・判定途中の投稿あり（返信記録なし 1）");
  assert.equal(counts({open_signals: {state: "partial", count: 1, reason: "pending"}, replies: {state: "partial", requests: 0}}), "未解消シグナル 1以上（判定途中の投稿あり）|依頼 判定途中の投稿あり");
  // What a partial count covers is said on screen, at the top of the panel the chip opens, not in a hover-only title.
  const partial = run("countChips")({open_signals: {state: "partial", count: 0, reason: "unreadable"}, replies: {state: "partial", requests: 2}});
  assert.equal(partial[0].title, undefined);
  assert.equal(partial[0].className, "chip chip-muted count-chip");
  assert.equal(run("state.countNotes.signals"), "一部の投稿は状態を読み取れません。件数（0件）は読み取れた範囲の数です。");
  assert.equal(run("state.countNotes.replies"), "判定途中の投稿があります。件数（2件）は判定を終えた範囲の数です。");
  assert.equal(run("mcsRoomLink")("https://example.invalid/projects/1")[0].className, "chip chip-link mcs-open-link");
  {
    const savedPanel = run("state.panel"), savedApi = sandbox.api, savedNotes = run("state.countNotes");
    run("state.project = 101; state.countNotes = {project: 101, signals: '判定途中の投稿があります。件数（1件）は判定を終えた範囲の数です。'}");
    sandbox.api = async () => ({project_id: 101, panel: {title: "未解消のシグナル", head: ["合成の範囲"], items: []}});
    run("state.panel = 'signals'");
    await run("loadPanel()");
    const intro = find(byId("panel-view"), node => node.className === "panel-intro");
    assert.equal(texts(intro.children), "判定途中の投稿があります。件数（1件）は判定を終えた範囲の数です。|合成の範囲");
    run("state.panel = 'replies'");
    await run("loadPanel()");
    assert.equal(texts(find(byId("panel-view"), node => node.className === "panel-intro").children), "合成の範囲");
    sandbox.api = savedApi;
    run("state").panel = savedPanel;
    run("state").countNotes = savedNotes;
  }
  assert.equal(counts({open_signals: {state: "synthetic_new", count: 0}, replies: {state: "synthetic_new", requests: 0}}), "未解消シグナル 取得失敗|依頼 取得失敗");
  assert.equal(counts({open_signals: {state: "complete", count: 0}, replies: {}}), "未解消シグナル 取得失敗|依頼 取得失敗");
  const badge = signals => run("signalBadge")(signals)?.textContent ?? null;
  assert.equal(badge({state: "confirmed", count: 0}), null); assert.equal(badge({state: "confirmed", count: 3}), "シグナル 3");
  assert.equal(badge({state: "synthetic_new", count: 0}), "シグナル 取得失敗"); assert.equal(badge({state: "partial", count: 0, reason: "unreadable"}), "シグナル 一部読み取れません");
  assert.equal(badge({state: "partial", count: 0}), "シグナル 判定中"); assert.equal(badge({state: "partial", count: 1}), "シグナル 1+");
  assert.equal(badge({state: "failed", count: null}), "シグナル 取得失敗");
  run("state.project = 101; state.countBox = el('span'); state.countRequest = 0");
  const savedShowView = sandbox.showView;
  let shown = null; run("showView = view => {globalThis.shownView = view;}"); // stubbed navigation
  sandbox.api = async kind => {assert.equal(kind, "counts"); return {open_signals: {state: "confirmed", count: 1}, replies: {state: "observed", requests: 1}};};
  await run("loadCounts()");
  const box = run("state.countBox");
  box.children[1].onclick(); shown = run("globalThis.shownView");
  sandbox.showView = savedShowView;
  assert.equal(shown, "replies"); assert.equal(box.children[0].tagName, "button");
  sandbox.api = async () => {throw new Error("x");};
  await run("loadCounts()");
  assert.equal(texts(box.children), "未解消シグナル 取得失敗|依頼 取得失敗");
  // Reply checks on the list row: partial is 判定中.
  const reply = replies => (run("replyBadge")(replies) || []).map(node => node.textContent).join("|") || null;
  assert.equal(reply({state: "observed", requests: 3, not_found: 0, unknown: 0}), null);
  assert.equal(reply({state: "observed", requests: 3, not_found: 1, unknown: 1}), "返信記録なし 1|確認できない 1");
  assert.equal(reply({state: "observed", requests: 3, not_found: 0, unknown: 1}), "確認できない 1");
  assert.equal(reply({state: "partial", requests: 1, not_found: 0, unknown: 0}), "依頼 判定中");
  assert.equal(reply({state: "partial", requests: 2, not_found: 1, unknown: 0}), "返信記録なし 1+");
  assert.equal(reply({state: "failed", requests: null}), "依頼 取得失敗"); assert.equal(reply({state: "synthetic_new", requests: 0}), "依頼 取得失敗");
  run("state.patients = [{project_id: 3, heading: '合成 三', message_count: 1, replies: {state: 'partial', requests: 0}, open_signals: {state: 'confirmed', count: 0}}]; state.openPatient = null; patientList()");
  assert.match(content(byId("patients")), /依頼 判定中/);
  // Summary states: attention and unknown are warnings next to pending/failed, on the row and in the detail.
  const summary = (value, label, detailed) => {const node = find(run("post")({message_id: 20, body_state: "full", body_complete: true, body_text: "合成", summary_state: value, summary_state_label: label}, detailed), node => node.textContent === label); return node && node.className;};
  assert.equal(summary("attention", "要約 要確認"), "chip chip-warn"); assert.equal(summary("unknown", "要約 状況不明", true), "chip chip-warn");
  assert.equal(summary("pending", "要約準備中"), "chip chip-info"); assert.equal(summary("failed", "要約 作成失敗", true), "chip chip-warn");
  const partialPending = run("post")({message_id: 21, body_state: "preview", body_complete: false, body_text: "一部",
    summary_state: "pending", summary_state_label: "要約 処理待ち"});
  assert.equal(partialPending.querySelector(".post-preview"), null);
  assert.match(content(partialPending), /本文は一部未取得/);
  // A complete post whose summary is still being prepared shows its opening lines instead,
  // marked as in preparation — never as a failed or missing read.
  const waitingSummary = run("post")({message_id: 24, body_state: "full", body_complete: true, body_text: "合成の本文\n続き",
    summary_state: "pending", summary_state_label: "要約 処理待ち"});
  assert.match(content(waitingSummary.querySelector(".post-preview")), /要約準備中[\s\S]*合成の本文/);
  assert.equal(find(waitingSummary, node => node.textContent === "要約 処理待ち"), null);
  // Attachment chip: OCR failed / unprocessed turn it amber; unreadable OCR settings stay off the row.
  const files = (groups, ocr) => {const node = run("attachmentChip")(groups, ocr); return node && `${node.className}|${node.textContent}`;};
  assert.equal(files([{state: "downloaded", count: 2}], [{state: "failed", count: 1}, {state: "unprocessed", count: 1}]), "chip chip-warn|添付 2件（OCR失敗 1・OCR未作成 1）");
  assert.equal(files([{state: "downloaded", count: 1}], [{state: "complete", count: 1}]), "chip chip-muted|添付 1件");
  assert.equal(files([{state: "downloaded", count: 2}], [{state: "complete", count: 1, tables_unrecovered: 1}, {state: "empty", count: 1, tables_unrecovered: 2}]), "chip chip-warn|添付 2件（読み取れなかった表 3）");
  assert.equal(files([{state: "downloaded", count: 1}], null), "chip chip-muted|添付 1件");
  assert.equal(files([{state: "downloaded", count: 1}]), "chip chip-muted|添付 1件");
  assert.equal(files([{state: "downloaded", count: 2}], [{state: "unknown", count: 2}]), "chip chip-muted|添付 2件", "unreadable settings are not an OCR failure");
  const unknownOcr = content(run("attachmentEntry")({attachment_id: 30, state: "downloaded", bytes: 10, ocr: {state: "unknown", reason: "config_unreadable"}}));
  assert.match(unknownOcr, /文字記録: 状態不明（設定を読み取れません）/); assert.doesNotMatch(unknownOcr, /失敗|未取得|未作成/);
  const unknownSummary = find(run("post")({message_id: 23, body_state: "full", body_complete: true, body_text: "合成", summary_state: "unknown", summary_state_label: "要約 状況不明"}), node => node.textContent === "要約 状況不明");
  assert.match(unknownSummary.title, /設定ファイルを読み取れない/);
  sandbox.api = async kind => kind === "attachments" ? {items: [], next_cursor: null} : {message: {}};
  run("state.detailRequest = 50; state.project = 101");
  await run("showMessageInfo({project_id: 101, message_id: 21, attachments_ocr: null}, 50, false)");
  assert.match(content(byId("message-info")), /OCR状態を読み取れません/);
  await run("showMessageInfo({project_id: 101, message_id: 22, attachments_ocr: []}, 50, false)");
  assert.doesNotMatch(content(byId("message-info")), /OCR状態/);
  const observed = {state: "observed", value: false};
  const detailFlags = {project_id: 101, message_id: 22, attachments: [],
    flags: {mention_self: observed, pinned: observed, bookmarked: observed}};
  await run("showMessageInfo")(detailFlags, 50, false);
  const folded = byId("message-info").querySelector(".post-flag-details");
  assert.ok(folded && !folded.open);
  assert.match(content(folded), /ブックマーク: なし/);
  detailFlags.flags.pinned = {state: "not_fetched"};
  await run("showMessageInfo")(detailFlags, 50, false);
  assert.ok(!byId("message-info").querySelector(".post-flag-details"));
  assert.match(content(byId("message-info")), /ピン留め: 未取得/);
  // 7. 連携サマリー: the four states and a failed latest fetch.
  const karte = value => content(run("karteCard")(value));
  assert.match(karte({state: "present", comment: "合成の連携コメント", updated_at: "2026-11-01", updater_profession: "看護師"}), /あり[\s\S]*合成の連携コメント[\s\S]*MCS の更新 2026-11-01 · 更新した職種 看護師/);
  assert.match(karte({state: "present", comment: "合成", failed_at: 1793491200}), /前回取得した内容を表示しています/);
  assert.match(karte({state: "not_fetched"}), /未取得[\s\S]*まだ取得していません/);
  assert.match(karte({state: "failed", failed_at: 1793491200}), /取得失敗[\s\S]*一度も取得できていません/);
  assert.match(karte({state: "empty"}), /空（MCS に記載がありません）[\s\S]*空でした/);
  // A stored summary that cannot be confirmed for the current karte shows nothing, and a failed latest fetch
  // never claims the previous content is shown.
  const unconfirmed = karte({state: "unknown", comment: null, failed_at: 1793491200});
  assert.match(unconfirmed, /未確認[\s\S]*確認できないため、表示できる内容はありません[\s\S]*最新の取得に失敗しました/);
  assert.doesNotMatch(unconfirmed, /前回取得した内容/);
  assert.match(karte({state: "empty", failed_at: 1793491200}), /空でした[\s\S]*前回取得した内容を表示しています/);
  assert.match(karte(null), /取得できませんでした/);
  // 9. Search: source and page, notes, empty, 続きを検索, unavailable.
  run("state.project = 101; state.query = '合成'; state.panel = ''");
  const pages = [{state: "searched", title: "検索結果", head: [], items: [{source: "chat", text: "合成の本文", message_id: 1}, {source: "ocr", page: 2, text: "合成のOCR", message_id: 2}], notes: ["添付の一部は未処理です。"], next_cursor: "c1", range_complete: false},
    {state: "searched", items: [{source: "ocr", page: null, text: "合成の続き", message_id: 3}], notes: [], next_cursor: null, range_complete: true}];
  const cursors = [], senderCalls = [];
  const posts = [{items: [{message_id: 8, body_state: "full", body_complete: true, body_text: "合成の送信者の投稿", sender_name: "合成 太郎"}], next_cursor: "s1"},
    {items: [{message_id: 9, body_state: "full", body_complete: true, body_text: "合成の送信者の古い投稿", sender_name: "合成 太郎"}], next_cursor: null}];
  sandbox.api = async (kind, params) => {if (kind === "senders") {assert.equal(params.q, "合成"); senderCalls.push(params.cursor); return posts.shift();} assert.equal(kind, "sources"); cursors.push(params.cursor); return pages.shift();};
  await run("loadSearch()");
  let view = content(byId("panel-view"));
  assert.match(view, /合成の本文[\s\S]*本文[\s\S]*合成のOCR[\s\S]*添付OCR 2ページ/); assert.match(view, /添付の一部は未処理です/);
  assert.equal(run("state.search.more").hidden, false);
  assert.match(run("state.search.total").textContent, /2件表示（続きあり）/);
  await run("state.search.more.onclick()");
  assert.equal(cursors.join("|"), "|c1"); view = content(byId("panel-view"));
  assert.match(run("state.search.total").textContent, /3件表示/);
  assert.doesNotMatch(run("state.search.total").textContent, /続きあり/);
  const hit = run("searchItem")({source: "ocr", page: 3, message_id: 22, byline: "合成 薬剤師", excerpt: ["合成の前", "<照合>", "合成の後"], original_available: false});
  assert.equal(hit.querySelector("mark").textContent, "<照合>");
  assert.match(content(hit), /合成 薬剤師[\s\S]*合成の前[\s\S]*合成の後[\s\S]*添付OCR 3ページ[\s\S]*原本ファイルはローカル未保存/);
  const source = {source: "attachment_ocr", page: 2, artifact_id: 71, message_id: 22,
    source_span: [2, 5], excerpt: ["🙂前", "Ａ Ｂ", "後"]};
  const ocrHit = run("searchItem")(source);
  assert.match(content(ocrHit), /添付OCR 2ページ[\s\S]*添付を開く/);
  assert.doesNotMatch(content(ocrHit), /本文/);
  const raw = "🙂前Ａ\nＢ後";
  const target = new Element("p");
  target.textContent = raw;
  const cross = {...source, match_text: "Ａ Ｂ", excerpt: "🙂前Ａ Ｂ後"};
  const crossTarget = new Element("p");
  crossTarget.textContent = raw;
  assert.equal(run("searchMark")(crossTarget, cross).textContent, "Ａ\nＢ");
  const mark = run("searchMark")(target, source);
  assert.equal(mark.textContent, "Ａ\nＢ");
  assert.equal(target.children.map(part => part.textContent).join(""), raw);
  for (const source_span of [null, {}, [1, 3], [-1, 2], [0, 7], [2, 5, 6]]) {
    const untouched = new Element("p");
    untouched.textContent = raw;
    assert.equal(run("searchMark")(untouched, {...source, source_span}), null);
    assert.equal(untouched.children.length, 0);
  }
  target.textContent = "🙂前Ａ\nＣ後";
  assert.equal(run("searchMark")(target, source), null);
  assert.equal(run("searchMark")(target, cross), null);
  assert.match(view, /合成のOCR[\s\S]*合成の続き\n\n添付OCR\n/); assert.equal(run("state.search.more").hidden, true);
  // Sender matches come from api/senders, with their own 続きを表示.
  const senders = find(byId("panel-view"), node => node.className === "sender-matches");
  assert.match(content(senders), /投稿者名が一致する投稿[\s\S]*合成の送信者の投稿/);
  const senderMore = find(senders, node => node.textContent === "続きを表示");
  assert.equal(senderMore.hidden, false);
  await senderMore.onclick();
  assert.match(content(senders), /合成の送信者の投稿[\s\S]*合成の送信者の古い投稿/); assert.equal(senderMore.hidden, true);
  assert.equal(senderCalls.join("|"), "|s1", "senders pages on its own cursor, not on 続きを検索");
  // First results are usable in either order. Retry only the failed reader, without losing hits or focus.
  for (const slow of ["sources", "senders"]) {
    const fast = slow === "sources" ? "senders" : "sources";
    const seen = [], reply = kind => kind === "sources" ? {state: "searched", items: [{text: "合成の先行本文"}]}
      : {items: [{...row, body_text: "合成の先行投稿者"}]};
    let fail;
    sandbox.api = async kind => {
      seen.push(kind);
      if (kind === slow && seen.length <= 2) return new Promise((resolve, reject) => {fail = reject;});
      return reply(kind);
    };
    const both = run("loadSearch()");
    await new Promise(setImmediate);
    const search = run("state.search"), ready = () => fast === "sources" ? search.list.firstElementChild : search.senders;
    const first = ready();
    assert.ok(first);
    assert.match(content(first), fast === "sources" ? /先行本文/ : /先行投稿者/);
    assert.match(content(search.box), slow === "sources" ? /本文・添付を検索中/ : /投稿者名を検索中/);
    fail(new Error("合成の一時エラー"));
    await both;
    assert.equal(first, ready());
    assert.match(content(search.box), /合成の一時エラー/);
    const retry = find(search.box, node => node.textContent === "もう一度読み込む");
    await retry.onclick();
    assert.deepEqual(seen, ["sources", "senders", slow]);
    assert.equal(first, ready());
    assert.doesNotMatch(content(search.box), /合成の一時エラー/);
    assert.match(content(search.box), /先行本文[\s\S]*先行投稿者/);
    assert.equal(search.box.contains(document.activeElement), true);
  }
  // The previous search can still be in flight after a new submit, and after the linked room changes.
  {
    let finish;
    sandbox.api = async kind => kind === "senders" ? new Promise(resolve => {finish = resolve;})
      : {state: "searched", items: [{text: "合成の旧本文"}]};
    const old = run("loadSearch()");
    await new Promise(setImmediate);
    assert.match(content(byId("panel-view")), /合成の旧本文/);
    sandbox.api = async kind => kind === "senders" ? {items: []} : {state: "searched", items: [{text: "合成の新本文"}]};
    await run("loadSearch()");
    finish({items: [{...row, body_text: "合成の旧投稿者"}]});
    await old;
    assert.match(content(byId("panel-view")), /合成の新本文/);
    assert.doesNotMatch(content(byId("panel-view")), /合成の旧/);
    sandbox.api = async kind => kind === "senders" ? {project_ids: [101, 102], items: [{...row, body_text: "別の部屋の投稿"}]}
      : {state: "searched", items: [{project_id: 103, text: "別の部屋の本文"}]};
    await run("loadSearch()");
    assert.doesNotMatch(content(byId("panel-view")), /別の部屋/);
    assert.match(content(byId("panel-view")), /本文・添付を検索できません/);
    assert.match(content(byId("panel-view")), /投稿者名での検索はできません/);
  }
  // A source page may land while the sender list is loading. Keep each
  // cursor independent and the focused sender row under the same screen point.
  {
    const deferred = {}, reads = [], area = run("scroller()");
    const style = sandbox.getComputedStyle, bounds = area.getBoundingClientRect;
    sandbox.getComputedStyle = () => ({overflowY: "auto", scrollPaddingTop: "0px"});
    area.getBoundingClientRect = () => ({top: 0});
    sandbox.api = async (kind, {cursor}) => {
      if (!cursor) return kind === "senders" ? {items: [row], next_cursor: "authors"}
        : {state: "searched", items: [{text: "合成の初回"}], next_cursor: "hits"};
      reads.push(cursor);
      return new Promise((resolve, reject) => {deferred[kind] = {resolve, reject};});
    };
    await run("loadSearch()");
    const {more, list, senders, feedback} = run("state.search");
    const sender = find(senders, node => node.textContent === "続きを表示");
    senders.getBoundingClientRect = sender.getBoundingClientRect = () => ({top: 85 * list.children.length - area.scrollTop});
    const hitPage = more.onclick();
    await more.onclick();
    assert.equal(more.getAttribute("aria-disabled"), "true");
    const authorPage = sender.onclick();
    assert.deepEqual(reads, ["hits", "authors"]);
    const position = sender.getBoundingClientRect().top;
    deferred.sources.resolve({state: "searched", items: [{text: "合成の次の結果"}], next_cursor: "last"});
    await hitPage;
    assert.equal(document.activeElement, sender);
    assert.equal(sender.getBoundingClientRect().top, position);
    deferred.senders.resolve({items: [{...row, message_id: 12}], next_cursor: null});
    await authorPage;
    assert.equal(sender.hidden, true);
    assert.equal(document.activeElement, senders.children[1].lastElementChild);
    const fail = more.onclick();
    deferred.sources.reject(new Error("合成の切断"));
    await fail;
    assert.equal(document.activeElement, more);
    assert.equal(more.getAttribute("aria-disabled"), null);
    assert.match(content(feedback), /続きを検索できませんでした/);
    const another = more.onclick();
    list.firstElementChild.focus();
    deferred.sources.resolve({state: "searched", items: [{text: "合成の末尾"}], next_cursor: null});
    await another;
    assert.equal(document.activeElement, list.firstElementChild);
    assert.equal(list.children.length, 3);
    assert.deepEqual(reads.slice(-2), ["last", "last"]);
    assert.equal(feedback.children.length, 0);
    area.getBoundingClientRect = bounds;
    sandbox.getComputedStyle = style;
  }
  // Notes of every range searched so far: a running skipped total, the latest notes, earlier notes kept.
  const ranged = [{state: "searched", items: [], notes: ["まだ調べていない範囲があります。「続きを検索」で進めます。", "合成の前の範囲の注記"], skipped: {ocr_pending: 2, body_unavailable: 1, unclassified: 0}, next_cursor: "r1", range_complete: false},
    {state: "searched", items: [], notes: ["まだ調べていない範囲があります。「続きを検索」で進めます。"], skipped: {ocr_pending: 1, body_unavailable: null, unclassified: 3}, next_cursor: "r2", range_complete: false},
    {state: "searched", items: [], notes: ["合成の最後の注記"], skipped: null, next_cursor: null, range_complete: true}];
  sandbox.api = async kind => kind === "senders" ? {items: [], next_cursor: null} : ranged.shift();
  await run("loadSearch()");
  await run("state.search.more.onclick()");
  let notes = texts(run("state.search.notes").children);
  assert.match(notes, /ここまでの範囲で: OCR未完了 3件 \/ 本文未取得 1件（件数の報告がない範囲を除く） \/ 未分類 3件(\||$)/);
  assert.match(notes, /合成の前の範囲の注記/); assert.equal((notes.match(/まだ調べていない範囲/g) || []).length, 1);
  await run("state.search.more.onclick()");
  notes = texts(run("state.search.notes").children);
  assert.match(notes, /件数の報告がない範囲を除く/); assert.match(notes, /合成の最後の注記[\s\S]*合成の前の範囲の注記/);
  assert.doesNotMatch(notes, /以上/, "an unreported count is excluded, not a lower bound");
  // OCR not examined (settings unreadable): null in every range never reads as 「OCR未完了 0件」.
  const unexamined = [{state: "searched", items: [], notes: ["合成のOCR未確認の注記"], skipped: {ocr_pending: null, body_unavailable: 0, unclassified: 0}, next_cursor: null, range_complete: true}];
  sandbox.api = async kind => kind === "senders" ? {items: [], next_cursor: null} : unexamined.shift();
  await run("loadSearch()");
  notes = texts(run("state.search.notes").children);
  assert.match(run("state.search.scopeLabel").textContent, /添付の文字は未検索/);
  assert.match(notes, /ここまでの範囲で: 本文未取得 0件 \/ 未分類 0件(\||$)/); assert.doesNotMatch(notes, /OCR未完了/);
  assert.doesNotMatch(notes, /まだ調べていない範囲/, "only the latest range says a range is left");
  // A query with no sender word skips the block; other failures say so.
  sandbox.api = async kind => {if (kind === "senders") throw Object.assign(new Error("x"), {code: "bad_request"}); return {state: "searched", items: [], notes: [], next_cursor: null};};
  await run("loadSearch()");
  assert.equal(find(byId("panel-view"), node => node.className === "sender-matches"), null); assert.doesNotMatch(content(byId("panel-view")), /投稿者名での検索/);
  // 0 hits with a cursor, then hits: the empty line says "so far" and goes away when an item arrives.
  const later = [{state: "searched", items: [], notes: [], next_cursor: "c2", range_complete: false, empty: "合成の一致なし"},
    {state: "searched", items: [{source: "chat", text: "合成の後の一致", message_id: 4}], notes: [], next_cursor: null, range_complete: true}];
  sandbox.api = async kind => kind === "senders" ? {items: [], next_cursor: null} : later.shift();
  await run("loadSearch()");
  assert.match(content(byId("panel-view")), /ここまでに検索した範囲では見つかりませんでした/);
  assert.equal(find(byId("panel-view"), node => node.className === "sender-matches"), null);
  await run("state.search.more.onclick()");
  view = content(byId("panel-view"));
  assert.match(view, /合成の後の一致/); assert.doesNotMatch(view, /見つかりませんでした|合成の一致なし/); assert.equal(run("state.search.empty").hidden, true);
  sandbox.api = async kind => kind === "senders" ? {items: [], next_cursor: null} : {state: "searched", items: [], notes: [], next_cursor: null, range_complete: true, empty: "合成の一致なし。"};
  await run("loadSearch()");
  assert.match(content(byId("panel-view")), /合成の一致なし。見つからないことは、記録がないことを意味しません。/);
  sandbox.api = async kind => {if (kind === "senders") throw Object.assign(new Error("x"), {code: "cursor_scope_or_generation_changed"}); return {state: "searched", items: [], notes: [], next_cursor: null};};
  await run("loadSearch()");
  assert.match(content(byId("panel-view")), /投稿者名での検索はできませんでした/);
  // One lost connection fails both reads: one notice, one button that repeats both.
  sandbox.api = async () => {throw Object.assign(new Error("通信できませんでした。合成"), {code: "connection_failed"});};
  await run("loadSearch()");
  const lost = find(byId("panel-view"), node => node.className === "read-problem");
  assert.equal(findAll(byId("panel-view"), node => node.className === "read-problem").length, 1);
  assert.equal(content(lost).trim(), "検索できませんでした。\n通信できませんでした。合成\nもう一度読み込む");
  const retried = [];
  sandbox.api = async kind => {
    retried.push(kind);
    return kind === "senders" ? {items: [], next_cursor: null} : {state: "searched", items: [], notes: [], next_cursor: null, range_complete: true, empty: "合成の一致なし。"};
  };
  await lost.querySelector("button").onclick();
  assert.ok(retried.includes("senders"), "the retry reads the sender matches again");
  assert.ok(retried.includes("sources"), "and the matching posts again");
  assert.equal(findAll(byId("panel-view"), node => node.className === "read-problem").length, 0, "the one button repeated both reads");
  assert.match(content(byId("panel-view")), /合成の一致なし。/);
  // A failed half of a shared retry stays visible even if the other half succeeds later.
  {
    const lostConnection = () => Object.assign(new Error("合成通信失敗"), {code: "connection_failed"});
    sandbox.api = async kind => {
      if (kind === "senders") await new Promise(setImmediate);
      throw lostConnection();
    };
    await run("loadSearch()");
    const search = run("state.search");
    let finish;
    sandbox.api = async kind => {
      if (kind === "senders") throw lostConnection();
      return new Promise(resolve => {finish = resolve;});
    };
    const retry = search.sourceError.querySelector("button").onclick();
    await new Promise(setImmediate);
    finish({state: "searched", items: [{text: "合成本文"}]});
    await retry;
    assert.match(content(search.box), /合成本文/);
    assert.match(content(search.senderError), /投稿者名での検索はできませんでした/);
    sandbox.api = async kind => {assert.equal(kind, "senders"); return {items: []};};
    await search.senderError.querySelector("button").onclick();
    assert.doesNotMatch(content(search.box), /合成通信失敗/);
  }
  // Punctuation is a search word: it is searched, not refused.
  run("state.query = '、。'");
  sandbox.api = async (kind, params) => {assert.equal(params.q, "、。"); return kind === "senders" ? {items: [], next_cursor: null} : {state: "searched", items: [], notes: [], next_cursor: null, range_complete: true, empty: "合成の一致なし。"};};
  await run("loadSearch()");
  assert.match(content(byId("panel-view")), /合成の一致なし。/); assert.doesNotMatch(content(byId("panel-view")), /語句を入れてください/);
  run("state.query = '合成'");
  sandbox.api = async kind => kind === "senders" ? {items: [], next_cursor: null} : {state: "unavailable", items: [], notes: [], empty: "合成の検索していない理由"};
  await run("loadSearch()");
  assert.match(content(byId("panel-view")), /合成の検索していない理由/);
  assert.equal(run("errorTexts.bad_search_filter").includes("検索の条件"), true);
  assert.equal(run("errorTexts.search_cursor_invalid").includes("もう一度検索"), true);
  assert.equal(run("errorTexts.config_unreadable"), "設定を読み取れないため表示できません。");
  sandbox.api = realApi;
  sandbox.fetch = async () => ({ok: false, json: async () => ({error: "bad_request"})});
  await assert.rejects(run("api")("senders"), error => error.code === "bad_request");
  sandbox.fetch = () => new Promise(() => {});
  assert.match(run("errorTexts.search_query_empty"), /語句[\s\S]*資料: 分類: 開始: 終了:/);
  // The measurement table keeps the sampling day separate from the posting date.
  const measurements = run("renderPanel")({title: "測定値の原文記録", measurements: [
    {kind: "vital", name: "収縮期血圧", key: "sbp", value: 132, unit: "mmHg", measured_on: "2026-10-02",
      posted_at: "2026-10-03", message_id: 5, project_id: 101, room_kind: "medical"},
    {kind: "vital", key: "dbp", value: 0, posted_at: "2026-10-03", room_kind: "patient", message_id: 6, project_id: 102},
  ]});
  assert.match(content(measurements).replace(/\s+/g, " "), /測定日.*収縮期血圧.*132 mmHg.*未確認.*0 単位未確認/);
  assert.doesNotMatch(content(measurements), /2026-10-03|vital|条件/);
  assert.deepEqual(measurements.querySelectorAll("button").map(b => b.getAttribute("aria-label")),
    ["医療者側の投稿を開く（投稿 5）", "患者側の投稿を開く（投稿 6）"]);
  const singleRoom = run("renderPanel")({section: "measurements", items: [
    {message_id: 7, name: "体温", value: 36.4, unit: "℃", condition: "朝", measured_on: "2026-10-04"},
  ]});
  assert.match(content(singleRoom).replace(/\s+/g, " "), /条件.*36\.4 ℃.*朝.*投稿を開く/);

  // 患者の状態: each row shows its state word, its fields and the way to the original post.
  const stateRow = (id, state, label, quote) => ({group: "食事・水分", state, state_label: label, quotes: [quote],
    attributes: id === 9 ? ["食形態 合成軟菜"] : [], source: `観察 ${id}`, message_id: id, project_id: 101});
  const statePanel = run("renderPanel")({title: "患者の状態", items: [{group: "食事・水分 · 最終報告", text: "旧形式の行"}], states: [
    stateRow(9, "latest", "最終報告", "本日、全量"), stateRow(8, "time_unknown", "時点不明", "先週、半量")]});
  assert.match(content(statePanel).replace(/\s+/g, " "), /食事・水分.*最終報告.*本日、全量.*食形態 合成軟菜.*観察 9.*時点不明.*先週、半量.*観察 8/);
  assert.doesNotMatch(content(statePanel), /旧形式の行/);
  assert.equal(statePanel.querySelectorAll("h3").length, 1);
  assert.deepEqual(statePanel.querySelectorAll("button").map(b => b.getAttribute("aria-label")),
    ["投稿を開く（投稿 9）", "投稿を開く（投稿 8）"]);

  // 8. MCS登録データ: separate record, states, compact rows and 他N件.
  const registered = data => content(run("renderRegistered")(data));
  assert.match(registered({state: "unavailable", collection_enabled: true}), /チャットの投稿とは別の記録[\s\S]*読み取れません/);
  assert.match(registered({state: "not_linked", collection_enabled: false, datasets: []}), /収集は設定で無効[\s\S]*取得していません/);
  const unreadable = registered({state: "not_linked", collection_enabled: null, config_state: "unreadable", datasets: []});
  assert.match(unreadable, /設定を読み取れません/); assert.doesNotMatch(unreadable, /無効/);
  const missing = registered({state: "not_linked", collection_enabled: false, collection_reason: "config_missing", config_state: "missing", datasets: []});
  assert.match(missing, /設定ファイルがないため、登録データは収集していません/); assert.doesNotMatch(missing, /無効/);
  const pending = run("renderRegistered")({state: "listed", collection_enabled: true, datasets: [
    {dataset: "observation_values", label: "観測値", state: "complete", state_label: "取得済み", item: {name: "合成値A", unit: "mg"}, rows: [{issued_at: "2026-01-01", scalar: 1}], rows_total: 1},
    {dataset: "observation_values", label: "観測値", state: "unknown", reason: "not_fetched", state_label: "未取得・未確認", item: {name: "合成値B", unit: "mmHg", reference: {upper_reference_limit_scalar: 9}}, rows: [], rows_total: 0},
    {dataset: "observation_values", label: "観測値", state: "unknown", reason: "not_fetched", state_label: "未取得・未確認", item: {name: "合成値C", unit: null, reference: {}}, rows: [], rows_total: 0}]});
  const pendingText = content(pending);
  assert.match(pendingText, /観測値（未取得の項目）[\s\S]*未取得 2項目[\s\S]*合成値B[\s\S]*mmHg[\s\S]*〜9[\s\S]*未取得[\s\S]*合成値C[\s\S]*未取得/);
  assert.equal(find(pending, node => node.className === "cards").children.length, 2, "unfetched items share one card");
  const unknown = reason => ({dataset: "observation_values", label: "観測値", state: "unknown", reason,
    state_label: "未取得・未確認", item: {name: null}, rows: [], rows_total: 0});
  const mixedReasons = registered({state: "listed", datasets: ["artifact_invalid", "not_fetched", "association_unverified"].map(unknown)});
  assert.match(mixedReasons, /記録の読み取り失敗[\s\S]*保存された記録を読み取れませんでした/);
  assert.match(mixedReasons, /MCS の医療記録との対応付けを確認できません/);
  assert.match(mixedReasons, /未取得 1項目/);
  assert.doesNotMatch(mixedReasons, /未取得 [23]項目/);
  const values = run("registeredCard")({dataset: "observation_values", label: "観測値", state: "complete", state_label: "取得済み", item: {name: "合成値", unit: "mmHg"}, rows: [
    {issued_at: "2026-01-02", max: 102, min: 60, left: 0, right: null}, {issued_at: "2026-01-01", max: 100, min: 62, left: null, right: 35}]});
  assert.equal(values.querySelector("table")["aria-label"], "観測値　合成値 mmHg");
  const headings = values.querySelector("thead").querySelectorAll("th");
  assert.equal(headings.length, 5);
  assert.ok(headings.every(cell => cell.scope === "col" && cell.getAttribute("role") === "columnheader"));
  const instant = "2026-12-05T12:13:14.078+09:00";
  const datesFor = times => run("registeredDates")(times.map(issued_at => ({issued_at})));
  const shared = datesFor([instant, "2026-11-03T03:00:00+09:00"]);
  assert.equal(shared.zone, "+09:00");
  assert.equal(shared.dates[0].dateTime, instant);
  assert.equal(shared.dates[0].textContent, "2026-12-05 12:13:14.078");
  const mixed = datesFor([instant, "2026-12-05T01:02Z", "2026-12-05T08:00", "合成の日時", null]);
  assert.equal(mixed.zone, "");
  assert.equal(mixed.dates[0].textContent, "2026-12-05 12:13:14.078 +09:00");
  assert.equal(mixed.dates[1].textContent, "2026-12-05 01:02 Z");
  assert.equal(mixed.dates[2].textContent, "2026-12-05 08:00");
  assert.equal(mixed.dates[3], "合成の日時");
  assert.equal(mixed.dates[4], "日付未記録");
  const dates = values.querySelector("tbody").querySelectorAll("th");
  assert.equal(dates.length, 2);
  assert.ok(dates.every(cell => cell.scope === "row" && cell.getAttribute("role") === "rowheader"));
  const first = values.querySelector("tbody").firstElementChild;
  assert.equal(first.children[3].textContent, "0");
  assert.equal(first.children[4].textContent, "—");
  assert.equal(first.children[4]["aria-label"], "表示できる値なし");
  assert.equal(first.children[1].firstElementChild.textContent, "最高");
  const listed = run("renderRegistered")({state: "listed", collection_enabled: true, datasets: [
    {dataset: "medication_periods", label: "合成の服薬期間", state: "complete", state_label: "取得済み", rows: [{begin_date: "2026-01-01", end_date: null, medicines: ["合成薬A"]}], rows_total: 3},
    {dataset: "observation_values", label: "合成の測定値", state: "failed", state_label: "取得失敗", reason: "http_error", rows: [], rows_total: 0},
    {dataset: "observation_items", label: "合成の項目", state: "unknown", state_label: "未確認", reason: "synthetic_new_reason", rows: [], rows_total: 0}]});
  const listedText = content(listed);
  const chooser = listed.querySelector("select"); chooser.value = "1"; chooser.onchange();
  assert.equal(chooser.closest("form").querySelector("button").disabled, false);
  chooser.closest("form").onsubmit({preventDefault() {}});
  assert.equal(document.activeElement.textContent, "合成の測定値");
  assert.match(listedText, /合成の服薬期間[\s\S]*取得済み[\s\S]*開始[\s\S]*2026-01-01[\s\S]*未記録[\s\S]*合成薬A[\s\S]*他2件（先頭 1 件を表示）/);
  assert.match(listedText, /合成の測定値[\s\S]*取得失敗[\s\S]*行を表示できません（取得失敗）/);
  assert.ok(find(listed, node => node.tagName === "table"));
  assert.match(listedText, /理由: MCS がエラーを返しました/); assert.match(listedText, /理由: 理由を判別できません/);
  assert.doesNotMatch(listedText, /http_error|synthetic_new_reason|理由コード/);
  const regTarget = {dataset: "observation_values", index: 4, row: 201, project: 101, generation: "fixture", match: 201};
  const regData = {snapshot: {generation_id: "fixture"}, dataset_index: 4, row_start: 200, collection_enabled: true,
    datasets: [{dataset: "observation_values", label: "合成の測定値", state: "stale", historical: true,
      item: {name: "合成項目", unit: "単位"}, rows_total: 415, rows: [
        {issued_at: "2026-10-02", scalar: 29}, {issued_at: "2026-10-01", scalar: 30}]}]};
  const matches = run("sameRegisteredRow");
  assert.ok(matches(regTarget, regData, 101));
  for (const change of [{project: 102}, {generation: "old"}, {index: 2}, {row: 199}, {row: 202}, {dataset: "observation_items"}]) {
    assert.ok(!matches({...regTarget, ...change}, regData, 101));
  }
  const turns = [];
  const slice = run("renderRegistered")(regData, target => turns.push(target), regTarget);
  const chosen = slice.querySelector("tbody").children[1];
  assert.ok(chosen.classList.contains("registered-match"));
  assert.equal(chosen.getAttribute("aria-current"), "true");
  assert.ok(!slice.querySelector("tbody").children[0].classList.contains("registered-match"));
  assert.match(content(chosen), /合成項目 · 単位 · 過去の記録[\s\S]*30/);
  assert.doesNotMatch(content(chosen), /2026-10-02/);
  const press = label => find(slice, node => node.tagName === "button" && node.textContent.includes(label)).onclick();
  press("一致した行へ");
  assert.equal(document.activeElement, chosen);
  press("前のページ"); press("次のページ"); press("全項目に戻る");
  assert.deepEqual(turns.map(t => t && [t.row, t.index, t.match]), [[199, 4, 201], [202, 4, 201], null]);
  // 10. The open patient is remembered by #project=N and found even off the first page.
  sandbox.location.hash = "#project=205";
  run("state.patients = [{project_id: 1}]");
  sandbox.api = async (kind, params) => {assert.equal(params.q, "205"); return {items: [{project_id: 2050}, {project_id: 205, heading: "合成"}]};};
  assert.equal((await run("rememberedPatient()")).project_id, 205);
  sandbox.location.hash = "#other";
  assert.equal(await run("rememberedPatient()"), null);
  sandbox.location.hash = "";
  run("state.patients = [{project_id: 1, heading: '合成 一', message_count: 1}]; state.project = 205; state.openPatient = {project_id: 205, heading: '合成 二', message_count: 2}; patientList()");
  const listRows = byId("patients").children;
  assert.equal(listRows[0].className, "patient selected"); assert.match(content(listRows[0]), /合成 二/); assert.equal(listRows.length, 2);
  // 記録の状態 lists each flag, including the ones not fetched.
  const lines = texts(run("flagLines")({mention_self: {value: null, state: "self_unknown"}, pinned: {value: null, state: "not_fetched"}, bookmarked: {value: false, state: "observed"}}));
  assert.equal(lines, "@自分宛て: 自分のアカウントを特定できません|ピン留め: 未取得|ブックマーク: なし");
  assert.equal(texts(run("flagLines")({})), "@自分宛て: 状態不明|ピン留め: 状態不明|ブックマーク: 状態不明");
}

async function checkPatientRoomShortcut() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = {api: sandbox.api, loadPatientContext: sandbox.loadPatientContext, loadSideStatus: sandbox.loadSideStatus,
    loadCounts: sandbox.loadCounts, refreshNavBadges: sandbox.refreshNavBadges};
  const calls = [], paired = {project_id: 11, project_ids: [11, 22]};
  const person = {...paired, patient_id: 8, link_kind: "patient_room", name: "合成 氏名"};
  const verified = {patient: {patient_id: 8}, mcs: {...paired, kind: "patient_room"},
    timeline: {...paired, items: [], next_cursor: "second"}};
  const listed = {items: [{...paired, heading: "合成 連携済み", message_count: 10}], next_cursor: null};
  const open = () => run("openPatientRoom")(8, person);
  try {
    run('hc.enabled = true; hc.mode = "patients"; hc.patientView = "unified"; hc.scope = "all"; hc.patient = null; state.project = null');
    for (const name of ["loadPatientContext", "loadSideStatus", "loadCounts", "refreshNavBadges"]) sandbox[name] = async () => {};
    let nextList, nextPage;
    sandbox.api = async (kind, params) => {
      calls.push([kind, params]);
      if (kind === "patients") return new Promise(resolve => {nextList = resolve;});
      if (kind === "hc/sheet-timeline") return new Promise(resolve => {nextPage = resolve;});
      if (kind === "timeline") return {...(params.project === 11 ? paired : {project_id: 33}), items: [], next_cursor: null};
      throw new Error("unexpected request " + kind);
    };
    byId("patient-filter").value = ""; byId("patient-station").value = "";
    byId("patient-search").value = "";
    run("renderHcPatients")([person], true, "");
    assert.equal(byId("patients").querySelector(".patient-room"), null);
    assert.match(content(byId("patients").querySelector(".hc-patient")), /患者情報/);
    assert.deepEqual(calls, [], "rendering a patient never requests their posts");
    const pending = open();
    assert.deepEqual(calls.map(([kind]) => kind).sort(), ["hc/sheet-timeline", "patients"]);
    const args = calls.find(([key]) => key === "hc/sheet-timeline")[1];
    assert.deepEqual([args.patient, args.project, args.shortcut], [8, 11, 1]);
    nextPage(verified);
    await new Promise(setImmediate);
    assert.equal(run("state.project"), null);
    assert.equal(run('hashParams().has("project")'), false, "reloading while verifying must not bypass the link check");
    nextList(listed); await pending;
    assert.equal(run("state.project"), 11);
    // A patient shortcut never becomes a bare room link: the hash keeps pointing at the
    // patient so a reload verifies the room's association again instead of bypassing it.
    assert.equal(run('hashParams().has("project")'), false, "a verified patient shortcut stays off the room link");
    assert.equal(run('hashParams().get("patient")'), "8", "the shortcut link re-verifies through the patient");
    assert.equal(calls.length, 2, "no extra first page after joint verification");
    await byId("older").onclick();
    assert.equal(calls[2][0], "timeline");
    assert.equal(calls[2][1].cursor, "second", "a supplied first page is consumed exactly once");

    for (const changed of [{...verified, patient: {patient_id: 9}}, {...verified, mcs: {project_id: null}},
      {...verified, mcs: {...verified.mcs, kind: "facility_group"}}, {...verified, timeline: {project_id: 11, items: []}},
      {...verified, timeline: {...paired, items: [{project_id: 33}]}}]) {
      const invalid = open();
      nextList(listed); nextPage(changed); await invalid;
      assert.equal(run("state.project"), null);
      assert.equal(run('hashParams().has("project")'), false);
      assert.match(content(byId("timeline-status")), /患者一覧で選び直す/);
      assert.doesNotMatch(content(byId("patient-name")), /連携済み/);
    }
    const stale = open();
    nextList(listed); await new Promise(setImmediate);
    const finish = nextPage;
    const replacement = run("openMcs(33)");
    nextList({items: [{project_id: 33, heading: "合成 次の患者", message_count: 1}], next_cursor: null});
    await replacement; finish(verified); await stale;
    assert.equal(run("state.project"), 33, "late link confirmation never reopens the previous patient");
    assert.match(content(byId("patient-name")), /次の患者/);
  } finally {Object.assign(sandbox, previous);}
}

// An MCS room confirmed on its information screen reads its first page together with the room lookup.
async function checkInfoRoomFirstPage() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = {api: sandbox.api, loadPatientContext: sandbox.loadPatientContext, loadSideStatus: sandbox.loadSideStatus,
    loadCounts: sandbox.loadCounts, refreshNavBadges: sandbox.refreshNavBadges};
  const room = {project_id: 44, heading: "合成 情報の部屋", message_count: 3};
  try {
    run('hc.enabled = true; hc.mode = "patients"; hc.patientView = "unified"; hc.scope = "all"; hc.patient = null; state.project = null; state.patients = []');
    for (const name of ["loadPatientContext", "loadSideStatus", "loadCounts", "refreshNavBadges"]) sandbox[name] = async () => {};
    for (const [label, page, expectTimeline] of [
      ["first page reused", {project_id: 44, items: [], next_cursor: null}, 1],
      ["failed early read retried", new Error("合成の取得失敗"), 2],
      ["other room ignored", {project_id: 55, items: [], next_cursor: null}, 2]]) {
      const calls = [];
      let nextList;
      sandbox.api = async (kind, params) => {
        calls.push(kind);
        if (kind === "patients") return new Promise(resolve => {nextList = resolve;});
        if (kind === "timeline") {
          if (calls.filter(k => k === "timeline").length === 1) {
            if (page instanceof Error) throw page;
            return page;
          }
          return {project_id: 44, items: [], next_cursor: null};
        }
        throw new Error("unexpected request " + kind);
      };
      run("state.project = null; state.patients = []");
      const request = run("state.patientRequest");
      const pending = run("openRoomTarget")(44, {info: room, current: () => request === run("state.patientRequest") && !run("state.project")});
      assert.deepEqual(calls.slice().sort(), ["patients", "timeline"], label + ": both reads start together");
      nextList({items: [room], next_cursor: null});
      await pending;
      await new Promise(setImmediate);
      assert.equal(run("state.project"), 44, label);
      assert.equal(calls.filter(k => k === "timeline").length, expectTimeline, label);
    }
    {
      // The patient opens at once while the first page is still on its way.
      let nextList, nextPage;
      const calls = [];
      sandbox.api = async kind => {
        calls.push(kind);
        if (kind === "patients") return new Promise(resolve => {nextList = resolve;});
        return new Promise(resolve => {nextPage = resolve;});
      };
      run("state.project = null; state.patients = []");
      const pending = run("openRoomTarget")(44, {info: room, current: () => !run("state.project")});
      nextList({items: [room], next_cursor: null});
      await pending;
      assert.equal(run("state.project"), 44, "a slow first page never holds back the patient screen");
      nextPage({project_id: 44, items: [], next_cursor: null});
      await new Promise(setImmediate);
      assert.deepEqual(calls.filter(k => k === "timeline"), ["timeline"], "the early page is still used");
    }
    // A room that changed while the information screen was open is not shown.
    const calls = [];
    let nextList;
    sandbox.api = async kind => {
      calls.push(kind);
      if (kind === "patients") return new Promise(resolve => {nextList = resolve;});
      return {project_id: 44, items: [], next_cursor: null};
    };
    run("state.project = null; state.patients = []");
    const pending = run("openRoomTarget")(44, {info: room, current: () => !run("state.project")});
    nextList({items: [{...room, project_ids: [44, 66]}], next_cursor: null});
    await pending;
    assert.equal(run("state.project"), null);
    assert.match(content(byId("timeline-status")), /患者一覧で選び直す/);
  } finally {Object.assign(sandbox, previous);}
}

async function checkPreviousPatientPanels() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = {api: sandbox.api, location: sandbox.location};
  const context = byId("patient-context"), rail = byId("side-status");
  const cleared = () => {
    assert.equal(run("state.sideProject"), null);
    assert.equal(context.children.length, 0);
    assert.equal(rail.children.length, 0);
  };
  let rejectItem;
  try {
    sandbox.api = async kind => {
      if (kind === "patients") return {items: [{project_id: 11, heading: "合成 十一", message_count: 1}]};
      if (kind === "context") return {sections: [{label: "病名", items: [{subject: "patient", text: "合成疾患A"}]}],
        side: {signals: {items: [{text: "合成シグナルA"}]}, replies: {items: []}}};
      if (kind === "item") return new Promise((resolve, reject) => {rejectItem = reject;});
      return {project_id: 11, items: []};
    };
    await run("openMcs(11)");
    await new Promise(setImmediate);
    assert.match(content(context), /合成疾患A/);
    assert.match(content(rail), /合成シグナルA/);
    await run('setScreen("collab")');
    assert.equal(run("hc.mode"), "collab");
    assert.ok(run("hc.page?.isConnected"));
    cleared();
    sandbox.location = {hash: "#item=" + "a".repeat(32)};
    const opening = run("restoreScreenFromHash()");
    assert.equal(run("hc.page"), null, "the MCS reader has released the previous contact page");
    assert.match(content(byId("timeline-status")), /照合しています/);
    cleared();
    rejectItem(new Error("合成の通知取得失敗"));
    await opening;
    assert.match(content(byId("timeline-status")), /合成の通知取得失敗/);
    cleared();
  } finally {Object.assign(sandbox, previous);}
}

async function checkOpenMcsPatientSelection() {
  await checkIncrementalSearch();
  await checkPatientRoomShortcut();
  await checkInfoRoomFirstPage();
  await checkPreviousPatientPanels();
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const p11 = {project_id: 11, heading: "合成 十一", message_count: 1}, p22 = {project_id: 22, heading: "合成 二十二", message_count: 1}, p33 = {project_id: 33, heading: "合成 三十三", message_count: 1};
  const shortcut = ({patient, project, shortcut}) => {
    assert.equal(shortcut, 1);
    assert.equal(patient, project + 100);
    return {patient: {patient_id: patient}, mcs: {project_id: project, kind: "patient_room"},
      timeline: {project_id: project, items: [], next_cursor: null}};
  };
  run("hc.enabled = true; hc.meta = {qualifications: {}, roles: {}, visit_kinds: {}}; state.project = 11; state.openPatient = null", sandbox);
  run("loadMain = async () => {}; loadPatientContext = async () => {}; loadSideStatus = async () => {}; loadCounts = async () => {}", sandbox);
  run("state.patients = [{project_id: 22, heading: '合成 旧二十二', message_count: 1}]", sandbox);
  sandbox.api = async (kind, params) => ({items: params.q === "22" ? [] : [p11], next_cursor: null});
  await run("openMcs(22)");
  assert.equal(run("state.project", sandbox), null);
  assert.equal(byId("patient-name").textContent, "患者が見つかりません");
  assert.equal(byId("patient-meta").textContent, "ID 22");
  assert.match(byId("timeline-status").textContent, /見つかりません/);

  const cards = [p11, p22, p33].map(room => ({patient_id: room.project_id + 100, name: room.heading,
    project_id: room.project_id, link_kind: "patient_room"}));
  const card = run('mcsCard({project_id: 22, patient_name: "合成 二十二", kind: "patient_room"}, () => true, 122)');
  const secondCard = run('mcsCard({project_id: 33, patient_name: "合成 三十三", kind: "patient_room"}, () => true, 133)');
  const inside = name => button(name, "MCSの投稿・背景を開く").onclick();
  const search = byId("patient-search");
  search.value = "合成";
  let resolveRoom;
  sandbox.api = async (kind, params) => {
    if (kind === "hc/sheet-timeline") return shortcut(params);
    if (kind === "hc/participation") return {};
    if (kind === "people") return {items: cards};
    assert.equal(kind, "patients");
    if (params.q === "22") return new Promise(resolve => {resolveRoom = resolve;});
    return {items: [p33]};
  };
  await run(pharmacyLoaded ? 'setMode("pharmacy")' : 'setMode("patients")');
  assert.equal(byId("patient-name").textContent, "患者一覧");
  assert.equal(document.body.dataset.listKind, "unified");
  const sort = byId("patient-sort"), previousSort = sort.value;
  sort.value = "activity";
  await sort.onchange();
  const firstChoice = byId("patients").querySelector(".hc-patient");
  const checking = inside(card);
  await inside(secondCard);
  assert.equal(run("state.project"), 33);
  resolveRoom({items: [p22]}); await checking;
  assert.equal(run("state.project"), 33);
  assert.equal(byId("patients").querySelector(".hc-patient"), firstChoice, "keep one scoped directory in the room");
  assert.equal(sort.value, "activity", "a kept list and its sort control must agree");
  assert.equal(byId("filter-state").textContent, "1");
  sort.value = previousSort;
  assert.equal(search.value, "合成");
  assert.equal(run("hc.patient"), 133);
  assert.ok(button(byId("heading-actions"), "患者情報へ戻る"));
  assert.equal(byId("more-patients").hidden, true);
  // A failed list must not hide a separately authorized exact room. A new search replaces it independently.
  let badList;
  const previous = sandbox.api;
  sandbox.api = async (kind, params) => {
    if (kind === "people") return new Promise((resolve, reject) => {badList = reject;});
    if (kind === "patients") return {items: [p22]};
    return previous(kind, params);
  };
  run("++hc.request");
  const independent = inside(card);
  badList(new Error("合成 一覧エラー"));
  await independent;
  assert.equal(run("state.project"), 22);
  assert.match(content(byId("patients")), /患者一覧を読み込めません/);
  assert.equal(byId("patient-name").textContent, p22.heading);
  sandbox.api = previous;
  await run('loadHcPatients({searchMode:"input"})');
  assert.doesNotMatch(content(byId("patients")), /一覧エラー/);
  assert.equal(run("state.project"), 22);
  // The standalone MCS reader still pages separately and pins a direct exact match.
  run('hc.enabled = false; state.lastProject = null');
  document.body.dataset.listKind = "mcs";
  const filtered = {project_id: 44, heading: "合成 旧検索", message_count: 1};
  byId("patient-search").value = "旧検索";
  sandbox.api = async () => ({items: [filtered], next_cursor: "old-search-page"});
  await run("loadPatients()");
  assert.match(content(byId("patients")), /旧検索/);
  sandbox.api = async (kind, params) => {
    if (kind === "hc/sheet-timeline") return shortcut(params);
    if (kind === "brief") return {sections: []};
    if (kind === "hc/patients") return {items: []};
    if (params.q === "22" && !params.cursor) return {items: [], next_cursor: "next"};
    if (params.q === "22" && params.cursor === "next") return {items: [{...p22, heading: "合成 新二十二"}], next_cursor: null};
    assert.equal(params.q, "");
    if (!params.cursor) return {items: [p11], next_cursor: "all-patients-page"};
    assert.equal(params.cursor, "all-patients-page", "an unfiltered page uses its own cursor");
    return {items: [p33], next_cursor: null};
  };
  await run("openMcs(22)");
  assert.equal(byId("patient-search").value, "");
  assert.equal(run("state.project"), 22);
  assert.equal(run("state.openPatient.heading"), "合成 新二十二");
  assert.match(content(byId("patients")), /合成 十一/);
  assert.doesNotMatch(content(byId("patients")), /合成 旧検索/);
  assert.equal(byId("more-patients").hidden, false);
  await byId("more-patients").onclick();
  assert.match(content(byId("patients")), /合成 三十三/);
  assert.equal(byId("more-patients").hidden, true);
  assert.equal(run("state.project"), 22);

  let answer22;
  sandbox.api = async (kind, params) => {
    if (kind === "hc/sheet-timeline") return shortcut(params);
    if (kind === "brief") return {sections: []};
    if (params.q === "22") return new Promise(resolve => {answer22 = resolve;});
    if (params.q === "33") return {items: [p33], next_cursor: null};
    return {items: [], next_cursor: null};
  };
  const first = run("openMcs(22)");
  for (let i = 0; i < 20 && !answer22; i++) await Promise.resolve();
  assert.equal(typeof answer22, "function");
  const second = run("openMcs(33)");
  await second;
  assert.equal(run("state.project", sandbox), 33);
  answer22({items: [p22], next_cursor: null});
  await first;
  assert.equal(run("state.project", sandbox), 33);

  // A later search owns the sidebar and selection even if the linked lookup then fails.
  let rejectOld;
  sandbox.api = async (kind, params) => {
    if (kind === "hc/sheet-timeline") return shortcut(params);
    if (kind === "brief") return {sections: []};
    if (params.q === "22") return new Promise((resolve, reject) => {rejectOld = reject;});
    return {items: params.q ? [p33] : [p11], next_cursor: params.q ? null : "new-page"};
  };
  const stale = run("openMcs(22)");
  for (let i = 0; i < 20 && !rejectOld; i++) await Promise.resolve();
  assert.equal(typeof rejectOld, "function");
  assert.equal(byId("more-patients").hidden, true, "the sidebar opens with its linked selection");
  assert.match(content(byId("patients")), /読み込んでいます/);
  assert.equal(byId("patient-count").textContent, "");
  byId("patient-search").value = "三十三";
  byId("patient-form").onsubmit({preventDefault() {}});
  for (let i = 0; i < 20 && run("state.project") !== 33; i++) await Promise.resolve();
  assert.equal(run("state.project"), 33);
  byId("error").hidden = true;
  rejectOld(new Error("合成 旧リンクの失敗"));
  await stale;
  assert.equal(byId("error").hidden, true);
  assert.match(content(byId("patients")), /合成 三十三/);

  // The first-page request can fail while the individually authorized linked patient opens.
  let rejectList;
  sandbox.api = async (kind, params) => {
    if (kind === "hc/sheet-timeline") return shortcut(params);
    if (params.q === "") return new Promise((resolve, reject) => {rejectList = reject;});
    return {items: params.q === "22" ? [p22] : [filtered], next_cursor: params.q === "22" ? null : "old-search-page"};
  };
  byId("patient-search").value = "旧検索";
  await run("loadPatients()");
  const linked = run("openMcs(22)");
  rejectList(new Error("合成 一覧エラー"));
  await linked;
  assert.equal(run("state.project"), 22);
  assert.equal(byId("patient-name").textContent, p22.heading);
  assert.equal(byId("patient-count").textContent, "");
  assert.match(content(byId("patients")), /患者一覧を取得できません/);
  assert.match(content(byId("patients")), /合成 二十二/);
  assert.doesNotMatch(content(byId("patients")), /旧検索|該当する患者はいません/);
  assert.equal(byId("more-patients").hidden, true);

  // A newer successful search replaces both the error and cursor, even if an earlier list fails late.
  const obsolete = run("openMcs(22)");
  byId("patient-search").value = "三十三";
  sandbox.api = async (kind, params) => {
    assert.equal(params.q, "三十三"); assert.equal(params.cursor, null);
    return {items: [p33], next_cursor: null};
  };
  byId("patient-form").onsubmit({preventDefault() {}});
  for (let i = 0; i < 20 && run("state.project") !== 33; i++) await Promise.resolve();
  rejectList(new Error("合成 古い一覧エラー"));
  await obsolete;
  assert.equal(run("state.project"), 33);
  assert.equal(byId("patient-count").textContent, "1");
  assert.match(content(byId("patients")), /合成 三十三/);
  assert.doesNotMatch(content(byId("patients")), /取得できません|旧検索|一覧エラー/);
  assert.equal(byId("error").hidden, true);
  sandbox.api = async () => ({items: [], next_cursor: null});
  await run("loadPatients()");
  assert.equal(byId("patient-count").textContent, "0");
  assert.match(content(byId("patients")), /該当する患者はいません/);

  // A search can identify a single patient, but page size, sort order and
  // clearing the field must never decide between several matches.
  run("state.project = null; state.openPatient = null");
  const input = byId("patient-search");
  input.value = "合成";
  sandbox.api = async () => ({items: [p11, p22], next_cursor: null});
  await run("loadPatients()");
  assert.equal(run("state.project"), null);
  assert.match(content(byId("patients")), /合成 十一[\s\S]*合成 二十二/);
  assert.match(content(byId("timeline-status")), /MCS ID/);
  sandbox.api = async () => ({items: [p11], next_cursor: "more"});
  await run("loadPatients()");
  assert.equal(run("state.project"), null);
  assert.equal(byId("more-patients").hidden, false);
  input.value = "";
  sandbox.api = async () => ({items: [p11], next_cursor: null});
  await run("loadPatients()");
  assert.equal(run("state.project"), null, "clearing a search only restores the list");

  let finish;
  sandbox.api = async () => new Promise(resolve => {finish = () => resolve({items: [p11], next_cursor: null});});
  input.value = "十一";
  const changing = run("loadPatients()");
  input.value = "二十二";
  finish(); await changing;
  assert.equal(run("state.project"), null, "do not open a result for a field that has since changed");
  document.body.classList.add("list-open");
  const closed = run("loadPatients()");
  document.body.classList.remove("list-open");
  finish(); await closed;
  assert.equal(run("state.project"), null, "dismissing a search cancels implicit selection");
  input.value = "十一";
  sandbox.api = async () => ({items: [p11], next_cursor: null});
  await run("loadPatients()");
  assert.equal(run("state.project"), 11);

  const reads = [], counts = [];
  sandbox.loadCounts = row => {counts.push(row?.project_id || null);};
  const pair = {...p11, project_ids: [11, 22], open_signals: {state: "confirmed", count: 0}, replies: {}};
  sandbox.api = async (kind, params) => {
    if (kind === "brief") return {sections: []};
    reads.push([kind, params.focus || null, params.cursor || null]);
    if (params.cursor) return {items: [pair], next_cursor: null};
    return {items: [p33], focused: pair, next_cursor: "all-2"};
  };
  await run("openMcs(22)");
  assert.deepEqual(reads, [["patients", 22, null]]);
  assert.deepEqual(counts, [11], "use the counts on the freshly authorized row");
  assert.equal(run("state.project"), 11);
  assert.equal(run("state.patients.length"), 1);
  assert.match(content(byId("patients")), /合成 十一/);
  await byId("more-patients").onclick();
  assert.deepEqual(reads[1], ["patients", null, "all-2"]);
  assert.equal(run("state.patients.length"), 2);
  assert.equal(content(byId("patients")).match(/合成 十一/g).length, 1);
  run("selectPatient(state.patients[1])");
  assert.deepEqual(counts, [11, null], "picking a saved row later needs fresh counts");

  const list = byId("patients"), [firstButton, secondButton] = list.children;
  firstButton.click();
  assert.equal(list.firstElementChild, firstButton, "clicking a listed patient leaves the loaded pages mounted");
  assert.equal(list.lastElementChild, secondButton);
  assert.equal(firstButton.getAttribute("aria-current"), "page");
  assert.equal(secondButton.getAttribute("aria-current"), "false");
  assert.equal(run("state.project"), 33);
  assert.equal(byId("more-patients").hidden, true);
  secondButton.click();
  assert.deepEqual(list.querySelectorAll(".selected"), [secondButton]);
  assert.equal(firstButton.getAttribute("aria-current"), "false");
  assert.equal(document.activeElement, byId("patient-name"));
  await run("openMcs(22)");
  const [pinned, ordinary] = list.children;
  assert.equal(pinned.dataset.pinned, "1");
  pinned.click();
  assert.equal(list.firstElementChild, pinned);
  ordinary.click();
  assert.equal(list.children.length, 1, "leaving a pinned result removes only that extra row");
  assert.equal(list.firstElementChild, ordinary);
  assert.equal(byId("more-patients").hidden, false);
  await byId("more-patients").onclick();
  assert.equal(list.firstElementChild, ordinary);
  assert.equal(list.lastElementChild.getAttribute("aria-current"), "false");
  assert.equal(list.children.length, 2);

  for (const focused of [p33, null, {...p11, project_ids: [22, 11]}]) {
    let calls = 0;
    sandbox.api = async () => {calls++; return {items: [p11], focused, next_cursor: null};};
    await run("openMcs(22)");
    assert.equal(calls, 1);
    assert.equal(run("state.project"), null);
    assert.equal(byId("patient-name").textContent, "患者が見つかりません");
  }
}

async function checkPatientSearchSelection() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const search = byId("patient-search"), rows = byId("patients"), more = byId("more-patients");
  const patient = id => ({project_id: id, heading: `合成 患者${id}`, message_count: 1});
  const submit = () => byId("patient-form").onsubmit({preventDefault() {}});
  let answer;
  const pages = [];
  sandbox.api = async (kind, {q, cursor}) => {
    if (kind === "hc/patients") return {items: []};
    if (q === "旧検索") return {items: [patient(11), patient(22)], next_cursor: "old-page"};
    pages.push([q, cursor]);
    if (cursor) return {items: [patient(55)], next_cursor: null};
    return new Promise(resolve => {answer = resolve;});
  };
  search.value = "旧検索"; submit(); await new Promise(setImmediate);
  search.value = "新検索"; submit();
  assert.equal(rows.getAttribute("aria-busy"), "true");
  assert.match(content(byId("directory-count")), /前の一覧/);
  rows.children.find(row => content(row).includes("合成 患者22")).onclick();
  assert.equal(byId("patient-name").textContent, "合成 患者22");
  assert.equal(more.hidden, true);
  answer({items: [patient(33)], next_cursor: "new-page"}); await new Promise(setImmediate);
  assert.match(content(rows), /合成 患者33/);
  assert.doesNotMatch(content(rows), /合成 患者11|合成 患者22/);
  assert.equal(more.hidden, false);
  assert.equal(rows.getAttribute("aria-busy"), null);
  assert.equal(content(byId("directory-count")), "");
  const kept = rows.firstElementChild;
  search.value = "";  // Editing the field does not submit another search.
  more.focus();
  const page = more.onclick();
  assert.equal(more.disabled, true);
  await more.onclick();
  await page;
  assert.equal(rows.firstElementChild, kept);
  assert.match(content(document.activeElement), /合成 患者55/);
  assert.equal(document.activeElement.scrollOptions.block, "start");
  assert.deepEqual(pages, [["新検索", null], ["新検索", "new-page"]]);
  assert.match(content(rows), /合成 患者33[\s\S]*合成 患者55/);
  assert.doesNotMatch(content(rows), /合成 患者22/);
  assert.equal(byId("patient-name").textContent, "合成 患者22");
  assert.equal(more.hidden, true);

  const load = sandbox.api;
  let fail = true;
  sandbox.api = async (kind, {cursor}) => {
    if (!cursor) return {items: [patient(66)], next_cursor: "another"};
    if (fail) throw new Error("合成 続きの取得失敗");
    return {items: [patient(77)]};
  };
  await run("loadPatients()");
  more.focus();
  await more.onclick();
  assert.match(content(rows), /合成 患者66/);
  assert.match(content(byId("directory-count")), /合成 続きの取得失敗/);
  assert.equal(more.disabled, false);
  assert.equal(run("listedQuery"), search.value.trim(), "paging failure leaves existing search rows navigable");
  assert.match(content(more), /もう一度/);
  fail = false;
  const retry = more.onclick();
  rows.firstElementChild.focus();
  await retry;
  assert.equal(document.activeElement, rows.firstElementChild);
  assert.match(content(rows), /合成 患者66[\s\S]*合成 患者77/);
  assert.equal(content(byId("directory-count")), "");
  // A pinned patient becomes an ordinary row once their own page arrives.
  sandbox.api = async (kind, {cursor}) => cursor ? {items: [patient(22)]} : {items: [patient(88)], next_cursor: "last"};
  await run("loadPatients()");
  assert.match(content(rows.firstElementChild), /合成 患者22/);
  more.focus();
  await more.onclick();
  assert.equal(rows.children.length, 2);
  assert.match(content(rows.firstElementChild), /合成 患者88/);
  assert.match(content(document.activeElement), /合成 患者22/);

  sandbox.api = load;
  search.value = "切替前"; submit();
  run("hc.enabled = true");
  sandbox.api = async kind => kind === "people" ? {items: []} : {};
  await run(pharmacyLoaded ? 'setMode("pharmacy")' : 'setMode("patients")');
  answer({items: [patient(66)], next_cursor: "abandoned-page"}); await new Promise(setImmediate);
  assert.equal(byId("patient-name").textContent, "患者一覧");
  assert.doesNotMatch(content(rows), /合成 患者66/);
  assert.equal(more.hidden, true);
}

async function checkIncrementalSearch() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = {api: sandbox.api, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout,
    AbortController: sandbox.AbortController};
  const list = byId("patients"), patient = byId("patient-search"), post = byId("message-search");
  const before = document.body.dataset.listKind, delays = new Set(), calls = [], pending = [];
  const edit = (input, value, isComposing = false) => {
    input.value = value;
    input.oninput({isComposing});
    input.listeners.input({isComposing});
  };
  const tick = async () => {
    for (const step of [...delays]) {delays.delete(step); step();}
    await new Promise(setImmediate);
  };
  const submit = form => byId(form).onsubmit({preventDefault() {}});
  try {
    sandbox.AbortController = AbortController;
    sandbox.setTimeout = step => {delays.add(step); return step;};
    sandbox.clearTimeout = step => delays.delete(step);
    sandbox.api = async (kind, params, {signal} = {}) => {
      calls.push([kind, params.q]);
      if (params.q === "旧") return new Promise(resolve => pending.push({signal, resolve}));
      if (kind === "patients") {
        assert.equal(params.cursor, null);
        return {items: [{project_id: 101, heading: "合成 候補", message_count: 1}], next_cursor: null};
      }
      if (kind === "senders") return {items: [{message_id: 5, sender_name: "合成 職員", body_text: "合成 投稿"}]};
      return {state: "searched", items: [], notes: ["合成の範囲"], skipped: {ocr_pending: null}, range_complete: true};
    };
    document.body.dataset.listKind = "mcs";
    list.replaceChildren();
    run('stopPatientListRead(); state.project = null; state.openPatient = null; state.panel = ""; hc.scope = "all"');
    patient.focus();
    edit(patient, "ご");
    patient.listeners.compositionstart();
    edit(patient, "ごうせい", true);
    submit("patient-form");
    await tick();
    assert.deepEqual(calls, [], "starting an IME conversion also cancels the previous timer");
    patient.value = "合成";
    patient.listeners.compositionend();
    await tick();
    assert.deepEqual(calls.splice(0), [["patients", "合成"]]);
    assert.equal(run("state.project"), null, "a single live match never opens a patient");
    assert.equal(document.activeElement, patient);
    edit(patient, "旧"); await tick();
    const clear = byId("clear-patient-search");
    assert.equal(clear.hidden, false);
    clear.focus();
    await clear.onclick();
    assert.equal(clear.hidden, true);
    assert.equal(document.activeElement, patient);
    assert.equal(patient.value, "");
    assert.ok(pending[0].signal.aborted, "the cleared query no longer owns the list");
    pending.shift().resolve({items: [], next_cursor: "obsolete"});
    await tick();
    assert.deepEqual(calls.splice(0), [["patients", "旧"], ["patients", ""]]);
    assert.equal(run("state.project"), null, "clearing the search cannot open the only candidate");
    assert.ok(list.querySelector(".patient"), "a late empty response cannot erase the restored list");
    edit(patient, "旧"); await tick();
    edit(patient, "新"); edit(patient, "新規"); await tick();
    assert.deepEqual(calls.splice(0), [["patients", "旧"], ["patients", "新規"]]);
    assert.ok(pending[0].signal.aborted);
    pending.shift().resolve({items: [], next_cursor: "stale"});
    await tick();
    assert.match(content(list), /合成 候補/);
    assert.equal(byId("more-patients").hidden, true);
    edit(patient, "");
    assert.deepEqual(calls.splice(0), [["patients", ""]], "clearing restores the list immediately");
    await tick();
    {
      const api = sandbox.api, sort = byId("patient-sort"), initial = sort.value;
      const station = byId("patient-station"), filter = byId("patient-filter"), attempted = [];
      const hash = sandbox.location.hash;
      sandbox.api = async (kind, params) => {
        attempted.push([kind, params.q, params.partial_id, params.sort, params.filter, params.station]);
        return {items: params.filter ? [] : [{project_id: 101, heading: "合成 候補", message_count: 1}], next_cursor: null};
      };
      try {
        sort.value = "name"; filter.value = "waiting"; station.value = "合成";
        edit(patient, "０１"); await tick();
        assert.match(content(list), /ステーション.*絞り込んでいます/);
        const action = button(list, "IDの一部で探す");
        patient.listeners.compositionstart();
        await action.onclick();
        assert.equal(attempted.length, 1, "ignore a recovery action during composition");
        patient.listeners.compositionend(); await tick();
        await action.onclick();
        assert.equal(byId("partial-id").checked, true);
        assert.equal(document.activeElement, byId("partial-id"));
        await button(list, "絞り込みを解除").onclick();
        assert.deepEqual(attempted, [
          ["patients", "０１", undefined, "name", "waiting", "合成"],
          ["patients", "０１", 1, "name", "waiting", "合成"],
          ["patients", "０１", 1, "name", undefined, undefined],
        ]);
        assert.equal(patient.value, "０１");
        assert.equal(run("state.project"), null);
        assert.match(content(list), /合成 候補/);
        assert.equal(button(list, "絞り込みを解除"), null);
        edit(patient, ""); await tick();
      } finally {
        sandbox.api = api; sandbox.location.hash = hash; sort.value = initial;
        station.value = filter.value = "";
      }
    }
    edit(patient, "０１");
    byId("partial-id").checked = true;
    await byId("partial-id").onchange();
    const submitButton = new Element("button");
    submitButton.className = "search-submit";
    byId("patient-form").append(submitButton);
    byId("sidebar").classList.add("fit-viewport");
    patient.focus();
    await submit("patient-form");
    assert.equal(document.activeElement, submitButton, "explicit Search releases the keyboard inside the drawer");
    assert.equal(patient.value, "０１");
    byId("sidebar").classList.remove("fit-viewport");
    submitButton.remove();
    patient.focus();
    await tick();
    assert.equal(run("state.patientPage.partial_id"), 1);
    assert.equal(run("state.project"), null, "a partial ID cannot implicitly open even a single candidate");
    edit(patient, "");
    await tick();
    assert.equal(run("state.patientPage.partial_id"), undefined);
    assert.equal(byId("partial-id").checked, false);
    calls.splice(0);
    for (const changed of [false, true]) {
      const api = sandbox.api, select = sandbox.selectPatient;
      try {
        sandbox.api = async () => {throw new Error("合成エラー");};
        patient.value = "合成";
        const lookup = run("loadPatients(false, {selection:'none', live:true})");
        submit("patient-form");
        await lookup;
        let opened = null;
        sandbox.selectPatient = row => {opened = row.project_id;};
        sandbox.api = api;
        if (changed) patient.value = "変更後";
        await run("state.patientListError.retry()");
        assert.equal(opened, changed ? null : 101, "retry confirms only the original query");
        calls.splice(0);
      } finally {
        sandbox.api = api;
        sandbox.selectPatient = select;
        patient.value = "";
      }
    }
    run("state.project = 101; startPatientReads()");
    post.focus();
    edit(post, "途"); edit(post, "途中"); post.listeners.compositionstart();
    edit(post, "変換中", true); await tick();
    assert.deepEqual(calls, []);
    post.value = "旧"; post.listeners.compositionend(); await tick();
    submit("message-form");
    assert.deepEqual(calls.splice(0), [["sources", "旧"], ["senders", "旧"]], "Enter reuses the live request");
    edit(post, "職"); edit(post, "職員"); submit("message-form"); await tick();
    assert.deepEqual(calls.splice(0), [["sources", "職員"], ["senders", "職員"]], "Enter flushes a pending search once");
    for (const {signal, resolve} of pending.splice(0)) {
      assert.ok(signal.aborted);
      resolve({items: [{text: "旧結果"}]});
    }
    await tick();
    const current = run("state.search");
    assert.equal(document.activeElement, post);
    assert.match(content(current.senders), /合成 職員/);
    assert.equal(current.empty.hidden, true, "name hits do not announce that the search was empty");
    assert.equal(current.scope.open, false);
    assert.match(current.scopeLabel.textContent, /未検索/);
    assert.doesNotMatch(content(current.box), /旧結果/);
    const nextDate = "合成 開始:2026-10-03";
    edit(post, nextDate);
    run('showView("registered")'); await tick();
    calls.splice(0);
    run("showView(searchTab)"); await tick();
    assert.deepEqual(calls.splice(0), [["sources", nextDate], ["senders", nextDate]]);
    assert.equal(post.value, nextDate);
    edit(post, "旧"); await tick();
    edit(post, "別の患者"); run("stopPatientReads(); state.project = 202"); await tick();
    assert.deepEqual(calls, [["sources", "旧"], ["senders", "旧"]]);
    assert.equal(post.value, "");
    assert.equal(run("state.search"), null);
    for (const {signal, resolve} of pending) {assert.ok(signal.aborted); resolve({items: []});}
    await tick();
  } finally {
    run("stopPatientListRead(); stopPatientReads(); state.project = null");
    document.body.dataset.listKind = before;
    Object.assign(sandbox, previous);
  }
}

async function checkScreenRegistryAndHash() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.day = null; hc.staff = []; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  // Pharmacy episode tab must be hidden when the pharmacy module is not active.
  run('hc.meta = {...(hc.meta || {}), modules: []}');
  assert.equal(run('hcScreens.definition("pharmacy.episode")'), null, "pharmacy episode tab stays hidden without pharmacy module");
  run('hc.meta = {...(hc.meta || {}), modules: [{name: "pharmacy"}]}');
  sandbox.api = async kind => {
    if (kind === "hc/patients") return {items: []};
    if (kind === "hc/visits" || kind === "hc/days") throw new Error("合成 読込失敗");
    if (kind === "hc/sheet") throw new Error("合成 台帳読込失敗");
    return {items: [], next_cursor: null};
  };
  sandbox.location.hash = "";
  await run('setScreen("visits", {date: "2026-12-01"})');
  assert.equal(run("hc.mode"), "visits");
  assert.equal(params().get("screen"), "visits");
  assert.equal(params().get("date"), "2026-12-01");
  assert.equal(document.body.dataset.view, "");
  const expectedModes = ["MCSチャット", "今日", "患者", "連絡・タスク", "訪問"];
  const navButtons = byId("hc-modes").children.filter(node => node.tagName === "button");
  assert.deepEqual(navButtons.map(button => content(button.querySelector(".nav-label")).replace(/[\n\u200b]/g, "")), expectedModes);
  const mcs = navButtons[0].querySelector(".nav-label");
  assert.equal(mcs.textContent, "MCS");
  assert.equal(mcs.querySelector(".nav-label-suffix").textContent, "チャット");
  assert.equal(byId("hc-scope-bar").parentElement, byId("hc-tools"), "the reading scope is one of the global controls");
  const globalControls = byId("hc-tools").children;
  assert.ok(globalControls.indexOf(byId("hc-modes")) < globalControls.indexOf(byId("hc-scope-bar")), "scope follows navigation");
  assert.ok(globalControls.indexOf(byId("hc-scope-bar")) < globalControls.indexOf(byId("hc-profile")), "operator and settings follow scope");
  assert.equal(byId("hc-account").parentElement, byId("hc-profile"));
  assert.equal(byId("hc-bar-help").nextElementSibling, byId("hc-account"), "the guide comes immediately before the operator");
  assert.equal(byId("hc-actor").closest("label").parentElement.className, "hc-account-menu", "operator choice lives in the account menu");
  run('hc.resident = true; hc.user = {staff_id: 2, name: "合成 看護師"}; hc.device = {mode: "personal"}; updateAccountMenu()');
  assert.equal(byId("hc-account-name").textContent, "合成 看護師");
  assert.equal(byId("hc-current-staff").hidden, false);
  assert.match(content(byId("hc-current-staff")), /利用中の職員　職員ID 2\n合成 看護師/);
  assert.equal(byId("account-login").hidden, false, "personal devices keep login settings in the account menu");
  assert.equal(byId("account-logout").hidden, false, "signed-in staff can always find logout in the account menu");
  assert.equal(byId("account-logout").children.at(-1).textContent, "ログアウト");
  run('hc.device = {mode: "shared"}; updateAccountMenu()');
  assert.equal(byId("account-logout").children.at(-1).textContent, "職員切替", "shared terminals label the same lock action honestly");
  assert.equal(byId("account-login").hidden, true, "shared terminals keep one staff-switch action rather than duplicate login settings");
  run('hc.resident = false; hc.user = null; hc.device = null; updateAccountMenu()');
  assert.equal(byId("hc-current-staff").hidden, true);
  assert.doesNotMatch(content(byId("hc-current-staff")), /合成 看護師/);
  const previousActor = run("hc.actor");
  const longName = "合成　訪問担当の同名職員";
  run("hc.actor = 2");
  sandbox.installStaff([1, 2].map(staff_id => ({staff_id, active: true, name: longName})));
  assert.deepEqual(byId("hc-actor").options.slice(1).map(x => x.textContent),
    [`職員ID 1　${longName}`, `職員ID 2　${longName}`], "put the distinction before a native select can ellipsize");
  assert.equal(byId("hc-account-name").textContent, `職員ID 2　${longName}`);
  assert.equal(run("staffLabel(2)"), `${longName}（職員ID 2）`, "other staff references retain their established label");
  sandbox.installStaff([]);
  run("hc").actor = previousActor;
  const disabledBefore = byId("hc-actor").disabled;
  byId("hc-actor").disabled = false;
  byId("board-expand").click();
  byId("hc-account").open = false;
  run("chooseOperator()");
  assert.equal(byId("hc-account").open, true);
  assert.equal(document.body.classList.contains("board-reading"), false);
  assert.equal(document.activeElement, byId("hc-actor"));
  byId("hc-actor").disabled = disabledBefore;
  byId("hc-account").open = false;
  assert.ok(byId("hc-scope-bar").querySelector(".scope-icon"), "compact widths still identify the patient scope");
  assert.equal(byId("scope-outside").parentElement, byId("site-header"), "exceptional scope status does not squeeze the menu");
  assert.equal(byId("page-head").contains(byId("hc-scope-bar")), false, "the patient header keeps its width for patient identity");
  // Module and master-data screens stay under その他 at every width, keeping the bar to daily work.
  const overflow = byId("hc-modes").children.find(node => node.tagName === "details");
  const extraKeys = overflow ? overflow.querySelectorAll("button").map(node => node.screenKey) : [];
  assert.deepEqual(navButtons.map(node => node.screenKey), ["chats", "today", "patients", "collab", "visits"], "secondary screens never crowd the top-level bar");
  assert.ok(!run('hcScreens.items["pharmacy.episode"]') || extraKeys.includes("pharmacy.episode"), "module screens stay reachable");
  {
    const definitions = run("hcScreens.visible()");
    assert.deepEqual([...extraKeys].sort(), Array.from(definitions, d => d.key)
      .filter(key => !navButtons.some(button => button.screenKey === key)).sort(), "all and only visible destinations exactly once");
    const groups = overflow.querySelectorAll(".nav-group");
    const keys = group => group.querySelectorAll("button").map(button => button.screenKey);
    assert.ok(groups.every(group => keys(group).length > 1 && !group.open));
    if (extraKeys.includes("pharmacy.episode")) {
      assert.deepEqual(keys(groups[0]), ["facilities", "pharmacy.episode", "pharmacy.cooperation"]);
      assert.deepEqual(keys(groups[1]), ["pharmacy.office", "pharmacy.dispensing", "pharmacy.adopted", "pharmacy.usage-presets"]);
      assert.match(content(groups[1].querySelector("summary")), /薬局・処方/);
    } else {
      assert.doesNotMatch(content(overflow), /薬局・処方/);
      assert.ok(!extraKeys.some(key => key.startsWith("pharmacy.")));
      assert.equal(overflow.querySelector(".nav-other-list").firstElementChild.screenKey, "facilities");
    }
    const selected = run("hc.mode"), active = extraKeys.includes("pharmacy.adopted") ? "pharmacy.adopted" : "office";
    const menu = run("extraScreenMenu"), destinations = definitions.filter(d => extraKeys.includes(d.key));
    run(`hc.mode = "${active}"`);
    const open = menu(destinations), selectedGroup = open.querySelectorAll(".nav-group").find(group => group.open);
    assert.equal(open.querySelector("summary").getAttribute("aria-current"), "page");
    if (active === "pharmacy.adopted" || extraKeys.some(key => key === "summary" || key === "operations")) {
      assert.ok(selectedGroup);
      assert.ok(keys(selectedGroup).includes(active));
      open.open = true;
      const escape = {key: "Escape", preventDefault() {}, stopPropagation() {}};
      selectedGroup.listeners.keydown({...escape, isComposing: true});
      assert.equal(selectedGroup.open, true);
      selectedGroup.listeners.keydown(escape);
      assert.equal(selectedGroup.open, false);
      assert.equal(open.open, true, "Escape leaves the other groups reachable");
      assert.equal(document.activeElement, selectedGroup.querySelector("summary"));
      const another = open.querySelectorAll(".nav-group").find(group => group !== selectedGroup);
      if (another) another.open = true;
      open.listeners.toggle({target: another || selectedGroup});
      assert.equal(selectedGroup.open, false, "browsing another group does not immediately reveal the current screen");
      open.open = false; open.listeners.toggle({target: open});
      open.open = true; open.listeners.toggle({target: open});
      assert.equal(selectedGroup.open, true, "opening the menu again reveals the current screen");
      if (another) assert.equal(another.open, false);
    }
    run(`hc.mode = "${selected}"`);
    const one = menu([destinations[0], {key: "sample", label: "追加画面"}]);
    assert.deepEqual(keys(one), [destinations[0].key, "sample"]);
    assert.equal(one.querySelectorAll(".nav-group").length, 0, "a single destination has no extra step");
  }
  const path = require("node:path");
  const markup = fs.readFileSync(path.join(path.dirname(process.argv[2]), "index.html"), "utf8");
  assert.doesNotMatch(markup, /hc-patient-view|統合一覧/);
  // The bell announces a dialog. The panel is one, named by its heading. A static aria-modal
  // would match `[aria-modal="true"]` while hidden and stop page scrolling and reading restores.
  const drawerTag = markup.match(/<[a-z]+ id="notif-drawer"[^>]*>/)[0];
  assert.match(drawerTag, /^<div /);
  assert.match(drawerTag, /role="dialog"/);
  assert.match(drawerTag, /aria-labelledby="notif-drawer-title"/);
  assert.doesNotMatch(drawerTag, /aria-modal/);

  sandbox.location.hash = "#screen=missing";
  await run("restoreScreenFromHash()");
  assert.equal(run("hc.mode"), "chats");
  assert.equal(params().get("screen"), "chats");
  assert.equal(params().get("view"), null);
  for (const view of ["unified", "register", "mcs"]) {
    sandbox.location.hash = "#screen=patients&view=" + view;
    await run("restoreScreenFromHash()");
    assert.equal(byId("patient-name").textContent, "患者一覧");
    assert.equal(document.body.dataset.listKind, "unified");
    assert.equal(params().get("view"), null);
  }

  sandbox.location.hash = "#screen=visits&date=2026-12-02";
  await run("restoreScreenFromHash()");
  assert.equal(run("hc.mode"), "visits");
  assert.equal(run("hc.day"), "2026-12-02");

  sandbox.location.hash = "#mode=staff";
  await run("restoreScreenFromHash()");
  assert.equal(run("hc.mode"), "office");
  assert.equal(params().get("section"), "staff");

  sandbox.location.hash = "#screen=patients&view=register&patient=12";
  await run("restoreScreenFromHash()");
  assert.equal(run("hc.mode"), "patients");
  assert.equal(run("hc.patientView"), "unified");
  assert.equal(run("hc.patient"), 12);
  assert.equal(params().get("patient"), "12");

  sandbox.location.hash = "#project=205";
  await run("restoreScreenFromHash()");
  assert.equal(run("hc.mode"), "patients");
  assert.equal(params().get("project"), "205");

  sandbox.location.hash = "#screen=patients&view=mcs&project=205";
  assert.equal(run("rememberedId()"), 205);

  run("state.lastProject = null");
  run("selectPatient")({project_id: 222, heading: "合成 患者222", message_count: 1});
  assert.equal(run("state.lastProject"), 222);
  assert.equal(params().get("project"), "222");
  await run('setScreen("visits", {date: "2026-12-03"})');
  assert.equal(params().get("project"), null);
  await run('setScreen("patients", {view: "mcs"})');
  assert.equal(params().get("project"), "222");

  await run('setScreen("visits", {date: "2026-12-04"})');
  const initialWide = run("hc.officeWide");
  run("hc.officeWide = true");
  byId("account-settings").focus();
  const opening = run('openMenuScreen("office", {section: "closing"})');
  assert.equal(document.activeElement, byId("patient-name"), "leave the closing menu when navigation starts");
  byId("refresh").focus();
  await opening;
  assert.equal(document.activeElement, byId("refresh"), "a delayed screen never takes back focus");
  assert.equal(params().get("section"), "closing", "the office link names the screen just opened");
  assert.equal(byId("panel-view").querySelector(".office-switch").querySelector("select").value, "closing");
  assert.equal(byId("panel-view").querySelector(".tabs").children.length, 11, "navigation also works without a staff session");
  assert.equal(run('officeChoices().find(([key]) => key === "professionals")[1]'), "他職種一覧");
  run("hc.officeWide = false");
  await run('setScreen("office", {section: "staff"})');
  assert.equal(params().get("section"), "staff");
  assert.equal(byId("panel-view").querySelector(".tabs").children.length, 10, "restricted launches omit statistics");
  assert.equal(run('officeChoices().some(([key]) => key === "stats")'), false);
  run("hc").officeWide = initialWide;
  assert.equal(document.body.dataset.listKind, "none", "the staff directory does not need a patient list");
  await run("loadHcPatients()");
  await button(byId("patients"), "＋ 患者を登録").onclick();
  assert.equal(run("hc.mode"), "patients");
  assert.equal(run("hc.patientView"), "unified");
  assert.equal(params().get("screen"), "patients");
  assert.equal(byId("patient-name").textContent, "新しい患者");

  sandbox.api = async kind => kind === "session" ? {csrf: "", homecare: false, routes: false, resident: false, user: null, stamps: {}, vocabulary: {}} : {items: [], next_cursor: null};
  byId("hc-modes").replaceChildren(); byId("hc-tools").hidden = true;
  await run("initHomecare()");
  assert.equal(byId("hc-tools").hidden, true);
  assert.equal(byId("hc-modes").children.length, 0);

  sandbox.location.hash = "#screen=patients&scope=facility%3A999";
  byId("hc-tools").hidden = true;
  run('hc.enabled = true; hc.scope = "all"; hc.scopeResolved = null; hc.user = null; hc.actor = null; hc.navLoaded = true');
  assert.equal(await run("loadScopeBar({items: []})"), false);
  assert.equal(byId("hc-tools").hidden, false, "scope recovery keeps the global controls visible");
  assert.equal(byId("hc-scope-bar").hidden, false);
  assert.equal(byId("hc-scope").value, "");
  assert.equal(byId("scope-name").textContent, "範囲を選択");
  assert.ok(byId("hc-modes").children.length > 0, "scope recovery still offers the main screens");
  assert.match(content(byId("panel-view")), /選び直してください/);
  const beforeSession = [];
  let answer, finishMeta;
  sandbox.api = async kind => {
    if (kind === "session") return new Promise(resolve => {answer = resolve;});
    beforeSession.push(kind);
    if (kind === "hc/meta") return new Promise(resolve => {finishMeta = resolve;});
    return {items: [], next_cursor: null};
  };
  sandbox.location.hash = "#screen=today";
  run('state.startupHash = "#screen=today"');
  const starting = run("initHomecare()");
  assert.deepEqual(beforeSession, []);
  answer({csrf: "", homecare: true, resident: false, summary: false});
  await new Promise(resolve => setImmediate(resolve));
  for (const kind of ["hc/meta", "hc/facilities", "hc/staff"]) assert.ok(beforeSession.includes(kind));
  assert.ok(!beforeSession.includes("hc/patients"), "do not load patient rows before installing the scope");
  finishMeta({qualifications: {}, roles: {}, visit_kinds: {}});
  await starting;
  assert.equal(run("hc.mode"), "today");
  assert.equal(beforeSession.includes("patients"), false, "no implicit MCS patient on the work list");
  assert.equal(beforeSession.includes("people"), false, "nor the linked-people read");
  assert.equal(beforeSession.includes("timeline"), false);

  const startupReads = [];
  let finishPlaces;
  sandbox.api = async kind => {
    startupReads.push(kind);
    if (kind === "session") return {homecare: true, resident: false, user: null};
    if (kind === "hc/meta") return {qualifications: {}, roles: {}, visit_kinds: {}, code_labels: {"core.visit.status": {done: "合成の語"}}};
    if (kind === "hc/facilities") return new Promise(resolve => {finishPlaces = resolve;});
    return {items: [], next_cursor: null, replies: []};
  };
  sandbox.location.hash = "#screen=chats";
  run('state.startupHash = "#screen=chats"; chatColumnState.clear(); chatWorkspace.columns = []');
  const openingDeck = run("initHomecare()");
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(startupReads.includes("chats") && startupReads.indexOf("chats") < startupReads.indexOf("hc/facilities"));
  finishPlaces({items: [{name: "合成施設", facility_id: 401}]});
  await openingDeck;
  assert.equal(run("Object.values(VISIT_STATUS).join()"), "予定,合成の語,中止", "the server's visit words replace the page's");
  run('VISIT_STATUS.done = "実施"');
  assert.ok([...byId("hc-scope").options].some(option => option.value === "facility:401"));
  assert.equal(run("hc.scope"), "all");

  sandbox.api = async kind => {
    if (kind === "session") return {csrf: "", homecare: true, routes: false, resident: false, user: null, stamps: {}, vocabulary: {}};
    if (kind === "hc/meta") return {qualifications: {}, roles: {}, visit_kinds: {}};
    return {items: [], next_cursor: null};
  };
  run('hc.mode = "patients"; hc.patientView = "mcs"; hc.staff = []; hc.enabled = false; state.project = null; state.lastProject = null; state.startupHash = "#project=205"');
  sandbox.location.hash = "#project=205";
  await run("initHomecare()");
  assert.equal(run("hc.mode"), "patients");
  assert.equal(params().get("project"), "205");
  run('hc.mode = "patients"; hc.patientView = "mcs"; hc.staff = []; hc.enabled = false; state.startupHash = ""');
  await run("initHomecare()");
  assert.equal(run("hc.mode"), "office", "a project hash written after startup must not cancel first-run staff setup");
  const firstStaff = byId("panel-view").querySelector(".staff-form");
  assert.ok(content(firstStaff).includes("最初の職員は在籍中の管理者"));
  assert.equal(firstStaff.querySelector('[name="admin"]'), null, "administration is compulsory on first registration");
  assert.equal(firstStaff.querySelector('[name="active"]'), null);
  assert.equal(run('directoryKey("ごうせい　Ａ")'), run('directoryKey("ゴウセイa")'));
  assert.equal(run('assignmentText("duty",{start_min: 1260, end_min: 480})'), "毎日 21:00〜翌日 08:00");
  assert.equal(run('assignmentText("duty",{start_min: 360, end_min: 900})'), "毎日 06:00〜15:00");
  assert.equal(run('staffCanManage()'), false);
  run('hc.mode = "patients"; hc.patientView = "mcs"; hc.staff = []; hc.enabled = false; state.startupHash = ""');
  sandbox.location.hash = "";
  await run("initHomecare()");
  assert.equal(run("hc.mode"), "office");
  sandbox.location.hash = "";
  sandbox.api = realApi;
}

// 09: two patients with the same name remain two explicit choices. Opening one is navigation only;
// it never confirms, links or writes the other patient.
async function checkSameNameDirectoryChoices() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["openPatient", "ledgerPatientScreen", "hcPost", "workspaceFetch"].map(key => [key, sandbox[key]]));
  const openings = [];
  let writes = 0;
  try {
    Object.assign(home, {patient: null, infoProject: null, mode: "patients", meta: {outlook_kinds: {}}, scope: "all", scopeResolved: null});
    sandbox.ledgerPatientScreen = () => false;
    sandbox.openPatient = async id => {openings.push(id);};
    sandbox.hcPost = async () => {writes++;};
    sandbox.workspaceFetch = async () => {writes++;};
    const row = run("patientChoice");
    const first = row({patient_id: 101, name: "合成 花子", kana: "ゴウセイ ハナコ", status: "active"}, false);
    const second = row({patient_id: 102, name: "合成 花子", kana: "ゴウセイ ハナコ", status: "active"}, false);
    assert.notEqual(first, second);
    assert.equal(first.dataset.patient, "101");
    assert.equal(second.dataset.patient, "102");
    assert.match(content(first), /合成 花子[\s\S]*患者ID 101/);
    assert.match(content(second), /合成 花子[\s\S]*患者ID 102/);
    assert.doesNotMatch(content(first), /患者ID 102/);
    assert.doesNotMatch(content(second), /患者ID 101/);
    await first.onclick();
    await second.onclick();
    assert.deepEqual(openings, [101, 102]);
    assert.equal(writes, 0);
  } finally {
    Object.assign(home, before);
    Object.assign(sandbox, saved);
  }
}

module.exports = [
  direct(checkMcsData),
  direct(checkOpenMcsPatientSelection),
  direct(checkPatientSearchSelection),
  direct(checkScreenRegistryAndHash),
  collected("1965-09 same-name directory choices keep patient IDs and write nothing", checkSameNameDirectoryChoices),
];
