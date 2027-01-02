"use strict";
// Office system, the patient directory and board, the ledger timeline and the patient's tabs.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, button, tick, settle, listeners, realApi} = require("../runtime");
const {rxPreviousRecord} = require("../rx_support");
const {direct, collected, whenPharmacy} = require("../registry");

// Record the arguments at entry and the outcome on the original promise. The page catches
// read failures, so an assertion made only inside a stub can otherwise go unnoticed.
function recordedReads(reply) {
  const calls = [];
  const requested = kind => calls.filter(call => call.kind === kind);
  const api = (kind, params, options) => {
    const call = {kind, params: structuredClone(params), signal: options?.signal,
      validator: options?.ifNoneMatch, onEtag: typeof options?.onEtag};
    calls.push(call);
    const answer = reply(kind, params, options);
    answer.then(() => {call.outcome = "ok";}, error => {call.outcome = error?.code ?? error?.status ?? error?.name ?? "rejected";});
    return answer;
  };
  return {api, calls, requested};
}

async function checkOfficeSystem() {
  const run = code => vm.runInContext(code, sandbox);
  const previousWide = run("hc.officeWide"), previousApi = sandbox.api;
  run('hc.officeWide = false');
  assert.equal(run('officeSection("stats")'), "outputs");
  assert.doesNotMatch(content(run('officePage("outputs")')), /統計/);
  run('hc.officeWide = true');
  // The ledger, MCS and period report remain independently accessible from the office statistics screen.
  let mcsState = "module", ledgerReads = 0, mcsReads = 0;
  sandbox.api = async kind => {
    if (kind === "hc/stats") ledgerReads++;
    if (kind === "hc/stats") return {
      date: "2026-11-03",
      visits: {today: {done: 2, planned: 3, cancelled: 1, timeless: 1, unassigned: 1, total: 6},
               week: {done: 5, planned: 4, cancelled: 2, total: 11},
               month: {done: 9, planned: 6, cancelled: 3, total: 18, by_kind: {"pharmacy.home_visit": 8}, emergency_done: 1, cancel_share: 0.25}},
      staff_load: {items: [{staff_id: 1, name: "合成 薬剤師", week_count: 6, week_target: 40}], over_weekly_guide: [], note: "週40回は目安"},
      patients: {active: 41, hospitalized: 1, no_location: 0, no_coverage: null, no_next: 2, no_team: 3, stale: []},
      records: {month_done: 9, memo_written: 8, memo_missing: 1},
      outputs: {schedules_issued_month: 2, handovers_month: 1, issued_without_handover: 0},
      notices: {open: 4, high: 1, acked: 2}};
    if (kind === "ops/statistics") {
      mcsReads++;
      if (mcsState === "denied") throw Object.assign(new Error("合成の拒否"), {status: 403});
      if (mcsState === "failure") throw new Error("合成の読取失敗");
      const partial = mcsState === "module" ? {unavailable_modules: [{module: "synthetic", label: "合成事業所"}]} : {};
      return {snapshot: {generated_at: 1793491200}, counts: {...partial, open: 12, overdue: 0, median: null, p90: 150, concentrated: 0.325, capture_median: 17, stamp_received: 23},
              homecare_stats_unavailable: mcsState === "ledger",
              coop_labels: {enrollment: "在宅協力薬局の登録", settlement: "協力薬局への依頼と精算", unavailable: "協力薬局の台帳を参照できません。", doc_missing: "協力薬局の初回文書の交付記録なし"}};
    }
    throw new Error(`unexpected ${kind}`);
  };
  await vm.runInContext('showOffice({section: "stats"})', sandbox);
  assert.deepEqual([ledgerReads, mcsReads], [1, 0]);
  const statButtons = document.getElementById("panel-view").querySelector(".stats-nav").querySelectorAll("button");
  const pending = statButtons[1].onclick();
  statButtons[0].onclick();
  await statButtons[1].onclick();
  await pending;
  assert.deepEqual([ledgerReads, mcsReads], [1, 1]);
  await statButtons[0].onclick();
  run("hc").officeWide = previousWide;
  const stats = content(document.getElementById("panel-view"));
  for (const label of ["訪問の数", "今日", "今週", "今月", "今日の時刻未定　1件", "職員の負荷", "患者と登録状況",
                       "利用中の患者", "41", "次の訪問予定がない患者", "担当職員がいない患者", "記録と文書（今月）",
                       "期限超過", "12件", "0件", "対象なし", "集計不可", "2.5分", "32.5%", "17秒", "23件",
                       "協力薬局の台帳を参照できません"]) assert.ok(stats.includes(label), label);
  // An unavailable open-signal count reads as not fetched, never as zero; a fetched one is office-wide.
  const signalRow = cards => [...cards.querySelectorAll("tr")].find(row => row.querySelector("th")?.textContent === "開いている候補");
  const signalCards = vm.runInContext("mcsStatsCards", sandbox);
  assert.match(content(signalCards({counts: {}})), /見直しの候補（シグナル）/);
  assert.doesNotMatch(content(signalCards({counts: {}})), /開いているシグナル/);
  assert.equal(signalRow(signalCards({counts: {}})).querySelector("td").textContent, "未取得");
  // An unreadable latest signal row withholds the count as not tallied, distinct from not fetched.
  assert.equal(signalRow(signalCards({counts: {signals_open_unreadable: 1}})).querySelector("td").textContent, "集計不可（読めない記録あり）");
  assert.equal(signalRow(signalCards({counts: {signals_open: 0}})).querySelector("td").textContent, "0件");
  assert.equal(signalRow(signalCards({counts: {signals_open: 5}})).querySelector("td").textContent, "5件");
  const statsPage = document.getElementById("panel-view");
  const overview = statsPage.querySelectorAll(".overview-table")[0];
  assert.deepEqual(overview.querySelectorAll("th").slice(0, 4).map(cell => cell.textContent), ["期間", "実施", "予定", "中止"]);
  const doneWord = run("VISIT_STATUS.done");
  try {
    run('VISIT_STATUS.done = "合成の語"');
    assert.equal(run("visitsOverview")({}).querySelectorAll("th")[1].textContent, "合成の語");
  } finally {run("VISIT_STATUS").done = doneWord;}
  assert.deepEqual(overview.querySelectorAll("tr")[1].querySelectorAll("td").map(cell => cell.textContent), ["2", "3", "1"]);
  assert.equal(statsPage.querySelector(".chat-statistics").hidden, true);
  statsPage.querySelector(".stats-nav").querySelectorAll("button")[1].onclick();
  assert.equal(statsPage.querySelector(".chat-statistics").hidden, false);
  assert.equal(statsPage.querySelector(".ledger-statistics").hidden, true);
  for (const area of [".ledger-statistics", ".chat-statistics"]) {
    const panel = statsPage.querySelector(area);
    const lookup = panel.querySelector(".stats-lookup"), select = lookup.querySelector("select");
    const sections = panel.querySelectorAll(".card");
    assert.equal(select.options.length, sections.length + 1);
    assert.ok(sections.every(section => section.querySelector(".stats-back")));
    select.value = "0";
    lookup.querySelector("button").onclick();
    assert.ok(document.activeElement === sections[0].querySelector("h3"));
    sections.at(-1).querySelector(".stats-back").onclick();
    assert.ok(document.activeElement === select);
    assert.equal(select.value, String(sections.length - 1));
  }
  const chatStats = statsPage.querySelector(".chat-statistics");
  const reload = () => chatStats.querySelector(".read-problem").querySelector("button").onclick();
  const chosen = chatStats.querySelector(".stats-lookup").querySelector("select").value;
  const firstTable = chatStats.querySelector("table");
  assert.match(content(chatStats), /合成事業所の集計を読み込めません/);
  mcsState = "failure";
  await reload();
  assert.ok(firstTable === chatStats.querySelector("table"));
  assert.match(content(chatStats), /前回の集計を表示しています[\s\S]*12件/);
  mcsState = "ledger";
  await reload();
  assert.match(content(chatStats), /台帳から取得する集計を読み込めません/);
  assert.ok(chatStats.querySelector(".read-problem").contains(document.activeElement));
  mcsState = "ok";
  await reload();
  assert.ok(!chatStats.querySelector(".read-problem"));
  assert.ok(document.activeElement === chatStats.querySelector(".stats-lookup").querySelector("select"));
  assert.equal(document.activeElement.value, chosen);
  assert.equal(ledgerReads, 1);
  statsPage.querySelector(".stats-nav").querySelectorAll("button")[0].onclick();
  assert.deepEqual([ledgerReads, mcsReads], [1, 4]);
  const blank = content(vm.runInContext("el('div', null, '', ...overviewCards({}))", sandbox));
  assert.match(blank, /未取得/);
  assert.doesNotMatch(blank, /(?:^|\D)0[件人]|すべての終了/);
  // The rolling-window ledger tallies are deduplicated into the one-pager and the period report: their sections are gone.
  assert.doesNotMatch(stats, /訪問と担当/);
  assert.doesNotMatch(stats, /患者と訪問実績/);
  assert.doesNotMatch(stats, /1\.75回/);
  // The period report panel is part of the same screen.
  assert.match(stats, /期間比較・月報・CSV/);
  // Reopening the saved MCS tab must leave the ledger alone. Lose access during a partial-result retry.
  run("hc").statsView = 1;
  mcsState = "module";
  await sandbox.showStats();
  const restored = document.getElementById("panel-view").querySelector(".chat-statistics");
  assert.equal(restored.hidden, false);
  assert.deepEqual([ledgerReads, mcsReads], [1, 5]);
  mcsState = "denied";
  await restored.querySelector(".read-problem").querySelector("button").onclick();
  assert.match(content(restored), /現在の接続では表示できません/);
  assert.equal(restored.querySelector("table"), null);
  assert.equal(restored.querySelector(".read-problem").querySelector("button"), null);
  run("hc").statsView = 0;
  let refused = true;
  const system = recordedReads(async kind => {
    if (refused) throw Object.assign(new Error("合成の拒否"), {status: 403});
    if (kind === "ops/system.news") return {items: [], readable: true};
    assert.equal(kind, "ops/system.status");
    return {snapshot: {generated_at: 1793491200}, patients: {total: 3, not_complete: 1},
      operation: {recorded_at: 100, observed_at: 160, unread_observed_at: 140,
        queues: {semantic_jobs: {pending: 2}, extract_qc_jobs: {pending: 1}, notify: {pending: 4}},
        last_interrupt: {count_24h: 1, detected_at: 150, reason: "host_restart"},
        lines: ["運用記録: 正常", "  通知の記録上の待ち件数: 4"]}};
  });
  const requests = () => system.calls.splice(0).map(({kind, params, outcome}) => [kind, params, outcome]);
  try {
    sandbox.api = system.api;
    await sandbox.showOfficeSystem();
    const denied = document.getElementById("panel-view").querySelector(".read-problem");
    assert.match(content(denied), /現在の接続ではシステムの状態を表示できません/);
    assert.equal(denied.querySelector("button"), null);
    assert.deepEqual(requests(), [["ops/system.status", undefined, 403]], "no news after access is refused");
    refused = false;
    await vm.runInContext("showOfficeSystem()", sandbox);
    const news = document.getElementById("panel-view").querySelector(".system-news");
    assert.equal(await news?.newsShown, true);
    assert.deepEqual(requests(), [["ops/system.status", undefined, "ok"], ["ops/system.news", undefined, "ok"]]);
    assert.match(content(news), /お知らせはありません/);
  } finally {
    sandbox.api = previousApi;
  }
  const text = content(document.getElementById("panel-view"));
  assert.match(text, /取得できていない患者/);
  assert.match(text, /1件（対象3件）/);
  assert.match(text, /要約・意味チェックの待ち/);
  assert.match(text, /未読収集の確認/);
  assert.match(text, /前回未完了の検出[\s\S]*記録時点の24時間で1件（直近 .*・端末の再起動）/);
  assert.doesNotMatch(text, /host_restart/);
  assert.match(text, /訪問ルートの計算/);
  assert.doesNotMatch(text, /通知先の設定/);
  assert.match(text, /2件/);
  assert.match(text, /運用記録: 正常/);
  assert.doesNotMatch(text, /合成 花子/);
}
// The dates beside a patient (#625): every kind in the directory, the leading dates for the narrow lists.
async function checkPatientOutlook(rows) {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const list = byId("patients"), sort = byId("patient-sort"), kind = document.body.dataset.listKind;
  sandbox.savedOutlook = {api: sandbox.api, meta: run("hc.meta"), sort: sort.value};
  try {
    run(`hc.meta = Object.assign({}, hc.meta, {outlook_kinds: {"pharmacy.rx_expected": "次回処方の見込み",
      "pharmacy.runout": "薬が切れる見込み", "pharmacy.rx_last": "直近の処方"}})`);
    const dated = {...rows[0], outlook: [{kind: "pharmacy.rx_last", date: "2026-11-20", recorded: true},
      {kind: "pharmacy.rx_expected", date: "2026-12-18", more: 1, adjusted: "薬剤師が補正"}]};
    const marked = {...rows[1], outlook: [{kind: "pharmacy.rx_expected", date: "2026-12-18"},
      {kind: "pharmacy.runout", date: "2026-12-20", mark: "次の訪問より前"}]};
    sort.value = "name";
    const leads = person => sandbox.patientChoice(person, true).querySelectorAll(".outlook-lead");
    const all = sandbox.patientChoice(dated, true).querySelector(".patient-outlook");
    assert.equal(all.children.length, 3);
    assert.match(content(all), /次回処方の見込み[\s\S]*12\/18[\s\S]*ほか1件[\s\S]*薬剤師が補正/);
    assert.match(content(all), /薬が切れる見込み[\s\S]*日付なし[\s\S]*直近の処方[\s\S]*11\/20/);
    assert.equal(leads(dated).length, 1);
    assert.match(content(leads(dated)[0]), /次回処方の見込み/, "a recorded date never leads");
    assert.match(content(leads(marked)[0]), /薬が切れる見込み[\s\S]*次の訪問より前/, "the marked date leads");
    assert.equal(leads(marked).length, 1, "other orders keep one date");
    assert.equal(sandbox.patientChoice(rows[1], true).querySelector(".patient-outlook"), null);
    // In the order of these dates the one that placed the row is always there, beside a later marked one.
    sort.value = "outlook";
    assert.equal(leads(dated).length, 1);
    assert.equal(leads(marked).length, 2);
    assert.match(content(leads(marked)[0]), /次回処方の見込み[\s\S]*12\/18/);
    assert.match(content(leads(marked)[1]), /薬が切れる見込み[\s\S]*12\/20[\s\S]*次の訪問より前/);
    const nearestMarked = {...marked, outlook: marked.outlook.map(row => ({...row, date: "2026-12-18"}))};
    assert.equal(leads(nearestMarked).length, 1, "one cell is enough when the marked date is the nearest");
    assert.match(content(leads(nearestMarked)[0]), /次の訪問より前/);
    sandbox.api = async () => ({items: [dated, rows[1], rows[3]], outlook_unavailable: ["薬局"]});
    await run("loadHcPatients()");
    // A failed read is not a missing date, neither in the number nor in a row the module partly answered.
    assert.equal(byId("directory-count").textContent, "3人");
    assert.match(content(list), /薬局の見込み日を確認できない/);
    assert.match(content(list), /薬が切れる見込み[\s\S]*確認できません/);
    assert.doesNotMatch(content(list), /日付なし/);
    sandbox.api = async () => ({items: [dated, rows[1], rows[3]]});
    await run("loadHcPatients()");
    assert.equal(byId("directory-count").textContent, "3人（日付なし 2人）");
    assert.ok(byId("directory-count").classList.contains("has-undated"));
    const reading = run("loadHcPatients()");
    assert.match(byId("directory-count").textContent, /読み込み中/);
    assert.ok(!byId("directory-count").classList.contains("has-undated"), "the reading text does not take the row of the longer count");
    await reading;
    assert.ok(byId("directory-count").classList.contains("has-undated"));
    assert.doesNotMatch(content(list), /確認できな/);
    assert.match(content(list), /薬が切れる見込み[\s\S]*日付なし/);
    // The same rows with a read that failed since: a submitted search must not keep the old number.
    const search = byId("patient-search"), typed = search.value;
    sandbox.api = async () => ({items: [dated, rows[1]], outlook_unavailable: ["薬局"]});
    search.value = "同名";
    search.oninput({isComposing: false});
    assert.match(byId("directory-count").textContent, /日付なし 1人/);
    await run('loadHcPatients({searchMode: "submit"})');
    assert.doesNotMatch(byId("directory-count").textContent, /日付なし/);
    search.value = typed;
    const options = ["name", "outlook", "next_visit", "no_visit"].map(value => {
      const option = document.createElement("option"); option.value = value; return option;
    });
    sort.append(...options);
    const hidden = () => options.map(option => {
      assert.equal(Boolean(option.disabled), Boolean(option.hidden), "an order that is not offered cannot be picked");
      return Boolean(option.hidden);
    });
    document.body.dataset.listKind = "unified";
    run('syncPatientSort("unified")');
    assert.deepEqual(hidden(), [false, false, false, false]);
    assert.equal(sort.value, "outlook");
    run('syncPatientSort("mcs")');
    assert.deepEqual(hidden(), [false, true, true, true]);
    assert.equal(sort.value, "activity", "the MCS list never asks for an order it does not have");
    run('hc.meta = Object.assign({}, hc.meta, {outlook_kinds: {}}); syncPatientSort("unified")');
    assert.deepEqual(hidden(), [false, true, false, false]);
    for (const option of options) option.remove();
  } finally {
    sandbox.api = sandbox.savedOutlook.api;
    run("hc.meta = savedOutlook.meta");
    sort.value = sandbox.savedOutlook.sort;
    if (kind === undefined) delete document.body.dataset.listKind; else document.body.dataset.listKind = kind;
    delete sandbox.savedOutlook;
  }
}
async function checkPatientDirectory() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  run('hc.enabled = true; hc.mode = "patients"; hc.patientView = "unified"; hc.scope = "all"; hc.patient = null');
  const list = byId("patients"), filters = byId("directory-filter"), search = byId("patient-search");
  // A missing room name is displayed as its ID. Only real names accept a numeric substring by default.
  {
    const sample = [{patient_id: null, project_id: 12345, name: "MCS ID 12345", name_is_id: true},
      {patient_id: null, project_id: 23, name: "合成"}, {patient_id: null, project_id: 789, name: "合成２３号"}];
    const ids = (typed, partial = false) => {
      byId("partial-id").checked = partial;
      sandbox.renderHcPatients(sample, true, "", {typed});
      return list.querySelectorAll(".patient").filter(row => !row.hidden).map(row => row.dataset.infoProject);
    };
    assert.deepEqual(ids("２３"), ["23", "789"]);
    assert.deepEqual(ids("23", true), ["12345", "23", "789"]);
    assert.deepEqual(ids("１２３４５"), ["12345"]);
  }
  let late;
  const rows = [
    {patient_id: 1, project_id: 101, project_ids: [101, 202], name: "合成 同名", kana: "ゴウセイ",
      mcs_names: ["合成 表記ゆれ"], next_visit: {visit_date: "2026-12-21"}},
    {patient_id: 2, project_id: null, name: "合成 同名"},
    {patient_id: 3, project_id: 999, name: "合成 範囲外", mcs_state: "out_of_scope"},
    {patient_id: null, project_id: 104, name: "合成 MCSのみ"},
  ];
  sandbox.api = async (kind, {q}) => {
    assert.equal(kind, "people");
    if (q === "先") return new Promise(resolve => {late = resolve;});
    if (q === "失敗") throw new Error("合成の取得失敗");
    return {items: q === "該当なし" ? [] : rows};
  };
  search.value = "先";
  const initial = run("loadHcPatients()");
  assert.equal(list.getAttribute("aria-busy"), "true");
  search.value = "";
  await run("loadHcPatients()");
  late({items: []}); await initial;
  assert.equal(list.getAttribute("aria-busy"), null);
  const visible = () => list.querySelectorAll(".patient").filter(b => !b.hidden);
  assert.equal(visible().length, 4, "the latest search wins");
  assert.match(content(visible()[0]), /患者ID 1[\s\S]*MCS ID 101/);
  assert.match(content(visible()[0]), /次回/);
  assert.match(content(visible()[1]), /患者ID 2[\s\S]*まちそいのみ/);
  assert.match(content(visible()[2]), /MCS閲覧範囲外/);
  assert.doesNotMatch(content(list), /999/);
  assert.match(content(visible()[3]), /MCS ID 104[\s\S]*患者情報/);
  assert.equal(list.querySelectorAll(".patient-room").length, 0, "no room shortcut on a directory row");
  assert.ok(visible().every(button => content(button).includes("患者情報")));
  {
    const [first, second] = visible(), notice = byId("patient-moved");
    const down = row => list.listeners.pointerdown({target: row.firstElementChild});
    const click = (row, detail = 1) => {
      let prevented = false, stopped = false;
      list.listeners.click({target: row.lastElementChild, detail,
        preventDefault() {prevented = true;}, stopImmediatePropagation() {stopped = true;}});
      assert.equal(prevented, stopped);
      return stopped;
    };
    down(first);
    list.listeners.pointerdown({target: second, isPrimary: false});
    list.listeners.pointercancel({isPrimary: false});
    assert.equal(click(second), true, "a touch must never open a different patient after a layout shift");
    assert.equal(notice.hidden, false);
    assert.equal(document.activeElement, notice);
    down(second);
    assert.equal(click(second), false, "a new press on the same row may reach another part of that button");
    assert.equal(notice.hidden, true);
    down(first);
    assert.equal(click(first.cloneNode(true)), true, "a replaced row must be checked again even with identical text");
    down(first);
    assert.equal(click(second, 0), false, "a keyboard action does not inherit a previous touch");
    down(first);
    list.listeners.pointercancel({});
    assert.equal(click(second), false, "cancelled scrolling leaves no pending press");
  }
  const activity = waiting => content(sandbox.patientChoice({...rows[0], activity: {latest_at: 1793664600, waiting}}, true));
  assert.doesNotMatch(activity(0), /確認 0件/);
  assert.match(activity(null), /確認件数不明[\s\S]*最終投稿/);
  assert.match(activity(2), /確認 2件[\s\S]*最終投稿/);
  await checkPatientOutlook(rows);
  await run("loadHcPatients()");
  const select = filters.querySelector("select"), tabs = filters.querySelectorAll("button");
  const preview = (q, isComposing = false) => {search.value = q; return search.oninput({isComposing});};
  const ids = () => visible().map(b => b.dataset.patient);
  {
    const saved = {visualViewport: sandbox.visualViewport, innerHeight: sandbox.innerHeight,
      submitPatientSearch: sandbox.submitPatientSearch};
    const previous = document.body.dataset.directory, browser = byId("patient-browser");
    const form = byId("patient-form"), submit = document.createElement("button");
    submit.className = "search-submit";
    const host = document.createElement("section");
    const viewport = {height: 235, scale: 1, offsetTop: 0};
    let submissions = 0;
    try {
      document.body.dataset.directory = "true";
      document.body.classList.add("pin-directory");
      host.append(browser); form.append(submit);
      Object.assign(sandbox, {visualViewport: viewport, innerHeight: 844, submitPatientSearch: () => {submissions++;}});
      search.focus();
      search.value = "同名";
      run("revealDirectorySearch()");
      assert.equal(list.scrollOptions.block, "start", "move even a short match list above the keyboard");
      form.onsubmit({preventDefault() {}, isComposing: true});
      assert.equal(submissions, 0);
      assert.equal(document.activeElement, search);
      form.onsubmit({preventDefault() {}});
      assert.equal(document.activeElement, submit, "release the keyboard without choosing a patient");
      assert.equal(search.value, "同名");
      search.focus();
      viewport.scale = 2;
      form.onsubmit({preventDefault() {}});
      assert.equal(document.activeElement, search, "pinch zoom alone is not a software keyboard");
      assert.equal(submissions, 2);
    } finally {
      search.value = "";
      submit.remove();
      byId("sidebar").append(browser);
      document.body.classList.remove("pin-directory");
      if (previous) document.body.dataset.directory = previous;
      else delete document.body.dataset.directory;
      Object.assign(sandbox, saved);
    }
  }
  {
    const browser = byId("patient-browser"), [first, second] = visible();
    const arrow = (key, extra = {}) => {
      let handled = false;
      browser.listeners.keydown({target: document.activeElement, key, preventDefault() {handled = true;}, ...extra});
      return handled;
    };
    const kind = document.body.dataset.listKind, patient = run("hc.patient");
    document.body.dataset.listKind = "unified";
    search.focus();
    assert.equal(arrow("ArrowDown", {isComposing: true}), false);
    assert.equal(arrow("ArrowDown", {keyCode: 229}), false);
    assert.equal(arrow("ArrowDown", {altKey: true}), false);
    list.setAttribute("aria-busy", "true");
    assert.equal(arrow("ArrowDown"), false);
    list.removeAttribute("aria-busy");
    assert.equal(document.activeElement, search);
    assert.ok(arrow("ArrowDown"));
    assert.equal(document.activeElement, first);
    assert.ok(arrow("ArrowUp"));
    assert.equal(document.activeElement, search);
    arrow("ArrowDown"); arrow("ArrowDown");
    assert.equal(document.activeElement, second);
    assert.equal(run("hc.patient"), patient, "moving focus never opens a patient");
    const directory = document.body.dataset.directory;
    delete document.body.dataset.directory;
    const top = list.scrollTop, name = second.className;
    second.className += " selected";
    list.getBoundingClientRect = () => ({top: 100, bottom: 400, height: 300});
    second.getBoundingClientRect = () => ({top: 620, bottom: 680, height: 60});
    const sidebar = byId("sidebar"), filters = byId("patient-filters");
    const layout = [sidebar.scrollHeight, sidebar.clientHeight, sidebar.scrollTop, filters.open];
    filters.open = true;
    const summary = document.createElement("summary");
    filters.append(summary);
    search.focus();
    let stopped = false;
    const escape = {key: "Escape", target: search, preventDefault() {}, stopPropagation() {stopped = true;}};
    browser.listeners.keydown({...escape, isComposing: true});
    assert.equal(filters.open, true);
    assert.equal(stopped, false);
    browser.listeners.keydown(escape);
    assert.equal(filters.open, false);
    assert.equal(stopped, true, "the drawer stays open when closing its filters from the search box");
    assert.equal(document.activeElement, summary);
    stopped = false;
    browser.listeners.keydown(escape);
    assert.equal(stopped, false, "a second Escape can close the drawer");
    summary.remove(); second.focus();
    filters.open = true;
    sidebar.scrollHeight = 560; sidebar.clientHeight = 390;
    sidebar.scrollTop = 0;
    sidebar.getBoundingClientRect = () => ({top: 0, bottom: 390});
    assert.equal(run("revealSidebarPatient()"), second);
    assert.equal(filters.open, false, "make room for the selected row on short screens");
    assert.equal(sidebar.scrollTop, 10, "keep the list inside the outer panel");
    assert.equal(list.scrollTop, top + 400, "the sidebar follows an off-screen record");
    second.getBoundingClientRect = () => ({top: 130, bottom: 190, height: 60});
    filters.open = true;
    filters.focus();
    run("revealSidebarPatient()");
    assert.ok(filters.open, "leave the filter in use open");
    second.focus(); sidebar.clientHeight = sidebar.scrollHeight;
    run("revealSidebarPatient()");
    assert.ok(filters.open, "leave filters open if they fit above the list");
    [sidebar.scrollHeight, sidebar.clientHeight, sidebar.scrollTop, filters.open] = layout;
    delete sidebar.getBoundingClientRect;
    assert.equal(list.scrollTop, top + 400, "leave a visible patient in place");
    second.getBoundingClientRect = () => ({top: 40, bottom: 510, height: 470});
    run("revealSidebarPatient()");
    assert.equal(list.scrollTop, top + 340, "an oversized row starts with the name, even when moving up");
    delete list.getBoundingClientRect; delete second.getBoundingClientRect;
    second.className = name; list.scrollTop = top;
    if (directory) document.body.dataset.directory = directory;
    document.body.dataset.listKind = kind;
    search.focus();
  }
  preview("ごうせい", true);
  assert.equal(visible().length, 4, "IME composition leaves the list in place");
  search.listeners.compositionend({type: "compositionend"});
  assert.deepEqual(ids(), ["1"]);
  preview("ｺﾞｳｾｲ ２０２");
  assert.deepEqual(ids(), ["1"], "search the second visible room as a complete id");
  preview("表記 ２０２");
  assert.deepEqual(ids(), ["1"], "the visible room name and ID find the same patient");
  preview("20");
  assert.deepEqual(ids(), [], "an id fragment is not a patient match");
  const partial = byId("partial-id");
  assert.equal(byId("partial-id-option").hidden, false);
  const fragment = button(list, "IDの一部で探す");
  const kindBefore = document.body.dataset.listKind;
  document.body.dataset.listKind = "unified";
  search.value = "２０";
  await fragment.onclick();
  assert.equal(partial.checked, false, "a stale prompt must not broaden a new search");
  search.value = "20";
  await fragment.onclick();
  assert.equal(document.activeElement, partial);
  assert.equal(partial.checked, true);
  assert.deepEqual(ids(), ["1"], "a partial search follows the same visible-ID rules as the checkbox");
  document.body.dataset.listKind = kindBefore;
  partial.checked = false;
  preview("20");
  partial.checked = true;
  preview("20");
  assert.deepEqual(ids(), ["1"], "explicitly opt in to part of the second visible ID");
  preview("ごうせい ０２");
  assert.deepEqual(ids(), ["1"]);
  preview("99");
  assert.deepEqual(ids(), [], "even part of a hidden room number cannot be searched");
  assert.equal(button(list, "IDの一部で探す"), null);
  preview("999");
  assert.deepEqual(ids(), [], "a hidden link is not a search key");
  preview("104");
  assert.deepEqual(ids(), [""], "a room without a local patient can still be found");
  preview("同名");
  assert.equal(partial.checked, false);
  assert.equal(byId("partial-id-option").hidden, true);
  assert.deepEqual(ids(), ["1", "2"]);
  assert.match(content(byId("directory-count")), /一覧内.*2人/);
  assert.equal(tabs.find(b => b.dataset.link === "both").firstElementChild.textContent, "1");
  tabs.find(b => b.dataset.link === "ledger").onclick();
  assert.equal(select.value, "ledger");
  assert.deepEqual(visible().map(b => b.dataset.patient), ["2"]);
  preview("ごうせい");
  assert.deepEqual(ids(), [], "editing a query must not discard the selected linkage filter");
  button(list, "連携状態を問わず表示（1人）").onclick();
  assert.deepEqual(ids(), ["1"]);
  assert.equal(document.activeElement, visible()[0]);
  assert.equal(search.value, "ごうせい");
  assert.equal(select.value, "all");
  tabs.find(b => b.dataset.link === "ledger").onclick();
  await button(list, "検索を解除").onclick();
  assert.deepEqual(ids(), ["2"]);
  const erase = byId("clear-patient-search");
  preview("１０");
  partial.checked = true;
  preview("１０");
  assert.equal(erase.hidden, false);
  erase.focus();
  await erase.onclick();
  assert.equal(erase.hidden, true);
  assert.equal(document.activeElement, search);
  assert.equal(partial.checked, false);
  assert.equal(select.value, "ledger");
  assert.deepEqual(ids(), ["2"], "clearing the text keeps the linkage filter");
  select.value = "outside"; select.onchange();
  assert.deepEqual(visible().map(b => b.dataset.patient), ["3"]);
  assert.equal(tabs.find(b => b.dataset.link === "outside").getAttribute("aria-pressed"), "true");
  assert.equal(byId("patient-count").textContent, "1");
  const idle = [];
  sandbox.requestIdleCallback = step => idle.push(step);
  try {
    const many = Array.from({length: 153}, (_, i) => ({patient_id: i + 1, name: "合成 患者" + (i + 1),
      project_id: i === 152 ? 700 : null}));
    run("renderHcPatients")(many, true, "");
    assert.equal(byId("patient-count").textContent, "153");
    assert.ok(visible().length > 0 && visible().length < 153, "paint the first rows before idle work");
    const batch = visible().length;
    idle.shift()({timeRemaining: () => 0});
    assert.equal(visible().length, batch * 2, "yield to input when the idle period is over");
    assert.equal(idle.length, 1);
    const filter = key => filters.querySelectorAll("button").find(b => b.dataset.link === key).onclick();
    preview("７００");
    while (idle.length) idle.shift()();
    assert.deepEqual(ids(), ["153"], "find unmounted patients immediately and discard previous idle work");
    preview("");
    filter("both");
    while (idle.length) idle.shift()();
    assert.deepEqual(visible().map(b => b.dataset.patient), ["153"], "filter includes rows not mounted yet");
    filter("all");
    while (idle.length) idle.shift()();
    assert.deepEqual(visible().map(b => b.dataset.patient), many.map(row => String(row.patient_id)));
    filter("ledger");
    run("++hc.request");
    const initial = visible().length;
    while (idle.length) idle.shift()();
    assert.equal(visible().length, initial, "an older render cannot append after a new search");

    // A return to a long list waits for the exact control, even beyond the first chunk.
    document.body.dataset.directory = "true";
    const scroll = run("scroller()");
    scroll.scrollTop = 0;
    const back = {patient: 153, project: 700};
    byId("patient-name").focus();
    run("renderHcPatients")(many, true, "", {position: back});
    assert.equal(document.activeElement, byId("patient-name"));
    while (idle.length) idle.shift()();
    assert.equal(document.activeElement, visible().find(item => item.dataset.patient === "153"));
    assert.equal(document.activeElement.scrollOptions.block, "center");
    assert.equal(run("hc.patient"), null, "focus does not reopen or select a patient");
    byId("patient-name").focus();
    run("renderHcPatients")(many, true, "", {position: back});
    search.focus();
    while (idle.length) idle.shift()();
    assert.equal(document.activeElement, search, "late rows never interrupt typing");
    byId("patient-name").focus();
    const returnHint = () => list.querySelector(".directory-return");
    const move = "連携状態を「すべて」にして移動";
    const hidden = {...back, filter: "ledger"};
    run("renderHcPatients")(many, true, "", {selected: "ledger", position: hidden});
    assert.match(content(returnHint()), /まちそいのみ/);
    assert.equal(document.activeElement, byId("patient-name"), "preserve the filter until the user requests the row");
    button(list, move).onclick();
    while (idle.length) idle.shift()();
    assert.equal(returnHint(), null);
    assert.equal(document.activeElement.dataset.patient, "153");
    assert.equal(run("hc.patient"), null, "clearing a linkage filter must not open the chart");
    byId("patient-name").focus();
    run("renderHcPatients")([...many, many.at(-1)], true, "", {position: back});
    while (idle.length) idle.shift()();
    assert.equal(document.activeElement, byId("patient-name"), "do not choose among duplicate IDs");
    assert.equal(button(list, move), null);
    run("renderHcPatients")(many, true, "", {position: {...back, project: 701}});
    while (idle.length) idle.shift()();
    assert.equal(document.activeElement, byId("patient-name"), "a different link cannot inherit the shortcut focus");
    assert.match(content(returnHint()), /この一覧で確認できません/);
    assert.equal(button(list, move), null);
    scroll.scrollTop = 900;
    document.body.classList.add("pin-directory");
    search.focus();
    preview("７００");
    assert.equal(returnHint(), null);
    assert.equal(list.scrollOptions.block, "start");
    assert.equal(document.activeElement, search);
    assert.deepEqual(ids(), ["153"]);
    document.body.classList.remove("pin-directory");
    scroll.scrollTop = 0;
    preview("");

    const go = run("patientListTransition");
    const previous = run("state.project"), actor = run("hc.actor");
    preview("合成 ７００");
    run('hc.patient = 153');
    assert.equal(go("patients", {openRoom: true}).keep, true, "a verified patient can keep the live directory");
    run('hc.patientView = "mcs"; state.project = 700');
    const resume = () => go("patients", {directory: true}).position;
    assert.equal(resume().patient, 153);
    assert.equal(resume().project, 700);
    assert.equal(resume().indexed, true);
    assert.equal(search.value, "合成 ７００");
    preview("別の検索");
    assert.equal(go("patients", {fromPatient: true}).keep, true);
    assert.equal(search.value, "別の検索");
    run("hc.actor = 501");
    assert.equal(resume(), undefined, "a different operator cannot inherit the return target");
    assert.equal(go("patients", {openRoom: true}).keep, undefined);
    // The first selection after choosing an operator belongs to that operator, even on an older list.
    run('hc.patientView = "unified"; hc.patient = null; state.project = null');
    preview("合成 ７００");
    filter("both");
    const open = sandbox.showHcPatient;
    sandbox.showHcPatient = id => {run("hc").patient = id;};
    try {visible()[0].onclick();} finally {sandbox.showHcPatient = open;}
    assert.equal(resume().patient, 153);
    assert.equal(resume().filter, "both");
    assert.equal(go("patients", {openRoom: true}).keep, undefined, "refresh the original operator's rows");
    run("hc.actor = 502");
    assert.equal(resume(), undefined, "a selection cannot follow a subsequent operator switch");
    Object.assign(run("hc"), {actor, patientView: "unified", patient: null});
    run("state").project = previous;
    search.value = "";
    delete document.body.dataset.directory;
  } finally {delete sandbox.requestIdleCallback;}
  const lookups = [];
  const directoryApi = sandbox.api;
  sandbox.api = async (kind, {q}) => {
    lookups.push([kind, q]);
    if (!q) return new Promise(resolve => {late = resolve;});
    return {items: rows.slice(0, 1)};
  };
  search.value = "101"; await run("loadHcPatients()");
  assert.deepEqual(ids(), ["1"]);
  const broader = preview("同名");
  preview("104"); late({items: rows}); await broader;
  assert.deepEqual(ids(), [""], "the latest input wins even while the complete list is coming back");
  preview("ごうせい"); preview("2"); preview("");
  assert.deepEqual(ids(), ["1", "2", "3", ""]);
  assert.deepEqual(lookups, [["people", "101"], ["people", ""]], "no requests for edits within a loaded list");
  {
    const position = {patient: 1, project: 101, indexed: true, filter: "both"};
    document.body.dataset.directory = "true";
    byId("patient-name").focus();
    preview("同名");
    const refreshing = run("loadHcPatients")({position});
    assert.equal(visible().length, 0, "no previous rows before the scoped read completes");
    late({items: rows}); await refreshing;
    assert.deepEqual(ids(), ["1"]);
    assert.equal(document.activeElement, visible()[0]);
    preview("表記");
    assert.deepEqual(ids(), ["1"]);
    assert.deepEqual(lookups.slice(2), [["people", ""]], "a return refreshes the index once, the next edit stays local");
    byId("patient-name").focus();
    const editing = run("loadHcPatients")({position});
    search.value = "同名";
    late({items: rows.slice(1)}); await editing;
    assert.deepEqual(ids(), [], "the old row cannot survive a change in access");
    assert.equal(document.activeElement, byId("patient-name"));
    const actor = run("hc.actor");
    const changing = run("loadHcPatients")({position});
    run("hc.actor = 502");
    late({items: rows}); await changing;
    assert.deepEqual(ids(), ["1", "2"], "do not apply the previous operator's linkage filter after a late reply");
    assert.equal(document.activeElement, byId("patient-name"));
    run("hc").actor = actor;
    delete document.body.dataset.directory;
    search.value = "";
    run("renderHcPatients")(rows, true, "");
  }
  const submit = () => run('loadHcPatients({searchMode: "submit"})');
  // A verified preview should not discard the complete, already scoped list or replace a focused row.
  {
    const submitted = [];
    sandbox.api = async (kind, {q}) => {
      submitted.push([kind, q]);
      return {items: q ? rows.slice(0, 2).map(row => ({...row})) : rows};
    };
    const first = visible()[0];
    preview("同名");
    assert.equal(visible()[0], first, "unchanged rows survive a narrower preview");
    first.focus();
    await submit();
    assert.equal(visible()[0], document.activeElement);
    assert.match(content(byId("directory-count")), /検索結果.*2人/);
    await preview("104");
    assert.deepEqual(ids(), [""]);
    assert.match(content(byId("directory-count")), /一覧内.*1人/);
    assert.deepEqual(submitted, [["people", "同名"]], "editing after confirmation needs no directory fetch");
    preview("");
    let fail;
    sandbox.api = () => new Promise((resolve, reject) => {fail = reject;});
    preview("同名");
    const waiting = submit();
    preview("104");
    fail(new Error("合成の古い失敗")); await waiting;
    assert.deepEqual(ids(), [""]);
    assert.doesNotMatch(content(list), /合成の古い失敗/);
    assert.equal(list.getAttribute("aria-busy"), null);
    // The same name and ID do not validate a changed pairing. Discard the old index on any change.
    const changed = {...rows[0], project_ids: [101, 404]};
    const reads = [];
    sandbox.api = async (kind, {q}) => {
      reads.push(q);
      return {items: q ? [changed, rows[1]] : [changed, ...rows.slice(1)]};
    };
    preview("同名"); await submit();
    assert.match(content(visible()[0]), /101 \/ 404/);
    await preview("202");
    assert.deepEqual(ids(), []);
    assert.deepEqual(reads, ["同名", ""]);
    preview("404"); assert.deepEqual(ids(), ["1"]);
    preview("");
    // Even an identical filtered reply cannot confirm that other patients are still in this scope.
    run('hc.scope = "mine"; hc.scopeResolved = {patients: [1, 2, 3], projects: [101, 404, 104]}');
    await run("loadHcPatients()");
    preview("同名"); await submit();
    sandbox.api = async (kind, {q}) => {
      reads.push(q);
      return {items: [changed, rows[1]]};
    };
    await preview("104");
    assert.deepEqual(ids(), []);
    assert.deepEqual(reads.slice(-3), ["", "同名", ""]);
    run('hc.scope = "all"; hc.scopeResolved = null');
    search.value = "";
    sandbox.api = directoryApi;
    await run("loadHcPatients()");
  }
  sandbox.api = async () => new Promise(resolve => {late = resolve;});
  const choose = key => filters.querySelectorAll("button").find(b => b.dataset.link === key).onclick();
  choose("ledger");
  preview("同名");
  const verified = submit();
  assert.equal(list.getAttribute("aria-busy"), "true");
  assert.deepEqual(ids(), ["2"], "a matching preview remains usable until verified");
  preview("範囲外");
  late({items: rows.slice(0, 2)}); await verified;
  assert.deepEqual(ids(), [], "ignore an earlier confirmation after typing again");
  choose("all");
  assert.deepEqual(ids(), ["3"]);
  choose("ledger");
  const noMatch = submit();
  late({items: rows.slice(2, 3)}); await noMatch;
  assert.deepEqual(ids(), [], "server confirmation preserves a selected filter with no matches");
  choose("all");
  assert.deepEqual(ids(), ["3"]);
  sandbox.api = async () => {throw new Error("合成の再検索失敗");};
  await submit();
  assert.equal(visible().length, 0);
  assert.equal(filters.children.length, 0, "buttons for the previous list cannot restore rejected rows");
  assert.match(content(list), /合成の再検索失敗/);
  sandbox.api = directoryApi;
  // A server-only search has no full index. Its empty-state button and the
  // clear button in the field must preserve exactly the same constraints.
  for (const inField of [true, false]) {
    search.value = "範囲外";
    run("syncPatientIdOption()");
    run("renderHcPatients")(rows.slice(2, 3), true, search.value, {selected: "ledger"});
    assert.deepEqual(ids(), []);
    await (inField ? erase : button(list, "検索を解除")).onclick();
    assert.equal(search.value, "");
    assert.deepEqual(ids(), ["2"], "keep the linkage selection after a remote clear");
    assert.equal(document.activeElement, search);
  }
  search.value = "失敗"; await run("loadHcPatients()");
  assert.equal(visible().length, 0, "a failed search does not leave selectable stale patients");
  assert.match(content(list), /合成の取得失敗/);
  search.value = "該当なし"; await list.querySelector(".read-problem").querySelector("button").onclick();
  assert.match(content(list), /条件に合う患者が見つかりません/);
  await list.querySelector("button").onclick();
  assert.equal(search.value, ""); assert.equal(visible().length, 4);

  // Shared input, different ID spaces and limits. Never truncate to a different name.
  search.value = "あ".repeat(101);
  await run("loadHcPatients()");
  assert.equal(visible().length, 4, "the combined list accepts 101 characters");
  run('hc.mode = "visits"');
  const queries = [];
  sandbox.api = async (kind, {q}) => {
    assert.equal(kind, "hc/patients");
    queries.push(q);
    return {items: q ? [] : rows.slice(0, 1)};
  };
  assert.equal(await run("loadHcPatients()"), false);
  assert.equal(search.value.length, 101);
  assert.equal(search.getAttribute("aria-invalid"), "true");
  assert.equal(search.getAttribute("aria-describedby"), "patient-query-error");
  assert.match(content(list), /100字以内/);
  assert.equal(list.getAttribute("aria-busy"), null);
  assert.equal(visible().length, 0);
  assert.equal(run("ledgerPatients().length"), 0);
  assert.deepEqual(queries, []);
  await list.querySelector("button").onclick();
  assert.equal(search.getAttribute("aria-invalid"), null);
  assert.equal(search.getAttribute("aria-describedby"), null);
  assert.equal(search.value, "");
  preview("101");
  assert.deepEqual(ids(), [], "the register never matches a room ID");
  preview("１");
  assert.deepEqual(ids(), ["1"]);
  preview("");
  search.value = "葛".repeat(99) + "𠮷";
  await run("loadHcPatients()");
  assert.deepEqual(queries, ["", search.value], "the API counts Unicode characters, not UTF-16 units");
  assert.match(content(list), /患者IDの全桁/);
  assert.doesNotMatch(content(list), /MCS ID/);
  run('hc.mode = "patients"; hc.patientView = "unified"');
  search.value = "";
}

