"use strict";
// 訪問前の確認 (#927): one order for the MCS snapshot and the ledger, read side by side.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const LINK = {project_id: 11, kind: "patient_room", since: 1768006800,
  since_visit: {visit_id: 4, visit_date: "2026-01-10", kind: "care", start_time: "10:00", actual_start_time: null}};
const row = (id, at, text) => ({message_id: id, posted_at_ts: at, quotes: [text], source: `01/12 #${id}`, group: ""});
const card = (key, items, more = {}) => ({key, title: `合成 — ${key}`, items, notes: [], page: 0, pages: 1,
  total: items.length, shown: items.length, empty: "この範囲で該当する記録は見つかりません", ...more});
function brief(link = LINK, sections = null, generation = "a") {
  return {patient_id: 7, mcs: link, data: {since: link.since, snapshot: {generation_id: generation, generated_at: 1768300000},
    sections: sections || [
      card("previsit", [row(90, 1, "載せない節")]),
      card("changes", [row(31, LINK.since + 60, "合成の変化")], {pages: 2, total: 9, head: ["全9件中 1〜1件目"]}),
      card("replies", [row(21, LINK.since - 60, "前からの依頼"), row(22, LINK.since + 60, "電話済み・返答待ちの依頼"),
        row(23, null, "時刻のない依頼")]),
      card("signals", [])]}};
}
async function withCheck(check) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), host = document.createElement("div");
  const kept = Object.fromEntries(["modules", "meta", "scope", "scopeResolved", "enabled", "patient", "actor", "user", "readOnly"].map(key => [key, hc[key]]));
  const stubs = {api: sandbox.api, openLinkedMessage: sandbox.openLinkedMessage};
  const calls = [], opened = [], answers = {
    "hc/sheet-brief": ({visit}) => brief(visit ? {...LINK, comparison_visit: {visit_id: visit, version: 1}} : LINK),
    "hc/visit-carryovers": ({target}) => ({items: [
      {patient_id: 7, state: "open", from_visit_id: 4, from_visit_date: "2026-01-10", body: "合成の申し送り"},
      {patient_id: 7, state: "checked", from_visit_id: 4, from_visit_date: "2026-01-10", body: "閉じた申し送り"}]
      .map(item => target ? {...item, target_id: target, target_version: 1, order: "earlier"} : item)})};
  document.body.append(host);
  try {
    Object.assign(hc, {enabled: true, scope: "all", actor: 1, user: null, patient: 7,
      meta: {modules: [], visit_kinds: {care: "訪問"}, visit_purposes: {sample: "合成"}}});
    run("stopPatientReads()");
    document.activeElement = null;
    sandbox.openLinkedMessage = async (...args) => {opened.push(args);};
    sandbox.api = async (kind, params, options) => {
      calls.push([kind, params]);
      if (!answers[kind]) throw new Error(`unexpected ${kind}`);
      return answers[kind](params, options);
    };
    const show = async (options = {}) => {
      const {project, visit = null, open = true} = {project: 11, ...options};
      const box = run("previsitCheck")({patient_id: 7, name: "合成 花子"}, visit, project, () => true);
      host.replaceChildren(box);
      if (open || box.open) {box.open = true; await box.ontoggle(); await settle();}
      return box;
    };
    await check({run, hc, host, answers, calls, opened, show});
  } finally {
    host.remove();
    hc.previsitPlace = null;
    Object.assign(sandbox, stubs);
    Object.assign(hc, kept);
  }
}

const checkPrevisitOrder = () => withCheck(async ({calls, show, answers}) => {
  const visit = {visit_id: 9, patient_id: 7, visit_date: "2026-01-20", start_time: "13:00", kind: "care"};
  const box = await show({visit, open: false});
  assert.deepEqual(calls, [], "nothing is read until the reader opens it");
  box.open = true; await box.ontoggle(); await settle();
  await box.ontoggle();
  assert.deepEqual(calls.map(([kind]) => kind).sort(), ["hc/sheet-brief", "hc/visit-carryovers"]);
  const text = content(box);
  assert.match(text, /合成 花子（患者ID 7）[\s\S]*1\/20[\s\S]*13:00[\s\S]*2026年1月10日\(土\) 10:00（予定時刻を起点） ・ 訪問[\s\S]*時点[\s\S]*台帳の読取り/);
  assert.match(text, /要確認・食い違い[\s\S]*前回からの変化[\s\S]*前回の持越し/);
  assert.match(text, /1〜3件目 \/ 3件/);
  assert.match(text, /1〜1件目 \/ 9件/, "a panel of several pages says which rows it shows");
  assert.doesNotMatch(text, /全9件中|載せない節|閉じた申し送り/);
  assert.match(text, /前回の訪問より後の依頼[\s\S]*電話済み・返答待ちの依頼[\s\S]*前回の訪問より前からの依頼[\s\S]*前からの依頼[\s\S]*投稿日時未確認の依頼[\s\S]*時刻のない依頼/);
  assert.match(text, /申し送り　1〜1件目 \/ 1件[\s\S]*合成の申し送り/);
  assert.equal(calls.find(([kind]) => kind === "hc/sheet-brief")[1].visit, 9);
  assert.equal(calls.find(([kind]) => kind === "hc/sheet-brief")[1].digest, "fixed");
  assert.ok(button(box, "2026-01-10の訪問を見る"));
  const actual = {...LINK, since_visit: {...LINK.since_visit, actual_start_time: "10:05"}};
  answers["hc/sheet-brief"] = () => brief(actual);
  assert.match(content(await show()), /10:05 ・ 訪問/);
  answers["hc/sheet-brief"] = () => brief({...LINK, since_visit: {...LINK.since_visit, start_time: null}});
  assert.match(content(await show()), /時刻の記録なし・当日0時を起点/);
});

const checkSameDayCarryovers = () => withCheck(async ({answers, calls, show}) => {
  const visit = {visit_id: 9, patient_id: 7, visit_date: "2026-01-20", start_time: "13:00", kind: "care",
    status: "done", actual_start_time: "13:00", actual_end_time: "14:00", version: 1};
  const row = {patient_id: 7, state: "open", from_visit_date: visit.visit_date, from_visit_status: "done",
    target_id: visit.visit_id, target_version: visit.version, order: "unknown", order_reason: "合成の時刻を確認",
    from_actual_start_time: "09:00", from_start_time: "15:20", from_actual_end_time: "10:00"};
  answers["hc/visit-carryovers"] = () => ({items: [
    {...row, from_visit_id: 90, body: "午前の依頼", order: "earlier", order_reason: "", carried: 1,
      marks: [{action: "carried", at: LINK.since, note: "電話済み、返答待ち"}]},
    {...row, from_visit_id: 4, body: "同日不明", from_actual_start_time: null, from_start_time: null},
    {...row, from_visit_id: 3, body: "開始が同時", from_actual_start_time: "13:00"},
    {...row, from_visit_id: 5, body: "終了未定", from_actual_end_time: "15:00"},
    {...row, from_visit_id: 9, body: "自訪問", order: "exclude"},
    {...row, from_visit_id: 2, body: "未来の依頼", order: "exclude", from_actual_start_time: "14:30"},
    {...row, from_visit_id: 1, body: "取下げ済み", state: "withdrawn"},
  ]});
  const box = await show({visit});
  assert.match(content(box), /申し送り　1〜4件目 \/ 4件[\s\S]*午前の依頼[\s\S]*持越し 1回・未確認[\s\S]*電話済み、返答待ち/);
  assert.match(content(box), /同日の訪問・順序未確認（3件）[\s\S]*同日不明[\s\S]*開始が同時[\s\S]*終了未定/);
  assert.doesNotMatch(content(box), /自訪問|未来の依頼|取下げ済み/);
  assert.ok(button(box, "2026-01-20 09:00の訪問を見る"));
  assert.deepEqual(calls.map(([kind]) => kind).sort(), ["hc/sheet-brief", "hc/visit-carryovers"]);
  assert.equal(calls.find(([kind]) => kind === "hc/visit-carryovers")[1].target, 9);
  assert.match(content(box), /合成の時刻を確認/);
  answers["hc/visit-carryovers"] = () => ({items: [
    {...row, from_visit_id: 90, order_reason: "両方の訪問を完了してから", body: "完了待ち", recheck: true,
      marks: [{action: "carried", note: "訂正前の理由", recheck: "corrected"}]}]});
  const planned = await show({visit: {...visit, status: "planned", actual_start_time: null, actual_end_time: null}});
  assert.match(content(planned), /順序未確認（1件）[\s\S]*完了待ち[\s\S]*実績を再確認[\s\S]*両方の訪問を完了/);
  assert.doesNotMatch(content(planned), /訂正前の理由/);
  answers["hc/visit-carryovers"] = () => ({items: [{...row, target_version: 2, body: "異なる版の本文"}]});
  const stale = await show({visit});
  assert.match(content(stale), /申し送りを読み込めません/);
  assert.doesNotMatch(content(stale), /異なる版の本文/);
});

const checkPrevisitFirstAndUnlinked = () => withCheck(async ({calls, show, answers}) => {
  const alone = await show({project: null});
  assert.match(content(alone), /予定なし[\s\S]*未連携または閲覧範囲外[\s\S]*変化と連絡は確認していません[\s\S]*MCS の記録は未確認です/);
  assert.doesNotMatch(content(alone), /前回なし|見つかりません/, "an unlinked room is neither a first visit nor no change");
  assert.match(content(alone), /合成の申し送り/);
  assert.match(content(alone), /未解消のシグナル[\s\S]*連絡・返答の確認[\s\S]*MCSの投稿・記録/, "each panel keeps its heading");
  assert.ok(!calls.some(([kind]) => kind === "hc/sheet-brief"));
  const first = {project_id: 11, kind: "patient_room", since: null};
  answers["hc/sheet-brief"] = () => brief(first);
  const box = await show();
  assert.match(content(box), /前回なし（直近7日）/);
  assert.doesNotMatch(content(box), /前回の訪問より/);
  // A visit that does not know its room asks for the current one.
  const current = {...first, project_id: 12};
  calls.length = 0;
  answers["hc/sheet"] = () => ({patient: {patient_id: 7}, mcs: current});
  answers["hc/sheet-brief"] = () => brief(current);
  const unknown = await show({project: undefined});
  assert.deepEqual(calls.filter(([kind]) => kind !== "hc/visit-carryovers")
    .map(([kind, params]) => [kind, params.patient, params.part, params.project]),
    [["hc/sheet", 7, "overview", undefined], ["hc/sheet-brief", 7, undefined, 12]]);
  assert.match(content(unknown), /合成の変化/);
});

