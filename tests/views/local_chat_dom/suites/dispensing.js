"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, direct, whenPharmacy} = require("../registry");

async function openSchedule(root) {
  const schedule = find(root, node => node.tagName === "details" && content(node).includes("関連訪問と配達予定を変更"));
  schedule.open = true;
  await schedule.ontoggle();
  return schedule;
}

async function checkVisitOrders(run, model, root, row) {
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const prior = {enabled: model.enabled, scope: model.scope, scopeResolved: model.scopeResolved, readOnly: model.readOnly};
  const visit = "hc/pharmacy/dispensing.by-visits", detail = "hc/pharmacy/dispensing.order", calls = [];
  const done = {...row, visit_id: 41, step: "set", status: "ready", ready: true, changed: false, voided: false};
  const second = {...done, order_id: 12, prescription_id: 25, institution: "合成診療所", department: "内科",
    step: "input", status: "open", ready: false};
  const target = {patient: 17, visit: 41, order: 8};
  const open = async (options = target) => {
    calls.length = 0;
    run("showDispensingBoard")(options);
    await settle();
  };
  const panel = () => root.querySelector(".dispensing-detail");
  let rows = [done], read = done, destination;
  try {
    Object.assign(model, {enabled: true, scope: "mine", scopeResolved: {patients: [17]}, readOnly: true});
    sandbox.setScreen = (screen, options) => {destination = [screen, options];};
    sandbox.api = async (route, params) => {
      calls.push([route, {...params}]);
      if (route === visit) {
        if (!rows) throw new Error("合成の一時エラー");
        return {visits: {"41": rows}};
      }
      if (route === "hc/pharmacy/episodes") return {items: [{episode_id: 52, visit_id: 42}]};
      if (route === detail) return {record: read, prescription: {patient_id: 17, prescription_id: read.prescription_id, lines: []}};
      throw new Error("unrelated read");
    };
    await open();
    assert.deepEqual(calls, [[visit, {visit_ids: "41"}], [detail, {id: 8}]]);
    assert.match(content(panel()), /セット完了/);
    assert.match(content(panel()), /閲覧のみ/);
    const heading = panel().querySelector(".dispensing-detail-head");
    assert.match(content(heading.querySelector("h2")), /セット完了/);
    assert.equal(button(heading, "一覧に戻る"), button(root, "一覧に戻る"));
    assert.equal(button(root, "完了"), null);
    await button(root, "一覧に戻る").onclick();
    assert.equal(document.activeElement, root.querySelector(".dispensing-entry"));
    assert.equal(button(root, "絞り込み解除").getAttribute("aria-label"), "訪問の絞り込み解除");
    assert.equal(button(root, "一覧を更新").getAttribute("aria-label"), "調剤指図の一覧を更新");
    await button(root, "絞り込み解除").onclick();
    assert.deepEqual(destination, ["pharmacy.dispensing", undefined]);

    const api = sandbox.api;
    for (const cancelled of [false, true]) {
      let complete;
      sandbox.api = (route, params) => route === detail ? new Promise(resolve => {complete = resolve;}) : api(route, params);
      await open({...target, order: null});
      root.querySelector(".dispensing-entry").click();
      await settle();
      button(root.querySelector(".pharmacy-flow"), "報告書").focus();
      const record = {...done, visit_created_at: 12, visit_status: cancelled ? "cancelled" : "planned"};
      complete({record, prescription: {patient_id: 17, prescription_id: record.prescription_id, lines: []}});
      await settle();
      const expected = cancelled ? button(root, "絞り込み解除") : button(panel(), "報告書");
      assert.ok(expected && document.activeElement === expected, "keep the same workflow action or the way out of a cancelled visit");
    }
    sandbox.api = api;
    rows = [done, second];
    await open({...target, order: null});
    assert.equal(root.querySelectorAll(".dispensing-entry").length, 2);
    assert.equal(calls.length, 1, "let the operator select between orders");
    read = second;
    const entry = root.querySelectorAll(".dispensing-entry").find(node => content(node).includes("指図 12"));
    assert.match(content(entry), /合成診療所.*内科.*処方ID 25/s);
    assert.match(content(root.querySelectorAll(".dispensing-entry").find(node => node !== entry)), /処方ID 23/);
    await entry.onclick();
    assert.deepEqual(calls.at(-1), [detail, {id: 12}]);
    assert.match(content(panel()), /合成 花子/);
    await open({...target, order: second.order_id});
    assert.deepEqual(calls, [[visit, {visit_ids: "41"}], [detail, {id: 12}]]);
    assert.match(content(panel()), /合成 花子/);
    rows = [second];
    await open();
    assert.equal(calls.length, 1, "do not auto-open a replacement order");
    assert.match(content(root), /指図が変わりました/);
    model.scopeResolved = {patients: []};
    await root.querySelector(".dispensing-entry").onclick();
    assert.equal(calls.length, 1, "a scope change must not read the prior patient's detail");
    model.scopeResolved = {patients: [17]};

    rows = [done];
    for (const change of [{visit_id: 42}, {patient_id: 18}, {prescription_id: 27}, {status: "cancelled"}]) {
      read = {...done, ...change, patient_name: "合成 別人"};
      await open();
      assert.equal(calls.length, 2);
      assert.doesNotMatch(content(panel()), /合成 別人/);
      assert.ok(button(panel(), "再読込") || button(panel(), "一覧を更新"));
    }
    rows = [{...done, patient_id: 19, patient_name: "合成 範囲外"}];
    await open();
    assert.equal(calls.length, 1);
    assert.doesNotMatch(content(root), /合成 範囲外/);
    model.scopeResolved = {patients: []};
    await open();
    assert.deepEqual(calls, []);
    assert.match(content(root), /表示範囲/);

    // Moving the order to another visit still affects the list after the detail closes.
    model.scopeResolved = {patients: [17]};
    model.readOnly = false;
    rows = [done];
    read = done;
    await open();
    let confirmation;
    sandbox.reviewAction = request => {confirmation = request; return false;};
    await button(panel(), "セット確認表").onclick();
    assert.deepEqual(Array.from(confirmation.fields.slice(-2), pair => [...pair]),
      [["関連訪問", "訪問ID 41"], ["配達予定日", row.due_on || "未定"]]);
    async function leaveWhileSaving() {
      const section = await openSchedule(root);
      const related = section.querySelector("select");
      related.value = "52";
      related.selectedOptions = [related.children[1]];
      related.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
      section.querySelector("input").validity = {valid: true};
      let finish;
      sandbox.reviewAction = () => true;
      sandbox.hcPost = () => new Promise(resolve => {finish = resolve;});
      const saving = button(section, "予定を保存").onclick();
      await settle();
      const oldAction = panel().querySelector(".record-operations");
      await button(panel(), "一覧に戻る").onclick();
      assert.equal(panel().children.length, 0);
      // The DOM shim does not disconnect descendants removed by replaceChildren().
      oldAction.isConnected = false;
      assert.equal(document.activeElement, root.querySelector(".dispensing-entry"));
      return async (remaining = [], updated = {...done, visit_id: 42}) => {
        rows = remaining;
        read = updated;
        finish({record: read});
        await saving;
        await settle();
      };
    }
    const complete = await leaveWhileSaving();
    await complete();
    assert.equal(root.querySelectorAll(".dispensing-entry").length, 0);
    assert.equal(panel().children.length, 0);
    assert.equal(document.activeElement, button(root, "絞り込み解除"));
    assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /指図 8/);

    rows = [done];
    read = done;
    await open();
    const moved = await leaveWhileSaving();
    await moved(null);
    assert.match(content(root), /一覧を取得できませんでした/);
    assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /指図 8/);

    const activeVisit = {...done, visit_created_at: 125};
    rows = [activeVisit];
    read = activeVisit;
    await open({...target, workTarget: {patient: 17, visit: 41, created: 125, current: sandbox.careScopeGuard()}});
    const cancelled = await leaveWhileSaving();
    await cancelled(null, {...activeVisit, visit_status: "cancelled"});
    assert.match(content(root), /訪問取消済み/);
    assert.match(content(root.querySelector(".pharmacy-flow")), /処方ID 23/);
    assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /訪問ID|指図/);
    assert.equal(button(root, "処方を選んで指図を作成"), null);

    for (const closeAgain of [false, true]) {
      rows = [done];
      read = done;
      await open();
      const finish = await leaveWhileSaving();
      const reads = () => calls.filter(([path]) => path === detail).length;
      const before = reads();
      const reopening = root.querySelector(".dispensing-entry").onclick();
      await settle();
      assert.equal(reads(), before, "do not read the old visit while its change is in flight");
      assert.equal(button(panel(), "セット確認表"), null);
      if (closeAgain) await button(panel(), "一覧に戻る").onclick();
      await finish();
      await reopening;
      assert.equal(reads(), before + (closeAgain ? 0 : 1));
      if (closeAgain) assert.equal(panel().children.length, 0);
      else assert.match(content(panel()), /この訪問の指図か確認できませんでした/);
      assert.equal(root.querySelectorAll(".dispensing-entry").length, 0);
      assert.equal(button(panel(), "セット確認表"), null);
    }
  } finally {Object.assign(sandbox, saved); Object.assign(model, prior);}
}

async function checkOrderReadFocus(root, row) {
  const before = sandbox.api, hidden = document.hidden;
  const other = {...row, order_id: 9, prescription_id: 24, patient_id: 18, patient_name: "合成 二郎"};
  let resolve, reject;
  try {
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: [row, other]};
      assert.ok(route.endsWith(".order"));
      assert.equal(params.id, row.order_id);
      return new Promise((ok, fail) => {resolve = ok; reject = fail;});
    };
    await button(root, "一覧を更新").onclick();
    await settle();
    const [first, next] = root.querySelectorAll(".dispensing-entry");
    const detail = root.querySelector(".dispensing-detail");
    first.click(); await settle();
    assert.match(content(document.activeElement), /読み込んでいます/);
    reject(new Error("synthetic")); await settle();
    for (const [target, success] of [["next", false], ["back", false], ["next", true]]) {
      button(detail, "再読込").click(); await settle();
      const back = button(detail, "一覧に戻る");
      (target === "back" ? back : next).focus();
      document.hidden = target === "back";
      if (success) resolve({record: row, prescription: {patient_id: row.patient_id, prescription_id: row.prescription_id, lines: []}});
      else reject(new Error("synthetic"));
      await settle();
      document.hidden = hidden;
      assert.equal(back, button(detail, "一覧に戻る"));
      assert.equal(document.activeElement, target === "back" ? back : next);
      const result = detail.querySelector(".sr-only");
      assert.equal(result.getAttribute("role"), "status");
      assert.equal(result.textContent, success ? "指図を読み込みました。" : "指図を取得できませんでした");
      assert.equal(first.getAttribute("aria-current"), "true");
    }
    assert.match(content(detail), /合成 花子/);
    button(detail, "一覧に戻る").click(); await settle();
    assert.equal(document.activeElement, first);
  } finally {sandbox.api = before; document.hidden = hidden;}
}

async function checkScheduleDraft(root, filter, row) {
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const other = {...row, order_id: 9, prescription_id: 24, patient_id: 18, patient_name: "合成 二郎"};
  const dialogs = [], opened = [];
  let discard = false, writes = 0, visits = 0, fail;
  try {
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: [row, other]};
      if (route.endsWith("/episodes")) visits++;
      if (route.endsWith(".order")) {
        opened.push(params.id);
        if (params.id === other.order_id) return {record: other, prescription: {patient_id: 18, prescription_id: 24, lines: []}};
      }
      return saved.api(route, params);
    };
    sandbox.reviewAction = async ({title}) => {
      dialogs.push(title);
      return title === "関連訪問と配達予定を変更" || discard;
    };
    sandbox.hcPost = async () => {
      writes++;
      if (writes === 1) return new Promise((_, reject) => {
        fail = () => reject(Object.assign(new Error("合成の一時エラー"), {code: "unavailable"}));
      });
      throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
    };
    await button(root, "一覧を更新").onclick();
    await settle();
    const [first, next] = root.querySelectorAll(".dispensing-entry");
    await first.onclick();
    const schedule = await openSchedule(root);
    const visit = schedule.querySelector("select"), date = schedule.querySelector("input");
    const change = control => control.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    change(visit);
    assert.ok(sandbox.hasEditors(root));
    date.value = "2026-11-23";
    date.validity = {valid: true};
    change(date);
    schedule.open = false;
    await schedule.ontoggle();
    schedule.open = true;
    await schedule.ontoggle();
    assert.equal(visits, 1);
    assert.equal(schedule.querySelector("input"), date);
    assert.equal(schedule.querySelector("select").value, "42");
    assert.deepEqual(dialogs, []);
    const previous = filter.value, day = root.querySelector("input");
    filter.value = "ready";
    await filter.onchange();
    assert.equal(filter.value, previous);
    day.value = "2026-11-24";
    await day.onchange();
    assert.equal(day.value, "");
    const applied = find(root, node => node.classList.contains("dispensing-filters")).firstElementChild;
    assert.match(content(applied), /入力/);
    assert.doesNotMatch(content(applied), /完了|2026-11-24/);
    for (const target of [next, button(root, "一覧に戻る"), button(root, "一覧を更新"), button(root, "処方から起こす")]) {
      await target.onclick();
      assert.equal(document.activeElement, visit);
      assert.equal(root.querySelector(".dispensing-detail").querySelector("input"), date);
    }
    assert.deepEqual(dialogs, Array(6).fill("未保存の入力があります"));
    assert.deepEqual(opened, [8]);
    assert.equal(first.getAttribute("aria-current"), "true");
    schedule.open = false;
    await schedule.ontoggle();
    await button(root, "完了").onclick();
    for (const title of ["作業確認表", "セット確認表"]) await button(root, title).onclick();
    assert.deepEqual(dialogs, Array(6).fill("未保存の入力があります"), "do not offer printing stale schedules");
    const resume = "予定の変更に戻る";
    // Real HTML elements expose uppercase tagName. The harness retains the creation spelling.
    assert.equal(schedule.tagName.toUpperCase(), "DETAILS");
    schedule.tagName = "DETAILS";
    assert.equal(findAll(root, node => node.tagName === "button" && node.textContent === resume).length, 1);
    assert.equal(document.activeElement, button(root, resume));
    button(root, resume).onclick();
    assert.equal(schedule.open, true);
    assert.equal(document.activeElement, visit);
    assert.equal(visits, 1);
    visit.value = "";
    visit.selectedOptions = [visit.children[0]];
    change(visit);
    button(root, resume).onclick();
    assert.equal(document.activeElement, date);
    const savedDate = date.value;
    date.value = row.due_on || "";
    change(date);
    assert.equal(button(root, resume), null);
    assert.equal(sandbox.hasEditors(root), false);
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    change(visit);
    date.value = savedDate;
    change(date);
    assert.equal(writes, 0);
    const pending = button(root, "予定を保存").onclick();
    await settle();
    assert.equal(writes, 1);
    await button(root, "一覧に戻る").onclick();
    assert.equal(dialogs.at(-1), "保存結果を確認しています");
    fail();
    await pending;
    assert.equal(date.closest("fieldset").disabled, false);
    assert.equal(date.value, "2026-11-23");
    assert.ok(sandbox.hasEditors(root));
    await button(root, "予定を保存").onclick();
    assert.equal(writes, 2);
    await button(root, "画面を更新する").onclick();
    assert.equal(dialogs.at(-1), "未保存の入力があります");
    assert.equal(date.value, "2026-11-23");
    assert.ok(sandbox.hasEditors(root));
    assert.deepEqual(opened, [8]);
    discard = true;
    await button(root, "画面を更新する").onclick();
    assert.deepEqual(opened, [8, 8]);
    assert.equal(sandbox.hasEditors(root), false);
    const another = (await openSchedule(root)).querySelector("input");
    assert.equal(another.value, row.due_on);
    another.value = row.due_on ? "" : "2026-11-25";
    change(another);
    assert.ok(sandbox.hasEditors(root));
    await next.onclick();
    assert.deepEqual(opened, [8, 8, 9]);
    assert.match(content(root.querySelector(".dispensing-detail")), /合成 二郎/);
    assert.equal(sandbox.hasEditors(root), false);
    const count = dialogs.length;
    await button(root, "一覧に戻る").onclick();
    assert.equal(dialogs.length, count);
    assert.equal(document.activeElement, next);
    // A save can finish while the operator is still deciding whether to move.
    for (const move of ["order", "filter-cancel", "filter-accept"]) {
      const before = filter.value;
      const [start, destination] = root.querySelectorAll(".dispensing-entry");
      await start.onclick();
      const edit = await openSchedule(root);
      const related = edit.querySelector("select");
      related.selectedOptions = [related.children[0]];
      const field = edit.querySelector("input");
      field.validity = {valid: true};
      field.value = "2026-12-19";
      change(field);
      let finish, answer;
      sandbox.hcPost = () => new Promise(resolve => {finish = resolve;});
      sandbox.reviewAction = ({title}) => title === "関連訪問と配達予定を変更" ? true :
        new Promise(resolve => {answer = resolve;});
      const saving = button(edit, "予定を保存").onclick();
      await settle();
      if (move !== "order") filter.value = "ready";
      const switching = move === "order" ? destination.onclick() : filter.onchange();
      assert.equal(typeof answer, "function");
      finish({record: row});
      await settle();
      assert.equal(root.querySelector(".dispensing-detail").querySelector("input"), field,
        "keep the selection until the leave prompt is answered");
      answer(move !== "filter-cancel");
      await Promise.all([saving, switching]);
      await settle();
      assert.equal(filter.value, move === "filter-accept" ? "ready" : before);
      const detail = root.querySelector(".dispensing-detail");
      if (move === "filter-accept") assert.equal(detail.children.length, 0);
      else assert.ok(content(detail).includes(move === "order" ? other.patient_name : row.patient_name));
      if (button(root, "一覧に戻る")) await button(root, "一覧に戻る").onclick();
    }
  } finally {Object.assign(sandbox, saved);}
}