// Exercise the real successful-response snapshot check, not an HTTP refusal with the same code.
async function checkDirectoryPublication() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const hc = run("hc"), state = run("state"), list = byId("patients"), search = byId("patient-search");
  const station = byId("patient-station"), previousStation = station.value;
  const saved = {hc: {...hc}, state: {...state}, directory: document.body.dataset.directory,
    pending: run("pendingSnapshotGeneration"), search: search.value, badges: run("hcNav").refreshNavBadges,
    hidden: document.hidden, schema: run("hcNav").loadProfileFields,
    api: sandbox.api, fetch: sandbox.workspaceFetch, post: sandbox.hcPost};
  const snapshot = generation_id => ({generation_id, generated_at: 1793491200});
  const mismatch = "cursor_scope_or_generation_changed";
  try {
    Object.assign(hc, {enabled: true, mode: "patients", patientView: "unified", patient: null,
      patientSection: null, scope: "all", actor: 2});
    document.body.dataset.directory = "true";
    search.value = "合成";
    sandbox.api = realApi;
    run("hcNav").refreshNavBadges = () => {};
    const load = run("loadHcPatients");
    const exercise = (answer, probe = () => snapshot("new")) => {
      state.generation = "old";
      run("pendingSnapshot")(null);
      const calls = [];
      sandbox.workspaceFetch = async url => {
        const [kind, query] = url.slice(4).split("?");
        calls.push([kind, query]);
        const result = kind === "generation" ? await probe() : await answer(calls.length);
        return {ok: !result.error, status: result.error ? 409 : 200, json: async () => result};
      };
      return calls;
    };
    const people = (id, gen = "new") => ({snapshot: snapshot(gen),
      items: [{patient_id: id, name: "合成" + id, project_id: null}]});
    const calls = exercise(n => people(n));
    delete document.body.dataset.directory;
    const initial = load();
    document.body.dataset.directory = "true"; // setScreen starts the request before mounting the list.
    assert.equal(await initial, true, "the directory can advance once to a newly published snapshot");
    assert.deepEqual(calls.map(([kind]) => kind), ["people", "generation", "people"]);
    assert.equal(calls[0][1], calls[2][1]);
    assert.equal(new URLSearchParams(calls[2][1]).get("q"), "合成");
    assert.equal(state.generation, "new");
    assert.equal(search.value, "合成");
    assert.equal(list.getAttribute("aria-busy"), null);
    assert.deepEqual(Array.from(hc.people, row => row.patient_id), [3]);
    assert.match(content(list), /合成3/);
    assert.doesNotMatch(content(list), /読み込めません|合成1/);
    const race = exercise(n => people(n, n === 1 ? "new" : "newer"));
    assert.equal(await load(), false);
    assert.equal(race.length, 3, "never spin if another publication wins the retry");
    assert.equal(hc.people.length, 0);
    assert.match(content(list), /表示内容が変わりました/);
    const denied = exercise(() => ({error: mismatch}));
    assert.equal(await load(), false);
    assert.equal(denied.length, 1, "a server refusal must not trigger a generation change");
    assert.equal(state.generation, "old");
    const side = exercise(() => people(4));
    delete document.body.dataset.directory;
    await load();
    assert.equal(side.length, 1, "a sidebar cannot advance an open chart");
    assert.equal(state.generation, "old");
    document.body.dataset.directory = "true";
    const outage = exercise(() => people(4), () => {throw new Error("unavailable");});
    assert.equal(await load(), false);
    assert.equal(outage.length, 2);
    assert.equal(state.generation, "old");
    assert.match(content(list), /表示内容が変わりました/);
    const unchanged = exercise(() => people(4, "old"));
    await list.querySelector(".read-problem").querySelector("button").onclick();
    assert.equal(unchanged.length, 1);
    assert.match(content(list), /合成4/);
    let send;
    const firstRead = exercise(n => n === 1 ? new Promise(resolve => {send = resolve;}) : people(5));
    state.generation = null;
    const startup = load();
    state.generation = "old";  // The counts arrived while the directory was pending.
    send(people(3));
    assert.equal(await startup, true);
    assert.equal(firstRead.length, 3);
    assert.match(content(list), /合成5/);
    const stale = exercise(() => people(5), () => new Promise(resolve => {send = resolve;}));
    const previous = load();
    await settle();
    assert.equal(stale.length, 2);
    hc.actor++;
    send(snapshot("new"));
    await previous;
    assert.equal(state.generation, "old", "the previous operator cannot adopt or re-read");
    assert.equal(stale.length, 2);
    assert.equal(hc.people.length, 0);
    const second = exercise(n => n === 1 ? people(1) : new Promise(resolve => {send = resolve;}));
    const changing = load();
    await settle();
    assert.equal(second.length, 3);
    hc.actor++;
    send(people(6));
    await changing;
    assert.equal(hc.people.length, 0);
    assert.doesNotMatch(content(list), /合成6/);
    // A normal sidebar GET starts before showHcPatient advances the view. A post
    // must not inherit the last patient's room when the new list arrives.
    delete document.body.dataset.directory;
    search.value = "";
    const room = id => ({...people(id).items[0], project_id: 891, link_kind: "patient_room", mcs_state: "in_scope"});
    hc.people = [room(2)];
    exercise(() => new Promise(resolve => {send = resolve;}));
    const sidebar = load();
    hc.view++;
    send({snapshot: snapshot("old"), items: [room(1)]});
    await sidebar;
    assert.equal(run("postLedgerPatient")(891), 1);
    assert.match(content(list), /合成1/);
    document.body.dataset.directory = "true";
    // A submit can keep the old index on screen until the publication changes.
    const submit = async (delayed, probe) => {
      const calls = exercise(n => n === 1 ? people(1) : delayed && n === 3 ?
        new Promise(resolve => {send = resolve;}) : people(8), probe);
      hc.people = [...people(7, "old").items, room(4)];
      run("renderHcPatients")(hc.people, true, "");
      byId("directory-filter").querySelectorAll("button").find(b => b.dataset.link === "ledger").onclick();
      search.value = "合成";
      await search.oninput();
      const done = load({searchMode: "submit"});
      await settle();
      return {done, calls};
    };
    // Returning from the chart must work with a sidebar that is loading or
    // showing a read error. There are no rows or patient targets to restore.
    for (const pending of [false, true]) {
      delete document.body.dataset.directory;
      hc.patient = 7;
      const calls = exercise(() => new Promise(resolve => {send = resolve;}));
      hc.people = [...people(7, "old").items, room(4)];
      run("renderHcPatients")(hc.people, true, "");
      byId("directory-filter").querySelectorAll("button").find(b => b.dataset.link === "ledger").onclick();
      search.value = "合成";
      await search.oninput();
      const reading = load({searchMode: "submit"});
      if (!pending) {
        send(people(8));
        await reading;
        assert.match(content(list), /表示内容が変わりました/);
      }
      assert.equal(calls.length, 1, "a sidebar cannot advance the publication");
      const transition = run("patientListTransition");
      const restore = transition("patients", {directory: true}).position;
      assert.equal(restore?.filter, "ledger");
      assert.equal(restore.patient, undefined);
      assert.equal(transition("patients", {patient: 4}).position, undefined);
      hc.actor++;
      assert.equal(transition("patients", {directory: true}).position, undefined);
      hc.actor--;
      hc.patient = null;
      document.body.dataset.directory = "true";
      exercise(() => ({snapshot: snapshot("new"), items: [room(4)]}));
      await load({position: restore});
      if (pending) {
        send(people(8));
        await reading;
      }
      assert.equal(list.querySelector(".directory-feedback").directory.filter(), "ledger");
      assert.equal(list.querySelector(".patient"), null);
    }
    // A new request must not re-bind an old filter to a different reader.
    for (const change of ["actor", "assignment", "button", "select"]) {
      delete document.body.dataset.directory;
      hc.patient = 7;
      search.value = "";
      exercise(() => people(8));
      hc.people = [...people(7, "old").items, room(4)];
      run("renderHcPatients")(hc.people, true, "");
      const filters = byId("directory-filter");
      const ledger = () => filters.querySelectorAll("button").find(b => b.dataset.link === "ledger").onclick();
      ledger();
      const original = hc.assignmentRevision;
      if (change === "assignment") hc.assignmentRevision = "other";
      else hc.actor++;
      search.value = "合成4";
      await search.oninput();
      if (change === "button") ledger();
      if (change === "select") {
        const choice = filters.querySelector("select");
        choice.value = "ledger";
        choice.onchange();
      }
      const chosen = change === "button" || change === "select";
      const trip = run("patientListTransition")("patients", {directory: true}).position;
      assert.equal(trip?.filter, chosen ? "ledger" : undefined);
      assert.equal(trip?.patient, undefined);
      await load({searchMode: "submit"});
      assert.match(content(list), /表示内容が変わりました/);
      const {position} = run("patientListTransition")("patients", {directory: true});
      assert.equal(position?.patient, undefined);
      hc.patient = null;
      document.body.dataset.directory = "true";
      exercise(() => ({snapshot: snapshot("new"), items: [room(4)]}));
      await load({position});
      assert.equal(list.querySelector(".directory-feedback").directory.filter(), chosen ? "ledger" : "all", change);
      assert.equal(list.querySelectorAll(".patient").length, chosen ? 0 : 1, change);
      hc.assignmentRevision = original;
    }
    // A search started by A can finish after B explicitly changes the linkage
    // filter. Its response must not undo B's choice or let it follow C.
    for (const phase of ["success", "changed", "failure"]) {
      for (const control of ["button", "select", "switch-again"]) {
        const calls = exercise(() => new Promise(resolve => {send = resolve;}));
        search.value = "";
        const items = [...people(7, "old").items, room(4)];
        hc.people = items;
        run("renderHcPatients")(items, true, "");
        search.value = "合成";
        await search.oninput();
        const reading = load({searchMode: "submit"});
        hc.actor++;
        const filters = byId("directory-filter");
        if (control === "button") {
          filters.querySelectorAll("button").find(b => b.dataset.link === "ledger").onclick();
        } else {
          const pick = filters.querySelector("select");
          pick.value = "ledger";
          pick.onchange();
        }
        if (control === "switch-again") hc.actor++;
        send(phase === "failure" ? {error: "unavailable"} :
          {snapshot: snapshot(phase === "changed" ? "new" : "old"), items});
        await reading;
        assert.equal(calls.length, 1);
        if (phase !== "success") {
          assert.equal(list.querySelector(".patient"), null);
          exercise(() => ({snapshot: snapshot("new"), items}));
          await list.querySelector(".read-problem").querySelector("button").onclick();
          await settle();
        }
        const filtered = control !== "switch-again";
        assert.equal(list.querySelector(".directory-feedback").directory.filter(), filtered ? "ledger" : "all", phase + control);
        assert.equal(list.querySelectorAll(".patient").length, filtered ? 1 : 2, phase + control);
      }
    }
    const failed = await submit(false, () => new Promise(resolve => {send = resolve;}));
    search.value = "合成8";
    await search.oninput();
    send({error: "unavailable"});
    await failed.done;
    search.value = "";
    await search.oninput();
    assert.equal(hc.people.length, 0);
    assert.doesNotMatch(content(list), /合成7/);
    assert.match(content(list), /表示内容が変わりました/);
    for (const phase of ["probe", "retry"]) {
      station.value = "確定";
      const {done, calls} = await submit(phase === "retry", phase === "probe" ?
        () => new Promise(resolve => {send = resolve;}) : undefined);
      station.value = "未確定";
      search.value = "合成8";
      await search.oninput();
      send(phase === "probe" ? snapshot("new") : people(8));
      await done;
      assert.equal(list.querySelector(".directory-feedback").directory.filter(), "ledger", phase);
      search.value = "";
      await search.oninput();
      assert.equal(state.generation, "new");
      assert.deepEqual(Array.from(hc.people, row => row.patient_id), [8], phase);
      for (const [kind, query] of calls) {
        if (kind === "people") assert.equal(new URLSearchParams(query).get("station"), "確定", phase);
      }
      assert.doesNotMatch(content(list), /合成7/);
      assert.match(content(list), /合成8/);
    }
    // Re-submitting replaces the loading row. Carry only the operator's selection,
    // even when the filtered result has no matching patient.
    for (const phase of ["probe", "retry"]) {
      const {done} = await submit(phase === "retry", phase === "probe" ?
        () => new Promise(resolve => {send = resolve;}) : undefined);
      search.value = "合成4";
      const first = send;
      sandbox.workspaceFetch = async url => ({ok: true, status: 200, json: async () =>
        url.slice(4).startsWith("generation") ? snapshot("new") : {snapshot: snapshot("new"), items: [room(4)]}});
      await load({searchMode: "submit"});
      first(phase === "probe" ? snapshot("new") : people(8));
      await done;
      assert.equal(list.querySelector(".directory-feedback").directory.filter(), "ledger", phase);
      assert.equal(list.querySelector(".patient"), null, phase);
      assert.match(content(list), /該当する患者はいません/);
    }
    for (const clear of [false, true]) {
      search.value = "合成";
      exercise(() => ({snapshot: snapshot("new"), items: [room(4)]}));
      const returning = load({position: {patient: 4, filter: "ledger", indexed: true}});
      if (clear) search.value = "";
      await returning;
      assert.equal(list.querySelector(".directory-feedback").directory.filter(), "ledger");
      assert.equal(list.querySelector(".patient"), null);
      assert.equal(list.querySelector(".directory-return"), null, "never restore an old chart target");
    }
    // A publication may also arrive while the chart itself is still open.
    hc.patient = 4;
    run("pendingSnapshot")(snapshot("next"));
    const back = run("patientListTransition")("patients", {directory: true}).position;
    assert.equal(back.filter, "ledger");
    assert.equal(back.patient, undefined);
    hc.actor++;
    assert.equal(run("patientListTransition")("patients", {directory: true}).position, undefined);
    hc.patient = null;
    station.value = "確定済み";
    const editing = await submit(false, () => new Promise(resolve => {send = resolve;}));
    station.value = "編集中";
    send(snapshot("new"));
    await editing.done;
    assert.equal(editing.calls.length, 3);
    assert.equal(editing.calls[0][1], editing.calls[2][1]);
    const leaving = await submit(true);
    assert.doesNotMatch(content(list), /合成7/, "the old patient cannot open during recovery");
    hc.view++;
    delete document.body.dataset.directory;
    hc.people = people(9).items;
    run("renderHcPatients")(hc.people, true, "");
    send(people(8));
    await leaving.done;
    assert.deepEqual(Array.from(hc.people, row => row.patient_id), [9]);
    assert.match(content(list), /合成9/);
    assert.doesNotMatch(content(list), /読み込めません/);
    document.body.dataset.directory = "true";
    exercise(() => new Promise(resolve => {send = resolve;}));
    hc.people = people(7, "old").items;
    run("renderHcPatients")(hc.people, true, "");
    search.value = "合成";
    await search.oninput();
    const suspended = load({searchMode: "submit"});
    search.value = "合成8";
    await search.oninput();
    document.hidden = true;
    send(people(8));
    await suspended;
    document.hidden = false;
    assert.equal(hc.people.length, 0);
    assert.equal(list.querySelector(".directory-feedback"), null);
    assert.match(content(list), /表示内容が変わりました/);
    run("hcNav").loadProfileFields = async () => null;
    const creates = [];
    sandbox.hcPost = async (op, body) => {creates.push([op, body]);};
    for (const phase of ["probe", "retry"]) {
      document.body.dataset.directory = "true";
      const {done} = await submit(phase === "retry", phase === "probe" ?
        () => new Promise(resolve => {send = resolve;}) : undefined);
      await run("openNewHcPatient")();
      send(phase === "probe" ? snapshot("new") : people(8));
      await done;
      assert.equal(list.getAttribute("aria-busy"), null);
      assert.doesNotMatch(content(list), /読み込んでいます/);
      assert.match(content(list), /もう一度読み込む/);
      assert.equal(byId("patient-name").textContent, "新しい患者");
      assert.deepEqual(creates, [], "opening a new-patient draft never creates the patient");
    }
  } finally {
    document.hidden = saved.hidden;
    run("hcNav").loadProfileFields = saved.schema;
    station.value = previousStation;
    Object.assign(hc, saved.hc);
    Object.assign(state, saved.state);
    run("pendingSnapshot")(saved.pending);
    run("hcNav").refreshNavBadges = saved.badges;
    if (saved.directory == null) delete document.body.dataset.directory;
    else document.body.dataset.directory = saved.directory;
    search.value = saved.search;
    sandbox.api = saved.api;
    sandbox.workspaceFetch = saved.fetch;
    sandbox.hcPost = saved.post;
  }
}