const checkPrevisitGuidance = () => withCheck(async ({show, answers, calls, opened}) => {
  const recent = {...LINK, guidance_key: "current", since: LINK.since + 86400,
    since_visit: {...LINK.since_visit, visit_date: "2026-01-11", visit_id: 5}};
  const earlier = {...LINK, guidance_key: "current", from_guidance: true};
  assert.doesNotMatch(content(await show()), /前回の指導記録から/);
  const read = ({compare, section, page}) => {
    if (compare === "visit") {
      const result = brief(recent);
      result.data.sections[1].head.push("前回の訪問: 1/11");
      return result;
    }
    assert.ok(["guidance", "current"].includes(compare));
    const result = brief(earlier);
    result.data.sections[1].head.push("両室とも　前回の訪問: 1/10");
    if (section) result.data = {...result.data, sections: undefined, section,
      panel: card(section, [row(32, LINK.since, "指導以降の続き")],
        {page, pages: 2, head: ["前回の指導記録: 1/10"]})};
    return result;
  };
  answers["hc/sheet-brief"] = read;
  calls.length = 0;
  const box = await show();
  assert.match(content(box), /前回の指導記録[\s\S]*1月10日[\s\S]*前回の指導記録より後の依頼[\s\S]*両室とも　前回の指導記録:/);
  await button(box, "次のページ").onclick(); await settle();
  assert.match(content(box), /前回の指導記録: 1\/10[\s\S]*指導以降の続き/);
  await box.querySelector('[data-post="32"]').onclick();
  const [project, message, source] = opened.at(-1);
  assert.deepEqual([project, message, source.patient, source.room.since_visit.visit_id], [11, 32, 7, 4]);
  assert.equal(calls.filter(([k]) => k === "hc/visit-carryovers").length, 1);
  const returned = await show({open: false});
  assert.match(content(returned), /前回の指導記録: 1\/10[\s\S]*指導以降の続き/);
  assert.equal(document.activeElement, returned.querySelector('[data-post="32"]'));
  const before = calls.filter(([k]) => k === "hc/visit-carryovers").length;
  await button(returned, "前回の訪問から").onclick(); await settle();
  assert.match(content(returned), /1月11日[\s\S]*前回の訪問: 1\/11/);
  assert.doesNotMatch(content(returned), /指導以降の続き|前回の指導記録: 1\/10/);
  assert.deepEqual(calls.filter(([k]) => k === "hc/sheet-brief").map(([, p]) => p.compare),
    ["guidance", "current", "current", "current", "visit"]);
  assert.equal(calls.filter(([k]) => k === "hc/visit-carryovers").length, before);
  await button(returned, "前回の指導記録から").onclick(); await settle();
  await returned.querySelector('[data-post="31"]').onclick();
  answers["hc/sheet"] = () => ({patient: {patient_id: 7}, mcs: recent});
  const resumed = await show({project: undefined, open: false});
  assert.match(content(resumed), /1月10日/);
  await button(resumed, "前回の訪問から").onclick(); await settle();
  answers["hc/sheet-brief"] = () => brief({...earlier, guidance_key: "changed"});
  await button(resumed, "前回の指導記録から").onclick(); await settle();
  assert.match(content(resumed), /MCS の記録を確認できませんでした/);
  assert.doesNotMatch(content(resumed), /合成の変化|前からの依頼/);
  assert.match(content(resumed), /合成の申し送り/);
  answers["hc/sheet-brief"] = read;
  await button(resumed, "もう一度読み込む").onclick(); await settle();
  assert.match(content(resumed), /1月10日/);
});

const checkPrevisitFailuresStayApart = () => withCheck(async ({show, answers}) => {
  const good = answers["hc/visit-carryovers"];
  answers["hc/sheet-brief"] = () => {throw new Error("合成の失敗");};
  answers["hc/sheet"] = () => ({patient: {patient_id: 7}, mcs: LINK});
  const box = await show();
  assert.match(content(box), /MCS の記録を確認できませんでした[\s\S]*MCS の記録は未確認です[\s\S]*合成の申し送り/);
  answers["hc/sheet-brief"] = () => brief();
  await button(box.querySelector(".sheet-brief"), "もう一度読み込む").onclick(); await settle();
  assert.match(content(box), /合成の変化/);
  assert.doesNotMatch(content(box), /未確認です/);
  answers["hc/visit-carryovers"] = () => {throw new Error("合成の失敗");};
  const other = await show();
  assert.match(content(other), /合成の変化[\s\S]*申し送りを読み込めませんでした/);
  answers["hc/visit-carryovers"] = good;
  // Unread attachments, a corrected post and a post that arrived late are all named; a shared room says so.
  const group = {...LINK, kind: "facility_group", residents: 2};
  answers["hc/sheet-brief"] = () => brief(group, [card("replies", []), card("signals", []), card("changes", [
    {...row(41, LINK.since + 1, "合成の訂正"), group: "訂正された報告"}, {...row(42, LINK.since - 1, "合成の遅着"), group: "後から取得した記録"}],
  {notes: ["添付 1件（解析失敗 1件）"]})]);
  assert.match(content(await show()), /共有しています[\s\S]*訂正された報告[\s\S]*合成の訂正[\s\S]*後から取得した記録[\s\S]*合成の遅着[\s\S]*解析失敗 1件/);
});

// Nothing found in an unfinished reading is unconfirmed, never a count of zero.
const checkPrevisitUnconfirmedIsNotZero = () => withCheck(async ({show, answers}) => {
  const unread = "解析が完了していないため、該当する記録の有無は未確認です";
  answers["hc/sheet-brief"] = () => brief(LINK, [card("changes", [], {empty: unread}), card("replies", [], {empty: unread}),
    card("signals", [], {empty: "確認できた範囲では該当なし。", notes: ["判定完了は未確認です。"]})]);
  const text = content(await show());
  assert.doesNotMatch(text, /(^|\D)0件/);
  assert.match(text, /未解消のシグナル\s*有無は未確認です。[\s\S]*確認できた範囲では該当なし/);
  answers["hc/sheet-brief"] = () => brief(LINK, ["changes", "replies", "signals"].map(key => card(key, [])));
  assert.match(content(await show()), /未解消のシグナル\s*0件[\s\S]*見つかりません/, "a finished reading still counts zero");
  answers["hc/sheet-brief"] = () => brief(LINK, [card("signals", [row(2, null, "確認済みの分")], {total: null})]);
  assert.match(content(await show()), /未解消のシグナル\s*総数未確認[\s\S]*確認済みの分/);
});

const checkPrevisitSignalPages = () => withCheck(async ({answers, show, calls, opened, hc}) => {
  const pair = {...LINK, project_ids: [11, 22]};
  const signals = page => card("signals", [11, 22].flatMap(project_id => {
    const count = project_id === 11 ? 101 : 51;
    return Array.from({length: Math.max(0, Math.min(50, count - 50 * page))}, (_, i) => {
      const id = project_id * 1000 + page * 50 + i + 1;
      return {...row(id, null, "合成シグナル" + id), project_id};
    });
  }), {page, pages: 3, total: 152, more: [52, 1, 0][page]});
  const replies = page => card("replies", [{...row(90 + page, LINK.since - 60, "持越しの依頼" + page), project_id: 22}],
    {page, pages: 2, total: 2, head: [`患者側　全2件中 ${page + 1}〜${page + 1}件目`]});
  const read = ({section, page}) => {
    const answer = brief(pair, [signals(0), replies(0)]);
    answer.data.project_ids = pair.project_ids;
    if (section) answer.data = {...answer.data, section, sections: undefined, panel: section === "signals" ? signals(page) : replies(page)};
    return answer;
  };
  answers["hc/sheet-brief"] = read;
  const first = await show(), turn = button(first, "次のページ");
  assert.equal(turn.type, "button");
  assert.match(content(first), /1〜100件目 \/ 152件[\s\S]*残り52件/);
  assert.doesNotMatch(content(first), /合成シグナル22051/);
  assert.equal(calls.length, 2, "no prefetch");
  await turn.onclick();
  assert.match(content(first), /101〜151件目 \/ 152件[\s\S]*合成シグナル22051[\s\S]*残り1件/);
  const [kind, params] = calls.at(-1);
  assert.deepEqual([calls.length, kind, params.patient, params.project, params.section, params.page, params.compare],
    [3, "hc/sheet-brief", 7, 11, "signals", 1, "visit"]);
  await first.querySelector('[data-post="22-22051"]').onclick();
  const [room, post, from] = opened[0];
  assert.deepEqual([room, post, from.patient, from.expandOriginal], [22, 22051, 7, true]);
  const back = await show({open: false});
  assert.equal(document.activeElement, back.querySelector('[data-post="22-22051"]'));
  await button(back, "次のページ").onclick();
  assert.match(content(back), /152〜152件目 \/ 152件[\s\S]*合成シグナル11101/);
  assert.doesNotMatch(content(back), /合成シグナル22051/);
  await button(back, "次のページ").onclick(); // Only the requests still have a next page.
  assert.match(content(back), /表示1件 \/ 2件[\s\S]*患者側　全2件中 2〜2件目[\s\S]*前回の訪問より前からの依頼[\s\S]*持越しの依頼1/);
  await back.querySelector('[data-post="22-91"]').onclick();
  assert.equal(opened[1][2].expandOriginal, true);
  const resumed = await show({open: false});
  assert.equal(document.activeElement, resumed.querySelector('[data-post="22-91"]'));
  for (const change of [a => {a.patient_id = 8;}, a => {a.data.panel.items[0].project_id = 33;},
    a => {a.data.snapshot.generation_id = "b";}, a => {a.mcs = {...pair, comparison_key: "other"};}]) {
    answers["hc/sheet-brief"] = params => {
      const answer = read(params);
      if (params.section) change(answer);
      return answer;
    };
    const box = await show();
    await button(box, "次のページ").onclick();
    assert.match(content(box), /続きを確認できませんでした/);
    assert.doesNotMatch(content(box), /合成シグナル22051/);
  }
  for (const change of [{actor: 2}, {patient: 8}]) {
    answers["hc/sheet-brief"] = params => {
      if (params.section) Object.assign(hc, change);
      return read(params);
    };
    const changed = await show();
    await button(changed, "次のページ").onclick();
    assert.doesNotMatch(content(changed), /合成シグナル|持越しの依頼/);
    assert.match(content(changed), /閲覧範囲が変わりました/);
  }
});