function mountDispensingBoard(shell, root) {
  let actions = [];
  shell.heading = (_title, _meta, _chips, controls = []) => { actions = controls; };
  sandbox.hcMain = node => root.replaceChildren(...actions, node);
}

async function checkDispensingBoard() {
  const run = code => vm.runInContext(code, sandbox);
  const model = run("hc"), shell = run("shell");
  const saved = {api: sandbox.api, hcMain: sandbox.hcMain, hcScreen: sandbox.hcScreen,
    reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const prior = {actor: model.actor, scope: model.scope, staff: model.staff, patients: model.patients, people: model.people,
    meta: model.meta, readOnly: model.readOnly, enabled: model.enabled, scopeResolved: model.scopeResolved, resident: model.resident};
  const heading = shell.heading, root = document.createElement("div"), reads = [], posts = [];
  document.body.append(root);
  try {
    const pharmacist = {staff_id: 1, active: true, name: "合成 職員", qualifications: ["pharmacy.pharmacist"]};
    Object.assign(model, {actor: 1, scope: "all", staff: [pharmacist], readOnly: false, resident: false,
      meta: {...model.meta, write_level: "clinical_confirm"},
      patients: [], people: []});
    mountDispensingBoard(shell, root);
    sandbox.hcScreen = () => () => true;
    const today = run("siteToday()");
    const row = {order_id: 8, prescription_id: 23, patient_id: 17, patient_name: "合成 花子", issued_on: "2026-11-20", kind: "regular",
      current_digest: "synthetic", priority: "urgent", due_on: today, status: "open", step: "input", version: 1,
      assignee: null, started: false, events: [], workers: [1]};
    sandbox.api = async (route, params) => {
      reads.push([route, {...params}]);
      if (route.endsWith(".board")) return {items: [{...row}]};
      if (route.endsWith("/episodes")) return {items: [{episode_id: 42, visit_id: 34}]};
      return {record: {...row}, prescription: {patient_id: 17, prescription_id: 23, lines: []}, allow_exception: false};
    };
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => {
      posts.push([op, body]);
      row.step = "packaging"; row.version++;
      return {record: {...row}};
    };
    // The order and the board carry the same flat summary. A raw blocker for the same line is not a second warning.
    const target = [{scope: "line", number: 1}];
    const reason = {kind: "processing", reason: "processing_unconfirmed", targets: target};
    const blocked = {...row, current_version: 3, step: "packaging", blocked_reasons: [reason],
      instruction_summary: {changed: false, requires_recheck: true, blocked_steps: ["packaging", "audit", "set"],
        items: [{...reason, label: "粉砕・分割・簡易懸濁", unconfirmed: true, summary: "粉砕・分割・簡易懸濁：薬剤師未確認（要確認）"}]}};
    const normalRead = sandbox.api;
    const prescription = {patient_id: 17, prescription_id: 23, version: 3, lines: []};
    const orders = [];
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: [blocked]};
      orders.push({...params});
      return {record: blocked, prescription: {...prescription}};
    };
    run("showDispensingBoard")();
    await settle();
    assert.match(content(root.querySelector(".dispensing-entry")), /追加指示の確認待ち/);
    await root.querySelector(".dispensing-entry").onclick();
    await settle();
    const warning = root.querySelector(".rx-instruction-changes");
    assert.deepEqual(orders, [{id: 8}]);
    assert.match(content(warning), /処方ID 23 第3版[\s\S]*1行目[\s\S]*粉砕・分割・簡易懸濁：薬剤師未確認/);
    assert.doesNotMatch(content(warning), /processing_unconfirmed/);
    assert.equal(warning.querySelectorAll("li").length, 1);
    assert.equal(button(warning, "1行目を開く"), null, "an old record has no matching prescription line");
    assert.equal(button(root, "始める"), null);
    assert.equal(button(root, "完了"), null);
    assert.equal(button(root, "一包化なし・対象外"), null);
    assert.ok(button(root, "差し戻す"));
    assert.match(content(warning), /「処方登録」で確認/);
    // A signed-in pharmacist reads both versions. A mismatch must not show stale instructions.
    model.resident = true;
    for (const version of [3, 2]) {
      prescription.version = version;
      run("showDispensingBoard")();
      await settle();
      await root.querySelector(".dispensing-entry").onclick();
      await settle();
      assert.deepEqual(orders.at(-1), {id: 8, patient: 17, prescription: 23, actor: 1, part: "handoff",
        version: 1, prescription_version: 3});
      if (version === 3) {
        assert.match(content(root.querySelector(".rx-instruction-changes")), /処方ID 23 第3版[\s\S]*薬剤師未確認/);
        assert.doesNotMatch(content(root), /指図または処方の版が変わりました/);
      } else {
        assert.equal(root.querySelector(".rx-instruction-changes"), null);
        assert.match(content(root), /指図または処方の版が変わりました/);
        assert.ok(button(root, "一覧を更新"));
      }
    }
    prescription.version = 3;
    model.resident = false;
    model.readOnly = true;
    run("showDispensingBoard")();
    await settle();
    await root.querySelector(".dispensing-entry").onclick();
    await settle();
    assert.match(content(root.querySelector(".rx-instruction-changes")), /「処方履歴」で確認/);
    assert.ok(button(root.querySelector(".pharmacy-flow"), "処方履歴"));
    assert.doesNotMatch(content(root), /処方登録/);
    model.readOnly = false;
    blocked.step = "input";
    run("showDispensingBoard")();
    await settle();
    await root.querySelector(".dispensing-entry").onclick();
    await settle();
    assert.ok(button(root, "完了"), "a pending pharmacist check leaves input available");
    assert.deepEqual(posts, []);
    sandbox.api = normalRead;
    run("showDispensingBoard")({patient: 17, workTarget: {patient: 17, current: sandbox.careScopeGuard()}});
    await settle();
    const scopedBoard = root.querySelector(".dispensing-board");
    const scopedTools = root.querySelector(".dispensing-toolbar");
    assert.ok(scopedTools && !scopedBoard.contains(scopedTools));
    assert.equal(reads.length, 1);
    assert.equal(reads[0][1].patient, 17);
    assert.equal(root.querySelectorAll(".dispensing-page-count").length, 1);
    assert.equal(button(scopedBoard, "絞り込み解除").parentNode, scopedBoard);
    const create = button(scopedTools, "処方から起こす");
    assert.equal(create.dataset.shortLabel, "指図作成");
    assert.ok(create.getAttribute("aria-label").includes(create.dataset.shortLabel));
    assert.ok(create.getAttribute("aria-label").includes(create.textContent));
    assert.equal(scopedBoard.querySelector(".dispensing-entry").dataset.readingRow, "true");
    reads.length = 0;
    run("showDispensingBoard()");
    await settle();
    const filters = find(root, node => node.classList.contains("dispensing-filters"));
    const summary = filters.firstElementChild;
    assert.equal(root.querySelector(".dispensing-board").contains(filters), false);
    assert.equal(root.querySelectorAll(".dispensing-toolbar").length, 1);
    assert.equal(button(root, "一覧を更新").getAttribute("aria-label"), "調剤指図の一覧を更新");
    const pageInfo = root.querySelector(".dispensing-page-count");
    assert.equal(pageInfo.getAttribute("aria-hidden"), "true");
    assert.match(content(pageInfo), /1件/);
    assert.equal(root.querySelectorAll(".dispensing-page-count").length, 1);
    assert.equal(!!filters.open, false);
    assert.equal(summary.getAttribute("aria-label"), "絞り込み　進行中");
    assert.equal(summary.querySelector(".dispensing-condition").textContent, "進行中");
    assert.equal(filters.contains(button(root, "一覧を更新")), false);
    const initialReads = reads.length;
    filters.open = true;
    const select = find(root, node => node.tagName === "select");
    const due = find(filters, node => node.type === "date");
    assert.ok(filters.contains(select));
    assert.equal(reads.length, initialReads);
    select.value = "input"; select.onchange(); await settle();
    assert.equal(reads.at(-1)[1].step, "input");
    due.value = today; await due.onchange(); await settle();
    assert.equal(reads.at(-1)[1].due_on, today);
    assert.equal(reads.at(-1)[1].step, "input");
    const filteredReads = reads.length;
    filters.listeners.keydown({key: "Escape", isComposing: true});
    assert.equal(filters.open, true);
    filters.listeners.keydown({key: "Escape", preventDefault() {}, stopPropagation() {}});
    assert.equal(filters.open, false);
    assert.equal(document.activeElement, summary);
    assert.ok(content(summary).includes("入力") && content(summary).includes(today));
    assert.equal(summary.getAttribute("aria-label"), "絞り込み　入力・配達 " + today);
    assert.equal(root.querySelector(".dispensing-applied").textContent, "入力・配達 " + today);
    assert.equal(reads.length, filteredReads);
    assert.equal(posts.length, 0);
    filters.open = true;
    due.value = ""; await due.onchange(); await settle();
    assert.ok(!content(summary).includes(today));
    assert.ok(!Object.hasOwn(reads.at(-1)[1], "due_on"));
    filters.open = false;
    const open = () => find(root, node => node.tagName === "button" && content(node).includes("合成 花子"));
    const first = open();
    assert.match(content(first), /至急/);
    assert.match(content(first), /配達 .*今日/s);
    assert.doesNotMatch(content(first), /作業中/);
    assert.equal(first.getAttribute("aria-current"), null);
    first.click(); await settle();
    assert.equal(first.getAttribute("aria-current"), "true");
    const done = button(root, "完了");
    assert.equal(done.type, "button");
    done.focus(); done.click(); await settle();
    assert.equal(posts[0][0], "pharmacy/dispensing.step");
    assert.deepEqual({...posts[0][1]}, {id: 8, expected_version: 1, expected_digest: "synthetic", step: "input", action: "done"});
    assert.match(content(document.activeElement), /一包化/);
    assert.ok(button(root, "一包化なし・対象外"));
    const schedule = await openSchedule(root);
    const visit = find(schedule, node => node.tagName === "select");
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    visit.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    const delivery = find(schedule, node => node.type === "date");
    delivery.value = "2026-11-22";
    delivery.validity = {valid: true};
    delivery.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.ok(sandbox.hasEditors(root));
    button(schedule, "予定を保存").click();
    await settle();
    assert.equal(sandbox.hasEditors(root), false);
    assert.equal(posts[1][0], "pharmacy/dispensing.schedule");
    assert.equal(posts[1][1].episode_id, 42);
    assert.equal(posts[1][1].due_on, "2026-11-22");
    // The list was rebuilt after each save, so closing returns to the same order in the new list.
    first.isConnected = false;  // the synthetic DOM keeps replaced nodes connected
    button(root, "一覧に戻る").click();
    assert.notEqual(open(), first);
    assert.equal(document.activeElement, open());
    await checkOrderReadFocus(root, row);
    await checkScheduleDraft(root, select, row);
    assert.equal(open().getAttribute("aria-current"), null);
    Object.assign(row, {step: "audit", priority: "normal", due_on: run("shiftDay")(today, -1), assignee: 1, started: true});
    select.value = "audit"; select.onchange(); await settle();
    const card = open();
    assert.match(content(card), /作業中/);
    assert.match(content(card), /合成 職員/);
    assert.match(content(card), /予定日を過ぎています/);
    assert.doesNotMatch(content(card), /至急|今日/);
    card.click(); await settle();
    assert.equal(findAll(root, node => node.tagName === "legend").length, 5);
    assert.match(content(root), /薬袋・ラベル/);
    assert.doesNotMatch(content(root), /再確認の時刻/);
    assert.equal(button(root, "完了"), null);
    assert.match(content(root), /入力や一包化を担当していない薬剤師/);
    assert.equal(findAll(root, node => node.tagName === "legend").every(legend => legend.closest("fieldset").disabled), true);
    // Choosing an operator in a normal launch is not a signed-in session.
    row.started = false;
    row.workers = [2];
    model.meta.write_level = "nonclinical_write";
    card.click(); await settle();
    assert.match(content(root), /常駐.*ログイン/);
    for (const label of ["始める", "完了", "差し戻す"]) assert.equal(button(root, label), null);
    assert.equal(findAll(root, node => node.tagName === "legend").length, 0);
    assert.ok(button(root, "作業確認表"));
    assert.ok(button(root, "調剤しない（指図を取り消す）"));
    model.meta.write_level = "clinical_confirm";
    pharmacist.qualifications = [];
    card.click(); await settle();
    assert.match(content(root), /薬剤師/);
    assert.equal(button(root, "始める"), null);
    assert.equal(button(root, "差し戻す"), null);
    pharmacist.qualifications = ["pharmacy.pharmacist"];
    card.click(); await settle();
    assert.ok(button(root, "始める") && button(root, "完了") && button(root, "差し戻す"));
    const remand = button(root, "差し戻す").closest(".dispensing-remand");
    assert.match(content(remand), /差し戻し先/);
    assert.ok(remand.querySelector("select"));
    assert.equal(findAll(root, node => node.tagName === "legend").length, 5);
    assert.equal(posts.length, 2);
    assert.doesNotMatch(JSON.stringify(reads), /合成/);
    button(root, "一覧に戻る").click();
    assert.equal(document.activeElement, card);
    Object.assign(row, {step: "set", status: "ready", changed: true, stale: true, assignee: null, started: false});
    card.click(); await settle();
    assert.match(content(root), /処方の内容が変わりました/);
    assert.ok(button(root, "新しい内容で続ける") && button(root, "取り外しを記録") && button(root, "差し戻す"));
    assert.equal(button(root, "作業確認表"), null);
    row.voided = true;
    card.click(); await settle();
    assert.match(content(root), /処方が取り消されました/);
    assert.ok(button(root, "取り外しを記録"));
    assert.equal(button(root, "差し戻す"), null);
    assert.equal(button(root, "新しい内容で続ける"), null);
    Object.assign(row, {step: "packaging", status: "open", changed: false, voided: false, stale: false, assignee: null, started: false});
    const linked = () => run("showDispensingBoard({patient: 17, prescription: 23})");
    const board = "hc/pharmacy/dispensing.board", order = "hc/pharmacy/dispensing.order";
    const initial = {status: "open", offset: 0, focus_patient: 17, focus_prescription: 23};
    const standalone = {patient: 17, prescription: 23, active: "1"};
    reads.length = 0;
    linked();
    await settle();
    // Older servers return no focus result. The listing cannot substitute for the exact lookup.
    assert.deepEqual(reads, [[board, initial], [board, standalone], [order, {id: 8}]]);
    assert.ok(button(root, "一包化なし・対象外"));
    assert.ok(button(root, "調剤しない（指図を取り消す）"));
    assert.equal(button(root, "指図を作成"), null);
    assert.equal(reads.at(-1)[1].id, 8);
    const regularRead = sandbox.api;
    let listing = async () => ({items: [], more: true, focus_order_id: 8});
    sandbox.api = async (route, params) => {
      if (route !== board || !params.focus_patient) return regularRead(route, params);
      reads.push([route, {...params}]);
      return listing();
    };
    reads.length = 0;
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [order, {id: 8}]]);
    assert.ok(button(root, "一包化なし・対象外"));
    model.meta.write_level = "read_only";
    reads.length = 0;
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [order, {id: 8}]]);
    assert.match(content(root), /閲覧のみ/);
    for (const label of ["処方から起こす", "完了", "一包化なし・対象外", "作業確認表", "調剤しない（指図を取り消す）"]) {
      assert.equal(button(root, label), null);
    }
    assert.ok(button(root, "一覧に戻る"));
    reads.length = 0;
    listing = async () => ({items: [], focus_order_id: null});
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial]]);
    assert.match(content(root), /新しい指図は作成できません/);

    reads.length = 0;
    listing = async () => {throw new Error("synthetic");};
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [board, standalone], [order, {id: 8}]]);
    assert.match(content(root), /一覧を取得できませんでした/);
    assert.ok(button(root, "一覧に戻る"));

    // An explicit refresh supersedes the prescription link, even if its response arrives last.
    let resolve;
    reads.length = 0;
    listing = () => new Promise(done => {resolve = done;});
    linked();
    button(root, "一覧を更新").click();
    resolve({items: [], focus_order_id: 8});
    await settle();
    assert.deepEqual(reads, [[board, initial], [board, {status: "open", offset: 0}]]);
    assert.equal(button(root, "一覧に戻る"), null);

    reads.length = 0;
    linked();
    Object.assign(model, {enabled: true, scope: "mine", scopeResolved: {patients: []}});
    resolve({items: [{...row}], focus_order_id: 8});
    await settle();
    assert.deepEqual(reads, [[board, initial]]);
    assert.match(content(root), /表示範囲を確認してください/);
    assert.doesNotMatch(content(root), /合成 花子/);
    linked();
    await settle();
    assert.deepEqual(reads.slice(1), [[board, {status: "open", offset: 0}]]);
    model.scope = "all";

    listing = async () => ({items: [], focus_order_id: 8});
    row.prescription_id = 24;
    linked();
    await settle();
    assert.match(content(root), /指図を取得できませんでした/);
    assert.doesNotMatch(content(root), /合成 花子/);
    row.prescription_id = 23;
    button(root, "再読込").click();
    await settle();
    assert.match(content(root), /合成 花子/);

    model.meta.write_level = "clinical_confirm";
    reads.length = 0;
    listing = async () => ({items: [], focus_order_id: null});
    const combinedRead = sandbox.api;
    const prescriptions = "hc/pharmacy/prescriptions";
    sandbox.api = (route, params) => {
      if (route !== prescriptions) return combinedRead(route, params);
      reads.push([route, {...params}]);
      return new Promise(done => {resolve = done;});
    };
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [prescriptions, {patient: 17, id: 23}], ["hc/pharmacy/episodes", {patient: 17}]]);
    model.scope = "mine";
    resolve({items: [{patient_id: 17, prescription_id: 23, lines: []}]});
    await settle();
    assert.match(content(root), /表示範囲を確認してください/);
    assert.equal(button(root, "指図を作成"), null);
    assert.equal(posts.length, 2);
    await checkVisitOrders(run, model, root, row);
  } finally {
    root.remove(); shell.heading = heading; Object.assign(sandbox, saved); Object.assign(model, prior);
  }
}
async function checkRegistrationLink() {
  const original = {rxEntry: sandbox.rxEntry, setScreen: sandbox.setScreen};
  let saved;
  const row = {patient_id: 17, prescription_id: 23, copied_from: 9};
  const label = "登録した処方を調剤ボードで開く";
  try {
    sandbox.rxEntry = (_, reload) => {saved = reload; return document.createElement("div");};
    let fail = false, destination;
    sandbox.setScreen = (screen, options) => {destination = {screen, ...options};};
    const current = Object.assign(() => true, {workTarget: {patient: 17, visit: 41, order: 9, prescription: 23,
      prescriptionVersion: 3, current: () => true}});
    const [notes, reports] = sandbox.pharmacyFollowup(17, current, null, async () => ({records: [], reports: []}));
    const history = sandbox.rxHistory(17, current, null, async () => {
      if (fail) throw new Error("合成の履歴エラー");
      return {items: [row]};
    });
    document.body.append(history, notes, reports);
    await settle();
    await saved(row);
    assert.equal(button(history, label), null);
    await saved(row, {remaining: []});
    assert.equal(button(history, label), null);
    await saved({...row, prescription_id: 24}, {registered: true});
    assert.ok(button(history, label));
    assert.equal(history.querySelectorAll(".pharmacy-flow").length, 1);
    assert.match(content(history.querySelector(".pharmacy-flow")), /処方ID 24/);
    fail = true;
    await assert.rejects(saved({...row, prescription_id: 25, version: 1}, {registered: true}), /履歴エラー/);
    button(history, label).click();
    assert.equal(destination.screen, "pharmacy.dispensing");
    assert.equal(destination.prescription, 25);
    assert.equal(destination.workTarget.prescriptionVersion, 1);
    assert.equal(destination.workTarget.registeredOrder, 25);
    assert.equal(destination.workTarget.visit, 41);
    assert.equal(destination.workTarget.order, null);
    assert.equal(destination.workTarget.sourceOnly, true);
    const selected = current.workTarget;
    sandbox.pharmacySelectWork(current, {...selected, visit: 42, created: 150});
    button(history, label).click();
    assert.equal(destination.workTarget.visit, 42, "the registration shortcut follows the current visit");
    assert.equal(destination.workTarget.created, 150);
    sandbox.pharmacySelectWork(current, selected);
    for (const card of [notes, reports]) {
      const menu = card.querySelector(".pharmacy-flow");
      assert.match(content(menu), /処方ID 25/);
      assert.doesNotMatch(content(menu), /指図 9/);
      button(menu, "調剤").click();
      assert.equal(destination.prescription, 25);
      assert.equal(destination.workTarget.visit, 41);
      card.remove();
    }
    sandbox.pharmacySelectWork(current, {...selected, prescription: 26});
    assert.equal(button(history, label), null);
    sandbox.pharmacySelectWork(current, {patient: 17, visit: 42, current: sandbox.careScopeGuard()});
    button(history.querySelector(".pharmacy-flow"), "調剤").click();
    assert.equal(destination.visit, 42);
    assert.equal(destination.prescription, undefined);
    history.remove();
  } finally {Object.assign(sandbox, original);}
}
const edit = (field, value) => {
  field.value = value;
  field.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
};
async function withDispensingDraft(test) {
  const run = code => vm.runInContext(code, sandbox);
  const model = run("hc"), shell = run("shell"), prior = {...model};
  const saved = {api: sandbox.api, hcMain: sandbox.hcMain, reviewAction: sandbox.reviewAction,
    hcPost: sandbox.hcPost, readPatientRows: sandbox.readPatientRows};
  const heading = shell.heading, root = document.createElement("div");
  const row = {order_id: 8, prescription_id: 23, patient_id: 17, patient_name: "合成 花子", issued_on: "2026-11-20",
    kind: "regular", current_digest: "synthetic", priority: "normal", status: "open", step: "audit", version: 1,
    started: false, events: [], workers: [2]};
  const rx = id => ({patient_id: 17, prescription_id: id, issued_on: "2026-11-20", version: 3, lines: []});
  const h = {root, model, row, rx, posts: [], reads: [], reviews: [], discard: false,
    page: () => ({items: [rx(23), rx(24)], more: false}), write: () => ({record: {...row}})};
  document.body.append(root);
  try {
    Object.assign(model, {actor: 1, scope: "all", enabled: true, readOnly: false, meta: {...model.meta, write_level: "clinical_confirm"},
      staff: [{staff_id: 1, active: true, name: "合成 職員", qualifications: ["pharmacy.pharmacist"]}], patients: [], people: []});
    mountDispensingBoard(shell, root);
    sandbox.readPatientRows = async () => [{patient_id: 17, name: "合成 花子", status: "active"}];
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: [{...row}]};
      if (route.endsWith(".order")) return {record: {...row}, prescription: rx(row.prescription_id), allow_exception: false};
      if (route.endsWith("/episodes")) return {items: []};
      if (route.endsWith("/prescriptions")) {h.reads.push({...params}); return h.page(params.offset || 0);}
      throw new Error("unexpected read " + route);
    };
    sandbox.reviewAction = async review => {
      h.reviews.push(review);
      return ["未保存の入力があります", "保存結果を確認しています"].includes(review.title) ? h.discard : true;
    };
    sandbox.hcPost = async (op, body) => {h.posts.push([op, body]); return h.write(body);};
    run("showDispensingBoard()");
    await settle();
    h.detail = root.querySelector(".dispensing-detail");
    h.create = async () => {
      await button(root, "処方から起こす").onclick();
      await settle();
      const patient = h.detail.querySelector("select");
      patient.value = "17";
      patient.onchange();
      await settle();
    };
    await test(h);
  } finally {
    for (const editor of sandbox.editingControls(root)) sandbox.trackEditor(editor, false);
    root.remove();
    shell.heading = heading;
    Object.assign(sandbox, saved);
    Object.assign(model, prior);
  }
}