async function checkDirectPatientDirectory() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const hc = run("hc"), shell = run("shell"), before = {...hc}, previous = {api: sandbox.api, drawPatientData: sandbox.drawPatientData,
    notifEnabled: sandbox.notifEnabled, openQuickMessageDialog: sandbox.openQuickMessageDialog, openQuickTaskDialog: sandbox.openQuickTaskDialog};
  const patient = {patient_id: 1, project_id: 101, name: "合成 一", link_kind: "patient_room", mcs_state: "in_scope"};
  const direct = () => run('setScreen("patients", {patient: 1, tab: "edit", section: "records"})');
  let lists = 0, details = 0, finish, failDirectory;
  try {
    // This is a trip from an already loaded visits screen. The facilities suite can leave the nav badges cold.
    Object.assign(hc, {enabled: true, actor: null, scope: "all", mode: "visits", navLoaded: true,
      people: [{patient_id: 2, name: "合成 二"}]});
    const directoryReads = recordedReads(async (kind, args) => {
      if (kind === "hc/participation") return {unlinked: [], narrow: [], window_days: 30,
        unmeasured: {incomplete: 0, no_posts: 0, profession_unknown: 0, shared_room: 0, out_of_scope: 0}};
      if (kind === "people") {
        lists++;
        return new Promise((resolve, reject) => {
          finish = (items = [patient]) => resolve({items});
          failDirectory = () => reject(new Error("合成の読み込み失敗"));
        });
      }
      if (kind === "hc/patient" && args.patient === 1 && args.register === "1") details++;
      else assert.equal(kind, "hc/sheet-timeline");
      return {patient};
    });
    sandbox.api = directoryReads.api;
    const asked = kind => directoryReads.requested(kind).map(call => call.params);
    sandbox.drawPatientData = ({patient}) => {hc.patientIdentity = patient;};
    const first = direct();
    await settle();
    assert.equal(details, 1);
    assert.equal(lists, 0, "an explicit register target does not need the entire directory");
    await first;
    assert.equal(directoryReads.calls.length, 1);
    assert.deepEqual(asked("hc/patient"), [{patient: 1, register: "1"}]);
    hc.actor = 948;
    assert.equal(hc.people.length, 0, "a previous operator's rows cannot be used");
    assert.equal(run("ledgerPatient(1)").name, patient.name);
    const prior = document.activeElement;
    let opened = 0;
    const show = () => run("showHcPatient")(1, "edit", "reports", () => {opened++;});
    const wheels = () => listeners.wheel?.length || 0;
    const count = wheels();
    const moved = show();
    byId("open-search-all").focus();
    await moved;
    assert.equal(opened, 0, "a slow register must not interrupt another action");
    const scrolled = show();
    for (const handler of [...(listeners.wheel || [])]) handler({type: "wheel", target: document.body});
    await scrolled;
    assert.equal(opened, 0, "scrolling before the section arrives cancels the jump");
    document.activeElement = prior;
    await show();
    assert.equal(opened, 1);
    assert.equal(wheels(), count, "release input listeners after each read");
    shell.openList(true);
    assert.equal(lists, 1);
    shell.openList(false); shell.openList(true);
    const search = byId("patient-search");
    search.focus();
    finish(); await settle();
    assert.equal(lists, 1, "opening during the read shares it");
    assert.equal(document.activeElement, search);
    assert.equal(hc.people[0].patient_id, 1);
    shell.openList(false); shell.openList(true);
    assert.equal(lists, 1, "a loaded list is kept");
    shell.openList(false);
    await direct();
    assert.equal(lists, 1);
    const posts = run('showHcPatient(1, "timeline")');
    assert.equal(lists, 2, "post actions need the current directory links");
    await posts;
    const presets = [];
    sandbox.notifEnabled = () => true;
    sandbox.openQuickMessageDialog = options => presets.push(["message", options.suggestedPatientId]);
    sandbox.openQuickTaskDialog = options => presets.push(["task", options.suggestedPatientId]);
    const actions = sandbox.postCollabButtons({project_id: 101, message_id: 1}, null);
    document.body.append(actions);
    const [message, task] = actions.querySelectorAll("button");
    const pending = task.onclick();
    await task.onclick();
    assert.deepEqual(presets, [], "the post is readable before the link is ready, but must not lose the patient");
    assert.match(content(actions), /患者を照合中/);
    finish(); await pending; await settle();
    assert.deepEqual(presets, [["task", 1]]);
    assert.doesNotMatch(content(actions), /患者を照合中/);
    await message.onclick();
    assert.deepEqual(presets[1], ["message", 1]);
    assert.equal(run("postLedgerPatient(101)"), 1);
    await direct();
    const refresh = run("loadHcPatients()");
    assert.equal(lists, 3);
    shell.openList(true);
    assert.equal(lists, 3, "an explicit search or refresh takes over");
    const stale = message.onclick();
    await direct();
    finish(); await refresh; await stale;
    assert.equal(presets.length, 2, "never open a composer after leaving the post");
    assert.equal(hc.people.length, 0, "a late response from the previous screen is ignored");
    const failedRead = run("loadHcPatients()");
    const manual = task.onclick();
    failDirectory(); await failedRead; await manual;
    assert.deepEqual(presets[2], ["task", null], "a failed lookup may never use an old suggestion");
    const switchRead = run("loadHcPatients()");
    const switched = message.onclick();
    const actor = hc.actor;
    hc.actor = 949;
    finish(); await switchRead; await switched;
    assert.equal(presets.length, 3, "do not open the previous operator's composer");
    hc.actor = actor;
    actions.remove();
    assert.deepEqual(asked("hc/participation"), [], "opening the sidebar does not fetch participation");
    const directory = run('setScreen("patients", {directory: true})');
    assert.equal(lists, 6, "the directory itself still loads immediately");
    finish(); await directory;
    assert.equal(hc.people[0].patient_id, 1);
    assert.deepEqual(asked("hc/participation"), [undefined]);
    const participation = byId("panel-view").querySelector(".hc-participation");
    assert.ok(participation);
    assert.match(content(participation), /MCS未連携 0人/);
    assert.deepEqual(asked("hc/patient"), [{patient: 1, register: "1"},
      ...Array(6).fill({patient: 1, register: "1", actor: 948})]);
    assert.deepEqual(asked("hc/sheet-timeline"), [{patient: 1}]);
    assert.deepEqual(asked("people"), Array(6).fill({q: ""}));
    assert.equal(directoryReads.calls.length, 7 + 1 + 6 + 1);
    assert.deepEqual(directoryReads.calls.filter(call => call.outcome !== "ok").map(call => [call.kind, call.outcome]),
      [["people", "Error"]], "only the deliberate directory lookup failed");
    // Editing from a chart defers the sidebar request until the list opens.
    // Its position still belongs to the reader who entered the editor.
    const items = [patient, {patient_id: 2, name: "合成 二", project_id: null}];
    for (const change of ["same", "actor", "assignment"]) {
      await direct();
      search.value = "";
      run("renderHcPatients")(items, true, "");
      byId("directory-filter").querySelectorAll("button").find(b => b.dataset.link === "both").onclick();
      const reading = run('loadHcPatients({searchMode: "submit"})');
      failDirectory();
      await reading;
      assert.equal(byId("patients").firstChild.directorySelection.filter, "both");
      const count = lists;
      await run('setScreen("patients", {patient: 1, fromPatient: true, tab: "edit"})');
      assert.equal(lists, count);
      if (change === "actor") hc.actor++;
      if (change === "assignment") hc.assignmentRevision = "reassigned";
      shell.openList(true);
      assert.equal(lists, count + 1);
      finish(items);
      await settle();
      const expected = change === "same" ? "both" : "all";
      assert.equal(byId("patients").querySelector(".directory-feedback").directory.filter(), expected, change);
      assert.equal(byId("patients").querySelectorAll(".patient").length, change === "same" ? 1 : 2, change);
      assert.equal(run('patientListTransition("patients", {directory: true})').position.filter, expected, change);
      shell.openList(false);
    }
  } finally {
    finish?.();
    shell.openList(false);
    Object.assign(sandbox, previous);
    Object.assign(hc, before);
  }
}