const checkPrevisitReturn = () => withCheck(async ({run, hc, calls, opened, show, answers}) => {
  answers["hc/sheet-brief"] = ({section, page}) => !section ? brief() : {...brief(), data: {...brief().data, sections: undefined, section,
    panel: card(section, [row(32, LINK.since + 90, "2ページ目の変化")], {page, pages: 2, total: 9})}};
  const turned = async (box, lands = document.body) => {
    const read = answers["hc/sheet-brief"];
    answers["hc/sheet-brief"] = params => {document.activeElement = lands; return read(params);};
    try {await button(box, "次のページ").onclick(); await settle();} finally {answers["hc/sheet-brief"] = read;}
  };
  const leave = async box => {
    await turned(box);
    assert.equal(document.activeElement.tagName, "h2", "the pager is gone: the focus continues at its panel");
    assert.match(content(document.activeElement), /MCSの投稿・記録/);
    const post = box.querySelector('[data-post="32"]');
    assert.equal(post.getAttribute("aria-controls"), null, "it leaves the sheet instead of opening the chat's detail");
    await post.onclick();
  };
  await leave(await show());
  const [project, message, from] = opened[0];
  assert.deepEqual([project, message, from.patient, from.room.project_id], [11, 32, 7, 11]);
  const back = await show({open: false});
  assert.match(content(back), /2ページ目の変化/);
  assert.equal(document.activeElement, back.querySelector('[data-post="32"]'));
  assert.equal(document.activeElement.scrollOptions.block, "center");
  back.open = false; await back.ontoggle();
  calls.length = 0;
  back.open = true; await back.ontoggle();
  assert.match(content(back), /合成の変化/);
  assert.doesNotMatch(content(back), /2ページ目の変化/);
  assert.deepEqual(calls.filter(([kind]) => kind === "hc/sheet-brief").map(([, p]) => p.compare), ["guidance"]);
  assert.equal((await show({open: false})).open, undefined, "the place is used once");
  // A page that cannot be read keeps the heading of its panel.
  const paged = answers["hc/sheet-brief"], broken = await show();
  answers["hc/sheet-brief"] = () => {throw new Error("合成の失敗");};
  await turned(broken);
  assert.match(content(broken), /MCSの投稿・記録[\s\S]*続きを確認できませんでした/);
  assert.equal(document.activeElement.textContent, "もう一度読み込む", "after a failed page the retry has the focus");
  answers["hc/sheet-brief"] = paged;
  const elsewhere = document.createElement("input");
  await turned(await show(), elsewhere);
  assert.equal(document.activeElement, elsewhere, "a reader who has moved on is left alone");
  // Unsaved input keeps the reader here, so no place is left behind.
  const staying = await show(), leaveEditors = sandbox.leaveEditors, before = opened.length;
  sandbox.leaveEditors = async () => false;
  try {await staying.querySelector('[data-post="31"]').onclick();} finally {sandbox.leaveEditors = leaveEditors;}
  assert.deepEqual([hc.previsitPlace, opened.length], [null, before]);
  // Another room answers now: the page and the row of the old one do not come back.
  await leave(await show());
  const moved = {...LINK, project_id: 12};
  answers["hc/sheet-brief"] = () => brief(moved, [card("changes", [row(51, LINK.since + 1, "新しい部屋の変化")], {pages: 2})]);
  calls.length = 0;
  const other = await show({project: 12, open: false});
  assert.match(content(other), /新しい部屋の変化/);
  assert.doesNotMatch(content(other), /2ページ目の変化|合成の変化/);
  assert.equal(calls.filter(([kind]) => kind === "hc/sheet-brief").length, 1);
  // A room that leaves the range while its rows are on screen takes them along instead of opening a post.
  answers["hc/sheet-brief"] = () => brief();
  const shown = await show(), post = shown.querySelector('[data-post="31"]'), count = opened.length;
  Object.assign(hc, {scope: "mine", scopeResolved: {patients: [7], projects: []}});
  await post.onclick();
  assert.equal(opened.length, count);
  assert.doesNotMatch(content(shown), /合成の変化|前からの依頼/);
  // Nor does a place survive a change of range or a visit to another patient.
  hc.scope = "all";
  await (await show()).querySelector('[data-post="31"]').onclick();
  hc.scopeResolved = {patients: [], projects: []};
  assert.equal((await show({open: false})).open, undefined);
  await (await show()).querySelector('[data-post="31"]').onclick();
  run("previsitCheck")({patient_id: 8, name: "合成 太郎"}, null, null, () => true);
  assert.equal(hc.previsitPlace, null);
});

const checkPrevisitCurrentPage = () => withCheck(async ({answers, show, hc, opened}) => {
  let finish, pageSignal;
  answers["hc/sheet-brief"] = async ({section, page}, {signal}) => {
    if (!section) return brief();
    if (page === 2) {
      pageSignal = signal;
      await new Promise(resolve => {finish = resolve;});
    }
    return {...brief(), data: {...brief().data, sections: undefined, section,
      panel: card(section, [row(31 + page, LINK.since, "合成の変化" + page)], {page, pages: 3, total: 3})}};
  };
  const box = await show();
  await button(box, "次のページ").onclick();
  const old = button(box, "次のページ").onclick();
  await button(box, "前のページ").onclick();
  const latest = box.querySelector('[data-post="31"]');
  assert.ok(latest);
  finish(); await old;
  assert.equal(box.querySelector('[data-post="31"]'), latest, "a delayed page cannot replace the last selection");
  if (pageSignal) assert.equal(pageSignal.aborted, true);
  // The operator can change while unsaved input is being settled before leaving for the original.
  const leave = sandbox.leaveEditors;
  sandbox.leaveEditors = async (root, proceed, options) => {
    hc.actor = 2;
    return leave(root, proceed, options);
  };
  try {await latest.onclick();} finally {sandbox.leaveEditors = leave;}
  assert.equal(opened.length, 0);
  assert.equal(hc.previsitPlace, null);
  assert.doesNotMatch(content(box), /合成の変化/);
});

const checkPrevisitReturnIdentity = () => withCheck(async ({answers, show, calls}) => {
  const visit = {visit_id: 9, version: 1, visit_date: "2026-01-20", start_time: "13:00", kind: "care"};
  const source = {...LINK, from_guidance: true, guidance_key: "first", comparison_key: "first",
    comparison_visit: {visit_id: visit.visit_id, version: 1}};
  answers["hc/sheet-brief"] = () => brief(source);
  await (await show({visit})).querySelector('[data-post="31"]').onclick();
  const revised = {...source, guidance_key: "second", comparison_key: "second", comparison_visit: {visit_id: 9, version: 2}};
  answers["hc/sheet-brief"] = () => brief(revised);
  const reopened = await show({visit: {...visit, version: 2}, open: false});
  assert.equal(calls.filter(([k]) => k === "hc/sheet-brief").at(-1)[1].compare, "guidance");
  assert.match(content(reopened), /合成の変化/);
  await reopened.querySelector('[data-post="31"]').onclick();
  answers["hc/sheet-brief"] = () => brief(revised, null, "b");
  const next = await show({visit: {...visit, version: 2}, open: false});
  assert.ok(next.querySelector('[data-post="31"]'));
  assert.notEqual(document.activeElement, next.querySelector('[data-post="31"]'), "a new snapshot cannot restore the old row");
});

const checkPrevisitRecordTime = () => withCheck(async ({hc, show, answers}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const source = {visit_date: "2026-01-10", start_time: "09:00", actual_start_time: "14:30", visit_status: "done"};
  answers["hc/pharmacy/previsit-sheet"] = () => ({sheet: {patient_id: 7,
    prescription_diff: {state: "none", items: [], evidence: []}, carryover: {items: [], evidence: [source]}}});
  answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, expected: null});
  answers["hc/pharmacy/residuals"] = () => ({patient_id: 7, items: [], more: false});
  const record = async () => content((await show()).querySelector(".previsit-carry"));
  assert.match(await record(), /実開始 14:30/);
  assert.doesNotMatch(await record(), /09:00/);
  Object.assign(source, {actual_start_time: null, order_uncertain: true, staff_name: "合成 担当者", visit_kind: "care"});
  assert.match(await record(), /予定 09:00.*担当 合成 担当者[\s\S]*実施順は未確認/);
  source.start_time = null;
  assert.match(await record(), /時刻未登録/);
  Object.assign(source, {visit_id: 5, record_id: 12, version: 2, visit_version: 3});
  for (const changed of [{version: 3}, {visit_version: 4}]) {
    answers["hc/pharmacy/visit-records"] = () => ({records: [{...source, ...changed, status: "confirmed",
      patient_id: 7, patient_specific: "訂正後の内容"}]});
    const panel = (await show()).querySelector(".previsit-carry").querySelector("details");
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /表示後に記録が変わりました/);
    assert.doesNotMatch(content(panel), /訂正後の内容/);
  }
});