async function checkRegisteredOrderResolution() {
  await withDispensingDraft(async ({root, row, model, rx, posts, reviews}) => {
    model.mode = "pharmacy.dispensing";
    model.resident = true;
    model.staff[0].qualifications = ["core.clerk"];
    const order = {...row, current_version: 3}, other = {...order, order_id: 9, kind: "partial"};
    const receipt = {action: "link_receipt", optional: true, patient_id: 17, prescription_id: 23, receipt_ids: [19]};
    const requests = [];
    let answer, detail = order, listed = [order], fail, noSession = false;
    sandbox.api = async (route, params) => {
      requests.push({...params});
      if (route.endsWith(".board")) return params.prescription ? answer() : {items: listed, focus_order_id: 8};
      if (route.endsWith(".order")) {
        if (fail) throw Object.assign(new Error("合成のエラー"), {code: fail});
        return {record: detail, prescription: rx(23),
          handoff: noSession ? null : {role: "general", has_order: true, order: detail}};
      }
      if (route.endsWith("/prescriptions") && params.part === "dispensing-handoff") return {handoff: await answer()};
      throw Error("unexpected request");
    };
    const show = async response => {
      requests.length = 0;
      answer = typeof response === "function" ? response : () => ({create_new: false, ...response});
      sandbox.showDispensingBoard({patient: 17, prescription: 23, workTarget: {patient: 17, prescription: 23,
        prescriptionVersion: 3, registeredOrder: 23, current: sandbox.careScopeGuard()}});
      await settle();
      assert.deepEqual(requests[1], model.resident ?
        {part: "dispensing-handoff", patient: 17, id: 23, version: 3, actor: 1} : {patient: 17, prescription: 23});
      assert.equal(button(root, "指図を作成"), null);
      return root.querySelector(".dispensing-detail");
    };
    for (const value of [{state: "read_failed"}, {state: "not_found"}, {state: "voided"}, {state: "cancelled"},
      {state: "incomplete", candidates: [order]}, {state: "resolved", target: {...order, patient_id: 41}},
      {state: "choose", candidates: [order, order]}, {state: "resolved", target: {...order, status: "cancelled"}},
      () => {throw Error("合成の取得失敗");}]) {
      const area = await show(value);
      assert.ok(button(area, "指図を再読込"));
      assert.equal(requests.length, 2);
    }
    const projected = [order, other].map(item => ({...item, patient_name: undefined}));
    const choose = {state: "choose", candidates: projected};
    let area = await show(choose);
    assert.equal(requests.length, 2);
    const choices = area.querySelectorAll(".dispensing-entry");
    assert.equal(choices.length, 2);
    for (const choice of choices) assert.match(content(choice), /合成 花子（患者ID 17）/);
    await choices[0].onclick();
    await settle();
    assert.deepEqual(requests[2], {part: "handoff", patient: 17, prescription: 23, prescription_version: 3,
      id: 8, version: 1, actor: 1});
    assert.doesNotMatch(content(area), /薬剤師の確認点/);
    await choices[1].onclick();
    assert.equal(requests.length, 3);
    answer = () => ({state: "cancelled", create_new: false});
    await button(area, "同じ処方の指図を選び直す").onclick();
    await settle();
    assert.match(content(area), /指図は取消済み/);
    assert.equal(button(root, "指図を作成"), null);
    area = await show({state: "resolved", target: order, receipt_guidance: receipt});
    assert.ok(button(area, "処方箋の受取を関連付ける（任意）"));
    detail = {...order, version: 2};
    area = await show({state: "resolved", target: order});
    assert.match(content(area), /版が変わりました/);

    // The candidate projection carries no name. Never borrow another patient's identity.
    listed = [{...order, patient_id: 41, patient_name: "合成 別人"}];
    model.patients = [{patient_id: 17, name: "合成 台帳"}];
    area = await show(choose);
    assert.match(content(area), /合成 台帳（患者ID 17）/);
    model.patients = [];
    area = await show(choose);
    assert.match(content(area), /氏名未取得（患者ID 17）/);
    assert.doesNotMatch(content(area), /合成 別人/);

    // An HTTP conflict must replace the candidate snapshot before a second read.
    listed = [detail];
    fail = "version_conflict";
    area = await show(choose);
    await area.querySelector(".dispensing-entry").onclick();
    await settle();
    assert.match(content(area), /版が変わりました/);
    assert.equal(button(area, "再読込"), null);
    fail = null;
    answer = () => ({...choose, create_new: false, candidates: [projected[1], {...projected[0], version: 2}]});
    await button(area, "一覧を更新").onclick();
    await settle();
    const refreshed = area.querySelectorAll(".dispensing-entry");
    assert.equal(document.activeElement, refreshed[1]);
    await refreshed[1].onclick();
    await settle();
    assert.deepEqual(requests.slice(3), [{status: "open", patient: 17, offset: 0}, requests[1],
      {...requests[2], version: 2}]);
    assert.match(content(area), /工程の記録/);
    area = await show(() => {throw Object.assign(new Error(), {code: "version_conflict"});});
    assert.match(content(area), /版が変わりました/);
    await button(area, "一覧を更新").onclick();
    await settle();
    assert.equal(requests.length, 3);
    assert.equal(requests[2].status, "open");

    noSession = true;
    for (const response of [() => null, () => {throw Object.assign(new Error(), {status: 403});},
      {state: "resolved", target: detail}]) {
      area = await show(response);
      assert.match(content(area), /ログインと閲覧範囲/);
      assert.doesNotMatch(content(area), /工程の記録/);
      assert.equal(requests.filter(p => p.prescription && !p.part).length, 0);
    }

    model.resident = false;
    const page = (...items) => ({items, more: false, focus_order_id: 8});
    for (const response of [page(), {...page(order), more: true}, {items: [order]}, page(order, order),
      page({...order, voided: 1}), page({...order, status: "cancelled"}), page({...order, patient_id: 41}),
      page(order, {...other, prescription_id: 24}), page({...order, current_version: 4})]) {
      area = await show(response);
      assert.ok(button(area, "一覧に戻る"));
      assert.equal(requests.length, 2);
      assert.equal(area.querySelector(".dispensing-entry"), null);
    }
    area = await show(page({...other, status: "cancelled"}, detail));
    assert.deepEqual(requests[2], {part: "handoff", patient: 17, prescription: 23, prescription_version: 3,
      id: 8, version: 2});
    assert.match(content(area), /工程の記録/);
    assert.doesNotMatch(content(area), /薬剤師の確認点|受取を関連付ける/);
    area = await show(page(detail, other));
    assert.equal(requests.length, 2);
    detail = other;
    await area.querySelectorAll(".dispensing-entry")[1].onclick();
    await settle();
    assert.equal(requests[2].id, 9);
    assert.match(content(area), /工程の記録/);
    for (detail of [{...order, patient_id: 41}, {...order, current_version: 4}, {...order, version: 2}]) {
      area = await show(page(order));
      assert.doesNotMatch(content(area), /工程の記録/);
    }
    assert.deepEqual(posts, []);
    assert.deepEqual(reviews, []);
  });
}

