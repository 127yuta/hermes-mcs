"use strict";
// Homecare tasks, collection receipts and care evidence.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, button, tick, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const visitTasksOf = values => ({collection: "none", method: "", amount_yen: null, service_on: "", prescription: "none",
  paperwork: "none", claim: "none", billing: {state: "unrecorded", revision: 0, reason: null, no_claim: false, collection_hold: false}, ...values});
async function checkVisitTaskSummaryAndCancellation() {
  const run = code => vm.runInContext(code, sandbox);
  const held = {state: "changing", revision: 1, reason: "changing", no_claim: true, collection_hold: true};
  const row = {visit_id: 21, patient_id: 3, patient_name: "合成 患者", status: "planned"};
  const onDay = {...row, visit_date: "2026-12-21", start_time: "09:30", visit_tasks: visitTasksOf({})};
  const control = run("visitTaskControl")(onDay, () => {});
  assert.match(control.querySelector("summary").getAttribute("aria-label"), /^用件・集金.*合成 患者（患者ID 3）.*12\/21.*09:30/);
  assert.equal(run("visitTaskControl")(row, () => {}), null, "missing task data does not create a collection control");
  const summary = run("dayWorkSummary");
  assert.equal(summary([{...row, visit_tasks: visitTasksOf({billing: held})}]), null, "a hold alone is not a task to do");
  const box = summary([{...row, visit_tasks: visitTasksOf({billing: held})},
    {...row, visit_id: 22, visit_tasks: visitTasksOf({billing: held, paperwork: "pending"})}]);
  assert.match(content(box.querySelector("summary")), /用件・集金 1件.*保留 1.*書類未回収 1/);
  const review = run("paymentReview");
  const cancelled = {kind: "pharmacy.home_visit", status: "cancelled", visit_date: "2026-12-21"};
  const note = await review(3, cancelled, visitTasksOf({collection: "pending", method: "cash", amount_yen: 2340, prescription: "pending", paperwork: "done"}));
  assert.match(content(note), /未集金 ・ 現金 ・ 2,340円、処方せん 未回収.*中止すると/);
  assert.doesNotMatch(content(note), /書類/);
  assert.equal(await review(3, cancelled, visitTasksOf({})), null);
  assert.equal(await review(3, cancelled, undefined), null);
  assert.equal(await review(3, cancelled, visitTasksOf({collection: "waiting", method: "debit"})), null, "the server refuses this cancellation");
}
async function checkSelectedVisitWork() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const saved = {api: sandbox.api, meta: hc.meta, focus: document.activeElement};
  const visit = {visit_id: 15, patient_id: 3, visit_date: "2026-12-22", start_time: "15:00", status: "planned",
    kind: "pharmacy.home_visit", staff_id: 1};
  const item = {work_item_id: 21, title: "合成の作業", visit_id: 15, patient_id: 3, visit_status: "planned",
    visit_kind: visit.kind, priority: "urgent", status: "blocked", blocked_reason: "合成の理由", due_date: "2026-12-23"};
  const asks = [];
  try {
    hc.meta = {...hc.meta, modules: [{name: "pharmacy"}]};
    let answer = () => ({items: [item]});
    sandbox.api = async (route, params) => {asks.push([route, {...params}]); return answer();};
    const draw = async (rows = [visit], current = () => true) => {
      const box = document.createElement("div");
      document.body.focus();
      const target = {visit: 15, date: visit.visit_date, searchWork: run("searchListTarget")("work", 21)};
      await run("patientVisits")(box, {patient_id: 3}, () => {}, current, true,
        visit.visit_date, () => {}, async () => ({items: rows}), target);
      await settle();
      return box;
    };
    const box = await draw([{...visit, visit_id: 14}, visit]);
    assert.deepEqual(asks, [["hc/pharmacy/work-items", {patient: 3, on: "2026-12-22", id: 21}]]);
    assert.ok(document.activeElement === box.querySelector(".visit-work-selection"));
    assert.ok(box.querySelectorAll(".hc-toggle").every(el => el.getAttribute("aria-expanded") === "false"));
    assert.match(content(box), /合成の作業[\s\S]*中断[\s\S]*緊急[\s\S]*12月23日[\s\S]*合成の理由/);
    for (const rows of [[], [visit, visit], [{...visit, patient_id: 4}], [{...visit, visit_date: "2026-12-23"}]]) {
      const invalid = await draw(rows);
      assert.match(content(invalid), /この日に該当する訪問を確認できません/);
      assert.equal(invalid.querySelector(".visit-work-selection"), null);
    }
    assert.equal(asks.length, 1);
    for (const change of [{patient_id: 4}, {visit_id: 19}, {work_item_id: 22}, {visit_status: "cancelled"},
      {visit_kind: "other"}]) {
      answer = () => ({items: [{...item, ...change}]});
      const stale = await draw();
      assert.match(content(stale), /この訪問に該当する業務を確認できません/);
      assert.doesNotMatch(content(stale), /合成の作業|合成の理由|この訪問を開く/);
    }
    answer = () => {throw Error("offline");};
    const failed = await draw();
    assert.match(content(failed), /訪問業務を読み込めません/);
    answer = () => ({items: [item]});
    await failed.querySelector(".read-problem").querySelector("button").onclick();
    await settle();
    assert.match(content(failed), /合成の理由/);
    let release, live = true;
    answer = () => new Promise(done => {release = done;});
    const delayed = await draw([visit], () => live);
    live = false;
    release({items: [item]}); await settle();
    assert.doesNotMatch(content(delayed), /合成の作業|合成の理由/);
  } finally {
    hc.meta = saved.meta;
    document.activeElement = saved.focus;
    sandbox.api = saved.api;
  }
}