const checkSelectedRecordBoundary = () => withCheck(async ({run, hc, calls, show, answers}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const visit = {patient_id: 7, visit_id: 9, version: 1, visit_date: "2026-01-20", start_time: "11:00",
    actual_start_time: "10:00", kind: "care"};
  const targetBasis = {prescription_id: 3, version: 1, issued_on: "2026-01-10", institution: "合成A院", department: ""};
  const currentBasis = {prescription_id: 4, version: 1};
  const sheet = {patient_id: 7, prescription_diff: {state: "first", evidence: [targetBasis], items: []},
    current_comparison_basis: currentBasis,
    carryover: {items: [{label: "合成の確認", text: "午前の訪問より前の合成記録"}],
      evidence: [{visit_date: visit.visit_date, actual_start_time: "08:00", visit_status: "done"}]}};
  const primary = "hc/pharmacy/previsit-sheet";
  answers[primary] = () => ({sheet: {...sheet, comparison_visit: {...visit}}});
  answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, expected: null, correctable: [], comparison_basis: currentBasis});
  answers["hc/pharmacy/residuals"] = () => ({patient_id: 7, items: [], more: false});
  const box = await show({visit});
  assert.match(content(box), /午前の訪問より前の合成記録/);
  assert.match(content(box), /訪問日（(?:2026\/)?1\/20\(火\)）時点の処方の違い/);
  assert.match(content(box), /訪問時点の今回 ・ 2026-01-10 ・ 第1版/);
  assert.match(content(box), /患者の現在の次回処方の見込み[\s\S]*患者の現在の処方 第1版/);
  assert.doesNotMatch(content(box), /処方が変わったため、次回処方の見込みを表示できません/);
  assert.deepEqual(calls.filter(([kind]) => kind === primary).map(([, params]) => ({...params})),
    [{patient: 7, part: "primary", visit: 9, visit_version: 1}]);
  const prepare = hc.modules.pharmacy.visitRun.prepare(visit, () => true);
  box.append(prepare);
  await settle();
  assert.match(content(prepare), /午前の訪問より前の合成記録/);
  assert.equal(calls.filter(([kind, p]) => kind === primary && p.visit === 9 && p.visit_version === 1).length, 2);
  const pending = [];
  answers[primary] = () => new Promise(resolve => pending.push(resolve));
  const loading = hc.modules.pharmacy.visitRun.prepare(visit, () => true);
  box.append(loading);
  const check = run("previsitCheck")({patient_id: 7, name: "合成 花子"}, visit, 11, () => true);
  box.append(check);
  check.open = true;
  const opened = check.ontoggle();
  await settle();
  assert.equal(pending.length, 1, "one in-flight primary read for both parts of the visit");
  pending.shift()({sheet: {...sheet, comparison_visit: {...visit}}});
  await opened;
  await settle();
  for (const pane of [loading, check]) assert.match(content(pane), /午前の訪問より前の合成記録/);
  const prepareAgain = () => box.append(hc.modules.pharmacy.visitRun.prepare(visit, () => true));
  prepareAgain();
  hc.actor = 2;
  prepareAgain();
  hc.actor = 1;
  visit.version++;
  prepareAgain();
  visit.version--;
  assert.equal(pending.length, 3, "a new operator or visit version cannot share the response");
  for (const resolve of pending) resolve({sheet: {...sheet, comparison_visit: {...visit}}});
  await settle();
  for (const changed of [{visit_id: 10}, {version: 2}, {visit_date: "2026-01-21"}, {actual_start_time: "15:00"}]) {
    answers[primary] = () => ({sheet: {...sheet, comparison_visit: {...visit, ...changed}}});
    assert.doesNotMatch(content(await show({visit})), /午前の訪問より前の合成記録/);
  }
  const read = run("registerReader")({"pharmacy/previsit-sheet": {params: {patient: "7", part: "primary"}, data: {sheet}}});
  const count = calls.length;
  assert.equal(await run("previsitRead")(7, read), sheet);
  assert.equal(calls.length, count, "the first page uses the exact preloaded response");
  await assert.rejects(run("previsitRead")(7, read));
  assert.equal(calls.length, count + 1, "another read cannot silently reuse that response");
});

const checkPrevisitExpansion = () => withCheck(async ({run, host, answers, calls}) => {
  const deferred = run("registerReads"), original = sandbox.patientApi;
  const primary = "hc/pharmacy/previsit-sheet", patient = {patient_id: 7, version: 2};
  const sheet = {patient_id: 7, prescription_diff: {state: "ok", items: ["合成の処方差分"], evidence: []},
    carryover: {items: [], evidence: []}, expected_next: null};
  const page = {patient, register: {"pharmacy/previsit-sheet": {params: {patient: "7", part: "primary"}, data: {sheet}}}};
  answers[primary] = () => {throw new Error("更新後の個別読取に失敗");};
  answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, expected: null, correctable: []});
  const count = () => calls.filter(([key]) => key === primary).length;
  try {
    for (const amount of [0, 1, 3]) {
      const plan = deferred(7, {patient, register_focus: "work"}, () => true);
      const part = run("previsitReview")(7, () => true, plan.read);
      host.replaceChildren(part.node);
      if (amount === 3) {
        sandbox.patientApi = async () => {throw new Error("一括読取に失敗");};
        await assert.rejects(plan.prepare(), /一括読取/);
      }
      for (let i = 0; i < amount; i++) part.refresh();
      await settle();
      assert.equal(count(), 0);
      sandbox.patientApi = async () => page;
      await plan.prepare();
      await settle();
      assert.equal(count(), 0, "expansion supplies the newest pre-request refresh");
      assert.match(content(part.node), /合成の処方差分/);
    }
    // A failed attempt cannot leave its refresh queued behind the next successful snapshot.
    const retry = deferred(7, {patient, register_focus: "work"}, () => true);
    const waiting = run("previsitReview")(7, () => true, retry.read);
    host.replaceChildren(waiting.node);
    let fail;
    sandbox.patientApi = () => new Promise((_, reject) => {fail = reject;});
    const failed = retry.prepare();
    const changed = waiting.refresh();
    fail(new Error("合成の一括取得失敗"));
    await assert.rejects(failed, /一括取得失敗/);
    assert.equal(count(), 0);
    const forecasts = () => calls.filter(([key]) => key === "hc/pharmacy/expected-next").length;
    const before = forecasts();
    sandbox.patientApi = async () => page;
    await retry.prepare();
    await changed;
    await settle();
    assert.equal(count(), 0);
    assert.equal(forecasts() - before, 1);
    assert.match(content(waiting.node), /合成の処方差分/);
    assert.doesNotMatch(content(waiting.node), /読み込めませんでした/);

    let release;
    const plan = deferred(7, {patient, register_focus: "work"}, () => true);
    const part = run("previsitReview")(7, () => true, plan.read);
    host.replaceChildren(part.node);
    sandbox.patientApi = () => new Promise(resolve => {release = resolve;});
    const opened = plan.prepare();
    const refresh = part.refresh();
    release(page);
    await Promise.all([opened, refresh]); await settle();
    assert.equal(count(), 1);
    assert.match(content(part.node), /読み込めませんでした/);
    assert.doesNotMatch(content(part.node), /合成の処方差分/);
    answers[primary] = () => ({sheet});
    await button(part.node, "もう一度読み込む").onclick(); await settle();
    assert.equal(count(), 2);
    assert.match(content(part.node), /合成の処方差分/);
  } finally {sandbox.patientApi = original;}
});

const checkIndependentForecast = () => withCheck(async ({hc, calls, show, answers}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const sheet = {patient_id: 7, prescription_diff: {state: "ok", items: ["合成の処方差分"], evidence: [], unchosen: null},
    carryover: {items: [{label: "前回の留意点", text: "合成の確定記録"}], evidence: [{visit_date: "2026-01-10", visit_status: "done"}]},
    expected_next: null};
  const trend = "hc/pharmacy/expected-next", primary = "hc/pharmacy/previsit-sheet";
  answers[primary] = () => ({sheet});
  answers["hc/pharmacy/residuals"] = () => ({patient_id: 7, items: [], more: false});
  let reject, resolve;
  answers[trend] = () => new Promise((yes, no) => {resolve = yes; reject = no;});
  const box = await show();
  assert.match(content(box), /合成の処方差分[\s\S]*次回処方の見込みを読み込んでいます[\s\S]*合成の確定記録/);
  reject(new Error("見込みのみ失敗"));
  await settle();
  assert.match(content(box), /傾向による目安を読み込めませんでした/);
  assert.doesNotMatch(content(box), /計算できる服用期間なし/);
  assert.equal(calls.find(([kind]) => kind === primary)[1].part, "primary");
  const retry = button(box.querySelector(".previsit-next"), "もう一度読み込む").onclick();
  resolve({patient_id: 7, expected: null, correctable: []});
  await retry; await settle();
  assert.doesNotMatch(content(box), /見込みのみ失敗/);
  assert.equal(calls.filter(([kind]) => kind === primary).length, 1);
  assert.equal(calls.filter(([kind]) => kind === trend).length, 2);
  const moved = await show();
  moved.open = false; await moved.ontoggle();
  resolve({patient_id: 7, expected: null, earliest_runout: {date: "2026-03-10", institution: "旧患者の合成処方元"}});
  await settle();
  assert.doesNotMatch(content(moved), /旧患者|合成の確定記録/);
  answers[trend] = () => ({patient_id: 8, expected: null, earliest_runout: {date: "2026-03-10", institution: "別患者の合成処方元"}});
  moved.open = true; await moved.ontoggle(); await settle();
  assert.match(content(moved), /合成の処方差分[\s\S]*次回処方の見込みを読み込めませんでした/);
  assert.doesNotMatch(content(moved), /旧患者|別患者/);
  assert.equal(calls.filter(([kind]) => kind === primary).length, 3);
  const basis = {prescription_id: 3, version: 1, issued_on: "2026-01-15", institution: "合成A院", department: ""};
  sheet.prescription_diff.evidence = [basis];
  for (const comparison_basis of [null, {...basis, version: 2}, {...basis, prescription_id: 4}]) {
    answers[trend] = () => ({patient_id: 7, expected: null, correctable: [], comparison_basis});
    assert.match(content(await show()), /処方が変わったため、次回処方の見込みを表示できません/);
  }
  answers[trend] = () => ({patient_id: 7, expected: null, correctable: [], comparison_basis: basis});
  assert.doesNotMatch(content(await show()), /処方が変わったため|次回処方の見込みを読み込めませんでした/);
  sheet.prescription_diff.evidence = [];
  sheet.prescription_diff.state = "unreadable_direction";
  sheet.prescription_diff.comparison_basis = basis;
  const unreadable = await show();
  assert.match(content(unreadable), /用法を読み取れない処方があり、比較できませんでした。処方の原本を確認/);
  assert.doesNotMatch(content(unreadable), /処方が変わったため|次回処方の見込みを読み込めませんでした/);
  answers[trend] = () => ({patient_id: 7, expected: null, comparison_basis: null});
  assert.match(content(await show()), /処方が変わったため/);
  answers[trend] = () => {throw Object.assign(new Error(), {code: "bad_scope"});};
  const revoked = await show();
  assert.match(content(revoked), /閲覧範囲が変わりました/);
  assert.doesNotMatch(content(revoked), /合成 花子|合成の処方差分|合成の確定記録|合成の変化|合成の申し送り/);
});