async function checkPharmacistOrderReview() {
  await withDispensingDraft(async ({root, model, row, rx, posts, reviews}) => {
    model.resident = true;
    const calls = [], staff = model.staff[0], line = {drug_name: "合成薬A", rp_no: 1, timings: ["evening"]};
    const orders = [8, 9].map(order_id => ({...row, order_id, step: "packaging", current_version: 3,
      content_version: null, content_digest: null}));
    const response = id => {
      const order = orders.find(o => o.order_id === id);
      const use = {use_id: 11, line_no: 1, needs_recheck: true, status_kind: "partially_reflected", inquiry_id: 42};
      const pharmacist_diff = {order_id: id, patient_id: 17, prescription_id: 23, order_version: 1,
        step: "packaging", status: "open", review_status: "partial_unavailable", unavailable_sources: ["old_pack_review"],
        versions: {registered: {prescription_version: 2}, current: {prescription_id: 23, prescription_version: 3, digest: "synthetic"},
          work_started: {locked: false, content_version: null, content_digest: null}},
        targets: [{target_key: "line:1", effective_instruction: line, residual_links: [use]}],
        inquiries: [{inquiry_id: id + 10, status_kind: "unanswered", unresolved: true}], residual_uses: [use]};
      return {record: {...order, pharmacist_diff}, prescription: {...rx(23), lines: [line]}};
    };
    let read = response, links = [], state = "verified";
    sandbox.api = async (route, params) => {
      calls.push({...params});
      if (route.endsWith(".board")) return {items: orders};
      assert.ok(route.endsWith(".order"));
      const result = await read(params.id);
      if (params.part !== "handoff") return result;
      const {pharmacist_diff: diff, ...order} = result.record;
      return {...result, record: order, handoff: {role: "pharmacist", has_order: true, order, diff, links, reference_state: state}};
    };
    sandbox.showDispensingBoard();
    await settle();
    const entries = root.querySelectorAll(".dispensing-entry");
    const panel = () => root.querySelector(".dispensing-diff");
    const open = async i => {await entries[i].onclick(); await settle();};
    assert.equal(calls.length, 1);
    assert.doesNotMatch(content(root), /薬剤師の確認点|照会 18/);
    await open(0);
    assert.deepEqual(calls.at(-1), {id: 8, patient: 17, prescription: 23, actor: 1, part: "handoff", version: 1, prescription_version: 3});
    assert.match(content(panel()), /照会 18.*未回答.*合成薬A.*夕.*照会 42.*一部反映.*未取得.*旧包/s);
    assert.equal(button(panel(), "1行目を開く"), null);
    let point = "residual_use_added";
    read = id => {
      const result = response(id);
      const diff = result.record.pharmacist_diff;
      diff.status_flags = ["late_evidence", "evidence_corrected"];
      Object.assign(diff.targets[0], {recheck_points: [point], original_diff: {original_version: 1,
        fields: ["days", "amount", "days", "合成の非公開メモ"], original: "合成の原文"}});
      return result;
    };
    await open(0);
    assert.match(content(panel()), /合成薬A.*夕.*原指示 第1版と異なる項目.*日数・用量・その他の項目.*残薬使用の追加.*指図作成後.*根拠の訂正/s);
    assert.doesNotMatch(content(panel()), /非公開メモ|合成の原文/);
    point = "residual_use_cancelled";
    await open(0);
    assert.match(content(panel()), /残薬使用の取消/);
    point = "original_line_unmatched";
    await open(0);
    assert.match(content(panel()), /原指示の対応行が不明/);
    assert.doesNotMatch(content(panel()), /日数・用量/);
    read = response;
    const target = {patient: 17, prescription: 23, prescriptionVersion: 3};
    const position = {kind: "on_hand", destination: "line", target, target_key: "line:1", line: 1};
    const inquiry = {kind: "inquiry", destination: "inquiry", target, inquiry_id: 18, dated_on: "2026-12-01"};
    links = [position, inquiry];
    await open(0);
    assert.match(content(panel()), /照会 18 2026-12-01.*未回答.*確認先を開く/s);
    assert.match(content(panel()), /手持ちと交付.*合成薬A.*夕.*1行目を開く/s);
    const saved = sandbox.pharmacyOpenRegister;
    const destinations = [];
    try {
      sandbox.pharmacyOpenRegister = (work, section, line) =>
        destinations.push([work.order, work.orderVersion, work.orderReference?.inquiry, section, line]);
      const jump = button(panel(), "1行目を開く");
      jump.click();
      button(panel(), "確認先を開く").click();
      assert.deepEqual(destinations, [[8, 1, undefined, "prescriptions", 1], [8, 1, 18, "prescriptions", null]]);
      for (const broken of [{...position, target: {...target, prescriptionVersion: 2}}, {...position, target: null},
        {...position, target_key: "line:2"}, {...position, line: 2}, {...position, target: {...target, patient: 44}}]) {
        links = [broken];
        await open(0);
        assert.equal(button(panel(), "1行目を開く"), null);
        assert.match(content(panel()), /参照先の版を確認できません/);
      }
      jump.click();
      assert.equal(destinations.length, 2);
    } finally {sandbox.pharmacyOpenRegister = saved;}
    const search = sandbox.openRegisterSearchHit;
    try {
      const visits = [];
      sandbox.openRegisterSearchHit = (item, section, {workTarget, expectedVersion, line}) =>
        visits.push([item.prescription_id, expectedVersion, line, workTarget.prescription, workTarget.order]);
      read = id => {
        const result = response(id);
        result.prescription.lines.push({...line, drug_name: "合成薬B"});
        result.record.pharmacist_diff.targets.push({target_key: "drugB", effective_instruction: null});
        return result;
      };
      const other = {patient: 17, prescription: 90, prescriptionVersion: 4};
      const ref = {...position, destination: "residual", line: null, target: other, target_key: "drugB"};
      links = [{...position, target_key: "drugB", line: 2}, ref];
      await open(0);
      button(panel(), "2行目を開く").click();
      button(panel(), "処方ID 90 第4版を開く").click();
      assert.deepEqual(visits, [[23, 3, 2, 23, 8], [90, 4, null, 23, 8]]);
      for (const invalid of [{...ref, target: {...other, patient: 18}}, {...ref, target: {...other, prescriptionVersion: null}},
        {...ref, destination: "line", line: 2}, ref]) {
        if (invalid === ref) state = "partial_unavailable";
        links = [invalid];
        await open(0);
        assert.equal(button(panel(), "処方ID 90 第4版を開く"), null);
        assert.equal(button(panel(), "2行目を開く"), null);
      }
    } finally {sandbox.openRegisterSearchHit = search;}
    read = response;
    links = [];
    await open(0);
    const source = button(panel(), "処方ID 23 第3版を確認");
    assert.ok(source);
    staff.qualifications = ["core.clerk"];
    panel().refreshActorRead();
    assert.equal(panel(), null);
    source.click();
    await open(0);
    assert.deepEqual(calls.at(-1), {id: 8});
    assert.doesNotMatch(content(root), /薬剤師の確認点|照会 18/);
    staff.qualifications = ["pharmacy.pharmacist"];
    let resolve;
    read = id => id === 8 ? new Promise(ok => {resolve = ok;}) : response(id);
    const late = entries[0].onclick();
    await settle();
    await open(1);
    resolve(response(8));
    await late;
    await settle();
    assert.match(content(panel()), /照会 19/);
    assert.doesNotMatch(content(root), /照会 18/);
    for (const change of [d => d.order_version++, d => d.versions.current.prescription_version++,
      d => d.patient_id++, d => d.versions.current.digest = "changed", d => d.order_id++]) {
      read = id => {
        const result = response(id);
        change(result.record.pharmacist_diff);
        return result;
      };
      await open(0);
      assert.match(content(panel()), /差分を照合できません/);
      assert.doesNotMatch(content(root), /照会 18|照会 19/);
    }
    read = id => {
      const result = response(id);
      result.record.pharmacist_diff.targets[0].effective_instruction = {...line, drug_name: "別の薬"};
      return result;
    };
    await open(0);
    assert.match(content(panel()), /対象薬未確認/);
    assert.doesNotMatch(content(panel()), /別の薬|合成薬A/);
    read = id => {
      const result = response(id);
      Object.assign(result.record.pharmacist_diff, {inquiries: [], residual_uses: [], unavailable_sources: [],
        review_status: "no_review_needed"});
      return result;
    };
    await open(1);
    assert.equal(panel(), null);
    read = () => new Promise(ok => {resolve = ok;});
    const pending = entries[1].onclick();
    await settle();
    model.actor = 2;
    resolve(response(9));
    await pending;
    await settle();
    assert.doesNotMatch(content(root), /薬剤師の確認点|照会 19/);
    model.actor = 1;
    read = () => {throw new Error("合成の読取失敗");};
    await open(1);
    assert.equal(panel(), null);
    assert.match(content(root), /指図を取得できません/);

    const changeItem = {relation: "stop", starts_on: "2027-01-14", first_timing: "evening", timings: ["evening"],
      evidence: "prescription", confirmation: "confirmed",
      previous: {prescription_id: 31, version: 2, position: 7}};
    const packetTarget = {prescription_id: 31, prescription_version: 2, position: 7, instruction_version: 4};
    const packet = {day: "2027-01-14", timing: "evening", packets: 1, observation_id: 31, version: 2,
      place_kind: "calendar", place: "自宅", matched_targets: [packetTarget]};
    read = id => {
      const result = response(id);
      result.prescription.medication_changes = [changeItem];
      result.record.pharmacist_diff.targets = [{target_key: "change:1", old_pack_scope: {
        origin: "packet_impact", prescription_id: 23, prescription_version: 3, incomplete_history: false,
        complete: false, pending: [], indefinite_unconfirmed: [],
        slots: [{day: packet.day, timing: packet.timing, target: packetTarget, drug_name: "合成薬A",
          change: {number: 1, relation: "stop"}, evidence: {state: "confirmed", candidates: [packet], unconfirmed: []}}]}}];
      return result;
    };
    links = [{kind: "same_pack", destination: "pack_review", line: null,
      target: {patient: 17, prescription: 23, prescriptionVersion: 3}, target_key: "change:1", dated_on: packet.day,
      change_number: 1, change_relation: "stop", origin_prescription_id: 31, origin_prescription_version: 2,
      origin_position: 7, origin_instruction_version: 4, timing: "evening", packet_state: "confirmed",
      place_kind: "calendar", place: "自宅", observation_id: 31, observation_version: 2, old_pack_complete: false}];
    state = "verified";
    await open(0);
    const packetAction = button(panel(), "変更1の旧包を開く");
    assert.ok(packetAction);
    const returnKey = packetAction.dataset.orderReference;
    const returned = {patient: 17, prescription: 23, prescriptionVersion: 3, order: 8, orderVersion: 1,
      current: () => true, returnReference: returnKey};
    sandbox.showDispensingBoard({patient: 17, prescription: 23, workTarget: returned});
    await settle();
    assert.equal(document.activeElement?.dataset.orderReference, returnKey);
    assert.equal(document.activeElement?.textContent, "変更1の旧包を開く");

    const replaceItem = () => ({relation: "replace", position: 1, confirmation: "confirmed",
      previous: {prescription_id: 31, version: 2, position: 7}});
    const packetSlot = number => ({day: packet.day, timing: packet.timing, target: packetTarget, drug_name: "合成薬A",
      change: {number, relation: "replace"}, evidence: {state: "confirmed", candidates: [packet], unconfirmed: []}});
    const replaceLink = number => ({...links[0], target_key: "line:1", change_number: number, change_relation: "replace"});
    read = id => {
      const result = response(id);
      result.prescription.medication_changes = [replaceItem(1), replaceItem(2)];
      result.record.pharmacist_diff.targets = [{target_key: "line:1", old_pack_scope: {
        origin: "packet_impact", prescription_id: 23, prescription_version: 3, incomplete_history: false,
        complete: false, pending: [], indefinite_unconfirmed: [],
        slots: [packetSlot(1), packetSlot(2)]}}];
      return result;
    };
    links = [replaceLink(1), replaceLink(2)];
    await root.querySelectorAll(".dispensing-entry")[0].onclick();
    await settle();
    const packetActions = Array.from(panel().querySelectorAll("button"))
      .filter(node => /^変更[12]の旧包を開く$/.test(node.textContent));
    assert.equal(packetActions.length, 2);
    assert.notEqual(packetActions[0].dataset.orderReference, packetActions[1].dataset.orderReference);
    const secondReturnKey = packetActions[1].dataset.orderReference;
    sandbox.showDispensingBoard({patient: 17, prescription: 23, workTarget: {...returned, returnReference: secondReturnKey}});
    await settle();
    assert.equal(document.activeElement?.dataset.orderReference, secondReturnKey);
    assert.equal(document.activeElement?.textContent, "変更2の旧包を開く");
    assert.deepEqual(posts, []);
    assert.deepEqual(reviews, []);
  });
}