async function checkPatientBoard() {
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view");
  const day = "2026-11-03", otherDay = "2026-11-04";
  const urgent = {kind: "urgent", label: "緊", count: 1, refs: [{message_id: 100}]};
  const task = {kind: "task", label: "依", count: 1, refs: [{message_id: 101}]};
  const person = {project_id: 1, patient_name: "合成 花子", status: "緊急1・次回訪問 11/4", fetch_state: "complete",
    days: [{date: day, state: "unverified", marks: [urgent]}, {date: otherDay, state: "open", marks: [urgent, task]}]};
  const data = {computed: true, days: [day, otherDay], items: [person, {project_id: 2, patient_name: "合成 花子",
    fetch_state: "complete", days: [{date: day, state: "complete", marks: []}, {date: otherDay, state: "open", marks: []}]}]};
  sandbox.api = async kind => {assert.equal(kind, "board"); return data;};
  await run("showPatientBoard()");
  const board = panel.querySelector(".patient-board");
  assert.ok(board, "patient board renders");
  assert.match(content(board), /緊急1・次回訪問 11\/4/);
  assert.match(content(board), /未確認/);
  assert.match(content(board), /MCS ID 2/);
  const [cell, multiple] = board.querySelectorAll("td");
  assert.equal(cell.tabIndex, 0);
  assert.equal(typeof cell.onclick, "function");
  assert.notEqual(button(board, "緊急").disabled, true);
  assert.match(button(cell, "緊急").getAttribute("aria-label"), /MCS ID 1/);
  const open = sandbox.openLinkedMessage, calls = [];
  sandbox.openLinkedMessage = (project, id) => calls.push([project, id]);
  try {
    cell.onclick({target: cell});
    assert.ok(!multiple.onclick, "a cell with several posts cannot open the wrong post from a blank area");
    button(multiple, "依頼").click();
    assert.deepEqual(calls, [[1, 100], [1, 101]]);
    const choose = run("boardMark")(person, day, {...task, count: 4, ref_count: 25,
      refs: [{message_id: 120}, {message_id: 121}, {message_id: 120}, {message_id: 0}, {signal_key: "example"}]});
    choose.click();
    const detail = document.getElementById("detail-content");
    assert.match(content(detail), /25件のうち先頭5件/);
    assert.equal(detail.querySelectorAll("button").length, 2);
    button(detail, "投稿ID 121 を開く").click(); run("closeDetail()");
    assert.deepEqual(calls.pop(), [1, 121]);
    const separate = {...person, project_ids: [1, 75, 89], multiple_channels: true};
    const mark = {...task, count: 3, refs: [{message_id: 131, project_id: 1}, {message_id: 175, project_id: 75},
      {message_id: 189, project_id: 89}, {message_id: 191}, {message_id: 192, project_id: 92}]};
    run("boardMark")(separate, day, mark).click();
    assert.equal(detail.querySelectorAll("button").length, 3);
    assert.doesNotMatch(content(detail), /医療者側|患者側|191|192/);
    button(detail, "MCS ID 89　投稿ID 189 を開く").click(); run("closeDetail()");
    assert.deepEqual(calls.pop(), [89, 189]);
    assert.equal(run("channelIds")(separate).length, 0, "independent rooms never become a paired channel");
    assert.equal(run("boardMark")(person, day, {kind: "signal", refs: [{signal_key: "sample"}]}).tagName, "span");
  } finally {sandbox.openLinkedMessage = open;}
  const select = panel.querySelector("select"), rows = board.querySelector("tbody").children;
  for (const value of ["marked", "uncertain", "all"]) {
    select.value = value; select.onchange();
    assert.equal(rows[0].hidden, false); assert.equal(rows[1].hidden, value !== "all");
  }
  sandbox.api = async () => ({computed: false, items: []});
  await run("showPatientBoard()"); assert.match(content(panel), /まだ集計されていません/);
  sandbox.api = async () => {throw Error("unavailable");};
  await run("showPatientBoard()"); assert.match(content(panel), /読み込めませんでした/);
  sandbox.api = async () => ({computed: true, items: []});
  await panel.querySelector(".read-problem").querySelector("button").onclick();
  assert.match(content(panel), /この範囲で表示できるMCSの患者はいません/);

  sandbox.api = async () => ({...data, open_computed: false});
  await run("showPatientBoard()");
  assert.match(content(panel), /確認項目.*未集計/);
  assert.ok(panel.querySelector(".patient-board"));
  for (const broken of [{computed: true}, {...data, days: []},
    {...data, items: [{...person, days: [{date: day, marks: []}, person.days[1]]}]},
    {...data, items: [{...person, days: [...person.days].reverse()}]}]) {
    sandbox.api = async () => broken;
    await run("showPatientBoard()");
    assert.match(content(panel), /読み込めませんでした/);
    assert.doesNotMatch(content(panel), /患者はいません|印はありません/);
    sandbox.api = async () => data;
    await panel.querySelector(".read-problem").querySelector("button").onclick();
    assert.ok(panel.querySelector(".patient-board"));
  }

  let finish;
  sandbox.api = () => new Promise(resolve => {finish = resolve;});
  const late = run("showPatientBoard()");
  run("clearTimeline()");
  finish(data); await late;
  assert.equal(panel.querySelector(".patient-board"), null, "a board cannot draw after a new view took over");
  const deferred = [];
  const originalIdle = sandbox.requestIdleCallback;
  sandbox.requestIdleCallback = callback => deferred.push(callback);
  const count = run("DIRECTORY_CHUNK") + 1;
  sandbox.api = async () => ({...data, items: Array.from({length: count}, (_, i) =>
    ({...(i === count - 1 ? person : data.items[1]), project_id: i + 1}))});
  try {
    await run("showPatientBoard()");
    const tbody = panel.querySelector("tbody"), filter = panel.querySelector("select");
    assert.equal(tbody.children.length, count - 1);
    assert.equal(tbody.getAttribute("aria-busy"), "true");
    assert.match(content(filter), /印あり　1人/);
    filter.value = "marked"; filter.onchange();
    assert.equal(panel.querySelector(".patient-board").hidden, false, "the last patient matches");
    deferred.shift()();
    assert.equal(tbody.children.length, count);
    assert.equal(tbody.getAttribute("aria-busy"), null);
    assert.equal(tbody.children.filter(node => !node.hidden).length, 1);
    assert.equal(tbody.lastElementChild.hidden, false);
    await run("showPatientBoard()");
    const previous = panel.querySelector("tbody");
    run("clearTimeline()");
    deferred.shift()();
    assert.equal(previous.children.length, count - 1);
  } finally {
    if (originalIdle) sandbox.requestIdleCallback = originalIdle;
    else delete sandbox.requestIdleCallback;
  }
}
async function checkLedgerTimeline() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const older = byId("older"), timeline = byId("timeline"), patient = {patient_id: 1, name: "合成 花子", status: "active"};
  const item = (id, project = 101) => ({
    project_id: project, message_id: id, posted_at_ts: 1793491200 + id, body_state: "full", body_text: `合成投稿 ${id}`
  });
  let problem = "", requests = 0;
  sandbox.api = async (kind, args) => {
    assert.equal(kind, "hc/sheet-timeline");
    assert.equal(args.patient, 1, "every page goes through the patient's current link");
    requests++;
    const mcs = {project_id: 101};
    if (!args.cursor) return {patient, mcs, timeline: {project_id: 101, items: [item(4), item(3)], next_cursor: "earlier"}};
    assert.equal(args.project, 101);
    assert.equal(args.cursor, "earlier");
    return {patient, mcs, timeline: {project_id: problem === "page" ? 102 : 101,
      items: [item(2), item(1, problem === "item" ? 102 : 101)], next_cursor: null}};
  };
  await run('showHcPatient(1, "timeline")');
  assert.equal(timeline.hidden, false);
  assert.equal(older.hidden, false);
  assert.match(content(timeline), /合成投稿 3[\s\S]*合成投稿 4/);
  for (problem of ["item", "page"]) {
    older.focus();
    const job = older.onclick();
    assert.equal(older.getAttribute("aria-disabled"), "true");
    older.onclick();
    await job;
    assert.equal(older.getAttribute("aria-disabled"), null);
    assert.equal(document.activeElement, older);
    assert.doesNotMatch(content(timeline), /合成投稿 [12]/);
    assert.match(content(byId("timeline-status")), /以前の投稿を取得できませんでした/);
  }
  problem = "";
  await older.onclick();
  assert.equal(requests, 4, "one page per action even on a repeated click");
  assert.equal(older.hidden, true);
  assert.match(content(timeline), /合成投稿 1[\s\S]*合成投稿 2[\s\S]*合成投稿 3[\s\S]*合成投稿 4/);
  assert.equal(timeline.children.filter(n => n.className === "date-divider").length, 1);
  assert.match(content(document.activeElement), /合成投稿 2/);
  const valid = sandbox.api, generation = run("state.generation");
  // Only the local snapshot check rejects an otherwise successful response without an HTTP status.
  run('state.generation = "synthetic-current"');
  const mismatch = "cursor_scope_or_generation_changed";
  for (const [code, status, changed] of [[mismatch, undefined, true], [mismatch, 409, false], ["unavailable", 503, false], ["offline", undefined, false]]) {
    sandbox.api = async () => {throw Object.assign(new Error(), {code, status});};
    await run('showHcPatient(1, "timeline")');
    const failure = byId("panel-view").querySelector(".read-problem");
    assert.match(content(failure), /MCSの投稿を読み込めませんでした/);
    assert.equal(!!failure.querySelector("button"), !changed);
    if (changed) {
      assert.match(content(failure), /画面上部.*更新.*同じ患者.*MCS投稿/);
      assert.equal(failure.firstElementChild.getAttribute("role"), "alert");
    }
    assert.equal(run("state.generation"), "synthetic-current");
    assert.equal(run("hc.patient"), 1);
  }
  // An earlier reply can still arrive after another screen has adopted the next snapshot.
  let rejectOld;
  sandbox.api = () => new Promise((resolve, reject) => {rejectOld = reject;});
  const prior = run('showHcPatient(1, "timeline")');
  run('state.generation = "synthetic-replaced"');
  rejectOld(Object.assign(new Error(), {code: mismatch}));
  await prior;
  assert.ok(byId("panel-view").querySelector(".read-problem").querySelector("button"));
  run("state").generation = generation;
  for (const failure of ["bad_scope", "project_not_allowed", "missing"]) {
    for (const more of [true, false]) {
      sandbox.api = valid;
      await run('showHcPatient(1, "timeline")');
      const view = run("hc.view");
      sandbox.api = async () => {
        if (failure === "missing") return {patient: {}, mcs: {project_id: null}};
        throw Object.assign(new Error(), {code: failure});
      };
      byId("detail-content").append("合成の詳細");
      if (more) await older.onclick();
      else await run('showHcPatient(1, "timeline")');
      assert.ok(run("hc.view") > view);
      assert.equal(run("hc.patient"), null);
      assert.equal(run("hc.patientIdentity"), null);
      assert.equal(timeline.children.length, 0);
      assert.equal(byId("detail-content").children.length, 0);
      assert.equal(byId("heading-actions").children.length, 0);
      assert.equal(byId("patient-name").textContent, "患者を確認できません");
    }
  }
  sandbox.api = valid;
  await run('showHcPatient(1, "timeline")');
  sandbox.api = async () => {throw new Error("offline");};
  await older.onclick();
  assert.equal(run("hc.patient"), 1);
  assert.match(content(timeline), /合成投稿 4/);
  assert.equal(older.getAttribute("aria-disabled"), null);
  let rejectPage;
  sandbox.api = () => new Promise((resolve, reject) => {rejectPage = reject;});
  const stale = older.onclick();
  sandbox.api = valid;
  await run('showHcPatient(1, "timeline")');
  rejectPage(Object.assign(new Error(), {code: "bad_scope"}));
  await stale;
  assert.equal(run("hc.patient"), 1);
  assert.match(content(timeline), /合成投稿 4/);
  await checkSheetPost(patient);
  await checkSheetProgress(patient);
  await checkPatientLoadOperator(patient);
  await checkSheetReread(patient);
  await checkChartTabSwitch(patient);
  await checkPatientRoutes(patient);
  await checkPatientRoutesThroughSheet(patient);
  await checkRoomTripFocus(patient);
}

function sheetReads(reply) {
  const reads = recordedReads((kind, params, options) => {
    if (kind !== "hc/audio-consent") return reply(kind, params, options);
    return Promise.resolve({patient_id: 1, consent: null, history: [], recording_enabled: false,
      choices: {recipient: {self: "本人", family: "家族", other: "その他"}, recording: {agreed: "同意する", declined: "同意しない"}}});
  });
  const checkConsent = (panel, count) => {
    assert.deepEqual(reads.requested("hc/audio-consent").map(({params, outcome}) => [params, outcome]),
      Array(count).fill([{patient: 1}, "ok"]));
    const consent = panel.querySelector(".audio-consent");
    assert.ok(consent);
    assert.ok(consent.querySelector(".read-problem") === null, "the recording consent must load");
    assert.match(content(consent), /未記録/);
  };
  return {...reads, checkConsent};
}