async function checkOutstandingVisitList() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen};
  const asked = [], moves = [];
  const visit = {visit_id: 31, patient_id: 3, patient_name: "合成 患者", kind: "pharmacy.home_visit", status: "planned",
    visit_date: "2026-12-14", start_time: "09:30", staff_id: 2, staff_name: "合成 二", version: 1,
    visit_tasks: visitTasksOf({collection: "pending", method: "cash", amount_yen: 2340})};
  const unknown = {...visit, visit_id: 32, visit_tasks: visitTasksOf({collection: "pending"})};
  try {
    Object.assign(home, {actor: 1, scope: "all", meta: {...home.meta, visit_kinds: {"pharmacy.home_visit": "訪問"}}});
    sandbox.api = async (_kind, params) => {
      asked.push(JSON.parse(JSON.stringify(params)));
      return params.staff === 5 ? {items: [], more: false, history_revision: "a", totals: {count: 0, collections: 0, amount_yen: 0, without_amount: 0}} :
        {items: [visit, unknown], more: true, history_revision: "a", totals: {count: 55, collections: 50, amount_yen: 98760, without_amount: 4}};
    };
    sandbox.setScreen = (key, options) => {moves.push([key, options]); return Promise.resolve();};
    const list = run("outstandingVisitTasks")("2026-12-21"), {box} = list;
    list.pick(5, "合成 五");
    box.open = true;
    await box.ontoggle();
    assert.match(content(box), /担当「合成 五」で絞り込んでいる/);
    assert.match(content(box), /担当「合成 五」の訪問に、該当する用件はありません/);
    assert.ok(button(box, "自分"));
    button(box, "全員の分を表示").onclick();
    await tick();
    assert.equal(asked.at(-1).staff, "all");
    assert.equal(button(box, "全員")["aria-pressed"], "true");
    assert.match(content(box), /該当 55件 ・ 未集金・入金待ち 50件　金額の合計 98,760円　ほかに金額未入力 4件/, "the sum is the server's, not this page's");
    assert.match(content(box), /未集金 ・ 現金 ・ 2,340円/);
    assert.match(content(box), /未集金 ・ 方法未定 ・ 金額未入力/);
    const task = box.querySelectorAll("select")[0];
    assert.ok(task.options.some(option => option.value === "hold" && option.textContent === "介護保険の保留"));
    task.value = "collection"; task.onchange();
    const method = box.querySelectorAll("select")[1];
    method.value = "cash"; await method.onchange();
    button(box, "自分").onclick();
    await tick();
    assert.deepEqual([asked.at(-1).staff, asked.at(-1).task, asked.at(-1).method], [1, "collection", "cash"]);
    const payments = sandbox.api;
    let broken = false;
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/pharmacy/work-items");
      assert.equal(params.assignee, 1);
      assert.equal(params.through, "2026-12-21");
      if (params.unrecorded && broken) throw new Error("合成の失敗");
      if (params.unrecorded) return {items: [{...visit, visit_id: params.offset ? 34 : 33, patient_name: params.offset ? "合成 続き" : "合成 患者",
        missing: params.offset ? ["report"] : ["drug_history", "report"], finished: []}], more: !params.offset, history_revision: "a"};
      return {items: [{...visit, title: "合成の入力", work_item_id: 8, assignee_name: "合成 一",
        due_date: null, status: "open"}], more: false, history_revision: "a"};
    };
    home.readOnly = false;
    task.value = "work"; task.onchange(); await settle();
    assert.match(content(box), /合成の入力/);
    assert.match(content(box), /確定した薬歴・報告書を確認できない訪問[\s\S]*薬歴・報告書　確定の記録なし/);
    await button(box, "さらに表示").onclick(); await settle();
    assert.match(content(box), /合成 続き[\s\S]*報告書　確定の記録なし/, "older visits stay in reach");
    assert.ok(!button(box, "さらに表示"));
    assert.ok(button(box, "担当を割り当てる") && button(box, "済みにする") && button(box, "中断する"));
    broken = true;
    task.onchange(); await settle();
    assert.match(content(box), /合成の入力[\s\S]*薬歴・報告書の記録を確認できない訪問を取得できませんでした/, "one failed list leaves the other");
    // A visit without records leads back to this same list, by its own name.
    broken = false;
    task.onchange(); await settle();
    button(box, run("visitIdentity")(visit)).onclick();
    const workBack = run("outstandingReturn")({...visit, visit_id: 33});
    assert.equal(workBack.textContent, "訪問業務の一覧に戻る");
    await workBack.onclick();
    const workAgain = run("outstandingVisitTasks")("2026-12-21");
    workAgain.pick("all", "全員");
    await workAgain.box.ontoggle();
    assert.equal(workAgain.box.querySelectorAll("select")[0].value, "work");
    assert.equal(document.activeElement, workAgain.box.querySelector("summary"));
    sandbox.api = payments;
    task.value = "collection"; task.onchange(); await settle();
    // Open one visit, then come back to the same list with the same filters.
    button(box, run("visitIdentity")(visit)).onclick();
    assert.equal(moves.at(-1)[1].section.visit, 31);
    const back = run("outstandingReturn")(visit);
    assert.equal(run("outstandingReturn")(unknown), null);
    await back.onclick();
    assert.equal(moves.at(-1)[0], "visits");
    assert.equal(moves.at(-1)[1].date, "2026-12-21");
    const again = run("outstandingVisitTasks")("2026-12-21");
    again.pick("all", "全員");
    assert.equal(again.box.open, true);
    await again.box.ontoggle();
    assert.deepEqual([asked.at(-1).staff, asked.at(-1).task, asked.at(-1).method], [1, "collection", "cash"]);
    assert.equal(document.activeElement, again.box.querySelector("summary"));
    assert.equal(run("outstandingVisitTasks")("2026-12-21").box.open, false, "a list is reopened once");
  } finally {
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    run("outstandingOrigin = null; outstandingResume = null;");
  }
}
async function checkCollectionReceiptNextSteps() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const visit = {visit_id: 41, patient_id: 3, patient_name: "合成 患者", kind: "pharmacy.task.collection", status: "planned",
    visit_date: "2026-12-21", start_time: "14:00", staff_id: 1, version: 1};
  const tasks = visitTasksOf({collection: "pending", method: "cash", amount_yen: 980, service_on: "2026-12-14"});
  const owed = (id, day) => ({...visit, visit_id: id, visit_date: day, kind: "pharmacy.home_visit",
    visit_tasks: visitTasksOf({collection: "pending", method: "cash", amount_yen: 980})});
  const reviews = [], moves = [];
  let reloads = 0, fails = false;
  const settle = async () => {
    const form = run("visitTaskEditor")(visit, {visit_tasks: tasks, version: 1}, async () => {reloads++;});
    form.querySelector('[name="collection"]').value = "collected";
    form.querySelector('[name="amount_yen"]').valueAsNumber = 980;
    await form.onsubmit({preventDefault() {}});
    return form;
  };
  try {
    Object.assign(home, {actor: 1, scope: "all", meta: {...home.meta, visit_kinds: {}}});
    sandbox.api = async (_kind, params) => {
      if (fails) throw new Error("合成の失敗");
      assert.deepEqual([params.scope, params.task], ["person:3", "collection"]);
      return {items: [owed(39, "2026-12-07"), owed(40, "2026-12-14"), {...visit, visit_tasks: tasks}], more: false};
    };
    sandbox.setScreen = (key, options) => {moves.push([key, options]); return Promise.resolve();};
    sandbox.reviewAction = async review => {reviews.push(review); return true;};
    sandbox.hcPost = async (_op, body, {verify}) => {
      const result = {record: {visit_id: 41, version: 2, visit_tasks: {...tasks, ...body.values}}};
      assert.ok(verify(result));
      return result;
    };
    const form = await settle();
    assert.match(content(reviews[0].controls[0]), /ほかの未集金・入金待ちが2件残っています/);
    assert.equal(reviews[0].controls[0].querySelectorAll("button").length, 0, "the confirmation cannot navigate away");
    const message = form.querySelector(".record-result");
    assert.match(content(message), /更新しました.*2件残っています/s);
    const open = message.querySelector("ul").querySelectorAll("button");
    assert.equal(open.length, 2);
    const {enabled, scopeResolved} = home;
    Object.assign(home, {enabled: true, scope: "facility:5", scopeResolved: {patients: [], projects: []}});
    open[0].onclick();
    assert.equal(moves.length, 0, "someone outside today's scope is explained here, not on another screen");
    assert.match(content(message), /いまの範囲に入らない患者です。「患者の範囲」を「全体」にすると開けます。/);
    Object.assign(home, {enabled, scope: "all", scopeResolved});
    open[0].onclick();
    assert.equal(moves.at(-1)[1].section.visit, 40, "the visit of the paid service day comes first");
    assert.equal(reloads, 0);
    assert.equal(form.querySelector(".record-actions").disabled, true, "a saved receipt cannot be sent twice");
    // A failed look-up is disclosed and does not stop the receipt.
    fails = true;
    const second = await settle();
    assert.match(content(reviews[1].controls[0]), /ほかの未集金を確認できませんでした/);
    assert.match(content(second.querySelector(".record-result")), /更新しました/);
    const host = document.createElement("div"), versions = [];
    document.body.append(host);
    try {
      sandbox.hcPost = async (_op, body, {verify}) => {
        const result = {record: {visit_id: 41, version: body.expected_version + 1, visit_tasks: {...tasks, ...body.values}}};
        assert.ok(verify(result));
        return result;
      };
      host.append(run("visitTaskEditor")(visit, {visit_tasks: tasks, version: 1}, () => {}, row => versions.push(row.version)));
      for (const state of ["collected", "pending"]) {
        const editor = host.querySelector("form");
        assert.ok(!editor.querySelector(".record-actions").disabled);
        editor.querySelector('[name="collection"]').value = state;
        editor.querySelector('[name="amount_yen"]').valueAsNumber = 980;
        await editor.onsubmit({preventDefault() {}});
        if (state === "collected") assert.match(content(host), /ほかの未集金を確認できませんでした/);
      }
      assert.deepEqual(versions, [2, 3]);
    } finally {host.remove();}
  } finally {
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    run("outstandingOrigin = null; outstandingResume = null;");
  }
}