const checkPrevisitPharmacyPart = () => withCheck(async ({hc, calls, show, answers}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const source = {prescription_id: 3, issued_on: "2026-01-15", institution: "合成A院", department: "", version: 1};
  const sheet = {patient_id: 7, prescription_diff: {state: "first", items: [], evidence: [source], unchosen: null},
    carryover: {state: "none", items: [], evidence: []}, expected_next: null};
  const residual = (key, more = {}) => ({item_key: key, patient_id: 7, drug_name: `合成薬${key}`, quantity: key, unit: "錠", visit_date: "2026-01-10", ...more});
  answers["hc/pharmacy/previsit-sheet"] = () => ({sheet});
  answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, expected: null, correctable: []});
  answers["hc/pharmacy/residuals"] = ({part}) => part === "previsit-count" ? {patient_id: 7, revision: 8, total: 6} :
    {patient_id: 7, revision: 8, items: [6, 5, 4, 3, 2].map(key => residual(key)), more: true};
  const box = await show({project: null}), text = content(box);
  assert.match(text, /要確認・食い違い[\s\S]*処方を前回と比べられません[\s\S]*前回からの変化[\s\S]*処方と残薬[\s\S]*前回の処方がないため、まだ比較できません[\s\S]*前回の持越し[\s\S]*確定した訪問の記録がまだありません/);
  assert.match(text, /1〜5件目 \/ 6件/);
  assert.doesNotMatch(text, /合成薬7|合成薬8|見込み日を直す/);
  assert.equal(calls.filter(([kind]) => kind === "hc/pharmacy/previsit-sheet").length, 1, "the parts share one read");
  assert.doesNotMatch(text, /先に切れる可能性/);
  const supply = (first, earliest, institution = "合成B院") => {
    answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, correctable: [], earliest_runout: {date: earliest, institution, department: "合成内科"},
      expected: first && {expected: "2026-02-20", first_runout: {date: first, human_adjustment: {calculated: null}}}});
  };
  supply("2026-02-10", "2026-01-29");
  assert.match(content(await show()), /薬が切れる見込み（薬剤師が補正）[\s\S]*2月10日[\s\S]*先に切れる可能性　[\s\S]*1月29日[\s\S]*合成B院 合成内科/);
  supply(null, "2026-01-29", "");
  assert.match(content(await show()), /計算できる服用期間なし[\s\S]*先に切れる可能性　[\s\S]*1月29日[\s\S]*処方元未登録 合成内科/);
  supply("2026-01-29", "2026-01-29");
  assert.doesNotMatch(content(await show()), /先に切れる可能性/);
  sheet.prescription_diff = {state: "ok", items: ["今回の処方に記載なし 合成薬B"], evidence: [source, {...source, prescription_id: 1}], unchosen: null};
  const compared = content(await show());
  assert.match(compared, /処方の違い　1〜1件目 \/ 1件[\s\S]*今回の処方に記載なし 合成薬B/);
  assert.doesNotMatch(compared, /処方を前回と比べられません|中止/);
  answers["hc/pharmacy/previsit-sheet"] = () => ({sheet: {...sheet, patient_id: 8}});
  const wrong = content(await show());
  assert.match(wrong, /合成の変化[\s\S]*処方の違いを読み込めませんでした/);
  assert.doesNotMatch(wrong, /合成薬B/);
  assert.doesNotMatch(text, /合成薬1・/);
});

const checkPrevisitTargetReferences = () => withCheck(async ({hc, show, answers, calls}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const source = {prescription_id: 3, issued_on: "2026-01-15", institution: "合成A院", department: "", version: 1};
  const previous = {...source, prescription_id: 2, issued_on: "2026-01-08"};
  const diff = {state: "unreadable_targets", items: [], evidence: [source], unchosen: previous};
  answers["hc/pharmacy/previsit-sheet"] = () => ({sheet: {patient_id: 7, prescription_diff: diff,
    carryover: {items: [], evidence: []}}});
  answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, expected: null, comparison_basis: source});
  answers["hc/pharmacy/residuals"] = () => ({patient_id: 7, items: [], more: false});
  const section = async () => (await show()).querySelector(".previsit-change");
  const prior = await section();
  assert.match(content(prior), /前回の処方で指示の対象.*比較できません。原本を確認/);
  assert.doesNotMatch(content(prior), /処方元が違う|変更なし|違いはありません|比べています|比較した項目/);
  const evidence = prior.querySelectorAll("details").find(node => node.querySelector("summary")?.textContent.startsWith("前回 ・ 2026-01-08"));
  assert.ok(evidence);
  const route = "hc/pharmacy/prescriptions";
  assert.ok(!calls.some(([kind]) => kind === route));
  answers[route] = () => ({items: [{...previous, patient_id: 8, note: "別患者の合成処方"}]});
  evidence.open = true;
  await evidence.ontoggle();
  assert.deepEqual({...calls.at(-1)[1]}, {patient: 7, id: 2});
  assert.match(content(evidence), /表示後に記録が変わりました/);
  assert.doesNotMatch(content(evidence), /別患者の合成処方/);
  diff.unchosen = null;
  const current = content(await section());
  assert.match(current, /今回の処方で指示の対象.*比較できません。原本を確認/);
  assert.doesNotMatch(current, /2026-01-08|処方元が違う|変更なし|違いはありません|比較した項目/);
  diff.unchosen = {...previous, institution: "合成別院"};
  for (const state of ["no_same_source", "unlinked"]) {
    diff.state = state;
    const other = content(await section());
    assert.match(other, /処方元が違う、または処方元の記録がない[\s\S]*比較していない処方 ・ 2026-01-08 ・ 合成別院/);
    assert.doesNotMatch(other, /指示の対象|前回 ・ 2026-01-08/);
  }
});