async function checkSheetProgress(base) {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const prev = sandbox.api, home = run("hc"), panel = byId("panel-view");
  const old = {scope: home.scope, scopeResolved: home.scopeResolved, readOnly: home.readOnly, enabled: home.enabled};
  const patient = {...base, caution_note: "合成の注意", version: 2, conditions: [], keypersons: []};
  const mcs = {project_id: null, kind: null, since: null};
  const overview = {patient, mcs, profile_sections: [{key: "clinical", items: [
    {key: "reaction", label: "副作用", code: "present", text: "あり"},
    {key: "reaction_details", label: "副作用の申告", text: "合成の申告"},
    {key: "history", label: "病歴", text: "合成の経過"},
  ]}], sheet_revision: "61:2026-12-20"};
  const details = {patient: {patient_id: 1, version: 2}, mcs, sheet_revision: overview.sheet_revision, team: [],
    next_visits: [], recent_visits: [], professionals: [], files: [], modules: {}};
  let finish, fail, full = 0;
  const previousController = sandbox.AbortController;
  old.actor = home.actor;
  old.staff = home.staff;
  const reads = [];
  try {
    Object.assign(home, {actor: 1, scope: "mine", scopeResolved: {patients:[1], projects:[]}, enabled: true, readOnly: true});
    home.staff = [{staff_id: 1, active: true}, {staff_id: 2, active: false}];
    const progress = sheetReads(async (kind, params, options) => {
      if (kind === "hc/patient-collab") {
        return new Promise((resolve, reject) => reads.push({resolve, reject, signal: options.signal}));
      }
      assert.equal(kind, "hc/sheet");
      assert.equal(params.scope, "mine");
      if (params.part === "overview") return overview;
      if (params.part === "details") return new Promise((resolve, reject) => {finish = resolve; fail = reject;});
      full++;
      return {...details, patient: {...patient, version: 3, caution_note: "再取得した注意"}};
    });
    sandbox.api = progress.api;
    const open = async () => {
      const ready = run('showHcPatient(1, "sheet")');
      await new Promise(setImmediate);
      assert.match(content(panel), /合成の注意/);
      const loading = panel.querySelector(".sheet-overview").querySelector(".sheet-loading");
      assert.ok(loading.querySelector(".is-loading"));
      assert.equal(loading.querySelector(".skel-line").getAttribute("aria-hidden"), "true");
      const blocks = panel.querySelectorAll(".kv");
      assert.match(content(blocks.find(node => node.classList.contains("profile-alerts"))), /合成の申告/);
      assert.match(content(blocks.find(node => node.classList.contains("profile-answers"))), /合成の申告/);
      const preview = content(panel.querySelector(".profile-preview"));
      assert.doesNotMatch(preview, /副作用|合成の申告/);
      assert.match(preview, /合成の経過/);
      assert.equal(panel.querySelector(".sheet-related"), null);
      assert.doesNotMatch(content(panel), /担当未登録|実施記録なし/);
      return {ready};
    };
    const first = await open();
    const contact = panel.querySelector(".sheet-overview").querySelector("button");
    contact.focus();
    finish(details); await first.ready;
    assert.equal(panel.querySelector(".sheet-loading"), null);
    assert.ok(panel.querySelector(".sheet-related"));
    assert.equal(document.activeElement, contact);
    assert.equal(full, 0);
    progress.checkConsent(panel, 1);
    const failure = await open();
    fail(new Error("合成の取得失敗")); await failure.ready;
    assert.match(content(panel), /合成の注意/);
    const retry = panel.querySelector(".sheet-loading").querySelector("button").onclick();
    await new Promise(setImmediate);
    finish({...details, sheet_revision: "62:2026-12-20"}); await retry;
    assert.equal(full, 1, "a concurrent ledger change gets a single consistent replacement");
    assert.match(content(panel), /再取得した注意/);
    assert.doesNotMatch(content(panel), /合成の注意/);
    progress.checkConsent(panel, 2);
    const wrong = await open();
    finish({...details, patient: {patient_id: 9, version: 2}}); await wrong.ready;
    assert.equal(home.patient, null);
    assert.doesNotMatch(content(panel), /合成の注意/);
    assert.equal(reads.length, 0);
    sandbox.AbortController = AbortController;
    Object.assign(home, {actor: 1, readOnly: false});
    const interrupted = await open();
    assert.equal(reads.length, 1, "collaboration starts while details are pending");
    const oldFinish = finish;
    const partial = await open();
    assert.ok(reads[0].signal.aborted);
    oldFinish(details);
    reads[0].resolve({patient_id: 1, messages: [], tasks: []});
    await interrupted.ready;
    reads[1].reject(new Error("合成の連絡取得失敗"));
    await new Promise(setImmediate);
    finish(details); await partial.ready;
    assert.ok(panel.querySelector(".sheet-related"));
    assert.match(content(panel), /連絡とタスクを読み込めませんでした/);
    progress.checkConsent(panel, 3);
    const late = await open();
    run("hcScreen()");
    panel.replaceChildren("移動先");
    reads[2].reject(new Error("合成の遅延失敗"));
    finish(details); await late.ready;
    assert.equal(content(panel).trim(), "移動先");
    const switching = await open();
    const detailSignal = progress.requested("hc/sheet").at(-1).signal;
    assert.equal(detailSignal?.aborted, false);
    const previousFinish = finish, select = byId("hc-actor");
    const start = sandbox.startNotificationCenter, selected = select.value;
    try {
      sandbox.startNotificationCenter = () => {};
      select.value = "2";
      await select.onchange();
      assert.equal(home.actor, 1, "an inactive staff member cannot take over the patient reads");
      assert.equal(detailSignal.aborted, false);
      assert.equal(reads.length, 4);
      home.staff[1].active = true;
      select.value = "2";
      const update = select.onchange();
      await tick();
      assert.ok(reads[3].signal.aborted, "a different operator cancels both patient reads");
      assert.ok(detailSignal.aborted);
      assert.equal(reads.length, 5);
      previousFinish(details);
      reads[3].resolve({patient_id: 1, messages: [], tasks: []});
      await switching.ready;
      assert.ok(panel.querySelector(".sheet-loading"));
      finish(details);
      reads[4].resolve({patient_id: 1, messages: [], tasks: []});
      await update;
      await tick();
      assert.equal(panel.querySelector(".sheet-loading"), null);
      assert.ok(panel.querySelector(".sheet-related"));
      progress.checkConsent(panel, 4);
      const sheets = progress.requested("hc/sheet");
      const target = {patient: 1, scope: "mine", actor: 1};
      for (const [part, count] of [["overview", 8], ["details", 9]]) {
        assert.deepEqual(sheets.filter(call => call.params.part === part).map(call => call.params),
          [...Array(count - 1).fill({...target, part}), {...target, part, actor: 2}]);
      }
      assert.deepEqual(sheets.filter(call => !call.params.part).map(call => call.params), [target]);
      assert.deepEqual(progress.requested("hc/patient-collab").map(call => call.params),
        [...Array(4).fill({patient: 1, actor: 1}), {patient: 1, actor: 2}]);
      assert.deepEqual(progress.calls.filter(call => call.outcome !== "ok").map(call => [call.kind, call.outcome]),
        [["hc/sheet", "Error"], ["hc/patient-collab", "Error"], ["hc/patient-collab", "Error"]]);
      assert.equal(progress.calls.length, 18 + 5 + 4);
    } finally {
      sandbox.startNotificationCenter = start;
      select.value = selected;
    }
  } finally {
    run("stopPatientReads()");
    sandbox.AbortController = previousController;
    sandbox.api = prev;
    Object.assign(home, old);
  }
}
// A chart asked for under one operator is not drawn for the next: while it is still loading, choosing another reads it
// again at once, and nothing waits for the earlier answer.
async function checkPatientLoadOperator(base) {
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view");
  const home = run("hc"), nav = run("hcNav"), select = document.getElementById("hc-actor"), chosen = select.value;
  const saved = {api: sandbox.api, AbortController: sandbox.AbortController, startNotificationCenter: sandbox.startNotificationCenter,
    setTimeout: sandbox.setTimeout};
  const old = Object.fromEntries(["scope", "scopeResolved", "readOnly", "enabled", "actor", "staff", "patient", "mode", "page", "meta"]
    .map(key => [key, home[key]]));
  const {registerView, drawSheet, patientEditor, loadProfileFields} = nav;
  let calls, drawn;
  const next = () => new Promise(setImmediate);
  const opened = () => new Promise(done => setTimeout(done, 60));  // Another patient's read waits out a quick selection.
  const reply = (id, extra = {}) => ({patient: {...base, patient_id: id, version: 2}, mcs: {project_id: null, kind: null, since: null}, history: [], ...extra});
  const charts = () => calls.filter(call => ["hc/patient", "hc/sheet"].includes(call.kind));
  const asked = () => charts().map(({params}) => [params.patient, params.actor ?? null]);
  const answer = async (call, extra) => {call.resolve(reply(call.params.patient, extra)); await next(); await next();};
  const choose = async id => {select.value = id; select.onchange(); await next();};  // Not the read that follows it.
  const start = async (tab, {actor = 1, patient = 1} = {}) => {
    calls = []; drawn = []; home.actor = actor; home.mode = "patients"; select.value = String(actor ?? "");
    run("stopPatientReads()");
    run("showHcPatient")(patient, tab); await next();
    assert.equal(charts().length, 1);
    return {first: charts()[0]};
  };
  const waiting = () => Boolean(home.page.querySelector(".is-loading"));
  try {
    Object.assign(home, {scope: "all", scopeResolved: null, enabled: true, readOnly: false, meta: {...home.meta, modules: []},
      staff: [{staff_id: 1, active: true}, {staff_id: 2, active: true}, {staff_id: 3, active: false}]});
    sandbox.AbortController = AbortController;
    sandbox.startNotificationCenter = () => {};
    sandbox.setTimeout = setTimeout;
    sandbox.api = (kind, params = {}, options = {}) => new Promise((resolve, reject) =>
      calls.push({kind, params: {...params}, signal: options.signal, resolve, reject}));
    const draw = tab => (id, data) => {
      drawn.push([tab, data.patient.patient_id, data.answerFor, home.actor]);
      return document.createElement("div");
    };
    nav.registerView = draw("edit");
    nav.drawSheet = data => {run("hcMain")(draw("sheet")(null, data));};
    nav.loadProfileFields = async () => ({});
    nav.patientEditor = () => {drawn.push(["profile"]); return document.createElement("div");};
    const missed = [];
    const check = async (name, body) => {try {await body();} catch (error) {missed.push(`${name}: ${error.message} ${JSON.stringify([asked(), drawn])}`);}};

    for (const tab of ["edit", "sheet"]) {
      await check(`${tab} 交代`, async () => {
        const {first} = await start(tab);
        await choose("2");
        assert.deepEqual(asked(), [[1, 1], [1, 2]]);
        assert.ok(first.signal.aborted, "the earlier read is stopped");
        // The earlier answer has not come, and is not waited for.
        await answer(charts()[1], {answerFor: 2});
        assert.deepEqual(drawn, [[tab, 1, 2, 2]]);
        assert.equal(waiting(), false);
        await answer(first, {answerFor: 1});
        assert.equal(drawn.length, 1);
      });
      await check(`${tab} A→B→A`, async () => {
        const {first} = await start(tab);
        await choose("2"); await choose("1");
        assert.deepEqual(asked(), [[1, 1], [1, 2], [1, 1]]);
        await answer(charts()[1], {answerFor: 2}); await answer(first, {answerFor: 1});
        assert.deepEqual(drawn, []);
        assert.equal(waiting(), true);
        await answer(charts()[2], {answerFor: 1});
        assert.deepEqual(drawn, [[tab, 1, 1, 1]]);
        assert.equal(waiting(), false);
      });
      await check(`${tab} 失敗`, async () => {
        const {first} = await start(tab);
        await choose("2");
        first.reject(new Error("合成の遅れた失敗")); await next();
        assert.doesNotMatch(content(panel), /読み込めませんでした/);
        charts()[1].reject(new Error("合成の失敗")); await next(); await next();
        assert.match(content(panel), /読み込めませんでした/);
        assert.equal(waiting(), false);
        button(panel, "もう一度読み込む").onclick(); await next();
        assert.deepEqual(asked().at(-1), [1, 2]);
        await answer(charts().at(-1), {answerFor: 2});
        assert.deepEqual(drawn, [[tab, 1, 2, 2]]);
      });
      await check(`${tab} 別患者`, async () => {
        const {first} = await start(tab);
        await choose("2");
        run("showHcPatient")(2, tab); await opened();
        assert.deepEqual(asked(), [[1, 1], [1, 2], [2, 2]]);
        await answer(charts()[2], {answerFor: 2}); await answer(charts()[1], {answerFor: 2}); await answer(first, {answerFor: 1});
        assert.deepEqual(drawn, [[tab, 2, 2, 2]]);
        await choose("1");
        assert.equal(asked().filter(([patient]) => patient === 1).length, 2, "the chart that was left is not read again");
      });
      await check(`${tab} 職員未選択から`, async () => {
        const {first} = await start(tab, {actor: null});
        await choose("2");
        assert.deepEqual(asked(), [[1, null], [1, 2]]);
        await answer(charts()[1], {answerFor: 2}); await answer(first, {answerFor: null});
        assert.deepEqual(drawn, [[tab, 1, 2, 2]]);
      });
      // Nothing changes hands: the read that is running is the one that is drawn.
      await check(`${tab} 交代なし`, async () => {
        for (const id of ["1", "3"]) {
          const {first} = await start(tab);
          await choose(id);
          assert.equal(home.actor, 1);
          assert.equal(first.signal.aborted, false);
          await answer(first, {answerFor: 1});
          assert.deepEqual(drawn, [[tab, 1, 1, 1]]);
          assert.deepEqual(asked(), [[1, 1]]);
        }
      });
    }
    await check("訪問・業務", async () => {
      await start("visits");
      await choose("2");
      assert.deepEqual(asked(), [[1, 1], [1, 2]]);
    });
    await check("職員を未選択に戻す", async () => {
      const {first} = await start("edit");
      await choose("");
      assert.deepEqual(asked(), [[1, 1], [1, null]]);
      await answer(first, {answerFor: 1}); await answer(charts()[1], {answerFor: null});
      assert.deepEqual(drawn, [["edit", 1, null, null]]);
    });
    // The list inside a card that a work row asked for is still the place that opens.
    await check("業務から開いた子の一覧", async () => {
      home.meta = {...home.meta, modules: [{name: "synthetic"}]};
      home.modules.synthetic = {registerParents: {child: "parent"}, registerWork: ["parent"]};
      const card = document.createElement("section"), panel = document.createElement("details");
      card.dataset.registerSection = "parent"; panel.dataset.registerChild = "child";
      panel.append(document.createElement("summary")); card.append(panel);
      const view = nav.registerView;
      nav.registerView = (...args) => {const root = view(...args); root.append(card); return root;};
      try {
        calls = []; drawn = []; home.actor = 1; select.value = "1";
        run("stopPatientReads()");
        run("showHcPatient")(1, "edit", "child", null, null, {patient: 1, current: () => home.actor === 1}); await next();
        select.value = "2";
        const switched = select.onchange(); await next();
        assert.deepEqual(asked(), [[1, 1], [1, 2]]);
        await answer(charts()[1], {answerFor: 2}); await switched;
        assert.deepEqual(drawn, [["edit", 1, 2, 2]]);
        assert.equal(panel.open, true);
      } finally {
        nav.registerView = view;
        delete home.modules.synthetic;
        home.meta = {...home.meta, modules: []};
      }
    });
    // An open sheet that reads itself again is not a loading page.
    await check("表示中の再読込", async () => {
      const {first} = await start("sheet");
      await answer(first, {answerFor: 1});
      const again = () => {}, turn = Object.assign(() => true, {reloadForActor() {}});
      home.page.reloadForActor = again;
      run("drawPatient")(1, "sheet", turn, "", null, true); await next();
      assert.equal(home.page.reloadForActor, again);
      assert.equal(Boolean(home.page.loadsForActor), false);
    });
    // Input in progress is asked about first; staying keeps the read and the operator.
    await check("確認中", async () => {
      const {first} = await start("edit");
      const leave = sandbox.leaveEditors; let proceed;
      sandbox.leaveEditors = (_root, change) => {proceed = change;};
      try {
        await choose("2");
        assert.equal(home.actor, 1);
        assert.equal(String(select.value), "1");
        assert.deepEqual(asked(), [[1, 1]]);
        assert.equal(first.signal.aborted, false);
        proceed(); await next();
        assert.deepEqual(asked(), [[1, 1], [1, 2]]);
      } finally {sandbox.leaveEditors = leave;}
    });
    // This answer does not depend on the operator.
    await check("職員によらない画面", async () => {
      const {first} = await start("profile");
      await choose("2");
      assert.deepEqual(asked(), [[1, null]]);
      assert.equal(first.signal.aborted, false);
    });
    await check("別画面", async () => {
      const {first} = await start("edit");
      run("hcScreen")(); run("hcMain")(document.createElement("div")); home.mode = "facilities";
      await choose("2"); await answer(first, {answerFor: 1});
      assert.deepEqual(asked(), [[1, 1]]);
      assert.deepEqual(drawn, []);
    });
    assert.deepEqual(missed, []);
  } finally {
    run("stopPatientReads()");
    Object.assign(sandbox, saved);
    Object.assign(nav, {registerView, drawSheet, patientEditor, loadProfileFields});
    Object.assign(home, old);
    select.value = chosen;
  }
}
// A re-read of an open sheet keeps it until the new one has arrived: offline it is all the reader has.
async function checkSheetReread(base) {
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view");
  const home = run("hc"), connection = run("connection"), state = run("state"), generation = state.generation;
  const prev = sandbox.api, pending = run("pendingSnapshotGeneration");
  // A successful generation probe also clears the update banner on this shared page.
  const saved = [[sandbox, "AbortController"], [sandbox, "AbortSignal"], [document, "querySelector"],
    [document.getElementById("snapshot-update"), "hidden"], [document.getElementById("refresh-label"), "hidden"],
    [document.getElementById("refresh"), "title"]].map(([owner, key]) => [owner, key, Object.getOwnPropertyDescriptor(owner, key)]);
  const old = {scope: home.scope, scopeResolved: home.scopeResolved, readOnly: home.readOnly, enabled: home.enabled,
    actor: home.actor, resident: home.resident};
  const network = {lost: connection.lost, missedRead: connection.missedRead};
  const sheet = note => ({patient: {...base, caution_note: note, version: 2, conditions: [], keypersons: []},
    mcs: {project_id: null, kind: null, since: null}, profile_sections: [], sheet_revision: "61:2026-12-20", team: [],
    next_visits: [], recent_visits: [], professionals: [], files: [], modules: {}});
  let answer = sheet("合成の注意"), finish = null, reads = 0;
  const failWith = fields => () => Promise.reject(Object.assign(new Error("合成の失敗"), fields));
  try {
    Object.assign(home, {actor: 1, scope: "mine", scopeResolved: {patients: [1], projects: [11]}, enabled: true, readOnly: true});
    connection.lost = false;
    document.querySelector = () => null;
    const reread = sheetReads(async kind => {
      if (kind === "generation") return null; // No change since the supplied ETag.
      assert.equal(kind, "hc/sheet");
      ++reads;
      return typeof answer === "function" ? answer() : answer;
    });
    Object.assign(sandbox, {api: reread.api, AbortController, AbortSignal});
    assert.equal(run("generationCheckRunning"), null);
    home.resident = false;
    state.generation = null;
    await run("checkSnapshotGeneration()");
    assert.deepEqual(reread.calls, [], "no probe without a resident session or a generation");
    home.resident = old.resident;
    state.generation = "open-sheet";
    const probes = () => reread.requested("generation").length;
    const stamp = () => panel.querySelector(".sheet-stamp"), automatic = () => stamp().reread({automatic: true});
    await run('showHcPatient(1, "sheet")'); await settle();
    reread.checkConsent(panel, 1);
    assert.equal(probes(), 0);
    assert.equal(run("sheetInUse()"), false);
    for (const failure of [{code: "connection_failed"}, {name: "TimeoutError"}, {status: 502}]) {
      answer = failWith(failure);
      await automatic(); await settle();
      assert.match(content(panel), /合成の注意/, "a failed re-read leaves the sheet");
      assert.match(content(stamp()), /時点の内容[\s\S]*更新できませんでした/);
    }
    await button(stamp(), "更新する").onclick(); await settle();
    assert.match(content(panel), /合成の注意/, "so does the reader's own re-read");
    assert.equal(probes(), 4);
    connection.lost = true; reads = 0;
    await automatic();
    assert.equal(reads, 0, "nothing is asked while the connection is lost");
    assert.equal(probes(), 4, "the offline attempt adds no probe");
    assert.equal(connection.missedRead, true, "the reconnect reads the screen instead");
    connection.lost = false;
    answer = () => new Promise(resolve => {finish = resolve;});
    const waiting = automatic(); await tick();
    assert.match(content(panel), /合成の注意/);
    finish(sheet("新しい注意")); await waiting; await settle();
    assert.match(content(panel), /新しい注意/);
    assert.doesNotMatch(content(panel), /合成の注意|更新できませんでした/);
    reread.checkConsent(panel, 2);
    assert.equal(probes(), 5);
    // Reading on past the first page of the MCS records holds the automatic re-read, not the reader's own.
    const link = {project_id: 11, since: 123, kind: "patient_room"}, brief = run('el("div")');
    const paged = {title: "変化", key: "changes", items: [{text: "合成の変化"}], page: 0, pages: 2};
    const rendered = {since: 123, snapshot: {generation_id: "a"}};
    let known = true;
    const granted = home.scopeResolved;
    home.scopeResolved = {patients: [], projects: []};
    reads = 0;
    await automatic();
    assert.equal(reads, 0, "a sheet created under another scope cannot fetch the patient");
    assert.equal(probes(), 5);
    home.scopeResolved = granted;
    const sheetApi = sandbox.api, pages = [];
    sandbox.api = async (kind, params, options) => {
      if (kind !== "hc/sheet-brief") return sheetApi(kind, params, options);
      pages.push(structuredClone(params));
      return known && {patient_id: 1, mcs: link, data: {...rendered, section: params.section, panel: {...paged, page: params.page}}};
    };
    home.page.append(brief);
    await run("sheetBrief")(brief, link, () => true, 1, {project: 11, result: Promise.resolve(
      {patient_id: 1, mcs: link, data: {...rendered, sections: [paged]}})});
    assert.equal(run("sheetInUse()"), false, "the first page does not hold it");
    reads = 0;
    answer = sheet("手動で更新した注意");
    await button(brief, "次のページ").onclick();
    assert.match(content(brief), /2 \/ 2/);
    await automatic(); await settle();
    assert.equal(reads, 0, "the page being read stays");
    assert.equal(probes(), 5);
    assert.match(content(panel), /2 \/ 2/);
    await button(brief, "前のページ").onclick();
    assert.equal(run("sheetInUse()"), false);
    known = false;
    await button(brief, "次のページ").onclick();
    assert.match(content(brief), /続きを確認できません/);
    assert.equal(run("sheetInUse()"), false, "a page that could not be read holds nothing");
    known = true;
    await run("sheetBrief")(brief, link, () => true, 1, {project: 11, result: Promise.resolve(
      {patient_id: 1, mcs: link, data: {...rendered, sections: [paged]}})});
    await button(stamp(), "更新する").onclick(); await settle();
    assert.equal(reads, 1);
    assert.equal(probes(), 6);
    reread.checkConsent(panel, 3);
    assert.match(content(panel), /手動で更新した注意/);
    const target = {patient: 1, actor: 1, scope: "mine"};
    assert.deepEqual(pages, [1, 0, 1].map(page => ({...target, section: "changes", project: 11, page})));
    // So does an open visit history, until the reader's own re-read closes it.
    reads = 0;
    const history = [];
    sandbox.api = async (kind, params, options) => {
      if (kind !== "hc/history/patient") return sheetApi(kind, params, options);
      history.push(structuredClone(params));
      return {items: [{id: 1, kind_label: "訪問予定の追加", entity_id: 5, at: 1, actor: "合成職員", fields: []}],
        more: false, through: 1};
    };
    await home.page.querySelectorAll("button").find(node => /履歴を読む/.test(content(node))).onclick(); await settle();
    assert.equal(run("sheetInUse()"), true);
    await automatic(); await settle();
    assert.equal(reads, 0, "the history being read stays");
    assert.equal(probes(), 6);
    assert.ok(home.page.querySelector(".visit-changes"));
    await button(stamp(), "更新する").onclick(); await settle();
    assert.equal(reads, 1);
    assert.equal(probes(), 7);
    reread.checkConsent(panel, 4);
    assert.equal(home.page.querySelector(".visit-changes"), null);
    answer = failWith({code: "project_not_allowed", status: 403});
    await automatic(); await settle();
    assert.equal(home.patient, null);
    assert.doesNotMatch(content(panel), /手動で更新した注意/, "a refusal still takes the sheet away");
    assert.equal(reads, 2);
    assert.equal(probes(), 8);
    assert.deepEqual(history, [{patient: 1}]);
    const sheets = reread.requested("hc/sheet");
    assert.deepEqual(sheets.map(call => call.params),
      [{...target, part: "overview"}, {...target, part: "details"}, ...Array(8).fill(target)]);
    assert.deepEqual(sheets.map(call => call.outcome),
      ["ok", "ok", "connection_failed", "TimeoutError", 502, 502, "ok", "ok", "ok", "project_not_allowed"]);
    assert.ok(sheets.every(call => call.signal instanceof AbortSignal));
    for (const probe of reread.requested("generation")) {
      assert.deepEqual(probe.params, {});
      assert.equal(probe.validator, '"open-sheet"');
      assert.equal(probe.onEtag, "function");
      assert.ok(probe.signal instanceof AbortSignal);
      assert.equal(probe.outcome, "ok");
    }
    assert.equal(reread.calls.length, 10 + 4 + 8);
  } finally {
    run("stopPatientReads()");
    state.generation = generation;
    run("previous => {pendingSnapshotGeneration = previous;}")(pending);
    sandbox.api = prev;
    for (const [owner, key, descriptor] of saved) {
      if (descriptor) Object.defineProperty(owner, key, descriptor);
      else delete owner[key];
    }
    Object.assign(home, old);
    Object.assign(connection, network);
  }
}
async function checkChartTabSwitch(patient) {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = {api: sandbox.api, AbortController: sandbox.AbortController};
  const bar = byId("heading-actions"), timeline = byId("timeline"), mcs = {project_id: 101};
  let late, signal, result = 1;
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = (kind, params, options) => {
      if (kind === "hc/sheet") return new Promise(resolve => {late = resolve; signal = options.signal;});
      if (kind === "hc/sheet-brief") return Promise.resolve(null);
      assert.equal(kind, "hc/sheet-timeline");
      const row = {project_id: 101, message_id: result, body_text: "合成の投稿 " + result, body_state: "full"};
      return Promise.resolve({patient, mcs, timeline: {...mcs, items: [row]}});
    };
    await run('showHcPatient(1, "timeline")');
    assert.equal(bar.querySelector("h2").textContent, "MCS投稿");
    assert.equal(bar.querySelectorAll("button").length, 1, "a work screen leads back to the patient");
    const back = button(bar, "患者情報へ戻る");
    back.focus();
    const waiting = back.onclick();
    const entries = bar.firstElementChild;
    assert.deepEqual(entries.querySelectorAll("button").map(node => node.textContent), ["MCS投稿", "訪問・業務", "登録内容"],
      "the verified room keeps its entry while the patient's records are read");
    assert.equal(entries.querySelector("[role=tab], [aria-selected]"), null);
    assert.equal(document.activeElement, byId("patient-name"), "focus stays with the patient during a slow read");
    assert.equal(timeline.children.length, 0);
    assert.equal(button(byId("patient-chips"), "投稿を検索"), null);
    assert.equal(signal.aborted, false);
    result = 2;
    const posts = button(entries, "MCS投稿");
    posts.focus();
    const newer = posts.onclick();
    const place = bar.firstElementChild, title = bar.querySelector("h2");
    assert.equal(document.activeElement, title);
    assert.ok(signal.aborted, "opening work cancels the previous patient read");
    await newer;
    // A response may have won the race with abort. It still cannot redraw or refocus.
    late({patient: {...patient, name: "古い合成名"}}); await waiting;
    assert.equal(bar.firstElementChild, place, "a slow read does not replace the heading");
    assert.equal(document.activeElement, title);
    assert.equal(title.textContent, "MCS投稿");
    assert.match(content(timeline), /合成の投稿 2/);
    assert.doesNotMatch(content(byId("patient-name")), /古い合成名/);
    run("patientHeading")(patient, "sheet", 101);
    assert.ok(button(bar, "MCS投稿"));
    run("patientHeading")(patient, "sheet", null);
    assert.equal(button(bar, "MCS投稿"), null, "losing a room removes its entry");
    const changed = run('showHcPatient(2, "sheet")');
    assert.equal(bar.children.length, 0, "a different patient cannot inherit the previous entries");
    assert.doesNotMatch(content(byId("patient-name")), /合成 花子/);
    byId("patients-toggle").click();
    byId("patient-search").focus();
    late({patient}); await changed;
    assert.ok(byId("panel-view").querySelector(".read-problem"));
    assert.equal(byId("sidebar")["aria-modal"], "true", "a late result must not dismiss a newer search");
    assert.equal(document.activeElement, byId("patient-search"));
    run("hcScreen()");
    assert.equal(byId("sidebar")["aria-modal"], undefined, "navigation still dismisses the drawer");
  } finally {
    run("stopPatientReads()");
    Object.assign(sandbox, previous);
  }
}
async function checkSheetPost(patient) {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const room = {project_id: 101, project_ids: [101, 102], patient_name: patient.name};
  const post = {project_id: 102, message_id: 23, posted_at_ts: 1793491230, body_text: "合成の投稿",
    body_state: "full", patient_context: [], stored_replies: 0, reply_count: 1, attachments: []};
  const answer = data => ({patient_id: patient.patient_id, mcs: room, data: {project_id: 102, ...data}});
  const timeline = byId("timeline"), detail = byId("detail-content"), requests = [];
  const previous = run("state.project"), home = run("hc");
  const auth = {resident: home.resident, user: home.user, readOnly: home.readOnly};
  let change = "", unblock;
  sandbox.api = async (kind, params) => {
    assert.equal(params.patient, patient.patient_id);
    if (kind === "hc/sheet-timeline") return {patient, mcs: room, timeline: {...room, items: [post]}};
    assert.equal(kind, "hc/sheet-post");
    assert.equal(params.project, 102, "the original post belongs to the second room");
    requests.push([params.part, params.message]);
    if (params.part === "thread") return answer({items: [
      {...post, message_id: 27, parent_id: 23, body_text: "合成の返信", attachments: [{state: "failed", count: 1}]}
    ]});
    if (params.part === "attachments") return answer({items: [
      {attachment_id: 30, message_id: params.message, state: "downloaded", name: "合成の添付.pdf"}
    ]});
    if (params.part === "meds") return answer({panel: {title: "返信の薬剤", items: []}});
    const data = answer({message: {...post, body_text: "照合済みの投稿"}});
    if (change === "patient") data.patient_id++;
    if (change === "room") data.mcs = {project_id: 101, project_ids: [101, 103]};
    if (change === "source") data.data.project_id = 101;
    if (change === "late") await new Promise(resolve => {unblock = resolve;});
    return data;
  };
  try {
    // The same signed-in reader must open the sheet, the reply and its attachment.
    Object.assign(home, {resident: true, user: {staff_id: 7}, readOnly: false});
    await run('showHcPatient(1, "timeline")');
    assert.ok(button(byId("heading-actions"), "患者情報へ戻る"));
    assert.equal(byId("heading-actions").querySelector("h2").textContent, "MCS投稿");
    assert.ok(button(byId("patient-chips"), "患者背景"));
    assert.ok(button(byId("patient-chips"), "投稿を検索"));
    const opener = button(timeline, "詳細・返信");
    opener.focus();
    await opener.onclick();
    assert.deepEqual(requests.splice(0), [["evidence", 23]], "confirmed empty lists need no second request");
    assert.equal(run("state.project"), previous, "keep the current patient view");
    assert.match(content(byId("detail-position")), /MCS ID 102/);
    assert.match(content(detail), /照合済みの投稿/);
    assert.match(content(detail), /未取得の返信があります/);
    assert.match(content(detail), /保存済みの添付はありません/);
    assert.ok(button(detail, "MCSの詳細で開く"));
    run("closeDetail()");
    for (change of ["patient", "room", "source"]) {
      await opener.onclick();
      assert.doesNotMatch(content(detail), /照合済みの投稿/);
      assert.match(content(detail), /投稿を取得できませんでした/);
    }
    assert.deepEqual(requests.splice(0), Array(3).fill(["evidence", 23]));
    change = "";
    post.stored_replies = 1;
    await detail.querySelector(".read-problem").querySelector("button").onclick();
    const reply = detail.querySelector(".thread-reply");
    assert.match(content(reply), /合成の返信/);
    await button(reply, "添付・記録の状態").onclick();
    const href = find(byId("message-info"), item => item.tagName === "a" && item.href.includes("mcs-attachment"))?.href;
    assert.deepEqual(Object.fromEntries(new URLSearchParams(href.split("?")[1])),
      {id: "30", project: "102", patient: String(patient.patient_id), message: "27", projects: "101,102",
        scope: home.scope, chat: "0"});
    assert.match(content(byId("message-info")), /合成の添付.pdf/);
    await button(reply, "この返信の薬剤").onclick();
    assert.match(content(reply), /返信の薬剤/);
    assert.deepEqual(requests.splice(0), [["evidence", 23], ["thread", 23], ["attachments", 27], ["meds", 27]]);
    change = "late";
    const delayed = opener.onclick();
    run("closeDetail()");
    unblock(); await delayed;
    assert.doesNotMatch(content(detail), /照合済みの投稿/);
    assert.deepEqual(requests, [["evidence", 23]], "a closed detail cannot trigger further reads");
    checkPostReference(post, room);
  } finally {Object.assign(home, auth); run("closeDetail()");}
}
function checkPostReference(post, room) {
  const {notifEnabled, openQuickMessageDialog, openQuickTaskDialog} = sandbox;
  const presets = [];
  try {
    sandbox.notifEnabled = () => true;
    sandbox.openQuickMessageDialog = data => presets.push(data);
    sandbox.openQuickTaskDialog = data => presets.push(data);
    for (const control of sandbox.postCollabButtons(post, room).querySelectorAll("button")) control.click();
    assert.deepEqual(presets.map(preset => [preset.projectId, preset.mcsMessageId]), [[102, 23], [102, 23]]);
    for (const preset of presets) {
      const original = preset.source();
      assert.equal(original.open, false);
      assert.equal(original.querySelector(".post-body").textContent, post.body_text);
      assert.ok(preset.defaultTitle.includes("#23") && !preset.defaultTitle.includes(post.body_text));
    }
    const root = {project_id: 703, patient_name: "合成返信先"};
    const response = {...post, project_id: 703, parent_id: 42, patient_name: null};
    const named = sandbox.namedPost(response, root);
    assert.equal(sandbox.patientIdentity(703, sandbox.postPatient(named, room)), "合成返信先　MCS ID 703");
    for (const control of sandbox.postCollabButtons(named, room).querySelectorAll("button")) control.click();
    assert.deepEqual(presets.slice(2).map(preset => preset.patientName), ["合成返信先", "合成返信先"]);
    assert.equal(sandbox.namedPost(response, room), response, "a different room supplies no label");
    assert.equal(sandbox.postPatient(response, room), null, "never substitute a different patient's name");
  } finally {Object.assign(sandbox, {notifEnabled, openQuickMessageDialog, openQuickTaskDialog});}
}
async function checkPatientChannel() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const previous = run("({project: state.project, openPatient: state.openPatient, patients: state.patients})");
  const room = {project_id: 101, project_ids: [101, 102], patient_name: "合成 統合"};
  const post = (id, project) => ({project_id: project, room_kind: project === 101 ? "medical" : "patient",
    message_id: id, posted_at_ts: 1793491200 + id, body_state: "full", body_complete: true,
    body_text: `合成記録 ${id}`, patient_context: []});
  const original = post(23, 102), timeline = byId("timeline"), reads = [];
  run("Object.assign")(run("state"), {project: 101, openPatient: room, patients: [room]});
  try {
    assert.equal(await run("rememberedPatient(102)"), room);
    assert.equal(run("inCurrentChannel(103)"), false);
    assert.equal(run("inCurrentChannel(102)"), true);
    assert.equal(run("sameChannel")({...room, project_ids: [101, 103]}, room), false);
    assert.match(run("patientIdentity(102)"), /合成 統合.*MCS ID 102/);
    const refs = run("boardMessages")({...room}, [{refs: [{project_id: 102, message_id: 23},
      {project_id: 103, message_id: 12}]}]);
    assert.deepEqual(JSON.parse(JSON.stringify(refs)), [[23, 102]]);
    sandbox.api = async (kind, args) => {
      if (kind === "timeline") return {...room, items: [original, post(17, 101)], next_cursor: null};
      reads.push([kind, args.project, args.message]);
      if (kind === "evidence") return {message: original};
      if (kind === "thread") return {items: [{...post(25, 102), parent_id: 23}]};
      return {items: []};
    };
    await run("loadTimeline()");
    assert.match(content(timeline), /医療者側[\s\S]*合成記録 17[\s\S]*患者側[\s\S]*合成記録 23/);
    await run("openPost(102, 23)");
    assert.deepEqual(reads, [["evidence", 102, 23], ["thread", 102, 23], ["attachments", 102, 23]]);
    assert.match(content(byId("detail-position")), /MCS ID 102/);
    assert.match(content(byId("detail-content")), /合成記録 25/);
    await assert.rejects(run("readEvidence(101, 23)"), /指定された患者と投稿/);
    sandbox.api = async () => ({...room, project_ids: [101, 103], items: [post(88, 103)]});
    await run("loadTimeline()");
    assert.doesNotMatch(content(timeline), /合成記録 88/);
    await checkParallelSheetBrief();
  } finally {
    run("closeDetail()");
    Object.assign(run("state"), previous);
  }
}
async function checkParallelSheetBrief() {
  const run = code => vm.runInContext(code, sandbox);
  const box = run('el("div")');
  const link = {project_id: 11, project_ids: [11, 22], since: 123, kind: "patient_room"};
  const card = {title: "前回から変わったこと", key: "changes", items: [{text: "合成 前回からの変化"}], page: 0, pages: 2};
  const data = {sections: [card], since: 123, project_ids: [11, 22], snapshot: {generation_id: "a"}};
  const answer = {patient_id: 3, mcs: link, data};
  const apiCalls = [];
  let generation = "a";
  sandbox.api = async (kind, params) => {
    apiCalls.push([kind, params.patient, params.project, params.section, params.page]);
    return {...answer, data: {snapshot: {generation_id: generation}, project_ids: [11, 22], section: params.section,
      panel: {...card, items: [{text: "合成 続き"}], page: params.page}}};
  };
  const show = (value, current = () => true) => run("sheetBrief")(box, link, current, 3,
    {project: 11, result: Promise.resolve(value)});
  await show(answer);
  assert.deepEqual(apiCalls, [], "consume the overlapping read exactly once");
  assert.match(content(box), /前回の訪問からの変化/);
  assert.match(content(box), /合成 前回からの変化/);
  await button(box, "次のページ").onclick();
  assert.match(content(box), /合成 続き/);
  assert.match(content(box), /前回の訪問からの変化/);
  generation = "b";
  await button(box, "前のページ").onclick();
  assert.match(content(box), /記録の続きを確認できません/);
  assert.deepEqual(apiCalls, [["hc/sheet-brief", 3, 11, "changes", 1], ["hc/sheet-brief", 3, 11, "changes", 0]]);
  for (const invalid of [null, {...answer, patient_id: 4}, {...answer, mcs: {...link, project_ids: [11, 33]}},
    {...answer, mcs: {...link, since: 456}}, {...answer, data: {...data, since: 456}},
    {...answer, data: {...data, project_ids: [11, 33]}}]) {
    await show(invalid);
    assert.match(content(box), /記録を確認できません/);
    assert.doesNotMatch(content(box), /合成 前回からの変化/);
  }
  for (const sections of [[], [{...card, items: null}], [{...card, items: [{project_id: 33, text: "別室の記録"}]}]]) {
    await show({...answer, data: {...data, sections}});
    assert.match(content(box), /記録を確認できません/);
    assert.doesNotMatch(content(box), /別室の記録/);
  }
  for (const panel of [{...card, page: 0}, {...card, page: 1, items: null}]) {
    await show(answer);
    sandbox.api = async () => ({...answer, data: {...data, section: card.key, panel}});
    await button(box, "次のページ").onclick();
    assert.match(content(box), /記録の続きを確認できません/);
  }
  await show(answer, () => false);
  assert.doesNotMatch(content(box), /合成 前回からの変化/);
  const first = {...link, since: null};
  const sections = ["previsit", "changes", "background", "replies"].map(key =>
    ({...card, key, title: key, notes: ["両室とも　解析未完了", ...(key === "replies" ? ["患者側　取得失敗"] : [])]}));
  sections.push({...card, key: "signals", title: "確認", notes: ["判定未確認"]});
  await run("sheetBrief")(box, first, () => true, 3, {project: 11, result: Promise.resolve(
    {...answer, mcs: first, data: {...data, sections, since: null}})});
  assert.match(content(box), /直近7日の変化/);
  assert.doesNotMatch(content(box), /実施済みの訪問がないため/);
  assert.equal(content(box).match(/両室とも　解析未完了/g)?.length, 1);
  assert.match(content(box), /患者側　取得失敗/);
  assert.match(content(box), /判定未確認/);
}
async function checkModulePatientTab() {
  const run = code => vm.runInContext(code, sandbox), main = document.getElementById("panel-view");
  const hc = run("hc"), before = {meta: hc.meta, modules: hc.modules, enabled: hc.enabled, mode: hc.mode};
  const api = sandbox.api, state = run("state"), project = state.project;
  hc.meta = {...hc.meta};
  hc.modules = {...hc.modules};
  try {
    await exerciseModulePatientTab(run, main);
  } finally {
    Object.assign(hc, before);
    sandbox.api = api;
    state.project = project;
  }
}
async function exerciseModulePatientTab(run, main) {
  run(`hc.enabled = true; hc.meta.modules = [{name: "synthetic"}];
       hc.modules.synthetic = {patientTab: {key: "modulex", label: "職種の記録", render: async (patientId, current, data) => {
         const box = el("section", null, "card"); box.append(el("h3", "職種の記録"), el("p", data.patient.name)); return box;
       }}}`);
  sandbox.api = async kind => kind === "hc/patient"
    ? {patient: {patient_id: 1, name: "合成 花子", status: "active"}, mcs: {project_id: null}, team: []}
    : {items: []};
  const patientApi = sandbox.api;
  const actions = document.getElementById("heading-actions");
  sandbox.api = async () => {throw Error("非表示の内部情報");};
  await run('showHcPatient(1, "modulex")');
  assert.doesNotMatch(content(main), /非表示の内部情報|合成 花子/);
  const retry = main.querySelector(".read-problem").querySelector("button");
  assert.equal(retry.textContent, "もう一度読み込む");
  sandbox.api = async (kind, values) => {
    if (kind === "hc/patient") assert.equal(values.patient, 1);
    return patientApi(kind);
  };
  await retry.onclick(); await settle();
  assert.ok(actions && content(actions).includes("職種の記録"), "an enabled module can add a patient tab");
  assert.match(content(main), /職種の記録[\s\S]*合成 花子/);
  run('hc.mode = "modulex"');
  sandbox.api = async () => ({patient: {patient_id: 2, name: "別の合成患者", status: "active"}});
  await run("showHcPatient(1)");
  assert.doesNotMatch(content(main), /別の合成患者|合成 花子/);
  assert.equal(run("hc.patientIdentity"), null);
  assert.ok(main.querySelector(".read-problem"));
  sandbox.api = patientApi;
  await run("showHcPatient(1)"); await settle();
  const view = run("hc.view");
  await retry.onclick();
  assert.equal(run("hc.view"), view, "a previous error cannot reopen a tab");
  assert.match(content(main), /職種の記録[\s\S]*合成 花子/);
  assert.equal(actions.querySelector("h2").textContent, "職種の記録");
}
// Each way into a patient's work, with or without a room, an occupation module and permission to write.
async function checkPatientRoutes(patient) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), bar = document.getElementById("heading-actions");
  const before = {...home}, api = sandbox.api, reads = [];
  const entries = () => bar.querySelectorAll("button").map(node => node.textContent);
  const module = {key: "synthetic.work", label: "職種の記録", render: () => sandbox.el("section", "職種の本文")};
  const room = {project_id: 101}, work = {patient: 1, visit: 30, prescription: 23, section: "records", current: () => true};
  try {
    sandbox.api = async (kind, params) => {
      reads.push([kind, {...params}]);
      if (kind === "hc/sheet-timeline") return {patient, mcs: room, timeline: {...room, items: []}};
      if (kind === "hc/patient") return {patient, mcs: room, team: []};
      throw Error("合成の取得失敗");
    };
    Object.assign(home, {mode: "patients", patientView: "unified", enabled: true, readOnly: false,
      meta: {...home.meta, modules: [{name: "synthetic"}]}, modules: {synthetic: {patientTab: module}}});
    for (const readOnly of [false, true]) {
      home.readOnly = readOnly;
      for (const [label, route, flag] of [["MCS投稿", "hc/sheet-timeline"], ["訪問・業務", "hc/patient", "visits"],
        ["登録内容", "hc/patient", "register"], ["職種の記録", "hc/patient"]]) {
        await sandbox.showHcPatient(1, "timeline", "", null, null, work);
        await button(bar, "患者情報へ戻る").onclick();
        // The patient's own record could not be read. Every other kind of work is still one press away.
        assert.deepEqual(entries(), ["MCS投稿", "訪問・業務", "登録内容", "職種の記録"]);
        reads.length = 0;
        await button(bar, label).onclick();
        const [kind, params] = reads[0];
        assert.deepEqual([kind, params.patient], [route, 1]);
        if (flag) assert.equal(params[flag], "1");
        assert.equal(bar.querySelector("h2").textContent, label);
        const {visit, prescription, section} = home.patientTurn.workTarget;
        assert.deepEqual([visit, prescription, section], [30, 23, ""], "the selected work follows the reader");
      }
    }
    // Until a room is verified, the posts do not name the screen.
    run("showChartTurn")(1, run("hcTurn")(), null);
    bar.replaceChildren();
    const unverified = sandbox.showHcPatient(1, "timeline");
    assert.equal(bar.querySelector("h2"), null);
    await unverified;
    assert.equal(bar.querySelector("h2").textContent, "MCS投稿");
    run("showChartTurn")(1, run("hcTurn")(), 101);
    const verified = sandbox.showHcPatient(1, "timeline");
    assert.equal(bar.querySelector("h2").textContent, "MCS投稿", "a verified room keeps its heading while reading");
    await verified;
    home.modules = {};
    run("patientHeading")(patient, "sheet", null);
    assert.deepEqual(entries(), ["訪問・業務", "登録内容"], "no room and no module add no entry");
    // A screen that belongs to the occupation opens there and keeps its own way in.
    Object.assign(home, {mode: module.key, modules: {synthetic: {patientTab: module}}});
    await sandbox.showHcPatient(1);
    assert.equal(bar.querySelector("h2").textContent, "職種の記録");
    await button(bar, "患者情報へ戻る").onclick();
    assert.equal(home.mode, module.key, "leaving the record does not move a draft to another screen");
    assert.equal(entries()[0], "職種の記録");
    // Another operator never inherits the work or the heading of the previous one.
    await sandbox.showHcPatient(1, "visits", "", null, null, work);
    home.actor = 99;
    const switched = sandbox.showHcPatient(1, "visits");
    assert.equal(bar.children.length, 0);
    await switched;
    assert.equal(home.patientTurn.workTarget, undefined);
  } finally {
    run("stopPatientReads()");
    sandbox.api = api;
    Object.assign(home, before);
  }
}
// The sheet's entries lead into the room and back. Neither trip may leave the keyboard on the page itself.
async function checkRoomTripFocus(patient) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), state = run("state"), byId = id => document.getElementById(id);
  const before = {...home}, query = document.querySelector, old = {sections: state.sections, panel: state.panel, query: state.query};
  const names = ["api", "loadPatientContext", "loadSideStatus", "loadCounts", "refreshNavBadges", "loadMain"], stubs = Object.fromEntries(names.map(key => [key, sandbox[key]]));
  const room = {project_id: 101}, mcs = {...room, kind: "patient_room"}, chart = {...patient, version: 2, conditions: [], keypersons: []};
  const entry = key => home.page.querySelector(`[data-view="${key}"]`);
  // The stub page keeps focus on a node that is gone. A browser moves it to the body.
  const press = (node, during = () => {}) => {
    node.focus();
    const done = node.onclick();
    document.activeElement = document.body;
    during();
    return done ?? settle();
  };
  const on = (node, why) => assert.ok(document.activeElement === node, why);
  // A narrow page scrolls as a whole. Its bar is pinned only after the record was placed below the name, as on a phone.
  const main = byId("timeline-panel"), head = byId("page-head"), bar = byId("view-bar"), shell = run("shell");
  const geometry = {scroller: sandbox.scroller, style: sandbox.getComputedStyle, fit: shell.fitReadingArea, reading: sandbox.focusReadingStart,
    pinned: bar.classList.contains("pinned"), height: bar.offsetHeight};
  const narrow = {scrollTop: 300, clientHeight: 800}, moved = [];
  try {
    sandbox.scroller = () => narrow;
    sandbox.getComputedStyle = () => ({});
    head.getBoundingClientRect = () => ({top: 0, bottom: 116, height: 116});
    main.getBoundingClientRect = () => ({top: 416 - narrow.scrollTop});
    bar.offsetHeight = 49;
    shell.fitReadingArea = () => bar.classList.add("pinned");
    sandbox.focusReadingStart = (...args) => {moved.push(args[0]); return geometry.reading(...args);};
    document.querySelector = () => null;
    for (const name of names.slice(1)) sandbox[name] = async () => {};
    // checkOpenMcsPatientSelection stubs loadMain for later checks. The record itself is read as on the page.
    sandbox.loadMain = () => {
      byId("panel-view").hidden = !state.panel;
      return state.panel ? sandbox.loadPanel() : undefined;
    };
    sandbox.api = async (kind, params) => {
      if (kind === "patients") return {items: [{...room, heading: "合成 花子", message_count: 1}], next_cursor: null};
      if (kind === "hc/sheet-timeline") return {patient: chart, mcs, timeline: {...room, items: []}};
      if (kind === "panel") return {...room, state_item: params.state_item, panel: {title: "患者の状態", items: [], page: 0, pages: 1}};
      // The entries come with the second of the two reads.
      if (kind === "hc/sheet" && params.part !== "overview") await settle();
      if (kind === "hc/sheet") return {patient: chart, mcs, sheet_revision: "61:2026-12-20", ...(params.part === "overview" ? {profile_sections: []} :
        {team: [], next_visits: [], recent_visits: [], professionals: [], files: [], modules: {}})};
      throw Error("合成の取得失敗");
    };
    Object.assign(state, {sections: [["", "タイムライン"], ["states", "患者の状態"]], query: ""});
    Object.assign(home, {mode: "patients", patientView: "unified", enabled: true, readOnly: true, scope: "all", previsitPlace: null});
    for (const [key, arrived] of [["states", () => byId("panel-view").querySelector("h2")], ["", () => byId("patient-name")]]) {
      await sandbox.showHcPatient(1, "sheet");
      bar.classList.remove("pinned");
      moved.length = 0;
      await press(entry(key));
      await settle();
      assert.equal(state.project, 101);
      on(arrived(), `the room opened by "${key}" starts at its heading`);
      if (key) assert.equal(main.getBoundingClientRect().top, 116 + 49, "the record starts below the pinned bar");
      else assert.equal(moved.length, 0, "the name is always in view, so the posts stay where they are");
      await press(button(byId("heading-actions"), "患者情報へ戻る"));
      await settle();
      assert.equal(home.patient, 1);
      assert.ok(entry(key));
      on(entry(key), `back at the entry "${key}"`);
    }
    // A move that was refused, as from an unsaved editor, keeps the button that was pressed.
    const nav = run("hcNav"), setScreen = nav.setScreen, kept = entry("states");
    nav.setScreen = async () => false;
    try {
      kept.focus();
      await kept.onclick();
      on(kept, "nothing was opened");
    } finally {nav.setScreen = setScreen;}
    // A reader who moved on while the room was read is left where they are.
    await press(entry("states"), () => {
      for (const handler of [...listeners.pointerdown]) handler({type: "pointerdown", target: byId("patient-search")});
      byId("patient-search").focus();
    });
    on(byId("patient-search"));
  } finally {
    run("stopPatientReads()");
    byId("panel-view").replaceChildren();
    sandbox.scroller = geometry.scroller;
    if (geometry.style) sandbox.getComputedStyle = geometry.style; else delete sandbox.getComputedStyle;
    shell.fitReadingArea = geometry.fit;
    sandbox.focusReadingStart = geometry.reading;
    bar.offsetHeight = geometry.height;
    bar.classList.toggle("pinned", geometry.pinned);
    delete head.getBoundingClientRect;
    delete main.getBoundingClientRect;
    document.querySelector = query;
    Object.assign(sandbox, stubs);
    Object.assign(home, before);
    Object.assign(state, old);
    document.activeElement = document.body;
  }
}
// The selected visit and prescription also pass through a patient sheet that was read and drawn.
async function checkPatientRoutesThroughSheet(patient) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), bar = document.getElementById("heading-actions");
  const before = {...home}, api = sandbox.api, query = document.querySelector, reads = [];
  const room = {project_id: 101}, chart = {...patient, version: 2, conditions: [], keypersons: []};
  const module = {key: "synthetic.work", label: "職種の記録", render: () => sandbox.el("section", "職種の本文")};
  const work = {patient: 1, visit: 30, prescription: 23, section: "records", current: () => true};
  const selected = () => {
    const {visit, prescription, section} = home.patientTurn.workTarget || {};
    return [visit, prescription, section];
  };
  try {
    document.querySelector = () => null;
    sandbox.api = async (kind, params) => {
      reads.push([kind, {...params}]);
      if (kind === "hc/sheet-timeline") return {patient: chart, mcs: room, timeline: {...room, items: []}};
      if (kind === "hc/patient") return {patient: chart, mcs: room, team: []};
      if (kind === "hc/sheet") return {patient: chart, mcs: room, sheet_revision: "61:2026-12-20",
        ...(params.part === "overview" ? {profile_sections: []} :
          {team: [], next_visits: [], recent_visits: [], professionals: [], files: [], modules: {}})};
      throw Error("合成の取得失敗");
    };
    Object.assign(home, {mode: "patients", patientView: "unified", enabled: true, readOnly: false,
      meta: {...home.meta, modules: [{name: "synthetic"}]}, modules: {synthetic: {patientTab: module}}});
    const fromHeading = label => button(bar, label), fromCard = label => button(home.page.querySelector(".sheet-overview"), label);
    for (const [label, entry, route] of [["MCS投稿", fromHeading, "hc/sheet-timeline"], ["訪問・業務", fromHeading, "hc/patient"],
      ["登録内容", fromHeading, "hc/patient"], ["職種の記録", fromHeading, "hc/patient"], ["訪問・業務", fromCard, "hc/patient"]]) {
      await sandbox.showHcPatient(1, "timeline", "", null, null, work);
      await button(bar, "患者情報へ戻る").onclick();
      assert.ok(home.page.querySelector(".sheet-related"), "the whole sheet was read");
      assert.deepEqual(selected(), [30, 23, ""], "the sheet keeps the selected work");
      reads.length = 0;
      await entry(label).onclick();
      assert.deepEqual([reads[0][0], reads[0][1].patient], [route, 1]);
      assert.equal(bar.querySelector("h2").textContent, label);
      assert.deepEqual(selected(), [30, 23, ""], `${label} opens with the selected work`);
    }
    // Another operator's sheet starts without it.
    await sandbox.showHcPatient(1, "timeline", "", null, null, work);
    home.actor = 99;
    await sandbox.showHcPatient(1, "sheet");
    assert.ok(home.page.querySelector(".sheet-related"));
    assert.equal(home.patientTurn.workTarget, undefined);
    await fromCard("訪問・業務").onclick();
    assert.equal(home.patientTurn.workTarget, undefined);
  } finally {
    run("stopPatientReads()");
    document.querySelector = query;
    sandbox.api = api;
    Object.assign(home, before);
  }
}
function checkPatientLinks() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const read = query => {
    const {screen, options} = run("hashScreenRequest")(new URLSearchParams(query));
    return [screen, options.view, options.patient, options.project, options.tab, options.month, Boolean(options.invalidTarget)];
  };
  try {
    Object.assign(home, {enabled: true, mode: "patients"});
    for (const [query, expected] of [
      ["screen=patients&patient=4", ["patients", "unified", 4, undefined, undefined, undefined, false]],
      ["patient=4&screen=patients&tab=visits&month=2026-12", ["patients", "unified", 4, undefined, "visits", "2026-12", false]],
      ["screen=patients&patient=4&tab=visits&month=bad", ["patients", "unified", 4, undefined, undefined, undefined, false]],
      ["project=101", ["patients", "mcs", undefined, 101, undefined, undefined, false]],
      ["screen=patients&project=101", ["patients", "mcs", undefined, 101, undefined, undefined, false]],
      ["mode=mcs&project=101", ["patients", "mcs", undefined, 101, undefined, undefined, false]],
      ["screen=patients&patient=4&project=101", ["patients", "mcs", undefined, undefined, undefined, undefined, true]],
      ["item=broken", ["patients", "mcs", undefined, undefined, undefined, undefined, true]],
    ]) assert.deepEqual(read(query), expected, query);
  } finally {Object.assign(home, before);}
}