async function checkCareCertification() {
  const run = code => vm.runInContext(code, sandbox), today = run("siteToday()"), day = n => run("shiftDay")(today, n);
  const note = (until, kind = "care") => run("certificationNote")({kind, cert_valid_until: until}, today);
  assert.equal(note(day(-1)).expired, true);
  assert.match(note(day(-1)).text, new RegExp(`認定期限切れ（${day(-1)}）`));
  assert.match(note(today).text, /今日まで/);
  assert.ok(!note(today).expired, "the last certified day is still valid");
  assert.match(note(day(30)).text, /期限まで 30日/);
  assert.equal(note(day(31)), null);
  assert.equal(note("").text, "認定期限 未入力");
  assert.equal(note("", "medical"), null);
  const row = {coverage_id: 5, version: 1, kind: "care", care_level: "要介護1", started_on: day(-300), ended_on: "",
    cert_valid_until: day(-1), confirmed_on: today, confirmed_method: "card", note: ""};
  const draw = async items => {
    const read = async kind => ({items: kind === "hc/pharmacy/coverages" ? items : [],
      kinds: {medical: "医療保険", care: "介護保険"}, methods: {card: "被保険者証"}, care_levels: ["", "要介護1"]});
    const node = run("coveragePeriods")(1, () => true, () => {}, read);
    await settle();
    return node;
  };
  const lapsed = await draw([row]);
  for (const place of [".period-current", ".period-range"]) {
    const box = lapsed.querySelector(place);
    assert.match(content(box.querySelector(".visit-caution")), /認定期限切れ/);
    assert.equal(box.querySelector(".period-active"), null);
    assert.doesNotMatch(content(box), /適用中/);
  }
  assert.equal(lapsed.querySelector(".period-current").querySelector("strong"), null, "a lapsed card is not shown in the accent colour");
  const valid = await draw([{...row, cert_valid_until: day(200)}]);
  assert.match(content(valid.querySelector(".period-range").querySelector(".period-active")), /適用中/);
  assert.match(content(valid), new RegExp(`認定は ${day(200)} まで`));
  assert.equal(valid.querySelector(".visit-caution"), null);
  const closed = await draw([{...row, ended_on: day(-2)}]);
  assert.match(content(closed.querySelector(".period-range")), /終了/);
  assert.doesNotMatch(content(closed), /認定期限切れ/, "a closed period is history, not a warning");
  const sheet = run("hc.modules.pharmacy.sheet")({label: "合成", coverage: row, coverage_on: today, prescriptions: []}, () => el("span"));
  assert.match(content(sheet), /介護保険（要介護1）[\s\S]*認定期限切れ/);
  function el(tag) {return document.createElement(tag);}
}
async function checkCareProofChoices() {
  const run = code => vm.runInContext(code, sandbox), today = run("siteToday()");
  const period = (id, start, end) => ({coverage_id: id, version: 1, kind: "care", care_level: "要介護1", started_on: start,
    ended_on: end, cert_valid_until: ""});
  const make = items => run("careReviewForm")({patient_id: 1, name: "合成 花子"}, {items, billing: {revision: 0},
    documents: [{file_id: 8, title: "合成証", taken_on: ""}, {file_id: 3, title: "合成割合証", taken_on: ""}]}, () => {}, true);
  const control = (form, name) => form.querySelector('[name="' + name + '"]');
  const many = make([period(12, "2026-07-01", ""), period(4, "2026-01-01", "2026-06-30")]);
  for (const [name, blank] of [["coverage_id", "選択してください"], ["certificate_id", "添付なし"], ["share_card_id", "添付なし"]]) {
    const select = control(many, name);
    assert.equal(select.options[0].value, "", name + " starts with the blank choice");
    assert.equal(select.options[0].textContent, blank);
    assert.equal(select.options.length, 3, "no choice is lost or repeated");
    assert.equal(select.value, "");
  }
  const one = make([period(12, "2026-07-01", "")]);
  assert.equal(control(one, "coverage_id").value, "12");
  assert.match(content(one), /2026-07-01 〜 終了日なし ・ 要介護1/);
  assert.equal(control(one, "confirmed").checked, false, "the check stays with the person");
  assert.equal(one.dataset.unsaved, undefined, "a preselected period is not an unsaved edit");
  assert.equal(control(one, "reviewed_on").value, today);
}
async function checkCareHoldsCard() {
  const run = code => vm.runInContext(code, sandbox), main = document.getElementById("panel-view");
  const prior = {api: sandbox.api, setScreen: sandbox.setScreen, ledgerPatient: sandbox.ledgerPatient};
  const kept = run("({scope: hc.scope, resolved: hc.scopeResolved, mode: hc.mode, enabled: hc.enabled, actor: hc.actor, modules: hc.meta?.modules})");
  const title = "介護保険の確認待ちで保留中の患者", asked = [], moves = [];
  const card = () => find(main, node => node.tagName === "section" && node.children[0]?.children[0]?.textContent === title);
  let answer;
  try {
    run('hc.enabled = true; hc.actor = 1; hc.meta.modules = [{name: "pharmacy"}]; hc.mode = "pharmacy.office"; hc.scope = "all"; hc.scopeResolved = null');
    sandbox.ledgerPatient = () => null;
    sandbox.setScreen = async (key, options) => {moves.push([key, options]);};
    sandbox.api = async (kind, params) => {
      if (kind !== "hc/pharmacy/care-holds") throw new Error("合成の読込失敗");
      asked.push({...params});
      return answer;
    };
    answer = {today: "2026-12-21", items: [
      {patient_id: 2, name: "合成 花子", status: "active", reason: "changing", applied_on: "2026-12-01"},
      {patient_id: 3, name: "合成 太郎", status: "ended", reason: "outside_period", applied_on: null}]};
    run("showPharmacyOfficeScreen")({}); await settle();
    assert.match(content(card()), /合成 花子[\s\S]*区分変更中[\s\S]*申請日 2026年12月1日[\s\S]*合成 太郎[\s\S]*終了[\s\S]*対象日の証を要確認[\s\S]*対象日 2026年12月21日/);
    assert.deepEqual(asked[0], {}, "the whole office needs no range");
    await button(card(), "合成 花子").onclick();
    assert.equal(JSON.stringify(moves), JSON.stringify([["patients", {patient: 2, tab: "edit", section: "coverage"}]]));
    // The chosen range goes to the server, and an empty list speaks only for that range.
    run('hc.scope = "mine"; hc.scopeResolved = {patients: [2], projects: []}');
    answer = {today: "2026-12-21", items: []};
    run("showPharmacyOfficeScreen")({}); await settle();
    assert.deepEqual(asked[1], {scope: "mine", actor: 1});
    assert.match(content(card()), /の患者のうち、介護保険の確認待ちで保留している患者はいません/);
    // A failed or unreadable answer is never an empty list.
    answer = {items: []};
    run("showPharmacyOfficeScreen")({}); await settle();
    assert.match(content(card()), /読み込めませんでした/);
    assert.doesNotMatch(content(card()), /患者はいません/);
  } finally {
    Object.assign(sandbox, prior);
    sandbox.keptOffice = kept;
    run("hc.scope = keptOffice.scope; hc.scopeResolved = keptOffice.resolved; hc.mode = keptOffice.mode; hc.enabled = keptOffice.enabled; hc.actor = keptOffice.actor; hc.meta.modules = keptOffice.modules");
    delete sandbox.keptOffice;
  }
}