const checkPrevisitResidualPages = () => withCheck(async ({hc, calls, show, answers}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const route = "hc/pharmacy/residuals";
  const row = key => ({patient_id: 7, item_key: key, visit_id: key, drug_name: "合成薬" + key, quantity: key, unit: "錠"});
  const page = (end, size, more = false) => ({patient_id: 7, revision: 57, more,
    items: Array.from({length: size}, (_, i) => row(end - i))});
  const count = {patient_id: 7, revision: 57, total: 57};
  answers["hc/pharmacy/previsit-sheet"] = () => ({sheet: {patient_id: 7,
    prescription_diff: {state: "ok", items: ["合成の処方差分"], evidence: [], unchosen: null},
    carryover: {items: [{label: "前回の留意点", text: "合成の確定記録"}], evidence: [{visit_date: "2026-01-10", visit_status: "done"}]}}});
  answers["hc/pharmacy/expected-next"] = () => new Promise(() => {});
  for (const size of [0, 1, 5]) {
    calls.length = 0;
    answers[route] = () => page(size, size);
    const box = await show();
    assert.equal(calls.filter(([kind]) => kind === route).length, 1);
    assert.ok(content(box).includes(size ? `1〜${size}件目 / ${size}件` : "手元に残る薬の記録は見つかりません"));
  }
  const queries = [];
  const legacy = {...row(14), remaining: 14, reuse: 0};
  assert.doesNotMatch(content(sandbox.residualDescription(legacy)), /今回使える量|活用する/);
  const reserved = {...legacy, reuse: 1, available_quantity: 14, available_after_reservations: 0, reserved_quantity: 14};
  assert.match(content(sandbox.residualDescription(reserved)), /全量予定済み/);
  assert.equal(button(sandbox.residualEntry(reserved, () => {}), "使った残薬を記録"), null);
  const planned = {...reserved, version: 1, drug_code: "abc", code_system: "synthetic", count_revision: "c1",
    reserved_for: [{prescription_id: 1, version: 2, line_no: 1, quantity: 14}]};
  assert.ok(button(sandbox.residualEntry(planned, () => {}), "予定した残薬の活用を記録"));
  assert.equal(button(sandbox.residualEntry({...planned, available_quantity: 0}, () => {}), "予定した残薬の活用を記録"), null);
  const original = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const posts = [];
  answers["hc/pharmacy/prescriptions"] = () => ({items: [{patient_id: 7, prescription_id: 1, version: 2,
    issued_on: "2026-12-01", lines: [{drug_name: legacy.drug_name, quantity_unit: "錠"}]}]});
  try {
    sandbox.hcPost = async (op, body) => {
      posts.push([op, body]);
      return {plan: {used_quantity: 1}, count_revision: body.count_revision && "changed"};
    };
    sandbox.reviewAction = async () => false;
    for (const count_revision of [undefined, "basis"]) {
      const form = await sandbox.residualUseForm({...legacy, version: 2, count_revision, reuse: 1, available_quantity: 14}, () => {});
      document.body.append(form);
      try {
        const used = form.querySelector('[name="used_at"]');
        assert.equal(Boolean(used), Boolean(count_revision));
        if (used) used.value = "2026-12-02T09:00";
        form.querySelector('[name="prescription"]').value = "1:1";
        form.querySelector('[name="amount"]').value = "1";
        await form.onsubmit({preventDefault() {}});
        const [op, body] = posts.at(-1);
        assert.equal(op, "pharmacy/residual.preview");
        assert.equal(body.count_revision, count_revision);
        assert.equal(body.used_at, used ? used.value : undefined);
        if (used) assert.match(content(form), /実測後の記録が変わりました/);
      } finally {form.remove();}
    }
    assert.equal(posts.length, 2);
    answers["hc/pharmacy/prescriptions"] = () => ({items: [1, 2].map(prescription_id => ({
      patient_id: 7, prescription_id, version: 2, issued_on: "2026-12-01", instructions: [], residual_day_reasons: ["", ""],
      lines: [planned, planned]}))});
    const form = await sandbox.residualUseForm(planned, () => {});
    document.body.append(form);
    try {
      const select = form.querySelector('[name="prescription"]');
      assert.deepEqual([...select.querySelectorAll("option")].map(o => o.value), ["", "1:1"]);
      assert.match(content(select), /予定 14錠/);
      select.value = "1:1";
      form.querySelector('[name="amount"]').value = "14";
      sandbox.reviewAction = async ({fields}) => {
        assert.ok(fields.some(([label, amount]) => label === "この処方に使える量" && amount === "14錠"));
        return true;
      };
      sandbox.hcPost = async (op, body) => {
        posts.push([op, {...body}]);
        if (op === "pharmacy/residual.preview") return {plan: {used_quantity: 14}, count_revision: "c1",
          allocation_revision: "r1", quantity_limit: 14, available_for_prescription: 14};
        throw Object.assign(new Error("合成の再確認"), {code: "invalid_fields", fields: ["lines.1.residual_reserved"]});
      };
      await form.onsubmit({preventDefault() {}});
      assert.equal(posts.at(-1)[0], "pharmacy/residual.use");
      assert.equal(posts.at(-1)[1].allocation_revision, "r1");
      assert.match(content(form), /1行目.*予定分を除いた残量/);
      assert.equal(form.querySelector('[name="amount"]').value, "14");
    } finally {form.remove();}
  } finally {Object.assign(sandbox, original);}
  const stock = {...page(6, 5, true), total: 6, available_total: 2};
  const measured = (key, quantity, used, reserved, available, reasons = []) => ({
    ...row(key), version: 2, count_revision: "edition", reuse: true, quantity,
    remaining: quantity == null ? null : quantity - used, used_quantity: used,
    reserved_quantity: reserved, available_quantity: available, count_reasons: reasons});
  stock.items = [measured(6, 14, 14, 0, 0), measured(5, 15, 0, 14, 1), measured(4, 14, 0, 14, 0),
    measured(3, 15, 14, 0, 1), measured(2, null, 0, 0, null, ["count_order"])];
  stock.items[4].review_visits = [{visit_id: 11, visit_date: "2026-12-09", reason: "declared_none"}];
  calls.length = 0;
  answers[route] = params => params.before ? {...page(1, 1), total: 6, available_total: 2,
    items: [measured(1, 0.5, 0.5, 0, 0)]} : stock;
  const balances = (await show()).querySelector(".previsit-residuals");
  assert.match(content(balances), /活用可能 2件 ・ 履歴 1〜5件目 \/ 6件/);
  assert.equal(calls.filter(([kind]) => kind === route).length, 1, "the first page already carries both totals");
  assert.match(content(balances), /実測 14錠[\s\S]*今回使える量 0錠（全量活用済み）[\s\S]*活用済み 14錠 ・ 台帳残り 0錠/);
  assert.match(content(balances), /全量予定済み/);
  const previousScreen = sandbox.setScreen;
  try {
    let destination;
    sandbox.setScreen = (screen, {patient, tab, section}) => { destination = [screen, patient, tab, section.visit, section.date]; };
    button(balances, "「残薬なし」の記録を見る（2026-12-09 ・ 訪問 11）").onclick();
    assert.deepEqual(destination, ["patients", 7, "visits", 11, "2026-12-09"]);
  } finally {sandbox.setScreen = previousScreen;}
  assert.match(content(balances), /未計数[\s\S]*数えた順序が不明/);
  assert.equal((content(balances).match(/今回使える量 1錠/g) || []).length, 2);
  assert.equal((content(balances).match(/活用する/g) || []).length, 2);
  await button(balances, "残り1件を見る").onclick();
  assert.match(content(balances), /活用可能 2件 ・ 履歴 1〜6件目 \/ 6件/);
  assert.match(content(document.activeElement), /合成薬1・実測 0.5錠/);
  answers[route] = params => params.before ? {...page(1, 1), total: 6, available_total: 1} : stock;
  const stale = (await show()).querySelector(".previsit-residuals");
  await button(stale, "残り1件を見る").onclick();
  assert.match(content(stale), /残薬の記録が変わりました/);
  assert.doesNotMatch(content(stale), /合成薬/);
  answers[route] = params => ({...page(params.before ? 2 : 7, params.before ? 2 : 5, !params.before),
    revision: 58, total: 7, available_total: 1});
  await button(stale, "もう一度読み込む").onclick();
  assert.match(content(document.activeElement), /合成薬2・/);
  let answerCount, answerLast;
  answers[route] = params => {
    queries.push(params);
    if (params.part === "previsit-count") return new Promise(resolve => {answerCount = resolve;});
    if (params.before === 53) return page(52, 50, true);
    if (params.before === 3) return new Promise(resolve => {answerLast = resolve;});
    return page(57, 5, true);
  };
  const first = await show();
  assert.match(content(first), /合成の処方差分[\s\S]*5件を表示中 ・ 総数を確認しています[\s\S]*合成の確定記録/);
  assert.doesNotMatch(content(first.querySelector(".previsit-residuals")), /1〜5件目|合成薬52/);
  assert.deepEqual(queries.map(p => p.part), ["previsit", "previsit-count"]);
  answerCount(count); await settle();
  assert.match(content(first), /1〜5件目 \/ 57件/);
  assert.equal(queries.length, 2, "the count does not fetch more details");
  await button(first, "次の50件を見る（残り52件）").onclick();
  assert.match(content(first), /1〜55件目 \/ 57件/);
  assert.match(content(document.activeElement), /合成薬52/);
  const group = document.activeElement;
  assert.match(content(group), /6〜55件目/);
  assert.equal((content(first).match(/残薬を確認した訪問を見る/g) || []).length, 55);
  button(group, "表示中の最後へ").onclick();
  assert.match(content(document.activeElement), /合成薬3・/);
  button(group, "続きへ").onclick();
  assert.equal(document.activeElement, button(first, "残り2件を見る"));
  assert.equal(queries.length, 3, "moving within a page must not request another page");
  const last = button(first, "残り2件を見る"), pending = last.onclick();
  await last.onclick();
  assert.deepEqual(queries.map(p => p.before), [undefined, undefined, 53, 3]);
  await first.querySelector('[data-post="31"]').onclick();
  const late = answerCount;
  const back = await show({open: false});
  assert.equal(document.activeElement, back.querySelector('[data-post="31"]'), "restore before the total, forecast and prior last page arrive");
  assert.notEqual(late, answerCount);
  answerLast(page(2, 2)); await pending;
  assert.doesNotMatch(content(back), /1〜57件目|合成薬2・/);
  answerCount(count); await settle();
  assert.equal(document.activeElement, back.querySelector('[data-post="31"]'));
  const parts = () => calls.filter(([kind]) => kind === "hc/pharmacy/previsit-sheet").length;
  const reads = parts();
  answers[route] = () => {throw new Error("合成の通信断");};
  await button(back, "次の50件を見る（残り52件）").onclick();
  assert.match(content(back), /合成薬53[\s\S]*残薬の続きを読み込めませんでした/);
  answers[route] = () => page(52, 50, true);
  await button(back, "次の50件を見る（残り52件）").onclick();
  answers[route] = () => page(2, 2);
  await button(back, "残り2件を見る").onclick();
  assert.match(content(back), /1〜57件目 \/ 57件/);
  assert.equal((content(back).match(/合成薬\d+・/g) || []).length, 57);
  const finalGroup = document.activeElement;
  assert.match(content(finalGroup), /56〜57件目/);
  assert.doesNotMatch(content(finalGroup), /続きへ/);
  button(back, "続きへ").onclick();
  assert.equal(document.activeElement, finalGroup, "go to the next loaded group without fetching");
  button(finalGroup, "表示中の最後へ").onclick();
  assert.match(content(document.activeElement), /合成薬1・/);
  assert.equal(parts(), reads, "the sheet is not reloaded with the list");

  for (const invalid of [{...page(2, 2), revision: 58}, page(3, 2), {...page(2, 2), items: [row(2), row(2)]},
    {...page(2, 2), items: [row(2), {...row(1), patient_id: 8}]}]) {
    answers[route] = ({part, before}) => part === "previsit-count" ? {...count, total: 7} : before ? invalid : page(7, 5, true);
    const updated = await show();
    await button(updated, "残り2件を見る").onclick();
    assert.match(content(updated), /残薬の記録が変わりました/);
    assert.equal(document.activeElement, button(updated.querySelector(".previsit-residuals"), "もう一度読み込む"));
    assert.doesNotMatch(content(updated), /合成薬\d+・/);
  }
  answers[route] = ({part}) => {
    if (part === "previsit-count") throw new Error("合成の通信断");
    return page(6, 5, true);
  };
  const failed = await show();
  assert.match(content(failed), /総数は未確認/);
  assert.doesNotMatch(content(failed), /1〜5件目/);
  answers[route] = () => ({...count, revision: 60, total: 6});
  await button(failed.querySelector(".previsit-residuals"), "もう一度読み込む").onclick();
  assert.match(content(failed), /残薬の記録が変わりました/);
  answers[route] = () => page(5, 5);
  await button(failed.querySelector(".previsit-residuals"), "もう一度読み込む").onclick();
  assert.match(content(failed), /1〜5件目 \/ 5件/);
  answers[route] = ({part}) => {
    if (part === "previsit-count") throw Object.assign(new Error(), {status: 403});
    return page(6, 5, true);
  };
  const denied = await show();
  assert.match(content(denied), /閲覧範囲が変わりました/);
  assert.doesNotMatch(content(denied), /合成薬|合成の確定記録|合成 花子/);
  answers[route] = ({part, before}) => {
    if (part === "previsit-count") return count;
    if (before === 3) throw Object.assign(new Error(), {status: 403});
    return before ? page(52, 50, true) : page(57, 5, true);
  };
  const revoked = await show();
  await button(revoked, "次の50件を見る（残り52件）").onclick();
  const jump = button(revoked, "続きへ");
  jump.onclick();
  await button(revoked, "残り2件を見る").onclick();
  assert.match(content(revoked), /閲覧範囲が変わりました/);
  assert.doesNotMatch(content(revoked), /合成薬|続きへ|表示中の最後へ/);
  const focus = document.activeElement;
  jump.onclick();
  assert.equal(document.activeElement, focus, "a removed shortcut cannot move focus");
});