async function checkMissingInstructionTarget() {
  await withDispensingDraft(async h => {
    const {root, row, rx, posts, model} = h;
    const missing = {kind: "instruction", reason: "missing_target", targets: []};
    const warning = /指示の対象の薬を特定できません。原本を確認してください/;
    const old = {...rx(23), unreadable_targets: ["instructions.1.targets"]};
    const read = sandbox.api;
    let prescription = {...rx(23), lines: [{drug_name: "合成薬"}], instructions: [{kind: "processing",
      status: "confirmed", targets: [{scope: "line", number: 1}], value: {method: "crush"}}]};
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board") && params.focus_prescription) return {items: [], focus_order_id: null};
      const data = await read(route, params);
      if (data.prescription) data.prescription = prescription;
      return data;
    };
    Object.assign(row, {step: "input", current_version: 3, blocked_reasons: [missing],
      instruction_summary: {items: [{label: "合成の旧対象", targets: [{scope: "line", number: 1}]}]}});
    const display = async (options = {}) => {
      sandbox.showDispensingBoard(options);
      await settle();
      return root.querySelector(".dispensing-detail");
    };
    const open = async () => {
      const detail = await display();
      const item = root.querySelector(".dispensing-entry");
      if (row.blocked_reasons.length) assert.match(content(item), /指示の対象薬が不明/);
      await item.onclick();
      await settle();
      assert.match(content(detail), warning);
      assert.doesNotMatch(content(detail), /合成の旧対象|1行目を開く|粉砕|missing_target|薬剤師確認が完了するまで|再開/);
      for (const label of ["始める", "完了", "一包化なし・対象外", "新しい内容で続ける", "作業確認表", "セット確認表"]) {
        assert.equal(button(detail, label), null, label);
      }
      return detail;
    };
    const input = await open();
    assert.ok(button(input, "差し戻す"));
    assert.ok(button(input, "調剤しない（指図を取り消す）"));
    assert.match(content(input), /関連訪問と配達予定を変更/);
    await button(input, "一覧に戻る").onclick();
    assert.equal(document.activeElement, root.querySelector(".dispensing-entry"));
    Object.assign(row, {step: "set", changed: true, stale: true});
    const changed = await open();
    assert.ok(button(changed, "取り外しを記録"));
    model.staff = [{...model.staff[0], qualifications: ["core.clerk"]}];
    assert.equal(button(await open(), "取り外しを記録"), null);
    Object.assign(row, {step: "packaging", blocked_reasons: [], stale: false, changed: false});
    prescription = old;
    assert.ok(button(await open(), "調剤しない（指図を取り消す）"));
    model.readOnly = true;
    assert.equal(button(await open(), "調剤しない（指図を取り消す）"), null);
    model.readOnly = false;
    h.page = () => ({items: [old], more: false});
    const direct = await display({patient: 17, prescription: 23, workTarget: {patient: 17, current: sandbox.careScopeGuard()}});
    assert.match(content(direct), warning);
    assert.equal(button(direct, "指図を作成"), null);
    assert.ok(button(direct, "一覧に戻る"));
    assert.deepEqual(posts, []);
  });
}

async function checkInstructionPrescriptionVersion() {
  await withDispensingDraft(async ({model, root, rx, row, detail, posts, reviews}) => {
    const {setScreen, api} = sandbox;
    try {
      model.meta = {...model.meta, modules: [{name: "pharmacy", search: {prescriptions: {
        label: "処方", section: "prescriptions", records: {prescription_id: "処方"}}}}]};
      const lines = [1, 2].map(n => ({drug_name: "合成薬", dose: n + "錠"}));
      const item = {label: "加工", unconfirmed: true, status: "different", targets: [{scope: "line", number: 2}]};
      const items = [item, {label: "別包", reason: "prescribed_only", targets: [{scope: "line", number: 1}]}];
      const summary = {prescription_id: 23, prescription_version: 3, previous_prescription_id: 21,
        previous_prescription_version: 2, report: {items}};
      const source = sandbox.rxWorkInstructionSource({summary, items}, {patient: 17, visit: 41});
      const unresolved = {status: "uncomparable", reason: "missing_previous_target", targets: [],
        summary: "比較元の処方で指示の対象薬を特定できません。原本を確認してください。"};
      const unavailable = sandbox.reportInstructionAlert({patient_id: 17, instruction_summary:
        {...summary, report: {items: [unresolved]}}});
      assert.match(content(unavailable), /比較元の処方で指示の対象薬を特定できません/);
      assert.ok(button(unavailable, "処方ID 21 第2版を確認") && button(unavailable, "処方ID 23 第3版を確認"));
      assert.doesNotMatch(content(unavailable), /行目を開く|変更あり/);
      const report = sandbox.reportInstructionAlert({patient_id: 17, instruction_summary: summary});
      sandbox.api = async (...args) => {
        const data = await api(...args);
        if (data.prescription) data.prescription.lines = lines;
        return data;
      };
      // Neither the order's own version nor the edition used to start work is the prescription shown now.
      Object.assign(row, {version: 11, content_version: 2, current_version: 3, changed: true, stale: true, instruction_summary: {items}});
      await root.querySelector(".dispensing-entry").onclick();
      await settle();
      const board = button(detail, "処方登録"), line = button(detail, "2行目を開く");
      assert.match(line.getAttribute("aria-label"), /処方ID 23 第3版/);
      assert.equal(button(detail, "比較元の1行目を開く"), null, "the working edition is not the current one");
      root.append(source, report);
      Object.assign(model, {mode: "patients", patient: 17, patientIdentity: {patient_id: 17}, page: root});
      const draft = document.createElement("input");
      root.append(draft);
      draft.value = "合成の入力";
      sandbox.trackEditor(draft, true, "予定の変更");
      await line.onclick();
      assert.equal(reviews.at(-1).title, "未保存の入力があります");
      assert.ok(document.activeElement === draft && sandbox.hasEditors(root));
      assert.equal(draft.value, "合成の入力");
      sandbox.trackEditor(draft, false);
      let destination;
      sandbox.setScreen = (screen, options) => {destination = options;};
      // A failed scope lookup keeps the report. A fresh click can use that unchanged page again.
      const sourceLine = button(report, "2行目を開く"), beforeLookup = sandbox.api;
      const reject = [];
      sandbox.api = (name, ...args) => name === "hc/scope"
        ? new Promise((resolve, stop) => reject.push(stop)) : beforeLookup(name, ...args);
      const attempt = () => sandbox.applyScope("mine", {fromPicker: true});
      try {
        const first = attempt(), second = attempt();
        reject[0](new Error("synthetic"));
        assert.equal(await first, false);
        sourceLine.click();
        assert.equal(destination, undefined, "the newer request is still pending");
        reject[1](new Error("synthetic"));
        assert.equal(await second, false);
        sourceLine.click();
        assert.equal(destination?.workTarget?.prescription, 23);
        destination = undefined;
        const later = attempt();
        sourceLine.click();
        assert.equal(destination, undefined);
        reject[2](new Error("synthetic"));
        assert.equal(await later, false);
        sandbox.trackEditor(draft, true, "予定の変更");
        assert.equal(await sandbox.applyScope("all", {fromPicker: true}), false);
        assert.ok(sandbox.hasEditors(root));
        sandbox.trackEditor(draft, false);
        sourceLine.click();
        const target = destination.workTarget;
        assert.deepEqual([target.patient, target.prescription, target.prescriptionVersion], [17, 23, 3]);
        assert.equal(typeof destination.onShown, "function");
      } finally {sandbox.api = beforeLookup;}
      const routes = [
        [button(source, "処方ID 23 第3版を確認"), 23, 3, false, true],
        [button(source, "処方ID 21 第2版を確認"), 21, 2, true, true],
        [board, 23, 3, true, false], [line, 23, 3, false, false, 2],
        [button(report, "2行目を開く"), 23, 3, false, false, 2],
        [button(report, "比較元の1行目を開く"), 21, 2, true, false, 1],
      ];
      for (const [link, id, version, older, sourceOnly, number] of routes) {
        const cases = ["newer", "other-patient", "actor-changed", "same"];
        if (number) cases.push("short", "voided", "changed-target", "left");
        for (const scenario of cases) {
          const card = document.createElement("section"), header = document.createElement("div");
          const heading = document.createElement("h3"), list = document.createElement("div");
          card.dataset.registerSection = "prescriptions";
          list.dataset.historyField = "prescription_id";
          header.append(heading);
          card.append(header, list);
          root.prepend(card);
          destination = null;
          link.click();
          const work = destination.workTarget;
          assert.equal(work.sourceOnly, sourceOnly);
          assert.deepEqual([work.patient, work.prescription, work.prescriptionVersion], [17, id, version]);
          const turn = Object.assign(sandbox.careScopeGuard(), {workTarget: work});
          const item = sandbox.rxEntry({...rx(id), patient_id: scenario === "other-patient" ? 18 : 17,
            version: scenario === "newer" ? version + 1 : version, lines: scenario === "short" ? [] : lines,
            voided_at: scenario === "voided" ? 1 : null}, () => {}, "read", null, turn);
          if (older) list.showOlderRecord = async () => {await settle(); list.append(item); return true;};
          else list.append(item);
          heading.focus();
          const showing = destination.onShown("edit");
          const actor = model.actor;
          if (scenario === "actor-changed") model.actor = 2;
          if (scenario === "left") model.patient = 18;
          if (scenario === "changed-target") turn.workTarget = {...work, prescription: 25};
          await showing;
          model.actor = actor;
          model.patient = 17;
          assert.equal(Boolean(item.open), scenario === "same", "only open the selected prescription edition");
          assert.equal(item.classList.contains("register-search-hit"), scenario === "same");
          if (scenario === "actor-changed" || scenario === "left") {
            assert.equal(card.querySelector(".register-search-head"), null);
            assert.ok(document.activeElement === heading);
          } else if (scenario !== "same") {
            assert.match(content(card), /更新してください/);
            assert.ok(document.activeElement === heading);
          } else if (number) {
            const rows = item.querySelector(".rx-table").querySelector("tbody").children;
            assert.ok(document.activeElement === rows[number - 1]);
            assert.deepEqual(rows.map(r => r.classList.contains("register-search-hit")), [number === 1, number === 2]);
            assert.ok(content(rows[number - 1]).includes("処方ID " + id + " 第" + version + "版・" + number + "行目"));
          } else assert.ok(document.activeElement === item.querySelector("summary"));
          card.remove();
        }
      }
      model.scope = "mine";
      model.scopeResolved = {patients: []};
      destination = null;
      line.click();
      assert.equal(destination, null);
      const malformed = [null, 0, -1, 1.5, "2", 61, Number.MAX_SAFE_INTEGER + 1].map(number => ({scope: "line", number}));
      const legacy = sandbox.rxWorkInstructionList({summary, items: ["旧記録", {...item, targets: [...malformed,
        {scope: "rp", number: 2}, {scope: "group", number: 2}, {scope: "mix", number: 2}]}]}, {patient: 17});
      assert.equal(legacy.querySelector("button"), null);
      assert.match(content(legacy), /旧記録[\s\S]*剤2[\s\S]*調製グループ2[\s\S]*混合2/);
      assert.deepEqual(posts, []);
    } finally {sandbox.setScreen = setScreen;}
  });
}

async function checkEpisodeNavigation() {
  const model = vm.runInContext("hc", sandbox), prior = {...model};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen, documentOpener: sandbox.documentOpener};
  const reads = [], calls = [], root = document.createElement("div");
  document.body.append(root);
  try {
    Object.assign(model, {mode: "pharmacy.episode", patient: 17, enabled: true, scope: "all", chartOrigin: null});
    sandbox.api = async (route, params) => {
      reads.push([route, params.patient_id]);
      return {records: [], reports: []};
    };
    sandbox.setScreen = (screen, options) => calls.push({screen, ...options});
    sandbox.documentOpener = () => null;
    const turn = sandbox.careScopeGuard();
    const episode = model.modules.pharmacy.patientTab.render(17, turn);
    root.append(episode);
    const [first, records, reports] = episode.children;
    await Promise.all([records.registerReady, reports.registerReady]);
    assert.deepEqual(reads, [["hc/pharmacy/visit-records", 17]]);
    assert.match(content(records), /この患者の訪問記録はまだありません/);
    button(reports, "報告書を開く").click();
    const opened = calls.pop();
    assert.equal(opened.section, "reports");
    const reportTurn = Object.assign(sandbox.careScopeGuard(), {workTarget: opened.workTarget});
    const page = model.modules.pharmacy.patientTab.render(17, reportTurn);
    root.append(page);
    await page.children[2].registerReady;
    assert.deepEqual(reads.filter(([route]) => route.endsWith("/reports")), [["hc/pharmacy/reports", 17]]);
    assert.match(content(page.children[2]), /この患者の報告はまだありません/);
    page.remove();
    const menu = active => {
      assert.equal(episode.querySelectorAll(".pharmacy-flow").length, 1);
      const nav = episode.firstElementChild;
      assert.deepEqual(nav.querySelector(".pharmacy-flow-links").children.map(node => node.textContent),
        ["処方登録", "調剤", "スケジュール", "訪問記録", "報告書"]);
      assert.deepEqual(nav.querySelectorAll("[aria-current]").map(node => node.textContent), [active]);
      return nav;
    };
    assert.equal(menu("訪問記録"), first);
    button(first, "報告書").click();
    assert.equal(calls.pop().section, "reports");
    sandbox.documentOpener = () => () => {};
    button(first, "報告書").click();
    const report = calls.pop();
    assert.equal(report.section, "reports");
    assert.equal(report.workTarget.section, "reports");
    const target = {...report.workTarget, visit: 41, created: 125, prescription: 23, order: 9};
    sandbox.pharmacySelectWork(turn, target);
    const updated = menu("報告書");
    button(first, "調剤").click();
    assert.equal(calls.length, 0, "the previous menu cannot navigate after a new selection");
    button(updated, "訪問記録").click();
    const next = calls.pop().workTarget;
    assert.deepEqual([next.patient, next.visit, next.created, next.prescription, next.order, next.section],
      [17, 41, 125, 23, 9, "records"]);
    const visit = {patient_id: 17, visit_id: 41, visit_date: "2026-11-24", start_time: "10:00"};
    assert.ok(sandbox.pharmacySelectVisit(visit, turn, 126, true, "reports"));
    button(menu("報告書"), "調剤").click();
    const order = calls.pop().workTarget;
    assert.deepEqual([order.patient, order.visit, order.created, order.prescription, order.order],
      [17, 41, 126, undefined, undefined], "a reused visit number must not carry over an order");
    assert.equal(episode.children[1], records);
    assert.equal(episode.children[2], reports);
    model.scope = "mine";
    button(menu("報告書"), "調剤").click();
    assert.equal(calls.length, 0);
  } finally {
    root.remove();
    Object.assign(sandbox, saved);
    Object.assign(model, prior);
  }
}