// The unfinished work and the visits without records, answered by one small ledger that orders, pages and saves.
async function withWorkBoard(check, {rows, visits = [], size = 50, attrs = {}}) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
  const rank = {urgent: 0, high: 1, normal: 2}, focused = document.activeElement;
  const h = {run, home, rows, visits, asked: [], posts: [], revision: 1, answer: null, before: null, after: null, refuse: null, error: null,
    async open(staff = "all", name = "全員") {
      const list = run("outstandingVisitTasks")("2026-12-21");
      document.body.append(h.host = list.box);
      list.pick(staff, name);
      list.box.open = true;
      list.box.querySelector("select").value = "work";
      list.box.querySelector("select").onchange();
      await settle();
      return list.box;
    },
    lines: () => h.host.querySelectorAll("li").filter(line => line.dataset.workItem),
    line: id => h.lines().find(line => line.dataset.workItem === String(id)),
    async press(id, label) {
      button(h.line(id), label).onclick();
      await settle();
      if (h.error) throw h.error;
    }};
  const page = (items, offset) => ({items: items.slice(offset, offset + size).map(row => ({...row})),
    more: items.length > offset + size, history_revision: String(h.revision)});
  try {
    Object.assign(home, {actor: 1, scope: "all", scopeResolved: null, readOnly: false, resident: false, user: null,
      staff: [{staff_id: 1, name: "合成 一", active: true}, {staff_id: 2, name: "合成 二", active: true}],
      meta: {...home.meta, visit_kinds: {"pharmacy.home_visit": "訪問"}}, ...attrs});
    sandbox.showNotice = () => {};
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/pharmacy/work-items");
      h.asked.push(JSON.parse(JSON.stringify(params)));
      if (h.before) await h.before(params);
      if (params.id) return {items: h.rows.filter(row => row.work_item_id === params.id && row.patient_id === params.patient), more: false};
      if (params.unrecorded) {
        assert.equal(params.order, undefined, "the derived list has no work order");
        return page(h.visits.filter(row => !params.assignee || row.staff_id === params.assignee), params.offset);
      }
      const open = h.rows.map(row => ({...row})).filter(row => ["open", "in_progress", "blocked"].includes(row.status));
      const late = open.filter(row => row.due_date && row.due_date < params.through);
      const own = open.filter(row => !params.assignee || row.assignee_staff_id === params.assignee)
        .sort((a, b) => rank[a.priority] - rank[b.priority] || (a.due_date || "9").localeCompare(b.due_date || "9") ||
          a.work_item_id - b.work_item_id);
      const answer = {...page(own, params.offset), ...(params.order === "due" ? {totals: {count: open.length, overdue: late.length,
        unassigned: open.filter(row => !row.assignee_staff_id).length, blocked: open.filter(row => row.status === "blocked").length}} : {})};
      if (h.after) await h.after(params);
      return answer;
    };
    // The dialog is answered by the test: it sees the controls, fills them and accepts, or leaves without an answer.
    sandbox.reviewAction = async review => {
      const problems = {shown: [], show(list) {this.shown = list; return list.length > 0;}};
      let answer = false;
      try {answer = h.answer(review, name => review.controls.map(node => node.querySelector(`[name="${name}"]`)).find(Boolean));}
      catch (error) {h.error = error;}
      if (answer === false) return null;
      const choice = review.collect ? review.collect(problems) : review.reason ? answer : true;
      h.problems = problems.shown;
      return choice;
    };
    sandbox.hcPost = async (op, body) => {
      h.posts.push([op, JSON.parse(JSON.stringify(body))]);
      if (h.refuse) throw Object.assign(new Error("合成の失敗"), {code: h.refuse});
      const row = h.rows.find(item => item.work_item_id === body.id);
      if (row.version !== body.expected_version) throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
      Object.assign(row, body.values, body.staff_id ? {assignee_staff_id: body.staff_id, assignee_name: "合成 二"} : {},
        body.to_status ? {status: body.to_status} : {}, {version: row.version + 1});
      h.revision++;
      return {record: {...row}};
    };
    await check(h);
  } finally {
    h.host?.remove();
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.activeElement = focused;
  }
}
const workRow = (id, attrs = {}) => ({work_item_id: id, version: 1, kind: "report", title: "合成の作業" + id, visit_id: 40 + id,
  patient_id: id, patient_name: "合成 患者" + id, visit_date: "2026-12-14", visit_status: "done", visit_kind: "pharmacy.home_visit",
  due_date: null, status: "open", priority: "normal", assignee_staff_id: 1, assignee_name: "合成 一", blocked_reason: null, ...attrs});