// The place lasts for the room of the opened post and the way back, not for a later visit to the chart.
const checkPrevisitPlaceEndsElsewhere = () => withCheck(async ({run, hc, answers, show}) => {
  const names = ["showPatientsScreen", "loadPatients", "loadHcPatients", "renderScreenNav", "writeScreenHash"];
  const stubs = Object.fromEntries(names.map(name => [name, sandbox[name]]));
  const before = Object.fromEntries(["mode", "patientView", "patientSection", "infoProject", "calendarMonth", "chartOrigin", "notice", "page"]
    .map(key => [key, hc[key]]));
  const state = run("state"), {project, patients} = state, listKind = document.body.dataset.listKind;
  const go = options => run("setScreen")("patients", options);
  const leave = async () => {
    await (await show()).querySelector('[data-post="31"]').onclick();
    assert.equal(hc.previsitPlace.patient, 7);
  };
  try {
    for (const name of names) sandbox[name] = async () => {};
    hc.page = null;
    await leave();
    const {patient, valid} = hc.previsitPlace;
    await go({view: "mcs", project: 11, linked: run("linkedRoom")(patient, LINK), openRoom: true});
    await go({patient, fromPatient: true});
    assert.ok(hc.previsitPlace && valid(), "the room of the post and the same patient keep the place");
    for (const elsewhere of [{directory: true}, {patient: 8}, {view: "mcs", project: 12, openRoom: true}]) {
      await leave();
      await go(elsewhere);
      await go({patient: 7});
      assert.equal(hc.previsitPlace, null, JSON.stringify(elsewhere));
    }
  } finally {
    Object.assign(sandbox, stubs);
    Object.assign(hc, before);
    Object.assign(state, {project, patients});
    if (hc.mode) run("shell").setMode(hc.mode, hc.mode === "patients" ? hc.patientView : "");
    if (listKind === undefined) delete document.body.dataset.listKind; else document.body.dataset.listKind = listKind;
  }
});

// The read names its patient and room before its answer may set the time the screen is shown at.
const checkPrevisitAnswerIsChecked = () => withCheck(async ({show}) => {
  const read = sandbox.readSheetBrief;
  let check;
  sandbox.readSheetBrief = (patient, project, options) => {check = options.checkSnapshot; return read(patient, project, options);};
  try {
    await show();
    const answer = brief();
    check(answer);
    assert.throws(() => check({...answer, patient_id: 8}), /投稿の対象が変わりました/);
    assert.throws(() => check({...answer, mcs: {...answer.mcs, project_id: 12}}), /投稿の対象が変わりました/);
    assert.throws(() => check({...answer, data: {...answer.data, since: LINK.since - 1}}), /投稿の対象が変わりました/);
    assert.throws(() => check({...answer, snapshot: {generation_id: "b"}}), /投稿の対象が変わりました/);
    assert.throws(() => check(null), /投稿の対象が変わりました/);
  } finally {sandbox.readSheetBrief = read;}
});

const checkBriefDigest = () => withCheck(async ({hc, answers, show, calls}) => {
  hc.modules = {pharmacy: {deferBriefDigest: hc.modules.pharmacy.deferBriefDigest}};
  hc.meta.modules = [{name: "pharmacy"}];
  const quote = "合成薬Aを1錠使用しました。", same = row(2, LINK.since + 10, quote);
  const answer = brief(LINK, [card("changes", [same]), card("replies", [same]), card("signals", [])]);
  answer.data.digest_at = 1768300000;
  answer.data.digest = [{quote, refs: [{section: "changes", message_id: 2}, {section: "replies", message_id: 2}]}];
  answers["hc/sheet-brief"] = () => answer;
  const box = await show(), group = box.querySelector(".brief-digest");
  assert.match(content(group), /自動整理[\s\S]*作成[\s\S]*全2件[\s\S]*原文[\s\S]*2か所/);
  for (const jump of group.querySelectorAll("button")) {
    jump.click();
    assert.equal(document.activeElement.dataset.post, "2");
    assert.equal(document.activeElement.closest(".brief-item").querySelector("h2").textContent, jump.textContent);
  }
  assert.equal(box.querySelectorAll('[data-post="2"]').length, 2);
  assert.ok(calls.every(([kind]) => ["hc/sheet-brief", "hc/visit-carryovers"].includes(kind)));
  await document.activeElement.onclick();
  const saved = answer.data.digest;
  delete answer.data.digest;
  const back = await show({open: false});
  assert.ok(!back.querySelector(".brief-digest"));
  assert.equal(document.activeElement.dataset.post, "2");
  assert.equal(document.activeElement.closest(".brief-item").querySelector("h2").textContent, "連絡・返答の確認");
  answer.data.digest = saved;
  const current = await show();
  hc.actor = 2;
  current.querySelector(".brief-digest").refreshActor();
  assert.ok(!current.querySelector(".brief-digest"));
  answer.data.digest[0].quote = "合成薬Aを10錠使用しました。";
  assert.ok(!content(await show()).includes("10錠"));
});

// The chart's first appointment is not a substitute for the afternoon visit the operator had open.
const checkScheduleRunReturn = () => withCheck(async ({run, hc, calls, answers}) => {
  const prior = {...hc}, host = document.createElement("div");
  const old = {visitWork: sandbox.visitWork, setScreen: sandbox.setScreen, visitVoiceBorrow: sandbox.visitVoiceBorrow};
  const date = "2026-01-20", visits = [1, 2].map(n => ({
    visit_date: date, visit_id: n, patient_id: 7, patient_name: "合成 花子", created_at: 100 + n,
    start_time: n === 1 ? "09:00" : "15:00", version: 1, kind: "care", status: "planned", staff_id: 1,
  }));
  const draw = (target, changed = {}) => {
    const board = sandbox.dayBoard(date, {items: [visits[0], {...visits[1], ...changed}], events: []},
      {items: []}, null, {visitTarget: target});
    host.replaceChildren(board);
    board.showSelectedStaff?.();
    return board.focusVisit?.();
  };
  document.body.append(host);
  try {
    Object.assign(hc, {day: date, mode: "visits", page: host, patient: null, readOnly: false,
      staff: [{staff_id: 1, name: "合成 薬剤師", active: true}], people: [], patients: []});
    Object.assign(hc.meta, {qualifications: {}, roles: {}, event_kinds: {}, write_level: "clinical_confirm"});
    sandbox.visitWork = () => null;
    sandbox.visitVoiceBorrow = () => ({node: document.createElement("div"), giveBack() {}});
    answers["hc/sheet"] = () => ({patient: {patient_id: 7}, mcs: LINK});
    answers["hc/patient-tags"] = () => ({patient_id: 7, tags: [], tag_ids: [], choices: [], limit: 5, revision: "0:"});
    draw(null);
    await host.querySelectorAll(".visit-run-start")[1].onclick();
    const check = host.querySelector(".previsit-check");
    check.open = true;
    await check.ontoggle();
    await check.querySelector('[data-post="31"]').onclick();
    const place = hc.previsitPlace;
    assert.deepEqual([place.run.next.visit_id, place.run.slot, place.run.date], [2, "prepare", date]);
    hc.mode = "patients";
    hc.patient = 7;
    let target;
    sandbox.setScreen = (screen, options) => {
      assert.equal(screen, "visits");
      assert.equal(options.date, date);
      target = options.chatVisitTarget;
    };
    const back = sandbox.patientRoomReturn(sandbox.linkedRoom(7, LINK));
    host.replaceChildren(back);
    assert.equal(content(back), "訪問の実施へ戻る");
    assert.doesNotMatch(content(sandbox.patientRoomReturn(sandbox.linkedRoom(7, {...LINK, project_id: 12}))), /実施/);
    hc.actor = 9;
    back.refreshActor();
    back.onclick();
    assert.equal(target, undefined);
    assert.equal(back.hidden, true);
    hc.actor = 1;
    back.refreshActor();
    back.onclick();
    hc.previsitPlace = null;
    hc.mode = "visits";
    hc.patient = null;
    for (const stale of [{patient_id: 8}, {version: 2}, {staff_id: 2}, {created_at: 200}, {status: "done"},
      {start_time: "09:00"}, {visit_date: "2026-01-21"}]) {
      await draw(target, stale);
      assert.equal(host.querySelector(".visit-run"), null);
    }
    await draw(target);
    assert.match(content(host.querySelector(".visit-run-head")), /15:00/);
    const reopened = host.querySelector(".previsit-check");
    assert.ok(reopened.open);
    await reopened.ontoggle();
    assert.equal(document.activeElement, reopened.querySelector('[data-post="31"]'));
    assert.deepEqual(calls.filter(([kind]) => kind === "hc/sheet-brief").map(([, p]) => p.visit), [2, 2]);
  } finally {
    host.remove();
    Object.assign(sandbox, old);
    Object.assign(hc, prior);
  }
});