async function checkPharmacyWorkflow() {
  await withDispensingDraft(async ({model, root, row, posts, reviews}) => {
    const saved = {setScreen: sandbox.setScreen, documentOpener: sandbox.documentOpener};
    const day = "2026-11-24", origin = {date: day, patientId: 17, visitId: 41, staff: 3, created: 125};
    const visit = {patient_id: 17, patient_name: row.patient_name, visit_id: 41, visit_date: day,
      kind: "pharmacy.visit", start_time: "14:30", created_at: origin.created};
    const calls = [];
    try {
      sandbox.setScreen = (screen, options) => calls.push({screen, ...options});
      const menu = sandbox.pharmacyDayFlow(visit, () => origin);
      assert.equal(menu.preparation, null);
      const shortcut = preparation => {
        const flow = sandbox.pharmacyDayFlow({...visit, status: "planned", preparation},
          () => ({...origin, work: {prescription: 999}}));
        root.append(flow.preparation);
        return flow.preparation;
      };
      const audit = shortcut({stage: "audit", order_id: 18});
      assert.match(audit.getAttribute("aria-label"), /監査未完、調剤を開く/);
      assert.match(content(audit), /監査未完[\s\S]*調剤を開く/);
      assert.match(content(shortcut({stage: "receipt_unknown"})), /処方箋の受取未確認[\s\S]*処方登録を開く/);
      assert.match(content(shortcut({stage: "no_receipt"})), /処方箋の受取なしの記録/);
      assert.match(content(shortcut({stage: "delivery_unknown"})), /配達未確認[\s\S]*訪問業務を開く/);
      audit.click();
      const direct = calls.pop();
      assert.deepEqual([direct.screen, direct.patient, direct.visit, direct.order], ["pharmacy.dispensing", 17, 41, 18]);
      assert.equal(direct.workTarget.back.staff, 3);
      assert.equal(direct.workTarget.back.work, undefined);
      model.meta.write_level = "read_only";
      const readShortcut = shortcut({stage: "entry"});
      assert.match(content(readShortcut), /処方履歴を開く/);
      assert.match(readShortcut.getAttribute("aria-label"), /処方履歴を開く/);
      model.meta.write_level = "clinical_confirm";
      const entry = shortcut({stage: "entry"});
      entry.click();
      const paper = calls.pop();
      assert.deepEqual([paper.patient, paper.tab, paper.section, paper.chartOrigin.visitId], [17, "edit", "prescriptions", 41]);
      const delivery = shortcut({stage: "delivery"});
      delivery.click();
      const work = calls.pop();
      assert.equal(work.section.visit, 41);
      assert.equal(work.section.work, true);
      assert.match(content(shortcut({stage: "unavailable"})), /取得できません/);
      const actor = model.actor;
      model.actor = 12345;
      audit.click();
      model.actor = actor;
      entry.remove();
      entry.click();
      assert.equal(calls.length, 0);
      root.append(menu);
      menu.open = true;
      const range = {enabled: model.enabled, scope: model.scope, scopeResolved: model.scopeResolved};
      Object.assign(model, {enabled: true, scope: "facility:5", scopeResolved: {patients: [], projects: []}});
      const outside = sandbox.pharmacyDayFlow(visit, () => origin);
      root.append(outside);
      outside.open = true;
      outside.ontoggle();
      assert.equal(outside.querySelector(".pharmacy-flow"), null);
      assert.match(content(outside), /いまの範囲に入らない患者です。「患者の範囲」を「全体」にすると開けます。/);
      outside.remove();
      Object.assign(model, range);
      menu.ontoggle();
      assert.match(content(menu), /14:30/);
      const active = node => find(node, child => child.getAttribute("aria-current") === "step");
      assert.equal(active(menu).textContent, "スケジュール");
      button(menu, "処方登録").click();
      const registration = calls.pop();
      assert.equal(registration.section, "prescriptions");
      assert.equal(registration.workTarget.visit, 41);
      const current = Object.assign(() => true, {workTarget: registration.workTarget});
      assert.equal(sandbox.pharmacyVisitFlow({...visit, status: "cancelled"}, current), null);
      const prescriptionOnly = Object.assign(() => true, {workTarget: {patient: 17, prescription: 23, prescriptionVersion: 3, current: () => true}});
      const fromPatient = sandbox.pharmacyVisitFlow(visit, prescriptionOnly);
      root.append(fromPatient);
      button(fromPatient, "調剤").click();
      const fromVisit = calls.pop().workTarget;
      assert.equal(fromVisit.prescription, 23);
      assert.equal(fromVisit.prescriptionVersion, 3);
      assert.equal(fromVisit.sourceOnly, true);
      assert.equal(fromVisit.date, day);
      const history = sandbox.pharmacyPatientFlow(17, current, "prescriptions");
      root.append(history);
      button(history, "調剤").click();
      const board = calls.pop();
      assert.equal(board.patient, 17);
      assert.equal(board.visit, 41);
      row.visit_id = 41;
      row.visit_created_at = origin.created;
      const read = sandbox.api;
      sandbox.api = async (route, params) => route.endsWith(".by-visits") ? {visits: {41: [row]}} : read(route, params);
      sandbox.showDispensingBoard(board);
      await settle();
      await root.querySelector(".dispensing-entry").onclick();
      const detail = root.querySelector(".dispensing-detail");
      assert.equal(active(detail.querySelector(".dispensing-steps")).textContent, "監査");
      button(detail, "指図の操作へ").click();
      assert.equal(document.activeElement, detail.querySelector(".record-actions"));
      const flow = detail.querySelector(".pharmacy-flow");
      await button(flow, "スケジュール").onclick();
      const {chartTarget} = calls.pop();
      assert.equal(chartTarget.staff, 3);
      assert.equal(chartTarget.work.prescription, 23);
      assert.equal(chartTarget.work.prescriptionVersion, 3);
      const entries = sandbox.el("div", null, "day-entries");
      const dayBoard = sandbox.el("section", null, "day-visits", entries);
      root.append(dayBoard);
      model.day = day;
      model.meta = {...model.meta, modules: [{name: "pharmacy"}]};
      model.modules = {pharmacy: {visitWork: {dayFlow: sandbox.pharmacyDayFlow, supportsFlow: sandbox.pharmacyWorkVisit}}};
      const link = sandbox.dayChartLink(sandbox.el("button"), {...visit, created_at: origin.created});
      const other = sandbox.dayChartLink(sandbox.el("button"), {...visit, created_at: origin.created + 1});
      entries.append(link, other);
      sandbox.appendVisitShortcuts(entries, visit, link);
      sandbox.focusDayChartPlace(dayBoard, chartTarget);
      assert.equal(sandbox.dayChartTarget(other, dayBoard).work, undefined);
      const resume = entries.querySelector(".pharmacy-day-flow");
      assert.equal(resume.open, true);
      resume.ontoggle();
      button(resume, "調剤").click();
      const resumed = calls.pop();
      assert.equal(resumed.prescription, 23);
      assert.equal(resumed.workTarget.prescriptionVersion, 3);
      assert.equal(resumed.workTarget.order, row.order_id);
      assert.equal(resumed.workTarget.orderKind, "regular");
      assert.equal(resumed.workTarget.visit, 41);
      // The patient link beside the menu can also return via the chart heading.
      model.chartOrigin = {...sandbox.dayChartTarget(link, dayBoard), current: sandbox.careScopeGuard()};
      const chart = () => true;
      const selection = sandbox.pharmacyTarget(17, chart);
      assert.equal(selection.time, "14:30");
      assert.equal(selection.order, row.order_id);
      sandbox.pharmacySelectWork(chart, {...selection, prescription: 24, order: null, orderKind: null, current: chart});
      assert.equal(model.chartOrigin.work.prescription, 24);
      assert.equal(model.chartOrigin.work.order, null);
      sandbox.pharmacySelectWork(chart, {patient: 17, visit: 42, prescription: 25, current: chart});
      assert.equal(model.chartOrigin.work, undefined, "no selection from another visit in the chart return");
      model.chartOrigin = null;
      button(flow, "処方登録").click();
      assert.equal(calls.pop().workTarget.prescription, 23);
      sandbox.documentOpener = () => () => {};
      button(flow, "訪問記録").click();
      const visitRecord = calls.pop();
      assert.equal(visitRecord.section, "records");
      assert.equal(visitRecord.workTarget.visit, 41);
      assert.equal(visitRecord.workTarget.prescription, 23);
      button(flow, "報告書").click();
      const report = calls.pop();
      assert.equal(report.section, "reports");
      assert.equal(report.workTarget.section, "reports");
      const record = {...visit, visit_created_at: origin.created, visit_kind: visit.kind, visit_status: "done", status: "confirmed", record_id: 9};
      const patientFlow = sandbox.pharmacyFlow("dispensing", {patient: 17}, chart);
      root.append(patientFlow);
      button(patientFlow, "報告書").click();
      const unselected = Object.assign(() => true, {workTarget: calls.pop().workTarget});
      assert.equal(unselected.workTarget.visit, undefined);
      assert.equal(unselected.workTarget.section, "reports");
      patientFlow.remove();
      for (const status of ["draft", "confirmed"]) {
        assert.ok(sandbox.pharmacySelectVisit({...record, status}, unselected, origin.created, true, "records"));
        assert.equal(unselected.workTarget.section, "records");
      }
      const records = [{...record, visit_id: 42, record_id: 10}, record];
      const chartTurn = Object.assign(() => true, {workTarget: visitRecord.workTarget});
      const visitCard = sandbox.pharmacyVisitRecords(17, chartTurn, async () => ({records}), () => {});
      await visitCard.registerReady;
      const visitEntry = visitCard.querySelector(".pharmacy-selected").querySelector("details");
      assert.equal(visitEntry.open, true);
      root.append(visitCard);
      model.patient = 17;
      visitEntry.ontoggle();
      assert.equal(visitEntry.querySelector(".visit-report-form"), null);
      button(visitEntry, "報告書を開く").click();
      const fromRecord = calls.pop();
      assert.deepEqual([fromRecord.section, fromRecord.patient, fromRecord.workTarget.visit, fromRecord.workTarget.created],
        ["reports", 17, 41, origin.created]);
      visitCard.remove();
      const recordMenu = sandbox.pharmacyRegisterFlow(visitCard, 17, chartTurn, "records");
      assert.equal(active(recordMenu).textContent, "訪問記録");
      assert.ok(button(recordMenu, "報告書"));
      const card = sandbox.pharmacyVisitRecords(17, unselected,
        async () => ({records}), () => {});
      await card.registerReady;
      const selected = card.querySelector(".pharmacy-selected").querySelector("details");
      assert.match(content(selected.querySelector("summary")), /訪問番号 41 ・ 記録ID 9/);
      assert.equal(selected.matchesWorkTarget({...unselected.workTarget, created: origin.created + 1}), false);
      assert.equal(selected.matchesWorkTarget(unselected.workTarget), true);
      assert.equal(selected.open, true);
      assert.equal(card.querySelectorAll(".pharmacy-entry").length, 2);
      sandbox.documentOpener = () => null;
      button(flow, "報告書").click();
      assert.equal(calls.pop().section, "reports");
      const data = {kinds: {}, reports: [], recipient_limit: 50};
      const draft = (id, created = origin.created) => {
        const target = {patient: 17, visit: id, created};
        const visit = sandbox.visitReportSource(records, target);
        return sandbox.visitReportForm(17, null, {
          fixed: options => sandbox.fixedReportFields({...options, data, reload: () => {}}), source: {records, target, visit}})
          .querySelector('[name="record_id"]');
      };
      assert.equal(draft(41).value, "9");
      assert.equal(draft(41, origin.created + 1).value, "");
      assert.equal(draft(43).value, "");
      records.push({...record, record_id: 11});
      assert.equal(draft(41).value, "");
      sandbox.api = async (route, params) => {
        assert.equal(route, "hc/visits");
        assert.deepEqual({...params}, {patient: 17, visit: 41});
        return {items: [visit]};
      };
      const picker = sandbox.chooseRecordVisit(17, {records: []}, () => {}, report.workTarget);
      root.append(picker);
      await settle();
      assert.equal(picker.querySelector('[name="visit_id"]').value, "41");
      sandbox.api = read;
      sandbox.setScreen = saved.setScreen;
      model.page = root;
      const field = detail.querySelector(".cards").querySelector("select");
      edit(field, "done");
      await button(flow, "スケジュール").onclick();
      assert.equal(reviews.at(-1).title, "未保存の入力があります");
      assert.equal(field.value, "done");
      assert.equal(posts.length, 0);
      sandbox.setScreen = screen => calls.push(screen);
      model.actor++;
      button(flow, "報告書").click();
      assert.equal(calls.pop(), "patients", "the chart stays on screen, so its menu works for the next operator");
      model.scope = "mine";
      button(flow, "報告書").click();
      assert.equal(calls.length, 0);
    } finally {Object.assign(sandbox, saved);}
  });
}