const finishedVisit = (id, missing, finished = []) => ({visit_id: id, patient_id: id, patient_name: "合成 訪問" + id, visit_date: "2026-12-14",
  start_time: "09:30", kind: "pharmacy.home_visit", staff_id: 2, staff_name: "合成 二", missing, finished});

async function checkOutstandingWorkNamesItsOwners() {
  await withWorkBoard(async h => {
    const box = await h.open();
    const [work, derived] = box.querySelectorAll("h4").map(node => node.parentNode);
    assert.doesNotMatch(content(box.querySelector(".hc-quiet")), /登録の新しい順|業務の担当/, "no single rule is told for both lists");
    assert.match(content(work), /未完了の訪問業務[\s\S]*業務担当「全員」の業務を、優先度・期限の順に表示します/);
    assert.match(content(work), /該当 5件　期限超過 1件 ・ 担当なし 1件 ・ 中断 1件/);
    assert.match(content(derived), /確定した薬歴・報告書を確認できない訪問[\s\S]*訪問担当「全員」の訪問を、新しい順に表示します/);
    assert.deepEqual(h.lines().map(line => Number(line.dataset.workItem)), [3, 1, 2, 5, 4]);
    assert.match(content(h.line(3)), /優先度 緊急[\s\S]*未着手[\s\S]*業務担当 未定/);
    assert.doesNotMatch(content(h.line(3)), /期限超過/, "work without a due date is never late");
    assert.match(content(h.line(1)), /期限 2026年12月20日[\s\S]*優先度 通常[\s\S]*期限超過[\s\S]*業務担当 合成 一/);
    assert.doesNotMatch(content(h.line(2)), /期限超過/, "the day itself is not late");
    assert.match(content(h.line(5)), /中断[\s\S]*中断の理由　合成の中断/);
    const rows = derived.querySelectorAll("li").map(content);
    assert.match(rows[0], /訪問担当 合成 二[\s\S]*報告書　作業済み・確定の記録なし/);
    assert.match(rows[1], /薬歴・報告書　確定の記録なし/);
    assert.doesNotMatch(rows[1], /作業済み/, "cancelled or absent work is not called finished");
    assert.match(rows[2], /薬歴　確定の記録なし[\s\S]*報告書　作業済み・確定の記録なし/);
    assert.equal(h.posts.length, 0, "reading writes nothing");
    assert.deepEqual(h.asked.map(params => [params.order, params.unrecorded]), [["due", undefined], [undefined, 1]]);
    // The same person is the owner of the work in one list and of the visit in the other.
    button(box, "自分").onclick(); await settle();
    const own = content(box);
    assert.match(own, /業務担当「自分」の業務を[\s\S]*該当 4件/);
    assert.doesNotMatch(own, /該当 5件|担当なし 1件/, "the office total is not this person's");
    assert.match(own, /訪問担当「自分」の訪問を/);
    assert.deepEqual(h.asked.slice(-2).map(params => params.assignee), [1, 1]);
  }, {rows: [workRow(1, {due_date: "2026-12-20"}), workRow(2, {due_date: "2026-12-21"}), workRow(4, {status: "in_progress"}),
    workRow(3, {priority: "urgent", assignee_staff_id: null, assignee_name: null}),
    workRow(5, {due_date: "2026-12-30", status: "blocked", blocked_reason: "合成の中断"})],
  visits: [finishedVisit(61, ["report"], ["report"]), finishedVisit(62, ["drug_history", "report"]),
    finishedVisit(63, ["drug_history", "report"], ["report"]), {...finishedVisit(64, ["report"]), staff_id: 1, staff_name: "合成 一"}]});
}

