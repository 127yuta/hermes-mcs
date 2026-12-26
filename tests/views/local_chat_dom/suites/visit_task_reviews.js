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
        missing: params.offset ? ["report"] : ["drug_history", "report"]}], more: !params.offset, history_revision: "a"};
      return {items: [{...visit, title: "合成の入力", work_item_id: 8, assignee_name: "合成 一",
        due_date: null, status: "open"}], more: false, history_revision: "a"};
    };
    home.readOnly = false;
    task.value = "work"; task.onchange(); await settle();
    assert.match(content(box), /合成の入力/);
    assert.match(content(box), /確定した薬歴・報告書を確認できない訪問[\s\S]*薬歴・報告書 確定の記録なし/);
    await button(box, "さらに表示").onclick(); await settle();
    assert.match(content(box), /合成 続き[\s\S]*報告書 確定の記録なし/, "older visits stay in reach");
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

module.exports = [
  whenPharmacy(collected("visit task summary and cancellation", checkVisitTaskSummaryAndCancellation)),
  whenPharmacy(collected("selected work must belong to this visit", checkSelectedVisitWork)),
  whenPharmacy(collected("outstanding visit list", checkOutstandingVisitList)),
  whenPharmacy(collected("next steps after a collection receipt", checkCollectionReceiptNextSteps)),
  whenPharmacy(collected("care certification dates", checkCareCertification)),
  whenPharmacy(collected("care proof choices", checkCareProofChoices)),
  whenPharmacy(collected("care holds card", checkCareHoldsCard)),
];