async function checkResumeOrder() {
  await withDispensingDraft(async ({root, row, rx, posts}) => {
    const first = {...row, visit_id: 41, visit_created_at: 125};
    const second = {...first, order_id: 9, kind: "temporary"};
    const selected = {patient: 17, prescription: 23, visit: 41, created: 125, current: sandbox.careScopeGuard()};
    const reads = [];
    let candidates = [first, second];
    let record = second;
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: candidates, focus_order_id: first.order_id};
      assert.ok(route.endsWith(".order"));
      reads.push(params.id);
      return {record, prescription: rx(23)};
    };
    const open = async workTarget => {
      sandbox.showDispensingBoard({patient: 17, prescription: 23, workTarget});
      await settle();
      return root.querySelector(".dispensing-detail");
    };
    const chooser = await open(selected);
    assert.deepEqual(reads, []);
    assert.match(content(chooser), /指図を選んでください/);
    assert.equal(chooser.querySelectorAll(".dispensing-entry")[1].querySelector("strong").textContent, "臨時");
    assert.match(content(chooser.querySelector(".dispensing-entry")), /監査/);
    await chooser.querySelectorAll(".dispensing-entry")[1].onclick();
    assert.deepEqual(reads, [9]);
    assert.match(content(chooser.querySelector(".pharmacy-flow")), /指図 9/);
    const back = button(chooser, "同じ処方の指図を選び直す");
    assert.ok(back);
    const result = chooser.querySelector(".cards").querySelector("select");
    edit(result, "done");
    await back.onclick();
    assert.equal(result.value, "done");
    assert.equal(chooser.querySelector(".cards").querySelector("select"), result);
    edit(result, "");
    second.step = "stapling";
    await back.onclick();
    assert.deepEqual(reads, [9]);
    const updated = chooser.querySelectorAll(".dispensing-entry");
    assert.equal(updated.length, 2);
    assert.match(content(updated[1]), /ホチキス止め/);
    assert.equal(document.activeElement, updated[1]);
    await button(chooser, "一覧に戻る").onclick();
    assert.match(content(root.querySelector(".pharmacy-flow")), /指図 9/);
    const resume = {...selected, order: 9, orderKind: "temporary"};
    const detail = await open(resume);
    assert.deepEqual(reads, [9, 9]);
    assert.match(content(detail), /臨時/);
    await button(detail, "同じ処方の指図を選び直す").onclick();
    assert.deepEqual(reads, [9, 9], "resuming and switching never preselects the first order");
    assert.equal(document.activeElement, detail.querySelectorAll(".dispensing-entry")[1]);
    record = first;
    await detail.querySelectorAll(".dispensing-entry")[0].onclick();
    assert.match(content(detail.querySelector(".pharmacy-flow")), /指図 8/);
    record = second;
    const refreshed = await open(selected);
    await refreshed.querySelectorAll(".dispensing-entry")[1].onclick();
    candidates = [first];
    await button(refreshed, "同じ処方の指図を選び直す").onclick();
    assert.equal(refreshed.querySelectorAll(".dispensing-entry").length, 1);
    assert.doesNotMatch(content(refreshed), /指図 9/);
    assert.equal(refreshed.querySelector(".record-actions"), null);
    record = {...second, visit_status: "cancelled"};
    candidates = [record];
    const cancelled = await open(selected);
    assert.match(content(cancelled.querySelector(".dispensing-entry")), /訪問取消済み/);
    await cancelled.querySelector(".dispensing-entry").onclick();
    assert.doesNotMatch(content(cancelled.querySelector(".pharmacy-flow")), /訪問ID 41/);
    assert.doesNotMatch(content(cancelled), /関連訪問が変わりました/);
    candidates = [first, second];
    for (const change of [{kind: "regular"}, {visit_id: 42}, {visit_created_at: 126}, {status: "cancelled"}]) {
      record = {...second, ...change};
      const choices = await open(selected);
      await choices.querySelectorAll(".dispensing-entry")[1].onclick();
      assert.match(content(choices), /関連訪問が変わりました/);
      assert.equal(choices.querySelector(".record-actions"), null);
    }
    for (const change of [{kind: "regular"}, {visit_created_at: 126}, {visit_id: 42}, {status: "cancelled"}, {visit_status: "cancelled"}]) {
      record = {...second, ...change};
      const stale = await open(resume);
      assert.match(content(stale), /関連訪問が変わりました/);
      assert.equal(stale.querySelector(".record-actions"), null);
      const menu = root.querySelector(".pharmacy-flow");
      assert.match(content(menu), /処方ID 23/);
      if (change.visit_status === "cancelled") assert.doesNotMatch(content(menu), /訪問ID 41/);
      else assert.match(content(menu), /訪問ID 41/);
      assert.doesNotMatch(content(menu), /指図 9/);
      assert.equal(resume.order, 9);
      sandbox.showDispensingBoard({patient: 17, workTarget: selected});
      await settle();
      await root.querySelectorAll(".dispensing-entry")[1].onclick();
      const panel = root.querySelector(".dispensing-detail");
      assert.match(content(panel), /関連訪問が変わりました/);
      assert.equal(panel.querySelector(".record-actions"), null);
    }
    record = {...second, visit_id: null};
    assert.match(content(await open({...resume, sourceOnly: true})), /移動元の訪問ID 41/);
    record = {...second, visit_id: 42};
    assert.match(content(await open({...resume, visit: null})), /関連訪問が変わりました/);
    const origin = {date: "2026-11-23", staff: 3, time: "10:15", visitId: 41, created: 125, current: selected.current};
    record = {...second, visit_date: "2026-11-25", start_time: "14:00", staff_id: 4};
    const moved = await open({...resume, back: origin});
    assert.match(content(moved.querySelector(".pharmacy-flow")), /11\/25.*14:00/);
    assert.equal(origin.date, "2026-11-25");
    assert.equal(origin.staff, "all");
    record = {...record, visit_created_at: 126, visit_date: "2026-11-26"};
    await open({...resume, back: origin});
    assert.equal(origin.date, "2026-11-25", "an unrelated replacement cannot change the return day");
    record = {...second, visit_status: "cancelled", visit_created_at: 126};
    await open({...resume, back: origin});
    assert.ok(origin.workVisit);
    record = {...second, visit_status: "cancelled"};
    await open({...resume, back: origin});
    assert.equal(origin.workVisit, false);
    assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /訪問ID 41|指図 9/);
    // A prescription can be voided while dispensing is open. The order still needs removal controls.
    record = {...second, step: "set", voided: true, stale: true};
    const voided = await open(resume);
    assert.match(content(voided), /処方が取り消されました/);
    assert.ok(button(voided, "取り外しを記録"));
    const checkVoided = () => {
      assert.equal(root.querySelectorAll(".pharmacy-flow").length, 2);
      for (const menu of root.querySelectorAll(".pharmacy-flow")) {
        assert.match(content(menu), /訪問ID 41/);
        assert.doesNotMatch(content(menu), /処方ID|指図 9/);
      }
    };
    checkVoided();
    candidates = [{...first, voided: true, stale: true}, record];
    const removed = await open(selected);
    assert.equal(removed.querySelectorAll(".dispensing-entry").length, 2);
    checkVoided();
    const {setScreen, api} = sandbox;
    const calls = [];
    try {
      sandbox.api = async route => {
        if (route.endsWith(".board")) return {items: [], focus_order_id: null};
        if (route.endsWith("/episodes")) return {items: []};
        return {items: [{...rx(23), voided_at: 200}]};
      };
      const empty = await open(selected);
      assert.match(content(empty), /処方が取り消されました/);
      assert.equal(button(empty, "以前の処方を表示"), null);
      checkVoided();
      sandbox.setScreen = (key, options) => calls.push({key, ...options});
      sandbox.api = async () => {throw new Error("合成の一時エラー");};
      const workTarget = {...selected, prescription: null};
      sandbox.showDispensingBoard({patient: 17, visit: 41, workTarget});
      await settle();
      assert.match(content(root), /一覧を取得できませんでした/);
      const menu = root.querySelector(".pharmacy-flow");
      button(menu, "報告書").click();
      assert.equal(calls[0].patient, 17);
      assert.equal(calls[0].workTarget.visit, 41);
      sandbox.api = async () => ({visits: {41: [first]}});
      await button(root, "再読込").onclick();
      assert.equal(root.querySelectorAll(".pharmacy-flow").length, 1);
      assert.equal(root.querySelector(".pharmacy-flow"), menu);
      assert.ok(root.querySelector(".dispensing-entry"));
      let linked = [first];
      sandbox.api = async route => route.endsWith(".order") ? {record: first, prescription: rx(23)} : {visits: {41: linked}};
      await root.querySelector(".dispensing-entry").onclick();
      await button(root, "一覧に戻る").onclick();
      const selectedMenu = root.querySelector(".pharmacy-flow");
      assert.match(content(selectedMenu), /訪問ID 41\s+処方ID 23\s+指図 8/);
      button(selectedMenu, "報告書").click();
      assert.equal(calls.at(-1).workTarget.order, 8);
      assert.equal(calls.at(-1).workTarget.orderKind, "regular");
      button(root, "処方を選んで指図を作成").click();
      assert.equal(calls.at(-1).workTarget, workTarget, "start another order from the original visit");
      linked = [first, second];
      await button(root, "一覧を更新").onclick();
      await settle();
      assert.match(content(root.querySelector(".pharmacy-flow")), /指図 8/);
      linked = [second];
      await button(root, "一覧を更新").onclick();
      await settle();
      assert.match(content(root.querySelector(".pharmacy-flow")), /訪問ID 41/);
      assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /指図|処方ID/);
      assert.match(content(root), /指図が変わりました/);
      // A visit can be cancelled between selecting an order and reading its detail, or before a refresh.
      const cancelledVisit = {...first, visit_status: "cancelled"};
      const assertVisitClosed = () => {
        assert.match(content(root), /訪問取消済み/);
        assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /訪問ID|指図/);
        assert.equal(button(root, "処方を選んで指図を作成"), null);
        assert.equal(root.querySelector(".dispensing-entry"), null);
        button(root.querySelector(".pharmacy-flow"), "報告書").click();
        assert.equal(calls.at(-1).workTarget.visit, undefined);
      };
      sandbox.api = async route => route.endsWith(".order") ?
        {record: cancelledVisit, prescription: rx(23)} : {visits: {41: linked}};
      linked = [first];
      await button(root, "一覧を更新").onclick();
      await settle();
      await root.querySelector(".dispensing-entry").onclick();
      assertVisitClosed();
      linked = [cancelledVisit];
      sandbox.showDispensingBoard({patient: 17, visit: 41, workTarget});
      await settle();
      assertVisitClosed();
      linked = [first];
      sandbox.showDispensingBoard({patient: 17, visit: 41, workTarget});
      await settle();
      linked = [cancelledVisit];
      const refresh = button(root, "一覧を更新");
      refresh.focus();
      await refresh.onclick();
      await settle();
      assertVisitClosed();
      const release = button(root, "絞り込み解除");
      assert.equal(document.activeElement, release, "the pressed button is gone, so focus moves to the way out");
      assert.ok(release.parentNode.classList.contains("dispensing-ended"), "a narrow screen keeps the way out visible");
      linked = [{...cancelledVisit, visit_created_at: 126}];
      sandbox.showDispensingBoard({patient: 17, visit: 41, workTarget});
      await settle();
      assert.match(content(root), /一覧を取得できませんでした/);
      assert.match(content(root.querySelector(".pharmacy-flow")), /訪問ID 41/);
      for (const invalid of [{patient: 18}, {visit: 42}, {current: () => false}]) {
        sandbox.showDispensingBoard({patient: 17, visit: 41, workTarget: {...workTarget, ...invalid}});
        await settle();
        assert.match(content(root), /表示範囲を確認/);
        assert.equal(root.querySelector(".pharmacy-flow"), null);
        assert.equal(root.querySelector(".dispensing-entry"), null);
      }
    } finally {Object.assign(sandbox, {setScreen, api});}
    assert.equal(posts.length, 0);
  });
}

async function checkAuditDraft() {
  await withDispensingDraft(async ({root, detail, row, posts, reviews, model}) => {
    await root.querySelector(".dispensing-entry").onclick();
    const results = detail.querySelectorAll(".cards").filter(item => item.tagName === "fieldset");
    assert.equal(results.length, 5);
    await button(detail, "完了").onclick();
    const issues = detail.querySelector(".form-problems");
    assert.equal(document.activeElement, issues);
    assert.equal(issues.querySelectorAll("button").length, 10);
    assert.match(content(issues), /薬袋・ラベル　実施者/);
    issues.querySelectorAll("button")[7].click();
    assert.equal(document.activeElement, results[3].querySelectorAll("select")[1]);
    const result = results[0].querySelector("select");
    result.value = "not_applicable";
    result.onchange();
    await button(detail, "完了").onclick();
    assert.match(content(issues), /該当しない理由/);
    result.value = "done";
    result.onchange();
    assert.doesNotMatch(content(issues), /該当しない理由/);
    assert.equal(posts.length, 0);
    assert.equal(reviews.length, 0);
    for (const item of results) {
      const [result, person] = item.querySelectorAll("select");
      edit(result, "done");
      edit(person, "1");
    }
    row.started = true;
    row.version++;
    await button(detail, "始める").onclick();
    await settle();
    assert.equal(posts[0][1].action, "start");
    assert.equal(posts[0][1].checks, undefined);
    assert.match(reviews[0].description, /「完了」で記録/);
    assert.equal(detail.querySelector(".cards").querySelector("select").value, "done", "starting must keep audit results");
    assert.ok(sandbox.hasEditors(detail));
    await button(detail, "一覧に戻る").onclick();
    assert.equal(reviews.at(-1).title, "未保存の入力があります");
    assert.equal(document.activeElement, results[0].querySelector("select"));
    const schedule = await openSchedule(root), visit = schedule.querySelector("select"), day = schedule.querySelector("input");
    visit.selectedOptions = [visit.children[0]];
    day.validity = {valid: true};
    edit(day, "2026-11-26");
    await button(detail, "完了").onclick();
    button(detail, "予定の変更に戻る").click();
    assert.equal(document.activeElement, day);
    row.due_on = day.value;
    row.version++;
    await button(schedule, "予定を保存").onclick();
    assert.equal(posts[1][0], "pharmacy/dispensing.schedule");
    assert.equal(detail.querySelector(".cards").querySelector("select").value, "done");
    const review = sandbox.reviewAction;
    sandbox.reviewAction = () => {model.meta.write_level = "nonclinical_write"; return true;};
    await button(detail, "完了").onclick();
    assert.equal(posts.length, 2, "lost permission during review");
    assert.ok(sandbox.hasEditors(detail));
    model.meta.write_level = "clinical_confirm";
    sandbox.reviewAction = review;
    row.step = "stapling";
    row.version++;
    await button(detail, "完了").onclick();
    assert.equal(posts.length, 3);
    assert.equal(posts[2][1].expected_version, 3);
    assert.equal(Object.keys(posts[2][1].checks).length, 5);
    assert.equal(posts[2][1].checks.patient.staff_id, 1);
    assert.equal(reviews.at(-1).title, "監査を完了");
    assert.equal(sandbox.hasEditors(detail), false);
  });
}

async function checkSelectedVisit() {
  const label = "訪問ID 41 を関連訪問に選ぶ";
  const episode = {episode_id: 52, patient_id: 17, visit_id: 41, visit_created_at: 125, phase: "planned", visit_status: "planned"};
  for (const create of [true, false]) {
    await withDispensingDraft(async ({root, posts}) => {
      const read = sandbox.api, calls = [];
      sandbox.api = async (route, params) => {
        if (!route.endsWith("/episodes")) return read(route, params);
        calls.push({...params});
        if (params.visit) return {episode};
        if (params.offset) return {items: [episode], more: false};
        return {items: [{...episode, episode_id: 53, visit_id: 42}], more: true};
      };
      const workTarget = {patient: 17, visit: 41, created: 125, current: sandbox.careScopeGuard()};
      sandbox.showDispensingBoard({patient: 17, create, workTarget});
      await settle();
      const detail = root.querySelector(".dispensing-detail");
      let select;
      if (create) {
        const picker = detail.querySelector("select");
        picker.value = "23";
        await picker.onchange();
        const checkMenus = id => {
          const menus = root.querySelectorAll(".pharmacy-flow").filter(menu => !menu.hidden);
          assert.equal(menus.length, 2);
          for (const menu of menus) {
            assert.match(content(menu), /訪問ID 41/);
            if (id) assert.match(content(menu), new RegExp("処方ID " + id));
            else assert.doesNotMatch(content(menu), /処方ID/);
            assert.doesNotMatch(content(menu), /指図 8/);
          }
        };
        checkMenus(23);
        picker.value = "";
        await picker.onchange();
        checkMenus(null);
        picker.value = "24";
        await picker.onchange();
        checkMenus(24);
        assert.deepEqual(calls, [{patient: 17}, {patient: 17, visit: 41}]);
        button(detail, "指図の入力欄へ").click();
        assert.equal(document.activeElement, detail.querySelector(".record-actions"));
        select = detail.querySelector(".record-actions").querySelectorAll("select")[2];
      } else {
        await root.querySelector(".dispensing-entry").onclick();
        select = (await openSchedule(root)).querySelector("select");
      }
      assert.equal(select.value, "");
      button(detail, label).click();
      assert.equal(select.value, "52");
      assert.equal(document.activeElement, select);
      assert.ok(sandbox.hasEditors(detail));
      if (create) {
        const picker = detail.querySelector("select");
        picker.value = "23";
        await picker.onchange();
        assert.equal(picker.value, "24");
        assert.match(content(root.querySelector(".pharmacy-flow")), /処方ID 24/);
        assert.equal(select.value, "52");
      }
      assert.equal(posts.length, 0);
    });
  }
  await withDispensingDraft(async ({root}) => {
    const read = sandbox.api;
    sandbox.api = async (route, params) => route.endsWith("/episodes") ? {items: [episode]} : read(route, params);
    const workTarget = {patient: 17, visit: 41, created: 126, current: sandbox.careScopeGuard()};
    sandbox.showDispensingBoard({patient: 17, workTarget});
    await settle();
    await root.querySelector(".dispensing-entry").onclick();
    const schedule = await openSchedule(root);
    assert.equal(button(schedule, label), null);
    assert.equal(schedule.querySelector("select").value, "");
  });
}

async function checkOtherOrderVisit() {
  const visitFields = {visit_id: 41, visit_created_at: 125, visit_date: "2026-11-24", start_time: "14:30"};
  for (const visit of [null, 41]) {
    await withDispensingDraft(async ({root, row, rx}) => {
      const linked = {...row, ...visitFields}, plain = {...row, order_id: 9, prescription_id: 24};
      const episode = {episode_id: 52, patient_id: 17, phase: "planned", visit_status: "planned", ...visitFields};
      sandbox.api = async (route, params) => {
        if (route.endsWith(".board")) return {items: [linked, plain]};
        if (route.endsWith("/episodes")) return {items: [episode]};
        const record = params.id === 9 ? plain : linked;
        return {record, prescription: rx(record.prescription_id), allow_exception: false};
      };
      const workTarget = {patient: 17, ...(visit ? {visit, created: 125} : {}), current: sandbox.careScopeGuard()};
      sandbox.showDispensingBoard({patient: 17, workTarget});
      await settle();
      const open = id => root.querySelectorAll(".dispensing-entry").find(node => content(node).includes("指図 " + id)).onclick();
      await open(8);
      assert.match(content(root.querySelector(".pharmacy-flow")), /訪問ID 41/);
      await button(root, "一覧に戻る").onclick();
      await open(9);
      for (const menu of root.querySelectorAll(".pharmacy-flow")) {
        assert.match(content(menu), /処方ID 24\s+指図 9/);
        if (visit) assert.match(content(menu), /移動元の訪問ID 41/);
        else assert.doesNotMatch(content(menu), /訪問ID|14:30/, "another order's visit is not where the reader came from");
      }
      const schedule = await openSchedule(root);
      assert.equal(Boolean(button(schedule, "訪問ID 41 を関連訪問に選ぶ")), Boolean(visit));
    });
  }
}