async function checkWorkDetailsAreCorrectedInPlace() {
  await withWorkBoard(async h => {
    const box = await h.open();
    button(box, "自分").onclick(); await settle();
    assert.match(content(box), /該当 2件以上/, "what has not been read is not counted as absent");
    button(box, "全員").onclick(); await settle();
    button(box, "さらに表示").onclick(); await settle();
    assert.deepEqual(h.lines().map(line => line.dataset.workItem), ["1", "2", "3", "4"]);
    // Leaving the dialog, or accepting it unchanged, sends nothing.
    h.answer = (review, input) => {
      assert.deepEqual(input("priority").options.map(option => option.value), ["normal", "high", "urgent"], "only what the ledger stores");
      return false;
    };
    await h.press(3, "題名・優先度・期限を直す");
    h.answer = () => true;
    await h.press(3, "題名・優先度・期限を直す");
    assert.match(h.problems[0].text, /変更がありません/);
    h.answer = (review, input) => {input("title").value = "　"; return true;};
    await h.press(3, "題名・優先度・期限を直す");
    assert.match(h.problems[0].text, /題名を入力/);
    assert.equal(h.posts.length, 0);
    // One changed field is the only one sent, and the list keeps its length and the reader's line.
    h.answer = (review, input) => {input("priority").value = "urgent"; return true;};
    const reads = h.asked.length;
    await h.press(3, "題名・優先度・期限を直す");
    assert.deepEqual(h.posts, [["pharmacy/work_item.update", {id: 3, expected_version: 1, values: {priority: "urgent"}}]]);
    assert.deepEqual(h.lines().map(line => line.dataset.workItem), ["3", "1", "2", "4"], "sorted again, with the older rows still shown");
    assert.equal(document.activeElement, h.line(3), "focus follows the corrected line");
    assert.deepEqual(h.asked.slice(reads).map(params => [params.order || "derived", params.offset]).sort(),
      [["derived", 0], ["due", 0], ["due", 2]]);
    assert.match(content(box), /期限超過 1件/);
    h.answer = (review, input) => {input("due_date").value = ""; input("title").value = " 合成の改題 "; return true;};
    await h.press(1, "題名・優先度・期限を直す");
    assert.deepEqual(h.posts.at(-1)[1], {id: 1, expected_version: 1, values: {title: "合成の改題", due_date: null}});
    assert.match(content(h.line(1)), /合成の改題/);
    assert.match(content(box), /期限超過 0件/);
    assert.deepEqual(h.lines().map(line => line.dataset.workItem), ["3", "2", "4", "1"], "without a due date it goes last");
    // Finished work leaves the list; the reader stays at the line that took its place, or at the last one.
    h.answer = () => true;
    h.visits = [finishedVisit(43, ["report"], ["report"])];
    await h.press(1, "済みにする");
    assert.equal(h.line(1), undefined);
    assert.equal(document.activeElement, h.line(4));
    assert.match(content(box), /該当 3件[\s\S]*報告書　作業済み・確定の記録なし/, "both lists are read again");
    await h.press(3, "済みにする");
    assert.equal(document.activeElement, h.line(2));
    // A reader who has moved on is left alone.
    const field = document.createElement("input");
    document.body.append(field);
    h.before = () => {field.focus();};
    await h.press(2, "済みにする");
    assert.equal(document.activeElement, field);
    field.remove();
  }, {size: 2, visits: [finishedVisit(61, ["drug_history"])], rows: [workRow(1, {due_date: "2026-12-10"}), workRow(2, {due_date: "2026-12-22"}), workRow(3, {due_date: "2026-12-23"}),
    workRow(4, {due_date: "2026-12-24"})]});
}