// Two prescriptions of one day, source, prescriber and length share every word of their heading.
// Only the number and the edition tell which row the reader had open when the sheet is read again.
async function checkSheetRecords() {
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view"), home = run("hc");
  const saved = {api: sandbox.api, query: document.querySelector}, old = {};
  for (const key of ["scope", "scopeResolved", "readOnly", "enabled", "actor", "mode", "patient", "page"]) old[key] = home[key];
  const modules = home.meta.modules, connection = run("connection"), lost = connection.lost;
  const rx = (id, extra = {}) => rxPreviousRecord({prescription_id: id, version: 2, ...extra});
  const patient = {patient_id: 1, name: "合成 花子", kana: "", birth_date: null, status: "active", version: 2, conditions: [], keypersons: []};
  const label = "薬ごとの変更と服用時点を照合";
  let list = [rx(8), rx(7)], sheets = 0, reads = [], details = [];
  const stamp = () => panel.querySelector(".sheet-stamp"), rows = () => panel.querySelectorAll(".rx-record");
  const row = id => rows()[list.findIndex(item => item.prescription_id === id)];
  const medication = node => node.querySelectorAll("details").find(item => content(item.querySelector("summary")) === label);
  const shape = () => rows().map((node, i) => [list[i].prescription_id, Boolean(node.open), Boolean(medication(node)?.open)]);
  const notes = () => panel.querySelectorAll(".state-note").map(content).filter(text => /処方/.test(text));
  // A browser fires toggle for every section that is open when it is drawn, and for each change afterwards.
  const set = async (node, open) => {node.open = open; node.shown = open; await node.ontoggle?.(); await settle();};
  const fire = async () => {
    for (let node; (node = panel.querySelectorAll("details").find(item => Boolean(item.open) !== Boolean(item.shown)));) await set(node, node.open);
  };
  const again = async () => {
    reads = []; details = [];
    await button(stamp(), "更新する").onclick(); await settle(); await fire();
  };
  const arrange = async (...states) => {
    for (const [id, open, child] of states) {
      await set(row(id), true);
      await set(medication(row(id)), child);
      await set(row(id), open);
    }
    assert.deepEqual(states.map(([id]) => shape().find(item => item[0] === id)), states);
  };
  try {
    connection.lost = false;
    document.querySelector = () => null;
    home.meta.modules = [{name: "pharmacy"}];
    Object.assign(home, {actor: 1, scope: "all", scopeResolved: null, enabled: true, readOnly: true});
    sandbox.api = async (kind, params) => {
      if (kind === "hc/sheet") {
        sheets++;
        return {patient, mcs: {project_id: null, kind: null, since: null}, profile_sections: [], sheet_revision: "61:2026-12-20",
          team: [], next_visits: [], recent_visits: [], professionals: [], files: [],
          modules: {pharmacy: {label: "最近の処方", prescriptions: list}}};
      }
      if (kind === "hc/audio-consent") return {patient_id: 1, consent: null, history: [], recording_enabled: false,
        choices: {recipient: {}, recording: {}}};
      if (kind === "hc/pharmacy/prescriptions" && params.part === "medication-changes") {
        reads.push(params.id);
        const item = list.find(one => one.prescription_id === params.id);
        return {patient_id: 1, prescription_id: item.prescription_id, version: item.version, current_version: item.version,
          on: params.on, historical: false, voided: false, events: [], withdrawals: [],
          lines: item.lines.map((line, i) => ({prescription_id: item.prescription_id, version: item.version, position: i + 1, line}))};
      }
      if (kind === "hc/pharmacy/prescriptions") {
        details.push(params.id);
        return {items: [{...list.find(one => one.prescription_id === params.id), three_layer: null}], more: false};
      }
      return {items: []};
    };
    await run('showHcPatient(1, "sheet")'); await settle(); await fire();
    assert.equal(rows().length, 2);

    for (const states of [[[8, true, true], [7, false, false]], [[8, false, false], [7, true, true]]]) {
      list = [rx(8), rx(7)];
      await again();
      await arrange(...states);
      await again();
      assert.deepEqual(shape(), states, "each row keeps its own state");
      assert.deepEqual(reads, [states.find(state => state[2])[0]], "only the open comparison is read again, once");
      // A newer sheet may list them the other way round.
      list = [rx(7), rx(8)];
      await again();
      assert.deepEqual(shape(), [states[1], states[0]]);
      assert.deepEqual(reads, [states.find(state => state[2])[0]]);
      assert.deepEqual(notes(), []);
    }
    assert.match(content(row(8).querySelector("summary")), /処方ID 8・第2版/, "rows that read the same show their numbers");
    assert.match(content(row(7).querySelector("summary")), /処方ID 7・第2版/);

    // A comparison left open inside a closed row costs no read until its row is opened.
    list = [rx(8), rx(7)];
    await again();
    await arrange([8, false, true], [7, false, false]);
    await again();
    assert.deepEqual([reads, details], [[], []], "a closed row reads nothing");
    assert.deepEqual(shape(), [[8, false, false], [7, false, false]]);

    // Another edition is another text: its row says so instead of passing for the one that was open.
    await arrange([8, false, false], [7, true, true]);
    list = [rx(8), rx(7, {version: 3})];
    await again();
    assert.deepEqual(reads, [], "the comparison of the earlier edition is not opened on the new one");
    assert.deepEqual(notes(), ["処方ID 7・第2版は第3版に更新されています。内容を確かめ直してください。"]);
    assert.equal(row(7).previousElementSibling.className, "state-note", "the note stands at the row it is about");
    assert.equal(shape()[0][1], false, "the other row stays as it was");
    await again();
    assert.deepEqual(notes(), [], "it is said once");

    await arrange([8, false, false], [7, true, false]);
    list = [rx(8)];
    await again();
    assert.deepEqual([shape(), reads], [[[8, false, false]], []], "the row that is left is not opened for the one that went");
    assert.deepEqual(notes(), ["開いていた処方ID 7・第3版を、更新後の表示で確認できません。「処方歴を開く」で確かめてください。"]);
    assert.doesNotMatch(content(row(8).querySelector("summary")), /処方ID/, "a heading of its own needs no number");

    // The same number twice, or no number: nothing on the sheet tells the rows apart, so none is chosen.
    for (const wrong of [[rx(7), rx(7)], [rx(7), rx(null)], [rx(7, {version: null}), rx(7, {version: null})]]) {
      list = [rx(8), rx(7)];
      await again();
      await arrange([8, false, false], [7, true, true]);
      list = wrong;
      const first = rows()[1];
      await again();
      assert.notEqual(rows()[1], first);
      if (wrong[1].prescription_id === null) {
        assert.deepEqual(reads, [7]);
        assert.match(content(rows()[1].querySelector("summary")), /処方IDは未取得/);
        await set(rows()[1], true);
        await again();
        assert.match(notes().join(), /処方IDは未取得.*確認できません/);
      } else {
        assert.deepEqual(reads, []);
        assert.equal(notes().length, 1);
        assert.match(notes()[0], /^開いていた処方ID 7・第2版を、更新後の表示で確認できません/);
      }
    }

    // A row made from a paper original compares it by a read of its own, only once the row is opened.
    const paper = {paper_origin: {trace: null}, issued_on: "2026-11-18"};
    list = [rx(8), rx(7, paper)];
    await again();
    assert.deepEqual(details, []);
    await set(row(7), true);
    assert.deepEqual(details, [7]);

    // Another operator starts from the sheet's own defaults, and what the previous one opened is not mentioned.
    list = [rx(8), rx(7)];
    await again();
    await arrange([8, false, false], [7, true, true]);
    const state = run("sheetDetailsState")(panel), before = shape();
    reads = [];
    home.actor = 2;
    await home.page.reloadForActor(); await settle(); await fire();
    assert.notDeepEqual(shape(), before);
    assert.deepEqual([shape().map(item => item[2]), reads, notes()], [[false, false], [], []]);
    assert.equal(state.records.length, 1);
    // The same when the operator changes while the new sheet is being drawn.
    await arrange([8, false, false], [7, true, true]);
    const draw = sandbox.drawPatientData;
    try {
      sandbox.drawPatientData = async (...args) => {await draw(...args); home.actor = 1;};
      await again();
      assert.deepEqual([shape().map(item => item[2]), reads, notes()], [[false, false], [], []]);
    } finally {sandbox.drawPatientData = draw;}
    assert.ok(sheets > 10);
  } finally {
    connection.lost = lost;
    document.querySelector = saved.query;
    sandbox.api = saved.api;
    home.meta.modules = modules;
    run("stopPatientReads()");
    Object.assign(home, old);
  }
}