const checkRegisterHistory = () => withCheck(async ({run, hc, host, answers, calls}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  hc.meta.write_level = "clinical_draft";
  hc.readOnly = false;
  const current = () => hc.patient === 7;
  const route = "hc/pharmacy/visit-records";
  const hit = {id: 4, key: "7:record_id:4", field: "record_id", label: "訪問記録"};
  const record = {patient_id: 7, visit_id: 8, record_id: 4, visit_date: "2026-01-10", version: 2, visit_version: 1,
    visit_status: "done", visit_kind: "care", status: "confirmed", patient_specific: "合成の前回の記録", updated_at: 1768006800};
  const recent = {...record, visit_id: 9, record_id: 5, visit_date: "2026-01-11"};
  answers["hc/pharmacy/reports"] = () => ({reports: []});
  answers["hc/visits"] = () => ({items: [], more: false});
  const open = async () => {
    const [notes, reports] = run("pharmacyFollowup")(7, current, null, sandbox.api, true);
    host.replaceChildren(notes, reports);
    await Promise.all([notes.registerReady, reports.registerReady]);
    notes.querySelector("h3").focus();
    return notes;
  };
  const reads = () => calls.filter(([kind]) => kind === route).map(([, params]) => ({...params}));
  const search = notes => run("focusRegisterHit")(notes, hit, current);
  const notes = await open();
  await notes.refresh();
  assert.deepEqual(reads(), []);
  answers[route] = () => ({records: [record]});
  await search(notes);
  assert.deepEqual(reads(), [{patient_id: 7, record_id: 4}]);
  const row = notes.querySelector(".pharmacy-entry");
  assert.ok(row?.classList.contains("register-search-hit"));
  assert.ok(row.open);
  assert.equal(document.activeElement, row.querySelector("summary"));
  answers[route] = () => {throw Error("合成の取得失敗");};
  await button(notes, "訪問の記録を表示").onclick();
  assert.match(content(notes), /訪問の記録を読み込めませんでした/);
  answers[route] = () => ({records: [recent, record]});
  await button(notes, "もう一度読み込む").onclick();
  assert.deepEqual([...notes.querySelectorAll(".pharmacy-entry")].map(item => item.dataset.registerRecord),
    ["7:record_id:5", hit.key]);
  assert.deepEqual(reads().slice(1), [{patient_id: 7}, {patient_id: 7}]);
  const writer = await open();
  await button(writer, "＋ 訪問の記録を書く").onclick();
  assert.ok(writer.querySelector(".note-picker"));
  assert.equal(reads().length, 4);
  for (const changed of [{patient_id: 8}, {record_id: 6}]) {
    answers[route] = () => ({records: [{...record, ...changed}]});
    const card = await open();
    await search(card);
    assert.equal(card.querySelector(".pharmacy-entry"), null);
  }
  let release;
  answers[route] = () => new Promise(resolve => {release = resolve;});
  const old = await open(), pending = search(old);
  await settle();
  hc.patient = 8;
  release({records: [record]});
  await pending;
  assert.equal(old.querySelector(".pharmacy-entry"), null);
});

const checkPrevisitChangeImpactRegression = () => withCheck(async ({hc, answers, host}) => {
  const {rxWorkspaceHarness} = require("../rx_support");
  const h = rxWorkspaceHarness({pharmacist: true});
  const savedOpen = sandbox.pharmacyOpenRegister;
  const docs = [];
  const ref = {patient_id: 1, prescription_id: 3, version: 2, issued_on: "2026-01-15", institution: "合成A院"};
  const panel = sandbox.rxChangeImpact(1, 3, 2);
  host.append(panel);
  try {
    sandbox.pharmacyOpenRegister = (target, section) => docs.push([target.patient, section]);
    // 別院処方・無関係変更で見直し行が増えず、文書根拠なし（未判定）でも他区分と文書検索導線を維持する
    h.answers["hc/pharmacy/change-impact"] = () => ({
      ...ref, revision: "p1", origin: {kind: "metadata", at: 1768400000},
      items: [], unavailable: ["document"],
    });
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /調剤内容の変更なし[\s\S]*未判定/);
    assert.equal(panel.querySelectorAll("h5").length, 0);
    button(panel, "この患者の文書を探す").onclick();
    assert.deepEqual(docs, [[1, "documents"]]);
    assert.deepEqual(h.posts, []);
  } finally {
    sandbox.pharmacyOpenRegister = savedOpen;
    panel.remove();
    h.restore();
  }
});


const checkPrevisitVisitSwitching = () => withCheck(async ({hc, calls, show, answers}) => {
  hc.meta.modules = [{name: "pharmacy"}];
  const visitA = {patient_id: 7, visit_id: 9, version: 1, visit_date: "2026-01-20", start_time: "11:00", kind: "care"};
  const visitB = {patient_id: 7, visit_id: 10, version: 2, visit_date: "2026-01-22", start_time: "13:00", kind: "care"};
  const basisA = {prescription_id: 3, version: 1, issued_on: "2026-01-10", institution: "合成A院", department: ""};
  const basisB = {prescription_id: 4, version: 1, issued_on: "2026-01-15", institution: "合成B院", department: ""};
  const currentBasis = {prescription_id: 5, version: 1};
  const echo = visit => ({visit_id: visit.visit_id, version: visit.version, visit_date: visit.visit_date,
    start_time: visit.start_time ?? null, actual_start_time: visit.actual_start_time ?? null});
  const primary = "hc/pharmacy/previsit-sheet";
  answers[primary] = params => {
    const visit = params.visit === 9 ? visitA : params.visit === 10 ? visitB : null;
    if (!visit || params.visit_version !== visit.version) throw new Error("合成の訪問照合失敗");
    return {sheet: {patient_id: 7, comparison_visit: echo(visit), current_comparison_basis: currentBasis,
      prescription_diff: {state: "first", items: [], evidence: [params.visit === 9 ? basisA : basisB], unchosen: null},
      carryover: {items: [], evidence: []}}};
  };
  answers["hc/pharmacy/expected-next"] = () => ({patient_id: 7, expected: null, correctable: [], comparison_basis: currentBasis});
  answers["hc/pharmacy/residuals"] = () => ({patient_id: 7, items: [], more: false});
  assert.match(content(await show({visit: {...visitA}})), /訪問時点の今回 ・ 2026-01-10 ・ 第1版 ・ 合成A院/);
  const between = content(await show({visit: {...visitB}}));
  assert.match(between, /訪問時点の今回 ・ 2026-01-15 ・ 第1版 ・ 合成B院/);
  assert.doesNotMatch(between, /合成A院/);
  const returned = content(await show({visit: {...visitA}}));
  assert.match(returned, /訪問時点の今回 ・ 2026-01-10 ・ 第1版 ・ 合成A院/);
  assert.doesNotMatch(returned, /合成B院/);
  assert.deepEqual(calls.filter(([kind]) => kind === primary).map(([, params]) => [params.visit, params.visit_version]),
    [[9, 1], [10, 2], [9, 1]]);
  const before = calls.length;
  answers[primary] = () => ({sheet: {patient_id: 7, comparison_visit: echo(visitA), current_comparison_basis: currentBasis,
    prescription_diff: {state: "temporary_only", items: [], evidence: [], unchosen: null},
    carryover: {items: [], evidence: []}}});
  const temporary = content(await show({visit: {...visitA}}));
  assert.match(temporary, /有効な処方は臨時のみ/);
  assert.doesNotMatch(temporary, /発行された処方はありません|合成A院|合成B院/);
  assert.equal(calls.slice(before).filter(([kind]) => kind === primary).length, 1);
});

function checkPrevisitContactSource() {
  const contact = vm.runInContext("previsitContactDocument", sandbox);
  const doc = {source: "care_plan", status: "redelivery_candidate", current_version: 2, delivered_on: "2026-01-12",
    label: "旧計画書の渡し直し候補", method_label: "手渡し", level: "confirm"};
  const message = content(contact({contact_document: doc}));
  assert.match(message, /計画書に交付日の記録あり（2026-01-12）。交付時の版・渡し方は記録なし。.*第2版の渡し直し候補/);
  assert.doesNotMatch(message, /手渡し/);
  assert.equal(contact({contact_document: {...doc, status: "delivered"}}), null);
}


module.exports = [
  whenPharmacy(collected("訪問前の1枚は展開開始前の更新だけをまとめる", checkPrevisitExpansion)),
  whenPharmacy(collected("訪問前は計画書だけの交付日に渡し方を付けない", checkPrevisitContactSource)),
  whenPharmacy(collected("register visit history waits for explicit intent", checkRegisterHistory)),
  collected("schedule visit return to second appointment", checkScheduleRunReturn),
  whenPharmacy(collected("previsit citations point to fixed rows", checkBriefDigest)),
  collected("previsit guidance comparison", checkPrevisitGuidance),
  collected("previsit check order and counts", checkPrevisitOrder),
  collected("previsit check answer is checked", checkPrevisitAnswerIsChecked),
  collected("previsit same day carryovers", checkSameDayCarryovers),
  collected("previsit check first and unlinked", checkPrevisitFirstAndUnlinked),
  collected("previsit check failures stay apart", checkPrevisitFailuresStayApart),
  collected("previsit check unconfirmed is not zero", checkPrevisitUnconfirmedIsNotZero),
  collected("previsit signal and request pages keep the authorized original", checkPrevisitSignalPages),
  collected("previsit check return", checkPrevisitReturn),
  collected("previsit latest page and operator", checkPrevisitCurrentPage),
  collected("previsit return requires matching appointment and snapshot", checkPrevisitReturnIdentity),
  collected("previsit check place ends elsewhere", checkPrevisitPlaceEndsElsewhere),
  whenPharmacy(collected("previsit record time", checkPrevisitRecordTime)),
  whenPharmacy(collected("previsit selected record boundary and register", checkSelectedRecordBoundary)),
  whenPharmacy(collected("previsit target comparison stays isolated between visits", checkPrevisitVisitSwitching)),
  whenPharmacy(collected("previsit forecast is independent", checkIndependentForecast)),
  whenPharmacy(collected("previsit current residual pages", checkPrevisitResidualPages)),
  whenPharmacy(collected("previsit check pharmacy part", checkPrevisitPharmacyPart)),
  whenPharmacy(collected("previsit distinguishes missing prescription targets from a different source", checkPrevisitTargetReferences)),
  whenPharmacy(collected("1586 previsit change-impact unjudged document regression", checkPrevisitChangeImpactRegression)),
];