async function checkWorkChangedElsewhere() {
  await withWorkBoard(async h => {
    const box = await h.open();
    Object.assign(h.rows[0], {version: 2, priority: "normal", due_date: "2026-12-31"});
    h.answer = (review, input) => {input("title").value = "合成の保留した訂正"; return true;};
    await h.press(1, "題名・優先度・期限を直す");
    assert.equal(h.line(1), undefined);
    assert.match(content(box), /変更は保存していません/);
    h.answer = () => true;
    await h.press(2, "済みにする");
    assert.equal(h.line(1), undefined);
    await button(box, "さらに表示").onclick();
    await settle();
    assert.match(content(h.line(1)), /変更は保存していません/);
    assert.doesNotMatch(content(h.line(3)), /合成の保留した訂正|変更は保存していません/);
    h.answer = (review, input) => {
      assert.equal(input("title").value, "合成の保留した訂正");
      assert.equal(input("due_date").value, "2026-12-31");
      return true;
    };
    await h.press(1, "題名・優先度・期限を直す");
    assert.deepEqual(h.posts.at(-1)[1], {id: 1, expected_version: 2, values: {title: "合成の保留した訂正"}});
    assert.doesNotMatch(content(h.line(1)), /変更は保存していません/);
  }, {size: 1, rows: [workRow(1, {priority: "high"}), workRow(2, {due_date: "2026-12-19"}),
    workRow(3, {due_date: "2026-12-20"})]});
  await withWorkBoard(async h => {
    const box = await h.open();
    Object.assign(h.rows[0], {version: 4, due_date: "2026-12-25", assignee_staff_id: 2, assignee_name: "合成 二"});
    h.answer = (review, input) => {input("title").value = "合成の下書き"; return true;};
    await h.press(1, "題名・優先度・期限を直す");
    const line = h.line(1);
    assert.match(content(line), /変更は保存していません/);
    assert.match(content(line), /期限　2026年12月10日\(木\) → 2026年12月25日\(金\)[\s\S]*業務担当　合成 一 → 合成 二/);
    assert.match(content(line), /期限 2026年12月25日/);
    assert.doesNotMatch(content(line), /期限超過/);
    assert.equal(h.posts.length, 1, "nothing is sent again by itself");
    // The refused text is offered again, on the version just read.
    h.answer = (review, input) => {
      assert.equal(input("title").value, "合成の下書き");
      assert.equal(input("due_date").value, "2026-12-25");
      return true;
    };
    await h.press(1, "題名・優先度・期限を直す");
    assert.deepEqual(h.posts.at(-1)[1], {id: 1, expected_version: 4, values: {title: "合成の下書き"}});
    assert.equal(h.rows[0].title, "合成の下書き");
    // Finished elsewhere: the explanation remains, the completed work leaves the count.
    Object.assign(h.rows[0], {version: 9, status: "done"});
    h.visits.push(finishedVisit(41, ["report"], ["report"]));
    h.answer = () => true;
    await h.press(1, "済みにする");
    assert.match(content(box), /状態　未着手 → 完了/);
    assert.equal(h.line(1), undefined);
    assert.match(content(box), /該当 1件　期限超過 0件/);
    assert.match(content(box), /報告書　作業済み・確定の記録なし/);
    // The latest state cannot be read: still nothing saved, and the operation can be tried again.
    Object.assign(h.rows[1], {version: 5});
    h.before = params => {if (params.id) throw new Error("合成の失敗");};
    await h.press(2, "済みにする");
    assert.match(content(h.line(2)), /最新の内容を確認できませんでした。変更は保存していません/);
    assert.ok(button(h.line(2), "済みにする"));
    // A lost answer is only read back.
    h.before = null; h.refuse = "outcome_unknown";
    const posts = h.posts.length;
    await h.press(2, "中断する");
    assert.equal(h.posts.length, posts + 1);
    button(h.line(2), "画面を更新する").onclick(); await settle();
    assert.equal(h.posts.length, posts + 1);
    assert.deepEqual(h.lines().map(row => row.dataset.workItem), ["2"]);
  }, {rows: [workRow(1, {due_date: "2026-12-10"}), workRow(2)]});
  await withWorkBoard(async h => {
    const box = await h.open(1, "自分");
    Object.assign(h.rows[0], {version: 2, assignee_staff_id: 2, assignee_name: "合成 二"});
    h.answer = () => true;
    const at = h.asked.length;
    await h.press(1, "済みにする");
    assert.deepEqual(h.lines().map(line => line.dataset.workItem), ["2"]);
    assert.match(content(box), /業務担当　合成 一 → 合成 二/);
    assert.match(content(box), /該当 1件/);
    assert.equal(h.posts.length, 1);
    assert.deepEqual(h.asked.slice(at).filter(q => !q.id).map(q => [q.assignee, !!q.unrecorded]), [[1, false], [1, true]]);
  }, {rows: [workRow(1), workRow(2)]});
}