// The replies below keep the names and shapes homecare_history gives: a visit's own columns arrive under their labels.
const historyField = (field, before, after) => ({field, before, after});
const visitChange = (visit, version, extra = {}) => ({at: 1798700000 + version, kind: "visit.update", kind_label: "予定の変更", actor: "合成 二郎",
  entity_id: visit, version, visit_date: "2026-12-30", start_time: "10:00", fields: [historyField("担当", 2, 1), historyField("staff_name", "合成 二郎", "合成 一郎")], ...extra});
const visitCreated = visit => visitChange(visit, 1, {kind: "visit.create", kind_label: "予定の登録", fields: [
  historyField("終了は翌日", null, null), historyField("登録日時", null, 1798692527.605628), historyField("種類", null, "core.other"),
  historyField("患者", null, 1), historyField("担当", null, 1), historyField("訪問時刻の連絡済み", null, 0), historyField("日付", null, "2026-12-30"),
  historyField("訪問", null, visit)]});
const visitDone = visitChange(1, 4, {visit_date: "2026-12-27", start_time: "14:00", fields: [historyField("終了は翌日", null, 1),
  historyField("実際の終了", null, "00:20"), {field: "結果", changed: true}, historyField("状態", "planned", "done")]});
const visitUndone = visitChange(3, 3, {batches: [{batch_id: 2, kind: "core.revert", kind_label: "取り消し"}]});
const visitMoved = visit => visitChange(visit, 2, {batches: [{batch_id: 9, kind: "core.reassign", kind_label: "振り直し"}]});

async function withPatientHistory(check) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), nav = run("hcNav");
  const saved = {...Object.fromEntries(["api", "hcPost", "setScreen", "reviewAction"].map(key => [key, sandbox[key]])), query: document.querySelector};
  const before = {...home}, {invalidatePatient} = nav;
  const page = document.createElement("div"), h = {run, home, page, reads: [], writes: [], live: true, answers: {}};
  document.body.append(page);
  try {
    document.querySelector = () => null;
    Object.assign(home, {actor: 1, scope: "all", scopeResolved: null, readOnly: false, page});
    for (const name of ["hcPost", "setScreen", "reviewAction"]) sandbox[name] = async (...args) => {h.writes.push([name, ...args]);};
    sandbox.api = async (kind, params = {}) => {
      h.reads.push([kind, {...params}]);
      if (!Object.hasOwn(h.answers, kind)) throw new Error("unexpected " + kind);
      return structuredClone(await h.answers[kind](params));
    };
    page.append(run("historyCard")(1, () => h.live));
    h.box = page.children[0].children[1];
    h.toggle = () => page.querySelectorAll("button").find(node => /履歴を(読む|閉じる)/.test(content(node)));
    h.press = async () => {await h.toggle().onclick(); await settle();};
    h.rows = (root = h.box) => root.querySelector(".visit-changes")?.children.filter(node => node.className === "visit-change") || [];
    h.set = async (node, open = true) => {node.open = open; await node.ontoggle(); await settle(); return node;};
    h.details = (root, start) => root.querySelectorAll("details").find(node => content(node.querySelector("summary")).trim().startsWith(start));
    await check(h);
    assert.deepEqual(h.writes, [], "reading a history saves nothing, moves nowhere and asks nothing");
    assert.ok(!h.reads.some(([kind]) => ["hc/history/day", "hc/visit-batch"].includes(kind)), "no day is read and no withheld value is looked up");
  } finally {
    page.remove(); nav.invalidatePatient = invalidatePatient;
    document.querySelector = saved.query; delete saved.query;
    Object.assign(sandbox, saved);
    for (const key of Object.keys(home)) if (!(key in before)) delete home[key];
    Object.assign(home, before);
  }
}

const PATIENT_HISTORY = "hc/history/patient", VISIT_HISTORY = "hc/history/visit", BATCH_HISTORY = "hc/history/batch";
// What the server stores for itself is no change to read, and the visit's day is never taken for the day of the change.
const checkHistoryWording = () => withPatientHistory(async h => {
  h.answers[PATIENT_HISTORY] = () => ({items: [visitDone, visitCreated(3)], more: false, offset: 50, through: 20});
  await h.press();
  const [done, created] = h.rows();
  const heads = [done, created].map(row => content(row.querySelector("summary")));
  assert.match(heads[0], /訪問予定 (?:2026\/)?12\/27\(日\) 14:00 ・ 訪問番号 1[\s\S]*変更 (?:\d{4}\/)?\d+\/\d+ [\d:]+ ・ 合成 二郎/);
  assert.match(heads[1], /訪問予定 (?:2026\/)?12\/30\(水\) 10:00 ・ 訪問番号 3[\s\S]*登録 (?:\d{4}\/)?\d+\/\d+ [\d:]+ ・ 合成 二郎/);
  await h.set(done); await h.set(created);
  assert.match(content(done), /終了は翌日\s*登録なし → はい/);
  assert.match(content(done), /結果\s*変更あり/);
  assert.doesNotMatch(content(created), /登録日時|1798692527|訪問\s*3(?!\d)(?!.*訪問番号)/s);
  assert.deepEqual(created.querySelectorAll("dt").map(content), ["種類", "患者", "担当", "訪問時刻の連絡済み", "日付"]);
});

// The patient's list mixes visits. From a row the reader follows that visit alone, and the number it returns opens the operation.
const checkHistoryPath = () => withPatientHistory(async h => {
  h.answers[PATIENT_HISTORY] = () => ({items: [visitUndone, visitDone, visitMoved(3)], more: false, offset: 50, through: 20});
  h.answers[VISIT_HISTORY] = ({id}) => ({items: [visitUndone, visitMoved(3), visitCreated(3)].filter(item => item.entity_id === id), more: false, offset: 50});
  h.answers[BATCH_HISTORY] = ({id}) => id === 2 ? {entries: [], kind: "core.revert", kind_label: "取り消し", visits: [3]} :
    {kind: "core.reassign", kind_label: "振り直し", visits: [1, 3], entries: [{at: 1798700000, kind: "visit_batch.apply", kind_label: "その他の操作",
      actor: "合成 一郎", entity_id: 9, fields: [historyField("visit_ids", null, [1, 3])]}]};
  await h.press();
  const [undo, plain] = h.rows();
  for (const row of [undo, plain]) await h.set(row);
  assert.deepEqual(h.reads, [[PATIENT_HISTORY, {patient: 1}]], "opening a change reads nothing more");
  assert.equal(h.details(plain, "まとめ操作"), undefined, "a change without an operation number offers none");
  await h.set(h.details(undo, "まとめ操作　元に戻した変更（操作番号 2）"));
  assert.match(content(undo), /この訪問の1つ前の変更から開けます/);
  const own = h.details(undo, "この訪問の変更履歴");
  assert.ok(own, "the visit's own changes are followed from its row");
  await h.set(own);
  const mine = h.rows(own);
  assert.equal(mine.length, 3);
  assert.ok(mine.every(row => /訪問番号 3(?!\d)/.test(content(row))));
  await h.set(mine[1]);
  assert.equal(h.details(mine[1], "この訪問の変更履歴"), undefined, "the visit's own list does not open itself again");
  await h.set(h.details(mine[1], "まとめ操作　振り直し（操作番号 9）"));
  assert.match(content(mine[1]), /対象の訪問番号\s*1、3（今の表示範囲で2件）[\s\S]*実行[\s\S]*合成 一郎/);
  assert.deepEqual(h.reads.slice(1), [[BATCH_HISTORY, {id: 2}], [VISIT_HISTORY, {id: 3}], [BATCH_HISTORY, {id: 9}]]);
  assert.deepEqual(h.page.querySelectorAll("button, form, input, select").map(node => content(node).trim()), ["履歴を閉じる"], "nothing here undoes or edits");
  // The next operator, or another range, starts from closed panels.
  h.home.actor = 2;
  for (const node of h.page.querySelectorAll(".actor-restricted")) node.refreshActor?.();
  assert.equal(own.open, false);
  assert.equal(h.rows(own).length, 0);
  const count = h.reads.length;
  Object.assign(h.home, {scope: "mine", scopeResolved: {patients: [1], projects: []}});
  await h.set(own);
  assert.equal(h.reads.length, count);
  assert.match(content(own), /表示の条件が変わりました/);
});