async function checkSavedOrderConflict() {
  for (const resident of [true, false]) await withDispensingDraft(async ({root, row, model, posts}) => {
    model.resident = resident;
    row.current_version = 3;
    const read = sandbox.api, versions = [];
    sandbox.api = async (route, params) => {
      if (route.endsWith(".order")) {
        versions.push(params.version);
        if (!resident && row.version === 2) {
          const result = await read(route, params);
          result.record.version = 3;
          return result;
        }
        if (params.version === 2) throw Object.assign(new Error("合成の版競合"), {code: "version_conflict"});
      }
      return read(route, params);
    };
    sandbox.showDispensingBoard({patient: 17, workTarget: {patient: 17, current: sandbox.careScopeGuard()}});
    await settle();
    const area = root.querySelector(".dispensing-detail");
    await root.querySelector(".dispensing-entry").onclick();
    const schedule = await openSchedule(root);
    const delivery = schedule.querySelector("input"), picker = schedule.querySelector("select");
    picker.selectedOptions = [picker.children[0]];
    delivery.validity = {valid: true};
    edit(delivery, "2026-12-23");
    row.version = 2;
    await button(schedule, "予定を保存").onclick();
    await settle();
    assert.match(content(area), /指図 8 を保存しました.*版が変わりました/);
    assert.equal(button(area, "再読込"), null);
    assert.equal(button(area, "予定を保存"), null);
    row.version = 3;
    const refresh = button(area, "一覧を更新");
    assert.match(refresh.className, /\bbutton-primary\b/);
    assert.doesNotMatch(button(area, "一覧に戻る").className, /\bbutton-primary\b/);
    await refresh.onclick();
    await settle();
    const fresh = root.querySelector(".dispensing-entry");
    assert.equal(document.activeElement, fresh);
    await fresh.onclick();
    await settle();
    assert.deepEqual(versions, resident ? [1, 2, 3] : [undefined, undefined, undefined]);
    assert.match(content(area), /工程の記録/);
    assert.equal(posts.length, 1);
    assert.equal(posts[0][0], "pharmacy/dispensing.schedule");
  });
}

async function checkSavedOrder() {
  for (const create of [true, false]) {
    for (const change of [null, {visit_created_at: 126}, {version: 3, current_version: null}, {kind: "temporary"},
      {version: 1}, {visit_created_at: 126, version: 3}, {kind: "temporary", version: 3}, {version: 3, voided: true}]) {
      await withDispensingDraft(async ({root, row, posts}) => {
        row.current_version = 3;
        const workTarget = {patient: 17, current: sandbox.careScopeGuard()};
        const read = sandbox.api;
        sandbox.api = async (route, params) => route.endsWith("/episodes") ?
          {items: [{episode_id: 52, patient_id: 17, visit_id: 41, visit_created_at: 125}]} : read(route, params);
        sandbox.showDispensingBoard({patient: 17, workTarget, create});
        await settle();
        const detail = root.querySelector(".dispensing-detail");
        let visit;
        if (create) {
          const picker = detail.querySelector("select");
          picker.value = "23";
          await picker.onchange();
          visit = detail.querySelector(".record-actions").querySelectorAll("select")[2];
        } else {
          await root.querySelector(".dispensing-entry").onclick();
          const schedule = await openSchedule(root);
          schedule.querySelector("input").validity = {valid: true};
          visit = schedule.querySelector("select");
        }
        visit.selectedOptions = [visit.children[1]];
        edit(visit, "52");
        Object.assign(row, {version: 2, visit_id: 41, visit_created_at: 125, episode_id: 52});
        sandbox.api = async (route, params) => {
          if (route.endsWith(".order")) throw new Error("合成の一時エラー");
          return read(route, params);
        };
        await button(detail, create ? "指図を作成" : "予定を保存").onclick();
        await settle();
        assert.match(content(detail), /指図 8 を保存しました/);
        assert.match(content(root.querySelector(".pharmacy-flow")), /訪問ID 41\s+処方ID 23\s+指図 8/);
        sandbox.api = read;
        Object.assign(row, change);
        await button(detail, "再読込").onclick();
        assert.equal(posts.length, 1);
        if (change) {
          assert.match(content(detail), /保存した指図を照合できませんでした/);
          assert.equal(button(detail, "始める"), null);
          assert.doesNotMatch(content(root.querySelector(".pharmacy-flow")), /指図 8/);
        } else {
          assert.ok(button(detail, "始める"));
        }
      });
    }
  }
}

async function checkOrderDraft() {
  await withDispensingDraft(async h => {
    h.page = () => ({items: [23, 24].map(id => ({...h.rx(id), institution: "合成診療所", department: "内科",
      prescription_kind: id === 23 ? "regular" : "temporary"})), more: false});
    await h.create();
    const picker = h.detail.querySelector("select");
    assert.match(content(picker.options[1]), /定期.*処方ID 23.*合成診療所.*内科/);
    assert.match(content(picker.options[2]), /臨時.*処方ID 24.*合成診療所.*内科/);
    picker.value = "23";
    await picker.onchange();
    const editor = h.detail.querySelector(".record-actions"), visit = editor.querySelectorAll("select")[2];
    visit.selectedOptions = [visit.children[0]];
    let finish;
    h.write = () => new Promise(resolve => {finish = () => resolve({record: {...h.row}});});
    const sent = button(editor, "指図を作成").onclick();
    await settle();
    picker.value = "24";
    await picker.onchange();
    assert.equal(h.reviews.at(-1).title, "保存結果を確認しています", "unchanged defaults are still being saved");
    assert.equal(picker.value, "23");
    assert.equal(h.posts.length, 1);
    finish();
    await sent;
    assert.equal(sandbox.hasEditors(h.root), false);
  });
  await withDispensingDraft(async h => {
    await h.create();
    const picker = h.detail.querySelector("select");
    const pick = id => {picker.value = String(id); return picker.onchange();};
    await pick(23);
    const editor = h.detail.querySelector(".record-actions");
    const priority = editor.querySelectorAll("select")[1], day = editor.querySelector("input");
    edit(priority, "urgent");
    edit(day, "2026-11-26");
    await pick(24);
    assert.equal(picker.value, "23", "declining a change keeps the selected prescription");
    await button(h.root, "患者を選び直す").onclick();
    assert.equal(h.detail.querySelector(".record-actions"), editor);
    assert.equal(day.value, "2026-11-26");
    assert.equal(document.activeElement, priority);
    assert.equal(h.reviews.length, 2);
    h.discard = true;
    await pick(24);
    assert.equal(picker.value, "24");
    assert.notEqual(h.detail.querySelector(".record-actions"), editor);
    assert.equal(h.detail.querySelector(".record-actions").querySelectorAll("select")[1].value, "normal");
    assert.equal(sandbox.hasEditors(h.root), false);
    assert.equal(h.posts.length, 0);
    const selected = h.detail.querySelector(".record-actions"), visit = selected.querySelectorAll("select")[2];
    visit.selectedOptions = [visit.children[0]];
    edit(selected.querySelector("input"), "2026-12-01");
    h.row.prescription_id = 24;
    h.discard = false;
    const save = button(selected, "指図を作成");
    await Promise.all([save.onclick(), save.onclick()]);
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].prescription, 24);
    assert.equal(h.posts[0][1].due_on, "2026-12-01");
    assert.equal(h.reviews.at(-1).title, "調剤の指図を確認");
    assert.equal(sandbox.hasEditors(h.root), false);
    assert.ok(button(h.detail, "始める"));
  });
}

async function checkOlderDispensingPrescriptions() {
  await withDispensingDraft(async h => {
    const skipped = Array.from({length: 20}, (_, i) => ({...h.rx(i + 30),
      ...(i % 2 ? {voided_at: 1} : i % 4 ? {unreadable_targets: ["instructions.1.targets"]} : {lines: [{unreadable_direction: true}]})}));
    let finish;
    h.page = offset => offset ? new Promise(resolve => {finish = resolve;}) :
      {items: skipped, more: true, history_revision: "40"};
    await h.create();
    const more = button(h.detail, "以前の処方を表示");
    assert.doesNotMatch(content(h.detail), /起票できる処方がありません/);
    assert.match(content(h.detail), /未取得/);
    const pending = more.onclick();
    await more.onclick();
    assert.deepEqual(h.reads, [{patient: 17}, {patient: 17, offset: 20}]);
    finish({items: [h.rx(23), h.rx(23)], more: true, history_revision: "40"});
    await pending;
    const picker = h.detail.querySelector("select");
    assert.deepEqual(picker.options.map(option => option.value), ["", "23"]);
    picker.value = "23";
    await picker.onchange();
    const day = h.detail.querySelector(".record-actions").querySelector("input");
    edit(day, "2026-11-26");
    h.page = () => {throw new Error("合成の読込エラー");};
    await more.onclick();
    assert.match(content(h.detail), /読み込めませんでした/);
    h.page = () => ({items: [h.rx(23), h.rx(12)], more: false, history_revision: "40"});
    await more.onclick();
    assert.deepEqual(h.reads.slice(-2).map(params => params.offset), [22, 22]);
    assert.deepEqual(picker.options.map(option => option.value), ["", "23", "12"]);
    assert.equal(button(h.detail, "以前の処方を表示"), null);
    assert.equal(picker.value, "23");
    assert.equal(h.detail.querySelector(".record-actions").querySelector("input"), day);
    assert.ok(sandbox.hasEditors(h.detail));
    assert.equal(h.posts.length, 0);
  });
}

async function checkDispensingPageChanges() {
  await withDispensingDraft(async h => {
    let finish;
    h.page = offset => offset ? new Promise(resolve => {finish = resolve;}) :
      {items: [h.rx(23)], more: true, history_revision: "4"};
    await h.create();
    const more = button(h.detail, "以前の処方を表示"), picker = h.detail.querySelector("select");
    const pending = more.onclick();
    h.model.actor = 2;
    finish({items: [h.rx(22)], more: true, history_revision: "4"});
    await pending;
    h.model.actor = 1;
    assert.deepEqual(picker.options.map(option => option.value), ["", "23"]);
    const mismatch = more.onclick();
    finish({items: [{...h.rx(21), patient_id: 18}], more: true, history_revision: "4"});
    await mismatch;
    assert.match(content(h.detail), /照合できません/);
    const changed = more.onclick();
    finish({items: [h.rx(20)], more: false, history_revision: "5"});
    await changed;
    assert.match(content(h.detail), /処方歴が変わりました/);
    assert.deepEqual(picker.options.map(option => option.value), ["", "23"]);
    await button(h.detail, "もう一度読み込む").onclick();
    const stale = button(h.detail, "以前の処方を表示").onclick();
    await button(h.detail, "患者を選び直す").onclick();
    finish({items: [h.rx(19)], more: false, history_revision: "4"});
    await stale;
    assert.match(content(h.detail), /患者を探す/);
    assert.doesNotMatch(content(h.detail), /処方ID 19/);
  });
}

async function checkChangeImpactDispensingRegression() {
  const {rxWorkspaceHarness} = require("../rx_support");
  const h = rxWorkspaceHarness({pharmacist: true});
  const savedTarget = sandbox.pharmacyDispensingTarget;
  const savedOpen = sandbox.openPatient;
  const opened = [], docs = [];
  const ref = {patient_id: 1, prescription_id: 23, version: 2, issued_on: "2026-11-20", institution: "合成医院"};
  const orderItem = {id: 8, version: 2, kind: "order", saved_version: 1, reasons: ["changed"], step: "set",
    status: "ready", ready: false, group: "review"};
  const panel = sandbox.rxImpactPanel(1, 23, 2, rx => sandbox.el("p", rx.name));
  document.body.append(panel);
  try {
    sandbox.pharmacyDispensingTarget = target => opened.push(target);
    sandbox.openPatient = (patient, options) => docs.push([patient, options]);
    h.answers["hc/pharmacy/change-impact"] = params => params.detail ? {
      ...ref, item: orderItem, detail: {
        saved: {...ref, version: 1, name: "合成薬旧"}, current: {...ref, name: "合成薬新"},
        order: {...ref, order_id: 8, version: 2, kind: "regular", events: []},
      }} : {...ref, revision: "rev1", origin: {kind: "update", at: 1797000000}, items: [orderItem], unavailable: ["document"]};
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /変更前にセット[\s\S]*未判定/);
    const inner = panel.querySelector("details");
    inner.open = true;
    await inner.ontoggle();
    button(panel, "調剤ボードでこの指図を開く").onclick();
    assert.equal(opened.length, 1);
    assert.equal(opened[0].order, 8);
    assert.equal(opened[0].prescription, 23);
    button(panel, "この患者の文書を探す").onclick();
    const pharmacy = vm.runInContext("hc.modules.pharmacy", sandbox);
    pharmacy.openDocuments(1);
    assert.equal(docs.length, 2);
    for (const [patient, {tab, workTarget}] of docs) {
      assert.deepEqual([patient, tab, workTarget.patient, workTarget.section], [1, "sheet", 1, "documents"]);
      assert.equal(workTarget.period, undefined);
      assert.equal(workTarget.current(), true);
    }
    h.model.scope = "mine";
    h.model.scopeResolved = {patients: [2]};
    assert.ok(docs.every(([, options]) => !options.workTarget.current()));
    pharmacy.openDocuments(1);
    assert.equal(docs.length, 2, "a patient outside the new scope cannot be opened");
    assert.deepEqual(h.posts, []);
  } finally {
    sandbox.pharmacyDispensingTarget = savedTarget;
    sandbox.openPatient = savedOpen;
    panel.remove();
    h.restore();
  }
}

// #1793 L02派生。同じ監査待ち指図を開いただけで着手・完了しない。
async function checkMixedAuditRoles() {
  for (const pharmacist of [false, true]) {
    await withDispensingDraft(async ({model, root, detail, posts, reviews}) => {
      model.staff[0].qualifications = [pharmacist ? "pharmacy.pharmacist" : "core.clerk"];
      await root.querySelector(".dispensing-entry").onclick();
      await settle();
      assert.match(content(detail.querySelector(".dispensing-action-subject")), /処方ID 23.*指図 8/);
      if (!pharmacist) assert.match(content(detail), /監査と差し戻しは薬剤師/);
      for (const label of ["始める", "完了", "差し戻す"]) {
        assert.equal(Boolean(button(detail, label)), pharmacist, label);
      }
      assert.equal(posts.length + reviews.length, 0);
    });
  }
}

module.exports = [whenPharmacy(direct(checkDispensingBoard)), whenPharmacy(direct(checkRegistrationLink)),
  whenPharmacy(collected("1793 事務と薬剤師が同じ監査待ち指図を開く", checkMixedAuditRoles)),
  ...[checkRegisteredOrderResolution, checkPharmacistOrderReview, checkMissingInstructionTarget, checkInstructionPrescriptionVersion, checkEpisodeNavigation, checkPharmacyWorkflow,
    checkSelectedVisit, checkOtherOrderVisit, checkResumeOrder, checkAuditDraft, checkOrderDraft, checkSavedOrder, checkSavedOrderConflict,
    checkOlderDispensingPrescriptions, checkDispensingPageChanges, checkChangeImpactDispensingRegression]
    .map(check => whenPharmacy(collected(check.name, check)))];