async function checkOutstandingWorkLateAnswersAndReaders() {
  await withWorkBoard(async h => {
    const box = await h.open();
    // The person changes while the previous list is on its way.
    const waiting = [];
    h.before = params => params.assignee ? new Promise(done => waiting.push(done)) : null;
    button(box, "自分").onclick(); await settle();
    button(box, "全員").onclick(); await settle();
    const shown = content(box);
    h.rows[0].title = "合成の古い応答";
    waiting.forEach(done => done()); await settle();
    assert.equal(content(box), shown, "a late answer draws nothing");
    h.before = null;
    // Two saves in a row: the reading after the first one still holds what the second one has finished.
    h.rows[0].title = "合成の作業1";
    const late = [];
    h.after = () => new Promise(done => late.push(done));
    h.answer = () => true;
    await h.press(1, "済みにする");
    h.after = null;
    await h.press(2, "済みにする");
    assert.deepEqual(h.lines().map(line => line.dataset.workItem), ["3"]);
    assert.equal(late.length, 1);
    late[0](); await settle();
    assert.deepEqual(h.lines().map(line => line.dataset.workItem), ["3"], "the older reading does not bring a finished line back");
    h.rows[0] = h.rows[2]; h.rows.length = 1; h.posts.length = 0;
    // Every row outside the asked range makes the answer unusable, and the other list stays.
    h.rows[0].visit_date = "2026-12-22";
    button(box, "更新する").onclick(); await settle();
    assert.match(content(box), /訪問業務を取得できませんでした[\s\S]*合成 訪問61/);
    h.rows[0].visit_date = "2026-12-14";
    for (const attrs of [{readOnly: true}, {readOnly: false, actor: null},
      {actor: 1, meta: {...h.home.meta, write_level: "read_only"}}]) {
      Object.assign(h.home, attrs);
      button(box, "更新する").onclick(); await settle();
      assert.equal(h.lines().length, 1);
      assert.equal(h.line(3).querySelectorAll("button").length, 0, "a reader without the right to write has no operation");
    }
    assert.equal(h.posts.length, 0);
  }, {rows: [workRow(1), workRow(2), workRow(3)], visits: [finishedVisit(61, ["report"], ["report"])]});
}

// 13: a collection review asks for the coverage of the service day, not a cached or unrelated day.
async function checkPaymentCoverageServiceDay() {
  const run = code => vm.runInContext(code, sandbox);
  const saved = sandbox.api, asks = [];
  const visit = {kind: "pharmacy.home_visit", status: "planned", visit_date: "2026-12-22"};
  try {
    sandbox.api = async (route, params) => {
      asks.push([route, {...params}]);
      return {billing: {state: "verified", revision: 1, reason: null, no_claim: false, collection_hold: false}};
    };
    const review = run("paymentReview");
    assert.equal(await review(3, visit, visitTasksOf({collection: "pending", service_on: "2026-12-20"})), null);
    assert.equal(await review(3, visit, visitTasksOf({collection: "pending", service_on: "2026-12-21"})), null);
    assert.deepEqual(asks, [
      ["hc/pharmacy/coverage-on", {patient: 3, date: "2026-12-20"}],
      ["hc/pharmacy/coverage-on", {patient: 3, date: "2026-12-21"}],
    ]);
    sandbox.api = async (route, params) => {
      asks.push([route, {...params}]);
      return {billing: {state: "changing", revision: 2, reason: "changing", no_claim: true, collection_hold: true}};
    };
    const note = await review(3, visit, visitTasksOf({collection: "pending", service_on: "2026-12-21"}));
    assert.deepEqual(asks.at(-1), ["hc/pharmacy/coverage-on", {patient: 3, date: "2026-12-21"}]);
    assert.match(content(note), /2026-12-21分の請求と回収は保留/);
  } finally {
    sandbox.api = saved;
  }
}

module.exports = [
  whenPharmacy(collected("1965-13 payment coverage follows the service day", checkPaymentCoverageServiceDay)),
  whenPharmacy(collected("visit task summary and cancellation", checkVisitTaskSummaryAndCancellation)),
  whenPharmacy(collected("selected work must belong to this visit", checkSelectedVisitWork)),
  whenPharmacy(collected("outstanding visit list", checkOutstandingVisitList)),
  whenPharmacy(collected("outstanding work names its owners", checkOutstandingWorkNamesItsOwners)),
  whenPharmacy(collected("work details are corrected in place", checkWorkDetailsAreCorrectedInPlace)),
  whenPharmacy(collected("work changed elsewhere", checkWorkChangedElsewhere)),
  whenPharmacy(collected("outstanding work late answers and readers", checkOutstandingWorkLateAnswersAndReaders)),
  whenPharmacy(collected("next steps after a collection receipt", checkCollectionReceiptNextSteps)),
  whenPharmacy(collected("care certification dates", checkCareCertification)),
  whenPharmacy(collected("care proof choices", checkCareProofChoices)),
  whenPharmacy(collected("care holds card", checkCareHoldsCard)),
];