// An open history holds the sheet's own re-read back, so the reader can put it away.
const checkHistoryClose = () => withPatientHistory(async h => {
  let answer = {items: [visitDone], more: true, offset: 50, through: 20};
  h.answers[PATIENT_HISTORY] = () => answer;
  assert.equal(h.toggle().getAttribute("aria-expanded"), "false");
  await h.press();
  assert.equal(h.rows().length, 1);
  assert.deepEqual([h.toggle().hidden, h.toggle().getAttribute("aria-expanded"), content(h.toggle()).trim()], [false, "true", "履歴を閉じる"]);
  assert.equal(h.run("sheetInUse()"), true);
  let resolve;
  answer = new Promise(done => {resolve = done;});
  const more = button(h.page, "以前の変更を表示").onclick();
  assert.deepEqual(h.reads.at(-1), [PATIENT_HISTORY, {patient: 1, offset: 1, through: 20}], "the next page follows what was read, up to where the reading began");
  await h.press();
  assert.equal(content(h.box), "");
  assert.equal(h.run("sheetInUse()"), false);
  assert.deepEqual([h.toggle().getAttribute("aria-expanded"), content(h.toggle()).trim()], ["false", "履歴を読む"]);
  resolve({items: [visitCreated(1)], more: false, offset: 100, through: 20});
  await more; await settle();
  assert.equal(content(h.box), "", "a page asked for before closing is dropped");
  // Closed while the first page is on its way, then opened again: only the later answer is shown.
  const slow = [];
  h.answers[PATIENT_HISTORY] = () => new Promise(done => slow.push(done));
  const first = h.toggle().onclick();
  await h.press();
  const second = h.toggle().onclick();
  slow[1]({items: [visitCreated(3)], more: false, offset: 50, through: 21});
  await second; await settle();
  slow[0]({items: [visitDone, visitDone], more: false, offset: 50, through: 20});
  await first; await settle();
  assert.deepEqual(h.rows().map(row => /訪問番号 3/.test(content(row))), [true]);
  await h.press();
  h.answers[PATIENT_HISTORY] = () => ({items: [], more: false, offset: 0});
  await h.press();
  assert.match(content(h.page), /変更履歴はまだありません/);
  // A refusal takes the chart away even when its history was closed meanwhile.
  let gone = 0;
  h.run("hcNav").invalidatePatient = () => {++gone;};
  h.answers[PATIENT_HISTORY] = async () => {throw Object.assign(new Error("合成の拒否"), {code: "project_not_allowed", status: 403});};
  await h.press();
  const refused = h.toggle().onclick();
  await h.press(); await refused; await settle();
  assert.equal(gone, 1);
});

async function checkStatsPatientContinuation() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, openPatient: sandbox.openPatient, setScreen: sandbox.setScreen};
  const day = "2026-11-03", person = (id, name = `合成 患者${id}`) => ({patient_id: id, name});
  const rows = (from, to, same = false) => Array.from({length: to - from + 1}, (_, index) => {
    const id = from + index;
    return person(id, same && (id === 20 || id === 21) ? "同姓 患者" : undefined);
  });
  const statsData = ({revision, total, first, cursor, date = day}) => ({
    date, visits: {}, staff_load: {items: []}, records: {}, outputs: {}, notices: {}, collaboration: {},
    patients: {active: total, hospitalized: 0, no_location: 0, no_next: total, no_team: 0, stale: [], stale_total: 0,
      no_next_patients: first, no_team_patients: [], patient_list_revision: revision,
      patient_lists: {no_next: {total, next_cursor: cursor}, no_team: {total: 0, next_cursor: null}, stale: {total: 0, next_cursor: null}}},
  });
  const patientRows = box => box.querySelector(".stats-patient-items").querySelectorAll("p");
  const continuation = box => box.querySelectorAll("button").find(node => node.textContent === "続きを表示");
  try {
    Object.assign(home, {mode: "office", officeSection: "stats", officeWide: true, statsView: 0});
    // 0・20・21人の初回表示: 0は操作なし、20は続きなし、21は総数と続きを区別する。
    const makeList = (count, total = count, cursor = null) => run("statsPatientList")("一覧", rows(1, count), total, "", undefined, undefined,
      {category: "no_next", day, revision: 7, total, nextCursor: cursor});
    assert.equal(makeList(0).querySelector("button"), null);
    const twenty = makeList(20);
    assert.equal(patientRows(twenty).length, 20);
    assert.equal(continuation(twenty).hidden, true);
    const twentyOne = makeList(20, 21, "c0");
    assert.match(content(twentyOne), /21人のうち20人を表示しています/);
    assert.equal(continuation(twentyOne).hidden, false);
    assert.match(content(makeList(1, null)), /1人を表示しています。総数は未取得/);
    assert.doesNotMatch(content(makeList(0, null)), /該当する患者はいません|0人/);

    // 3区分とも統計APIの対象日・版・続きを受け取る。14日以上は予定ありを未対応として強調しない。
    const wiredData = statsData({revision: 7, total: 21, first: rows(1, 20), cursor: "c0"});
    wiredData.patients.no_team = 21;
    wiredData.patients.no_team_patients = rows(31, 50);
    wiredData.patients.patient_lists.no_team = {total: 21, next_cursor: "team0"};
    wiredData.patients.stale_total = 21;
    wiredData.patients.stale = Array.from({length: 20}, (_, index) => ({patient_id: 61 + index, name: `合成 経過${index + 1}`,
      days_since: 14 + index, has_planned: index === 0}));
    wiredData.patients.patient_lists.stale = {total: 21, next_cursor: "stale0"};
    const wired = run("el")("div", null, "", ...run("overviewCards")(wiredData));
    for (const [category, cursor] of [["no_next", "c0"], ["no_team", "team0"], ["stale", "stale0"]]) {
      const box = wired.querySelector(`[data-stats-category="${category}"]`);
      assert.equal(continuation(box).hidden, false, category);
      assert.equal(box.statsList.capture().nextCursor, cursor, category);
    }
    const staleRows = wired.querySelector('[data-stats-category="stale"]').querySelector(".stats-patient-items").querySelectorAll("p");
    assert.deepEqual([staleRows[0].className, staleRows[1].className], ["hc-quiet", "hc-caution"]);
    assert.match(content(staleRows[0]), /14日 ・ 予定あり/);

    // 41人: 途中失敗は既に表示した20人を残し、再試行で21〜40人、もう一度で41人目まで読む。
    const first20 = rows(1, 20, true), pages = {
      c1: {category: "no_next", day, revision: 7, total: 41, items: rows(21, 40, true), next_cursor: "c2"},
      c2: {category: "no_next", day, revision: 7, total: 41, items: rows(41, 41), next_cursor: null},
    };
    const calls = [];
    let failFirst = true;
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/stats-patients");
      calls.push({...params});
      if (failFirst) {
        failFirst = false;
        throw new Error("合成の読取失敗");
      }
      return pages[params.cursor];
    };
    const list = run("statsPatientList")("一覧", first20, 20, "", undefined, undefined,
      {category: "no_next", day, revision: 7, total: 41, nextCursor: "c1"});
    const more = continuation(list);
    await more.onclick();
    assert.equal(patientRows(list).length, 20);
    assert.match(content(list), /続きの患者を読み込めませんでした/);
    assert.equal(more.hidden, true, "失敗した続きには再試行だけを出す");
    assert.equal(document.activeElement, list.querySelector(".read-problem").querySelector("button"));
    await list.querySelector(".read-problem").querySelector("button").onclick();
    assert.equal(list.querySelector(".read-problem"), null);
    assert.equal(more.hidden, false);
    assert.equal(patientRows(list).length, 40);
    assert.equal(document.activeElement.dataset.statsPatient, "21");
    assert.match(content(list), /41人のうち40人を表示しています/);
    await more.onclick();
    assert.equal(patientRows(list).length, 41);
    assert.equal(more.hidden, true);
    assert.match(content(list), /全41人を表示しています/);
    assert.deepEqual(calls.map(call => [call.cursor, call.category, call.day]), [["c1", "no_next", day], ["c1", "no_next", day], ["c2", "no_next", day]]);
    const sameNames = list.querySelectorAll("button").filter(node => node.dataset.statsPatient && node.textContent.startsWith("同姓 患者"));
    assert.deepEqual(sameNames.map(node => node.dataset.statsPatient), ["20", "21"]);
    assert.notEqual(sameNames[0].getAttribute("aria-label"), sameNames[1].getAttribute("aria-label"));

    // 21人目を開く操作は、区分・日付・版・展開済みの範囲・患者IDだけをメモリ上の出発元へ入れる。
    const opened = [];
    sandbox.openPatient = (id, options) => opened.push({id, options});
    sameNames[1].onclick();
    assert.equal(opened.length, 1);
    assert.equal(opened[0].id, 21);
    const back = opened[0].options.back;
    assert.deepEqual([back.screen, back.section, back.label, back.category], ["office", "stats", "統計の一覧に戻る", "no_next"]);
    assert.deepEqual([back.stats.day, back.stats.revision, back.stats.patientId, back.stats.rows.length, back.stats.nextCursor],
      [day, 7, 21, 41, null]);
    assert.equal(back.returnOptions.section, "stats");
    assert.equal(back.returnOptions.statsReturn.patientId, 21);

    // 患者画面の戻る操作は統計へ必要な復帰状態だけを渡す。別患者では同じ出発元を使わない。
    home.chartOrigin = {...back, patientId: 21, current: () => true};
    let requested = null;
    sandbox.setScreen = (key, options) => {requested = {key, options};};
    run("patientHeading")({patient_id: 21, name: "同姓 患者", status: "active", version: 1}, "sheet");
    const returnButton = document.getElementById("patient-chips").querySelector("button");
    assert.equal(returnButton.textContent, "統計の一覧に戻る");
    returnButton.onclick();
    assert.equal(requested.key, "office");
    assert.equal(requested.options.section, "stats");
    assert.equal(requested.options.statsReturn.patientId, 21);
    assert.equal(run("patientChartOrigin")(22), null);

    const statsReturn = back.returnOptions.statsReturn;
    const renderStats = async (data, snapshot, replies = {}, failures = new Set(), sheet = null) => {
      const reads = [];
      sandbox.api = async (kind, params) => {
        if (kind === "hc/stats") return data;
        if (kind === "hc/stats-patients") {
          reads.push({...params});
          if (failures.delete(params.cursor)) throw new Error("合成の読取失敗");
          return replies[params.cursor];
        }
        if (kind === "hc/sheet") return sheet || {patient: {patient_id: params.patient, status: "active"}, next_visits: [{visit_id: 91}],
          team: [], recent_visits: []};
        throw new Error(`unexpected ${kind}`);
      };
      await run("showStats")({statsReturn: snapshot});
      return reads;
    };
    const statsBox = () => document.getElementById("panel-view").querySelector("[data-stats-category=\"no_next\"]");

    // 版が変わっていなければ、開いていた41人分をメモリから戻し、続きの再取得は0回で21人目へ立つ。
    let reads = await renderStats(statsData({revision: 7, total: 41, first: rows(1, 20, true), cursor: "c1"}), statsReturn);
    assert.equal(reads.length, 0);
    assert.equal(patientRows(statsBox()).length, 41);
    assert.equal(document.activeElement.dataset.statsPatient, "21");

    // 最終頁の1人も同じ区分と展開済みの全行を保持する。職員の再検索や先頭からの読み直しは不要。
    const finalLink = statsBox().querySelectorAll("button").find(node => node.dataset.statsPatient === "41");
    finalLink.onclick();
    assert.equal(opened.length, 2);
    const last = opened.pop();
    assert.equal(last.id, 41);
    const lastReturn = last.options.back.returnOptions.statsReturn;
    assert.equal(lastReturn.patientId, 41);
    reads = await renderStats(statsData({revision: 7, total: 41, first: rows(1, 20, true), cursor: "c1"}), lastReturn);
    assert.deepEqual(reads, []);
    assert.equal(document.activeElement.dataset.statsPatient, "41");
    assert.equal(patientRows(statsBox()).length, 41);

    // 版が変わり、21人目が先頭頁へ移った例では、続きを読まずに初回の20人から見つける。
    reads = await renderStats(statsData({revision: 8, total: 41, first: [person(21, "同姓 患者"), ...rows(1, 19)], cursor: "c3"}),
      {...statsReturn, revision: 7}, {c3: pages.c1});
    assert.equal(reads.length, 0);
    assert.equal(document.activeElement.dataset.statsPatient, "21");

    // 版が変わり、まだ21人目にいる例では、復帰時だけ必要な続きを読んで同じ患者へ立つ。
    reads = await renderStats(statsData({revision: 9, total: 21, first: rows(1, 20), cursor: "fresh"}),
      {...statsReturn, revision: 8}, {fresh: {category: "no_next", day, revision: 9, total: 21, items: [person(21)], next_cursor: null}});
    assert.deepEqual(reads.map(call => [call.cursor, call.category, call.day]), [["fresh", "no_next", day]]);
    assert.equal(document.activeElement.dataset.statsPatient, "21");

    // 復帰時の続きが失敗したら、再試行は読み直しではなく中断した場所から再開し、同じ患者へ立つ。
    reads = await renderStats(statsData({revision: 11, total: 21, first: rows(1, 20), cursor: "gap"}),
      {...statsReturn, revision: 10}, {gap: {category: "no_next", day, revision: 11, total: 21, items: [person(21)], next_cursor: null}},
      new Set(["gap"]));
    assert.equal(reads.length, 1);
    assert.match(content(statsBox()), /戻る前の患者を確認する続きを読み込めませんでした/);
    await statsBox().querySelector(".read-problem").querySelector("button").onclick();
    assert.equal(reads.length, 2);
    assert.equal(document.activeElement.dataset.statsPatient, "21");
    assert.equal(statsBox().querySelector(".read-problem"), null);

    // 条件から外れた例では、次の患者を自動で開かず、外れた理由と更新後の件数を示す。
    reads = await renderStats(statsData({revision: 10, total: 20, first: rows(1, 20), cursor: null}), {...statsReturn, revision: 9});
    assert.equal(reads.length, 0);
    assert.match(content(statsBox()), /同姓 患者（患者ID 21）は次の訪問予定が登録されたため、この一覧から外れました。現在は20人です/);
    assert.equal(opened.length, 1, "復帰時に別の患者を自動で開かない");

    // 最後の1人も条件から外れた場合と、続きの再試行で非該当を確認できた場合。
    await renderStats(statsData({revision: 12, total: 0, first: [], cursor: null}), statsReturn);
    assert.equal(statsBox().open, true);
    assert.equal(document.activeElement, statsBox().querySelector(".stats-return-note"));
    assert.match(content(statsBox()), /患者ID 21.*次の訪問予定が登録された.*現在は0人です/);
    assert.equal(statsBox().querySelector("button"), null);
    const empty = statsData({revision: 12, total: 0, first: [], cursor: null});
    empty.staff_load.items = [{staff_id: 31, name: "合成 職員"}];
    const sheet = {patient: {...person(21), status: "active"}, team: [{staff_id: 31}],
      recent_visits: [{status: "done", visit_date: "2026-10-21"}]};
    for (const [category, reason] of [["no_team", "担当職員がいる"], ["stale", "前回の訪問から14日未満になった"]]) {
      await renderStats(empty, {...statsReturn, category}, {}, new Set(), sheet);
      assert.ok(content(document.activeElement).includes(`${reason}ため、この一覧から外れました。現在は0人です`));
    }
    assert.equal(run("statsResolutionReason")("no_team", sheet, day, [{staff_id: 32}]), null);
    await renderStats(empty, statsReturn, {}, new Set(), {clinical_restricted: true, patient: {patient_id: 21}});
    assert.match(content(statsBox()), /理由は確認できませんでした。現在は0人/);
    assert.doesNotMatch(content(statsBox()), /同姓 患者|訪問予定が登録された/);
    reads = await renderStats(statsData({revision: 13, total: 21, first: rows(1, 20), cursor: "tail"}), statsReturn,
      {tail: {category: "no_next", day, revision: 13, total: 21, items: [person(22)], next_cursor: null}}, new Set(["tail"]));
    await statsBox().querySelector(".read-problem").querySelector("button").onclick();
    assert.deepEqual(reads.map(read => read.cursor), ["tail", "tail"]);
    assert.match(content(statsBox()), /患者ID 21.*現在は21人です/);
    assert.equal(document.activeElement, statsBox().querySelector(".stats-return-note"));
    assert.equal(opened.length, 1);

    // 旧応答に続きがないときは、21人目が条件から外れたと推測しない。
    const legacy = statsData({revision: 14, total: 21, first: rows(1, 20), cursor: null});
    delete legacy.patients.patient_lists;
    delete legacy.patients.patient_list_revision;
    await renderStats(legacy, {...statsReturn, revision: undefined});
    assert.match(content(statsBox()), /現在も対象か確認できません/);
    assert.equal(patientRows(statsBox()).length, 20);

    // 日付を跨いだら旧一覧を現在の集計へ混ぜない。
    await renderStats(statsData({revision: 10, total: 20, first: rows(1, 20), cursor: null, date: "2026-11-04"}), {...statsReturn, revision: 10});
    assert.match(content(statsBox()), /集計日が変わりました/);

    // 復帰の最初の読取り、21人目の取得、0人になった理由の確認の各段階で操作を割り込ませる。
    home.actor = 31;
    for (const delayed of ["hc/stats", "hc/stats-patients", "hc/sheet"]) {
      const requests = [], zero = delayed === "hc/sheet";
      const first = zero ? empty : statsData({revision: 15, total: 21, first: rows(1, 20), cursor: "wait"});
      const page = {category: "no_next", day, revision: 15, total: 21, items: [person(21)], next_cursor: null};
      let finish;
      sandbox.api = async (kind, params) => {
        requests.push([kind, params.actor]);
        if (kind === delayed && !finish) await new Promise(resolve => {finish = resolve;});
        return kind === "hc/stats" ? first : kind === "hc/stats-patients" ? page : sheet;
      };
      const origin = document.getElementById("patient-name");
      origin.focus();
      const pending = run("showStats")({statsReturn});
      await settle();
      assert.equal(typeof finish, "function");
      const pick = document.getElementById("panel-view").querySelector(".stats-lookup")?.querySelector("select");
      if (delayed === "hc/stats") {
        for (const listener of [...(listeners.wheel || [])]) listener({type: "wheel", target: origin});
      } else {
        if (!zero) {
          const next = continuation(statsBox());
          assert.equal(next.hidden, true);
          await next.onclick();
        }
        pick.focus();
      }
      finish();
      await pending;
      assert.equal(document.activeElement, pick || origin, delayed);
      assert.deepEqual(requests.filter(([kind]) => kind !== "hc/sheet"),
        zero ? [["hc/stats", 31]] : [["hc/stats", 31], ["hc/stats-patients", 31]]);
      if (zero) assert.match(content(statsBox()), /現在は0人です/);
      else {
        assert.equal(patientRows(statsBox()).length, 21);
        assert.equal(statsBox().querySelector(".stats-return-note"), null);
        assert.equal(requests.some(([kind]) => kind === "hc/sheet"), false);
      }
    }

    // 読み始めた職員・範囲が変わったら、遅れた応答を連結せずフォーカスも奪わない。
    for (const change of [{actor: 901}, {scope: "facility:1"}, {officeWide: false}]) {
      const original = {...home}, pendingList = makeList(20, 21, "late");
      let finish;
      sandbox.api = () => new Promise(resolve => {finish = resolve;});
      const pending = continuation(pendingList).onclick();
      Object.assign(home, change);
      const elsewhere = document.getElementById("patient-name");
      elsewhere.focus();
      finish({category: "no_next", day, revision: 7, total: 21, items: [person(21)], next_cursor: null});
      await pending;
      assert.equal(patientRows(pendingList).length, 20);
      assert.equal(document.activeElement, elsewhere);
      Object.assign(home, original);
    }
    for (const change of [{total: 22}, {revision: 8}, {day: "2026-11-04"}, {category: "no_team"}]) {
      const changed = makeList(20, 21, "old");
      sandbox.api = async () => ({category: "no_next", day, revision: 7, total: 21, items: [person(21)], ...change});
      await continuation(changed).onclick();
      assert.equal(patientRows(changed).length, 20);
      assert.match(content(changed), /表示中に統計が変わりました/);
      assert.equal(document.activeElement, changed.querySelector(".read-problem").querySelector("button"));
    }
  } finally {
    if (!("chartOrigin" in before)) delete home.chartOrigin;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
  }
}

module.exports = [
  direct(checkOfficeSystem),
  direct(checkStatsPatientContinuation),
  direct(checkPatientDirectory),
  direct(checkDirectoryPublication),
  direct(checkDirectPatientDirectory),
  direct(checkPatientBoard),
  direct(checkLedgerTimeline),
  direct(checkPatientChannel),
  direct(checkModulePatientTab),
  direct(checkPatientLinks),
  whenPharmacy(collected("再読込した患者シートの処方は番号と版で開閉を戻し、別の行へ移さない", checkSheetRecords)),
  collected("V5-10 変更履歴は内部の値を出さず、訪問の予定日と変更した日時を区別する", checkHistoryWording),
  collected("V5-10 患者の履歴の行から訪問の履歴、まとめ操作の順にたどる", checkHistoryPath),
  collected("V5-10 患者の変更履歴を閉じて戻る", checkHistoryClose),
];
