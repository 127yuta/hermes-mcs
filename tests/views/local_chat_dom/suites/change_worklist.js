"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const DAY = "2026-12-23";

async function workday(check) {
  const home = vm.runInContext("hc", sandbox), before = {...home};
  const host = sandbox.el("main"), signal = new AbortController();
  const saved = {api: sandbox.api, AbortController: sandbox.AbortController, openRegisterSearchHit: sandbox.openRegisterSearchHit};
  const calls = [], moves = [], hidden = document.hidden, active = document.activeElement;
  const staff = [{staff_id: 1, active: true, name: "合成 甲", qualifications: ["pharmacy.pharmacist"]}];
  Object.assign(home, {page: host, mode: "today", actor: 1, patient: null, scope: "all", todayPlaces: new Map(),
    readOnly: false, enabled: true, staff, resident: true, meta: {write_level: "clinical_confirm", modules: [{name: "pharmacy"}]}});
  sandbox.AbortController = AbortController;
  sandbox.openRegisterSearchHit = (...args) => moves.push(args);
  const rows = [{kind: "order", id: 3, prescription: 8, current_version: 2, label: "旧版で準備", staff: "合成 甲"},
    {kind: "contact", id: 4, label: "折返し", time: "14:00", due: DAY, recipient: "合成A院"},
    {kind: "document", id: 5, label: "提供先の再確認", recipient: "合成B院", organization: 19},
    {kind: "assessment", id: 6, label: "提案後の再評価", inquiry_id: 2, inquiry_version: 2, due: DAY}].map(
    r => ({patient_id: 1, patient: "合成 同姓甲", version: 1, ...r}));
  const reply = items => ({items, patients: 1, total: items.length, date: DAY, visits: 2});
  sandbox.api = async (route, params, {signal}) => {
    assert.equal(route, "hc/pharmacy/change-worklist");
    calls.push({params, signal});
    if (params.visits) return reply(params.visits.split(",").map(id => ({...rows[0], for_visit: +id})));
    return reply(rows.filter(row => params.owner === "mine" ? row.staff : params.owner === "unassigned" ? !row.staff : true));
  };
  document.body.append(host);
  try {await check({home, host, calls, moves, rows, reply, signal: signal.signal});}
  finally {
    signal.abort();
    host.remove();
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.hidden = hidden;
    document.activeElement = active;
  }
}

async function worklistBoard() {
  await workday(async ({host, signal, calls, moves}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    await panel.load(DAY);
    assert.equal(calls.length, 1);
    assert.match(content(host), /期限の記録なし/);
    assert.match(content(host), /1人.*作業4件/);
    assert.equal(host.querySelectorAll(".change-patient").length, 1);
    const order = button(host, "処方を開く");
    assert.match(order.getAttribute("aria-label"), /合成 同姓甲.*旧版で準備　処方 8/);
    order.onclick();
    assert.equal(moves[0][0].prescription_id, 8);
    assert.equal(moves[0][0].patient_id, 1);
    const report = button(host, "文書を開く");
    assert.match(report.getAttribute("aria-label"), /提供先の再確認　合成B院　文書 5/);
    report.onclick();
    assert.equal(moves[1][0].document_id, 5);
    assert.equal(moves[1][2].workTarget.organization, 19);
    await button(host, "自分").onclick();
    assert.equal(calls.at(-1).params.owner, "mine");
    assert.match(content(host), /作業1件/);
    assert.doesNotMatch(content(host), /折返し/);
    await button(host, "未割当").onclick();
    assert.match(content(host), /14:00/);
    assert.doesNotMatch(content(host), /旧版で準備/);
    assert.equal(calls.length, 3);
  });
}

async function changeScope() {
  await workday(async ({home, host, signal, calls, rows, reply}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    document.hidden = true;
    await panel.load(DAY);
    assert.equal(calls.length, 0);
    document.hidden = false;
    let finish;
    sandbox.api = () => new Promise(resolve => {finish = resolve;});
    const delayed = panel.load(DAY);
    home.actor = 2;
    await panel.load(DAY);
    finish(reply(rows));
    await delayed;
    assert.doesNotMatch(content(host), /合成|作業4件/);
  });
}

async function professionSwitchDiscards() {
  await workday(async ({home, host, signal, calls, rows, reply}) => {
    home.staff = [
      {staff_id: 1, active: true, name: "合成 事務", qualifications: ["core.clerk"]},
      {staff_id: 2, active: true, name: "合成 薬剤師", qualifications: ["pharmacy.pharmacist"]},
    ];
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    await panel.load(DAY);
    assert.equal(calls.length, 0, "a clerk never reads the pharmacist worklist");

    let finish;
    sandbox.api = (route, params, options) => {calls.push({params, signal: options?.signal}); return new Promise(resolve => {finish = resolve;});};
    home.actor = 2;
    const pending = panel.load(DAY);
    home.actor = 1;
    finish(reply(rows));
    await pending;
    assert.equal(calls.length, 1, "the pharmacist starts one read");
    assert.doesNotMatch(content(host), /旧版で準備|作業4件/);

    await panel.load(DAY);
    assert.equal(calls.length, 1, "switching back to the clerk does not read it again");
    assert.doesNotMatch(content(host), /旧版で準備|作業4件/);

    home.actor = 2;
    home.meta.write_level = "clinical_confirm";
    sandbox.api = (route, params, options) => {calls.push({params, signal: options?.signal}); return new Promise(resolve => {finish = resolve;});};
    const permissionRead = panel.load(DAY);
    home.meta.write_level = "nonclinical_write";
    finish(reply(rows));
    await permissionRead;
    assert.equal(calls.length, 2, "the pharmacist starts a second read");
    assert.doesNotMatch(content(host), /旧版で準備|作業4件/, "a response read without clinical permission is not applied");

    sandbox.api = (route, params, options) => {calls.push({params, signal: options?.signal}); return reply(rows);};
    home.meta.write_level = "clinical_confirm";
    await panel.load(DAY);
    assert.equal(calls.length, 3, "a later read with permission starts afresh");
    assert.match(content(host), /旧版で準備/);
  });
}

async function settingsReloadDiscards() {
  await workday(async ({home, host, signal, calls, rows, reply}) => {
    for (const mutate of [
      () => {home.meta = {...home.meta, modules: []};},
      () => {home.meta.modules.splice(0);},
    ]) {
      home.meta = {...home.meta, modules: [{name: "pharmacy"}]};
      const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
      host.replaceChildren(panel.box);
      let finish;
      sandbox.api = (route, params, options) => {calls.push({params, signal: options?.signal}); return new Promise(resolve => {finish = resolve;});};
      const pending = panel.load(DAY);
      mutate();
      finish(reply(rows));
      await pending;
      assert.doesNotMatch(content(host), /旧版で準備|作業4件/);
      host.replaceChildren();
    }
    assert.equal(calls.length, 2);
  });
}

async function visitBatch() {
  await workday(async ({home, host, calls, moves}) => {
    home.mode = "visits";
    for (const id of [3, 4]) sandbox.appendScheduleWork(host,
      {visit_id: id, visit_date: DAY, patient_id: 1, status: "planned"});
    await settle();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].params.visits, "3,4");
    assert.equal(host.querySelectorAll("button").length, 2);
    host.querySelector("button").onclick();
    assert.equal(moves[0][0].prescription_id, 8);
    home.actor = 2;
    host.querySelector("button").onclick();
    assert.equal(moves.length, 1);
  });
}

async function staleCallback() {
  await workday(async ({host}) => {
    for (const items of [[], [{thread_id: 4, last_id: 2, open: true}], [{thread_id: 4, last_id: 1, open: false}]]) {
      sandbox.api = async () => ({items, choices: {}, recipients: []});
      const area = sandbox.contactAdder("続きを記録", {patient_id: 1}, {
        threadId: 4, expectedLastId: 1, current: () => true, saved() {}}).area;
      host.replaceChildren(area);
      area.reveal();
      await settle();
      assert.match(content(area), /折返しの記録が変わりました/);
      assert.equal(area.querySelector("form"), null);
    }
  });
}

module.exports = [
  whenPharmacy(collected("1588 折返しの終了や元版の変更を新規入力に置き換えない", staleCallback)),
  whenPharmacy(collected("1588 正本と期限を読み、担当ごとに再照会して同じ宛先へ戻る", worklistBoard)),
  whenPharmacy(collected("1588 非表示と職員交代を越えて旧患者を表示しない", changeScope)),
  whenPharmacy(collected("1971 設定再読込で職種構成が変わった応答を捨てる", settingsReloadDiscards)),
  whenPharmacy(collected("1971 事務と薬剤師の交代で専用一覧と旧応答を残さない", professionSwitchDiscards)),
  whenPharmacy(collected("1588 同日再訪を一括で読み職員交代後は開かない", visitBatch)),
];

// Each role sees the same day. The two visits used the same medicine name, never the same observed range.
async function shiftChange() {
  for (const role of ["assigned", "cover_pharmacist", "office", "out_of_scope"]) {
    await workday(async ({host, home, rows, moves, calls, signal, reply}) => {
      const actor = {assigned: 1, cover_pharmacist: 2, office: 3, out_of_scope: 4}[role];
      home.actor = actor;
      home.staff = [{staff_id: actor, name: "合成 職員", active: true,
        qualifications: role === "office" ? ["core.clerk"] : ["pharmacy.pharmacist"]}];
      if (role === "office") home.meta.write_level = "nonclinical_write";
      if (role === "out_of_scope") Object.assign(home, {scope: "mine", scopeResolved: {patients: [2]}});
      const pending = [rows[1], {...rows[2], recipient: "合成 居宅", label: "文書の処方を再確認"}];
      const before = [{...rows[0]}, {...rows[2], id: 8, organization: 21, recipient: "合成 医院"}, pending[1]];
      let state = before;
      sandbox.api = async (route, params) => {
        assert.equal(route, "hc/pharmacy/change-worklist");
        assert.equal(params.actor, actor);
        calls.push(route);
        return role === "out_of_scope" ? {...reply([]), patients: 0} : reply(state);
      };
      const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
      host.append(panel.box);
      await panel.load(DAY);
      if (role === "office" || role === "out_of_scope") {
        assert.equal(panel.box.hidden, true);
        assert.equal(calls.length, role === "office" ? 0 : 1);
        assert.doesNotMatch(content(host), /合成|折返し/);
        return;
      }
      assert.match(content(host), /旧版で準備/);
      assert.match(content(host), /合成 医院/);
      assert.equal(host.querySelectorAll(".change-action").length, 3);
      state = pending;
      await panel.load(DAY);
      assert.doesNotMatch(content(host), /旧版で準備|合成 医院/);
      assert.match(content(host.querySelector(".change-action")), /折返し[\s\S]*期限.*14:00/);
      assert.equal(host.querySelectorAll(".change-action").length, 2);
      const report = button(host, "文書を開く");
      assert.match(report.getAttribute("aria-label"), /文書の処方を再確認　合成 居宅　文書 5/);
      report.onclick();
      assert.equal(moves.length, 1);
      assert.equal(moves[0][0].patient_id, 1);
      assert.equal(moves[0][0].document_id, 5);
      assert.equal(moves[0][2].workTarget.organization, 19);
      const morning = {starts_on: "2026-12-21", ends_on: DAY, timing: "morning", place_kind: "calendar",
        place: "居間", source: "direct", current: true, result: "set"};
      const bag = {...morning, timing: "evening", place_kind: "bag", place: "別袋", source: "family"};
      assert.match(sandbox.homeObservationText(morning), /カレンダー.*2026-12-23.*朝.*職員が現認/);
      assert.match(sandbox.homeObservationText(bag), /別袋.*夕.*家族の申告/);
      assert.doesNotMatch(sandbox.homeObservationText(bag), /現認/);
    });
  }
}
module.exports.push(whenPharmacy(collected("1588 同姓・同名薬の引継ぎで再監査と再提供を別に扱う", shiftChange)));

async function resumeEditedWork() {
  await workday(async ({host, signal, rows, reply}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    await panel.load(DAY);
    const group = host.querySelectorAll(".change-action")[1], editor = sandbox.el("textarea");
    group.append(editor);
    editor.value = "合成の入力";
    editor.focus();
    sandbox.trackEditor(editor, true, "折返し");
    try {
      const next = "2026-12-24", dates = [];
      let version = 1;
      sandbox.api = async (_, params) => {
        dates.push(params.date);
        return {...reply([{...rows[1], version}]), date: params.date, gaps: ["document"]};
      };
      await panel.load(next);
      assert.equal(group.verified, true);
      assert.match(content(host), /文書の根拠を一部確認できません/);
      version++;
      await panel.load(next);
      assert.deepEqual(dates, [next, next]);
      assert.equal(group.verified, false);
      assert.equal(editor.isConnected, true);
      assert.equal(editor.value, "合成の入力");
      assert.equal(document.activeElement, editor);
      assert.match(content(host), /保存を止めています/);
    } finally {sandbox.trackEditor(editor, false);}
  });
}
module.exports.push(whenPharmacy(collected("1588 翌日も入力を残し、元版が変わった作業は保存を止める", resumeEditedWork)));

async function exactUse() {
  await workday(async ({host, signal, rows, reply}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    const uses = [1, 2].map(id => ({...rows[3], id, version: id, direct_use: true, prescription_id: 6,
      position: 1, observed_at: DAY + (id === 1 ? "T11:30" : "T14:00")}));
    sandbox.api = async () => reply(uses);
    await panel.load(DAY);
    const [a, b] = host.querySelectorAll(".change-action"), requests = [];
    const data = {items: [{patient_id: 1, inquiry_id: 2, inquiry_version: 2, status: "partial", sent_at: DAY + "T08:00",
      target_drug: "合成薬", lines: [{prescription_id: 6, position: 1, drug_name: "合成薬", line_kind: "prn"}],
      history: uses.map(r => ({...r, kind: "use", result: "used", source_kind: "direct", outcome_id: r.id,
        drug_name: "合成薬", evidence: "合成根拠" + r.id, created_at: 1798000000}))}], plans: [], count: 1};
    sandbox.api = () => new Promise(resolve => requests.push(resolve));
    a.querySelector("button").onclick();
    const first = a.details.ontoggle();
    b.querySelector("button").onclick();
    const second = b.details.ontoggle();
    requests[1](data);
    await second;
    requests[0](data);
    await first;
    assert.doesNotMatch(content(a), /合成根拠/);
    assert.match(content(b), /合成根拠2/);
    assert.doesNotMatch(content(b), /合成根拠1/);
    a.querySelector("button").onclick();
    const stale = a.details.ontoggle();
    data.items[0].history[0].version++;
    requests[2](data);
    await stale;
    assert.match(content(a), /使用の記録が変わりました/);
    assert.doesNotMatch(content(a), /合成根拠/);
  });
}
module.exports.push(whenPharmacy(collected("1588 同じ提案の使用回を区別し、遅れた応答や旧版を適用しない", exactUse)));
async function worklistOrderAndDocumentVersions() {
  // B + N09: carry prescriptionVersion/orderVersion for orders and documentVersion/confirmedVersion for documents.
  await workday(async ({home, host, signal, moves, rows, reply}) => {
    rows[0] = {...rows[0], visit_id: 17};
    rows[2] = {...rows[2], id: 5, visit_id: 6, version: 4, edition: 2, document_kind: "pharmacy.visit_report",
      organization: 19, contact: 7, relation: "physician", label: "訂正後の提供先を再確認"};
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    host.append(panel.box);
    await panel.load(DAY);

    // 1. Order click carries both prescriptionVersion (current_version) and orderVersion (version), plus back.
    button(host, "処方を開く").onclick();
    assert.equal(moves.length, 1);
    assert.equal(moves[0][0].prescription_id, 8);
    assert.equal(moves[0][2].expectedVersion, 2, "expectedVersion carries current_version");
    assert.equal(moves[0][2].workTarget.prescriptionVersion, 2);
    assert.equal(moves[0][2].workTarget.orderVersion, 1);
    assert.equal(moves[0][2].workTarget.order, 3);
    assert.equal(moves[0][2].workTarget.visit, 17);
    assert.ok(moves[0][2].workTarget.back?.changeWork);

    // 2. Document click carries documentVersion and confirmedVersion separately (never expectedVersion).
    button(host, "文書を開く").onclick();
    assert.equal(moves.length, 2);
    assert.equal(moves[1][0].document_id, 5);
    assert.equal(moves[1][2].expectedVersion, undefined, "document never reuses prescription expectedVersion");
    assert.equal(moves[1][2].workTarget.documentVersion, 4);
    assert.equal(moves[1][2].workTarget.confirmedVersion, 2);
    assert.equal(moves[1][2].workTarget.documentReviewReason, "訂正後の提供先を再確認");

    // 3. Same patient/visit/document/recipient with version/edition 4/2 -> 5/3 produces distinct version context.
    rows[2] = {...rows[2], version: 5, edition: 3};
    await panel.load(DAY);
    button(host, "文書を開く").onclick();
    assert.equal(moves.length, 3);
    assert.equal(moves[2][2].workTarget.documentVersion, 5);
    assert.equal(moves[2][2].workTarget.confirmedVersion, 3);

    // 4. Unconfirmed document (edition null or 0) keeps confirmedVersion as null, never 0.
    for (const edition of [null, 0, undefined]) {
      rows[2] = {...rows[2], version: 6, edition};
      await panel.load(DAY);
      button(host, "文書を開く").onclick();
      const last = moves.at(-1)[2].workTarget;
      assert.equal(last.documentVersion, 6);
      assert.equal(last.confirmedVersion, null, `unconfirmed edition (${edition}) must not become 0`);
    }

    // 5. Return & switch owner filter ("mine") drops unassigned rows and prevents stale navigation;
    //    delayed response during actor switch is discarded.
    await button(host, "自分").onclick();
    assert.equal(button(host, "文書を開く"), null);
    let releaseDelayed;
    sandbox.api = () => new Promise(resolve => {releaseDelayed = resolve;});
    const pending = panel.load(DAY);
    home.actor = 2;
    releaseDelayed(reply(rows));
    await pending;
    assert.doesNotMatch(content(host), /処方 8|文書 5/);
  });

  // B end-to-end: (i) both match, (ii) transfer-only rx 2->3 stops focusRegisterHit,
  // (iii) order 1->2 only opens rx 2 then dispensing handoffRead catches mismatch (pharmacist & non-pharmacist & denied),
  // (iv) cancelled/missing target stops cleanly.
  const realOpenRegisterSearchHit = sandbox.openRegisterSearchHit;
  await workday(async ({home, host}) => {
    const saved = {setScreen: sandbox.setScreen, api: sandbox.api, hcPost: sandbox.hcPost};
    const posts = [], handoffCalls = [];
    sandbox.hcPost = async (...a) => {posts.push(a); return {record: {}};};
    sandbox.openRegisterSearchHit = realOpenRegisterSearchHit;
    try {
      home.meta = {...home.meta, modules: [{name: "pharmacy", search: {prescriptions: {
        label: "処方", section: "prescriptions", records: {prescription_id: "処方"}}}}]};
      const runRxJump = async renderedVersion => {
        let opened;
        sandbox.setScreen = (_, opts) => {opened = opts;};
        sandbox.pharmacyOpenRegister({
          patient: 1, prescription: 8, prescriptionVersion: 2, order: 3, orderVersion: 1,
          back: {screen: "today", changeWork: true, current: sandbox.careScopeGuard()},
        }, "prescriptions");
        assert.ok(opened && opened.onShown);
        home.mode = "patients";
        home.patient = 1;
        home.patientIdentity = {patient_id: 1, name: "合成 同姓甲"};
        const nodes = [];
        if (renderedVersion != null) {
          const entry = sandbox.el("details", null, "rx-entry", sandbox.el("summary", "処方 8"));
          entry.registerVersion = renderedVersion;
          sandbox.registerRecord(entry, {patient_id: 1, prescription_id: 8, version: renderedVersion}, "prescription_id", "pharmacy");
          nodes.push(entry);
        }
        const card = sandbox.card("処方", nodes, {wide: true});
        card.dataset.registerSection = "prescriptions";
        const heading = card.querySelector("h3");
        card.registerReady = Promise.resolve();
        home.page = sandbox.el("div", null, "hc-register", card);
        host.replaceChildren(home.page);
        heading.tabIndex = -1;
        heading.focus();
        await opened.onShown("edit");
        await settle();
        return {card, opened};
      };

      // (i) both match (rx v2)
      const matched = await runRxJump(2);
      assert.equal(matched.card.querySelector("details").open, true);
      assert.match(content(matched.card), /選んだ処方/);
      assert.doesNotMatch(content(matched.card), /選んだ処方の版を確認できません/);

      // (ii) transfer-only prescription bump 2 -> 3: blocked without confirming stale row or posting
      const bumped = await runRxJump(3);
      assert.equal(Boolean(bumped.card.querySelector("details").open), false);
      assert.match(content(bumped.card), /選んだ処方の版を確認できません/);

      // (iv) missing/voided target absent from list
      const missing = await runRxJump(null);
      assert.equal(missing.card.querySelector("details"), null);
      assert.match(content(missing.card), /選んだ処方の版を確認できません/);

      // (iii) order 1 -> 2 only: rx v2 opened, then moving to dispensing runs handoffRead and detects mismatch
      const baseRx = {prescription_id: 8, patient_id: 1, version: 2, issued_on: "2026-12-20",
        institution: "合成院", lines: [], prep_groups: [], mixes: [], instructions: []};
      const baseOrder = {order_id: 3, patient_id: 1, prescription_id: 8, version: 2, current_version: 2,
        kind: "regular", status: "open", step: "input", priority: "normal", issued_on: "2026-12-20",
        patient_name: "合成 同姓甲", events: []};
      for (const role of ["pharmacist", "clerk", "denied"]) {
        handoffCalls.length = 0;
        home.mode = "pharmacy.dispensing";
        home.patient = null;
        home.resident = true;
        home.readOnly = false;
        home.staff = [{staff_id: 1, active: true, name: "合成 甲",
          qualifications: role === "clerk" ? ["core.clerk"] : ["pharmacy.pharmacist"]}];
        home.meta = {...home.meta, write_level: role === "clerk" ? "nonclinical_write" : "clinical_confirm",
          modules: [{name: "pharmacy"}], dispensing: {kinds: {regular: "定期"}, steps: {input: "入力"}, priorities: {normal: "通常"}}};
        sandbox.api = async (route, params) => {
          handoffCalls.push([route, {...params}]);
          if (route.endsWith(".board")) return {items: [baseOrder], total: 1};
          if (route.endsWith(".order")) {
            if (role === "denied") throw Object.assign(new Error("forbidden"), {status: 403, code: "pharmacist_required"});
            return {record: baseOrder, prescription: baseRx,
              handoff: {role: "pharmacist", has_order: true, order: baseOrder, diff: null, links: [], reference_state: "verified"}};
          }
          return {items: []};
        };
        const target = {patient: 1, prescription: 8, prescriptionVersion: 2, order: 3, orderVersion: 1,
          back: {screen: "today", changeWork: true, current: sandbox.careScopeGuard()},
          current: sandbox.careScopeGuard()};
        sandbox.showDispensingBoard({patient: 1, prescription: 8, workTarget: target});
        await settle();
        const orderReq = handoffCalls.find(([r]) => r.endsWith(".order"));
        assert.ok(orderReq, `${role}: reads dispensing.order`);
        if (role === "pharmacist" || role === "denied") {
          assert.equal(orderReq[1].part, "handoff");
          assert.equal(orderReq[1].version, 1);
          assert.equal(orderReq[1].prescription_version, 2);
        }
        const boardText = content(document.getElementById("panel-view"));
        if (role === "denied") {
          assert.match(boardText, /職員のログインと閲覧範囲を確認してください/);
        } else {
          assert.match(boardText, /指図または処方の版が変わりました/, `${role}: catches order version 1 -> 2 mismatch`);
        }
      }
      // Today can point to an order linked to a visit on a different day from the due date.
      home.staff[0].qualifications = ["pharmacy.pharmacist"];
      const appointment = {patient_id: 1, visit_id: 17, visit_date: DAY, created_at: 49, status: "planned",
        kind: "pharmacy.home_visit", start_time: "09:00"};
      for (const state of ["planned", "cancelled", "reassigned"]) {
        const record = {...baseOrder, version: 1, visit_id: state === "reassigned" ? 18 : 17, visit_created_at: 49,
          visit_date: DAY, visit_status: state === "cancelled" ? state : "planned", due_on: "2026-12-25"};
        const target = {patient: 1, prescription: 8, prescriptionVersion: 2, order: 3, orderVersion: 1, visit: 17,
          back: {screen: "today", changeWork: true}, current: sandbox.careScopeGuard()};
        sandbox.api = async (route, params) => {
          if (route.endsWith(".board")) return {items: [record], total: 1};
          if (route.endsWith(".order")) return {record, prescription: baseRx,
            handoff: {role: "pharmacist", has_order: true, order: record, diff: null, links: [], reference_state: "verified"}};
          if (route === "hc/visits" && params.visit === 17 && params.patient === 1) return {items: [appointment]};
          return {items: []};
        };
        sandbox.showDispensingBoard({patient: 1, prescription: 8, workTarget: target});
        await settle();
        const detail = home.page.querySelector(".dispensing-detail");
        if (state === "planned") {
          assert.match(content(detail), /訪問ID 17/);
          let opened;
          sandbox.setScreen = (screen, options) => {opened = {screen, ...options};};
          await button(detail.querySelector(".pharmacy-flow"), "スケジュール").onclick();
          assert.deepEqual([opened.screen, opened.date, opened.chartTarget.visitId], ["visits", DAY, 17]);
          const {work} = opened.chartTarget;
          assert.equal(work.orderVersion, 1, "the appointment must not drop the order version");
          record.version++;
          for (const role of ["core.clerk", "pharmacy.pharmacist"]) {
            home.staff[0].qualifications = [role];
            const fromDay = {...work, patient: 1, visit: 17, back: {screen: "visits", visitId: 17},
              current: sandbox.careScopeGuard()};
            sandbox.showDispensingBoard({patient: 1, prescription: 8, workTarget: fromDay});
            await settle();
            const changed = home.page.querySelector(".dispensing-detail");
            assert.match(content(changed), /指図または処方の版が変わりました/, role);
            assert.equal(changed.querySelector(".record-actions"), null);
          }
        } else {
          assert.match(content(detail), /指図の状態または関連訪問が変わりました/);
          assert.equal(detail.querySelector(".record-actions"), null);
        }
      }
      assert.equal(posts.length, 0, "viewing never selects/confirms an order or writes");
    } finally {
      Object.assign(sandbox, saved);
    }
  });
}
module.exports.push(whenPharmacy(collected("N09・B 今日の指図と文書の版文脈を引き継ぎ再照合する", worklistOrderAndDocumentVersions)));

async function separateVisitAndDeadline() {
  await workday(async ({host, signal, rows, moves, reply}) => {
    const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
    const visits = [1, 2].map(visit_id => {
      const item = sandbox.el("div");
      host.append(item);
      panel.visit(item, {visit_id, patient_id: 1});
      return item;
    });
    host.append(panel.box);
    const [order, callback, report] = rows;
    const other = {...report, patient_id: 2, id: 7};
    const items = [callback, {...order, visit_id: 1}, other, report];
    sandbox.api = async () => ({...reply(items), patients: 2, gaps: ["assessment"]});
    await panel.load(DAY);
    assert.equal(panel.box.querySelectorAll(".change-patient").length, 3, "same name with different IDs stays separate");
    assert.match(content(panel.box), /確認できた分[\s\S]*再評価の根拠を一部確認[\s\S]*折返し/);
    assert.match(content(visits[0]), /旧版で準備/);
    assert.doesNotMatch(content(visits[1]), /14:00|折返し/);
    assert.equal(host.querySelectorAll(".change-due").length, 1);
    visits[0].querySelector("button").onclick();
    assert.equal(moves[0][0].prescription_id, 8, "single action from the linked visit");
    sandbox.api = async () => ({...reply([]), patients: 0, gaps: ["contact"]});
    await panel.load(DAY);
    assert.match(content(panel.box), /連絡の根拠を一部確認/);
    assert.doesNotMatch(content(panel.box), /該当する作業はありません|合成/);
    assert.equal(visits[0].querySelector("button"), null);
    assert.equal(panel.box.hidden, false);
  });
}
module.exports.push(whenPharmacy(collected("1588 連絡の期限を同日の別訪問に置かず、同名と一部取得を区別する", separateVisitAndDeadline)));

async function recheckAccess() {
  await workday(async ({home, host, signal, rows, reply}) => {
    for (const schedule of [false, true]) {
      let denial;
      sandbox.api = async () => {
        if (denial) throw denial;
        return reply([{...rows[3], for_visit: schedule ? 1 : undefined}]);
      };
      const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
      host.replaceChildren(panel.box);
      home.mode = schedule ? "visits" : "today";
      const wrapper = sandbox.el("div");
      host.append(wrapper);
      const load = () => schedule ? sandbox.scheduleWorkDay(DAY, [{slot: wrapper, visit: {visit_id: 1, patient_id: 1},
        same: () => true}]) : panel.load(DAY);
      await load();
      await settle();
      const group = host.querySelector(".change-action"), input = sandbox.el("textarea");
      group.append(sandbox.el("p", "合成の根拠"), input);
      input.value = "合成の再評価";
      sandbox.trackEditor(input, true, "再評価");
      try {
        denial = new Error("合成の通信失敗");
        await load();
        await settle();
        assert.ok(input.isConnected);
        assert.equal(group.verified, false);
        denial = Object.assign(new Error("合成の拒否"), {code: "pharmacist_required"});
        await load();
        await settle();
        assert.equal(host.querySelector("textarea"), null);
        assert.doesNotMatch(content(host), /合成|作業1件/);
        assert.match(content(host), /閲覧権限/);
      } finally {sandbox.trackEditor(input, false);}
    }
  });
}
module.exports.push(whenPharmacy(collected("1588 通信失敗と職種の再照合拒否で編集中の再評価を区別する", recheckAccess)));

async function refreshAssessment() {
  await workday(async ({host, home, signal, rows, reply}) => {
    const h = require("../rx_support").rxWorkspaceHarness({pharmacist: true});
    try {
      home.patient = null;
      const work = "hc/pharmacy/change-worklist";
      h.answers[work] = params => ({...reply(h.posts.length ? [] : [rows[3]]),
        date: params.date, patients: h.posts.length ? 0 : 1});
      h.answers["hc/pharmacy/outcomes"] = {count: 1, plans: [], items: [{
        patient_id: 1, inquiry_id: 2, inquiry_version: 2, status: "partial", version: 0,
        sent_at: DAY + "T08:00", target_drug: "合成薬", prescription_id: 6, history: [],
        lines: [{prescription_id: 6, position: 1, drug_name: "合成薬"}]}]};
      h.writes["pharmacy/outcome.record"] = body => ({ok: true, data: {record: {
        ...body.values, patient_id: 1, actor: 1, inquiry_id: 2, version: 1, inquiry_version: 2, outcome_id: 22}}});
      const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
      host.append(panel.box);
      await panel.load(DAY);
      const group = host.querySelector(".change-action");
      button(group, "評価を開く").click();
      await group.details.ontoggle();
      button(group, "再評価を記録").click();
      await settle();
      const form = host.querySelector("form");
      const values = {target: "6:1", result: "uncertain", item: "合成の痛み", informant: "本人", source_kind: "direct",
        evidence: "合成の聴取", observed_at: "2026-12-11T09:50"};
      for (const [key, value] of Object.entries(values)) form.querySelector('[name="' + key + '"]').value = value;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.posts.length, 1);
      assert.equal(h.reads.filter(([route]) => route === work).length, 2);
      assert.equal(host.querySelector(".change-action"), null);
    } finally {h.restore();}
  });
}
module.exports.push(whenPharmacy(collected("1588 再評価保存後は詳細と一覧を読み直して終了した作業を外す", refreshAssessment)));

async function contactResume() {
  const {listeners} = require("../runtime");
  await workday(async ({host, signal, rows, reply}) => {
    let contactId = 1, version = 1, time = "14:00", waiting = true, count = 0;
    const day = vm.runInContext("siteToday()", sandbox);
    sandbox.api = async route => {
      if (route === "hc/contact-followups") {
        count++;
        return {items: waiting ? [{thread_id: 4, contact_id: contactId, patient_id: 1, patient: "合成 同姓甲",
          purpose_label: "訪問前の連絡", recipient_name: "合成A院", result_label: "折返し", contacted_at: day + "T09:00",
          due_date: day, due_time: time}] : []};
      }
      assert.equal(route, "hc/pharmacy/change-worklist");
      return {...reply(waiting ? [{...rows[1], due: day, time, version}] : []), date: day};
    };
    const contacts = sandbox.contactFollowups(signal);
    const panel = sandbox.todayChangeWork(signal, contacts, null, sandbox.todayBoardPlace);
    const notice = listeners.visibilitychange.at(-1);
    const visit = sandbox.el("div");
    host.append(contacts, panel.box, visit);
    panel.visit(visit, {visit_id: 9, patient_id: 1});
    await Promise.all([contacts.loaded, panel.load(day)]);
    assert.match(content(contacts), /14:00/);
    const resume = async () => {
      document.hidden = true; notice();
      document.hidden = false; await notice();
    };
    contactId = version = 2;
    time = "15:00";
    await resume();
    assert.equal(count, 2);
    assert.match(content(contacts), /返事待ち 1件.*15:00/s);
    assert.match(content(visit), /15:00/);
    assert.doesNotMatch(content(host), /14:00/);
    assert.equal(panel.box.querySelector(".change-action"), null);
    version++;
    await resume();
    assert.ok(button(panel.box, "連絡を開く"), "different contact editions cannot share a button");
    const task = panel.box.querySelector(".change-action"), input = sandbox.el("textarea");
    task.append(input);
    input.value = "合成の折返しメモ";
    input.focus();
    sandbox.trackEditor(input, true, "折返し");
    try {
      waiting = false;
      await resume();
      assert.ok(contacts.hidden);
      assert.equal(task.verified, false);
      assert.equal(document.activeElement, input);
      assert.equal(input.value, "合成の折返しメモ");
      assert.match(content(panel.box), /保存を止めています/);
    } finally {sandbox.trackEditor(input, false);}
    await resume();
    assert.ok(contacts.hidden && panel.box.hidden);
    assert.doesNotMatch(content(visit), /15:00/);
    assert.equal(count, 5);
  });
}
module.exports.push(whenPharmacy(collected("1588 復帰時に折返しの期限と返事待ち件数を連動して更新する", contactResume)));

async function deniedAssessment() {
  await workday(async ({home, host, signal, rows, reply}) => {
    for (const schedule of [false, true]) {
      home.mode = schedule ? "visits" : "today";
      sandbox.api = async route => {
        if (route === "hc/pharmacy/outcomes") throw Object.assign(new Error(), {code: "project_not_allowed", status: 403});
        return reply([{...rows[3], for_visit: schedule ? 1 : undefined}]);
      };
      const slot = sandbox.el("div");
      host.replaceChildren(slot);
      if (schedule) sandbox.scheduleWorkDay(DAY, [{slot, visit: {visit_id: 1, patient_id: 1}, same: () => true}]);
      else {
        const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
        slot.append(panel.box);
        await panel.load(DAY);
      }
      await settle();
      const group = slot.querySelector(".change-action");
      button(group, "評価を開く").click();
      await group.details.ontoggle();
      assert.doesNotMatch(content(slot), /合成|作業1件/);
      assert.match(content(slot), /閲覧権限/);
    }
  });
}
module.exports.push(whenPharmacy(collected("1588 再評価の読取拒否で今日と訪問の作業欄から患者情報を外す", deniedAssessment)));

async function delayedAssessment(schedule, scenario, multiple = false) {
  await workday(async ({home, host, signal, rows, reply}) => {
    const h = require("../rx_support").rxWorkspaceHarness({pharmacist: true});
    const work = "hc/pharmacy/change-worklist", assessments = "hc/pharmacy/outcomes";
    const slot = sandbox.el("div");
    let releaseSave, releaseList, form, other, draftCurrent, state = "initial";
    const bind = sandbox.bindEditorDraft;
    sandbox.bindEditorDraft = (editor, identity, permitted, editable) => {
      if (identity[1] === "outcome.record" && !draftCurrent) draftCurrent = permitted;
      return bind(editor, identity, permitted, editable);
    };
    const row = {...rows[3], for_visit: schedule ? 1 : undefined};
    try {
      home.patient = null;
      home.mode = schedule ? "visits" : "today";
      host.append(slot);
      h.answers[work] = params => {
        const page = items => ({...reply(multiple ? [...items, {...row, patient_id: 2, patient: "合成乙", id: 8, inquiry_id: 3}] : items),
          date: params.date});
        if (state === "pending") return new Promise(resolve => {releaseList = () => resolve(page([row]));});
        if (state === "failed") throw new Error("合成の通信失敗");
        if (state === "removed") return page([]);
        return page([state === "revised" ? {...row, version: 2} : row]);
      };
      h.answers[assessments] = {count: 1, plans: [], items: [{
        patient_id: 1, inquiry_id: 2, inquiry_version: 2, status: "partial", version: 0,
        sent_at: DAY + "T08:00", target_drug: "合成薬", prescription_id: 6, history: [],
        lines: [{prescription_id: 6, position: 1, drug_name: "合成薬"}]}]};
      h.writes["pharmacy/outcome.record"] = () => new Promise(resolve => {releaseSave = resolve;});
      if (schedule) sandbox.scheduleWorkDay(DAY, [{slot, visit: {visit_id: 1, patient_id: 1}, same: () => true}]);
      else {
        const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
        slot.append(panel.box);
        await panel.load(DAY);
      }
      await settle();
      const visible = require("../runtime").listeners.visibilitychange.at(-1);
      const group = slot.querySelector(".change-action");
      button(group, "評価を開く").click();
      await group.details.ontoggle();
      button(group, "再評価を記録").click();
      await settle();
      form = group.querySelector("form");
      const values = {target: "6:1", result: "uncertain", item: "合成の痛み", informant: "本人", source_kind: "direct",
        evidence: "合成の聴取", observed_at: "2026-12-11T09:50"};
      for (const [key, value] of Object.entries(values)) form.querySelector('[name="' + key + '"]').value = value;
      form.dispatchEvent(new sandbox.Event("input"));
      if (multiple) {
        const second = slot.querySelectorAll(".change-action")[1];
        const original = h.answers[assessments].items[0];
        h.answers[assessments] = {count: 1, plans: [], items: [{...original, patient_id: 2, inquiry_id: 3}]};
        button(second, "評価を開く").click();
        await second.details.ontoggle();
        button(second, "再評価を記録").click();
        await settle();
        other = second.querySelector("form");
        other.querySelector('[name="evidence"]').value = "合成の別の聴取";
        other.dispatchEvent(new sandbox.Event("input"));
      }
      const save = form.onsubmit({preventDefault() {}});
      await settle();
      assert.ok(sandbox.hasEditors(group));
      document.hidden = true;
      visible();
      const deny = () => releaseSave({ok: false, status: 403, data: {error: "project_not_allowed"}});
      if (scenario === "hidden") {
        deny(); await save;
        assert.equal(slot.querySelector("form"), null);
        assert.match(content(slot), /閲覧権限/);
        return;
      }
      state = scenario === "failure" ? "revised" : scenario;
      document.hidden = false;
      const resume = visible();
      await settle();
      if (scenario === "pending") {
        deny(); await save;
        releaseList(); await resume; await settle();
        assert.doesNotMatch(content(slot), /合成|作業1件/);
        assert.equal(slot.querySelector("form"), null);
        assert.match(content(slot), /閲覧権限/);
        return;
      }
      await resume;
      assert.equal(group.verified, false);
      releaseSave(scenario === "removed" ? {unknown: true, data: {}} :
        {ok: false, status: 409, data: {error: "version_conflict"}});
      await save;
      const update = button(form, "画面を更新する");
      assert.ok(draftCurrent(), "the locked form can retire its original draft");
      for (const [key, other] of Object.entries({patient: 91, actor: 92, assignmentRevision: "other", page: sandbox.el("main")})) {
        const previous = home[key];
        home[key] = other;
        assert.equal(draftCurrent(), false, "draft must not cross " + key);
        home[key] = previous;
      }
      const times = () => h.reads.filter(([route]) => route === work).length;
      assert.equal(times(), 2);
      h.review(() => false);
      await update.onclick();
      assert.equal(times(), 2);
      assert.equal(form.querySelector('[name="evidence"]').value, "合成の聴取");
      h.review(() => true);
      if (scenario === "failure") state = "failed";
      await update.onclick();
      await settle();
      assert.equal(times(), 3, "after discarding, read the current worklist rather than the old proposal");
      assert.ok(![...slot.querySelectorAll("form")].includes(form));
      if (scenario === "failure") {
        assert.match(content(slot), /作業を確認できません/);
        assert.ok(sandbox.hasEditors(other) && !other.closest(".change-action").verified);
        assert.equal(slot.querySelector("form"), other);
        assert.equal(h.posts.length, 1);
        return;
      }
      assert.equal(slot.querySelectorAll(".change-action").length, Number(multiple) + Number(scenario === "revised"));
      assert.equal(slot.querySelectorAll("form").length, Number(multiple));
      assert.doesNotMatch(content(slot), /画面を更新する|更新前の入力/);
      if (multiple) {
        assert.equal(slot.querySelector("form"), other);
        assert.ok(sandbox.hasEditors(other) && other.closest(".change-action").verified);
        assert.equal(other.querySelector('[name="evidence"]').value, "合成の別の聴取");
      }
      assert.equal(h.posts.length, 1);
    } finally {
      if (other) sandbox.trackEditor(other, false);
      sandbox.bindEditorDraft = bind;
      if (form) sandbox.trackEditor(form, false);
      slot.refreshActorRead?.();
      h.restore();
    }
  });
}
for (const schedule of [false, true]) for (const scenario of ["hidden", "pending", "removed", "revised"]) {
  module.exports.push(whenPharmacy(collected("1588 assessment return " + (schedule ? "visits " : "today ") + scenario,
    () => delayedAssessment(schedule, scenario))));
}

for (const scenario of ["removed", "revised", "failure"]) {
  module.exports.push(whenPharmacy(collected("1588 再評価を2件編集中に片方だけ破棄 " + scenario,
    () => delayedAssessment(false, scenario, true))));
}

async function refreshBesideDraft(delayed = false) {
  const {listeners} = require("../runtime");
  await workday(async ({host, signal, rows, reply}) => {
    const day = vm.runInContext("siteToday()", sandbox);
    const saved = sandbox.MutationObserver;
    let observer, release, id = 1, time = "14:00", waiting = true, reads = 0;
    sandbox.MutationObserver = class {
      constructor(callback) {observer = callback;}
      observe() {}
      disconnect() {}
    };
    sandbox.api = async route => {
      if (route === "hc/contact-followups") return {items: waiting ? [{thread_id: 4, contact_id: id, patient_id: 1,
        patient: "合成甲", purpose_label: "訪問前の連絡", recipient_name: "合成A院", result_label: "折返し",
        contacted_at: day + "T09:00", due_date: day, due_time: time}] : []};
      assert.equal(route, "hc/pharmacy/change-worklist");
      reads++;
      const items = [{...rows[3], patient_id: 2, patient: "合成乙"}];
      if (waiting) items.unshift({...rows[1], version: id, due: day, time});
      const result = {...reply(items), date: day};
      if (delayed && reads === 2) return new Promise(resolve => {release = () => resolve(result);});
      return result;
    };
    const input = sandbox.el("textarea");
    try {
      const contacts = sandbox.contactFollowups(signal);
      const panel = sandbox.todayChangeWork(signal, contacts, null, sandbox.todayBoardPlace);
      const visible = listeners.visibilitychange.at(-1), visit = sandbox.el("div");
      host.append(contacts, panel.box, visit);
      panel.visit(visit, {visit_id: 9, patient_id: 1});
      await Promise.all([contacts.loaded, panel.load(day)]);
      assert.match(content(visit), /14:00/);
      const group = panel.box.querySelector(".change-action");
      group.append(input);
      input.value = "合成の再評価";
      sandbox.trackEditor(input, true, "再評価");
      input.focus();
      document.hidden = true; visible();
      id = 2; time = "15:00";
      document.hidden = false;
      const resume = visible();
      observer();
      if (delayed) await settle();
      else {
        await resume;
        assert.match(content(visit), /15:00/);
        assert.match(content(panel.box), /作業2件/);
        assert.doesNotMatch(content(host), /14:00/);
      }
      assert.equal(reads, 2);
      assert.match(content(contacts), /15:00/);
      waiting = false;
      await contacts.reread();
      observer();
      await settle();
      if (delayed) {release(); await resume;}
      assert.equal(reads, 3);
      assert.match(content(panel.box), /作業1件/);
      assert.equal(visit.querySelector("button"), null);
      assert.doesNotMatch(content(host), /折返し|15:00/);
      assert.equal(document.activeElement, input);
      assert.equal(input.value, "合成の再評価");
      assert.ok(group.verified && panel.box.contains(group) && sandbox.hasEditors(group));
    } finally {
      sandbox.trackEditor(input, false);
      sandbox.MutationObserver = saved;
    }
  });
}
module.exports.push(whenPharmacy(collected("1588 入力を保ったまま訪問行の期限と回答後の件数を更新", refreshBesideDraft)));

module.exports.push(whenPharmacy(collected("1588 復帰時の古い一覧が回答後に届いても期限を戻さない",
  () => refreshBesideDraft(true))));

async function draftDuringWorkRead(mode, schedule = false) {
  await workday(async ({home, host, signal, rows, reply}) => {
    const h = require("../rx_support").rxWorkspaceHarness({pharmacist: true}), saved = sandbox.crypto;
    let release, finish, finishDrop, form, slot, saves = 0;
    try {
      home.patient = null;
      sandbox.crypto = {subtle: {digest: async () => new Uint8Array(32)}};
      const row = {...rows[3], for_visit: schedule ? 1 : undefined}, route = "hc/pharmacy/change-worklist";
      h.answers[route] = reply([row]);
      h.answers["hc/pharmacy/outcomes"] = {count: 1, plans: [], items: [{
        patient_id: 1, inquiry_id: 2, inquiry_version: 2, status: "partial", version: 0,
        sent_at: DAY + "T08:00", target_drug: "合成薬", history: [], lines: []}]};
      h.writes["editor-draft"] = body => {
        const value = mode.startsWith("restore") && body.op === "read" ? '[[0,"合成の旧入力"]]' : body.value ?? null;
        const result = {ok: true, data: {value, version: "a".repeat(64)}};
        if (mode === "restore" && h.posts.length === 2) return new Promise(resolve => {finish = () => resolve(result);});
        if (body.op === "save" && ++saves === 1) return new Promise(resolve => {finish = () => resolve(result);});
        if (body.op === "drop" && (mode.startsWith("sent-") ||
            ["discard-pending", "erase-again", "erase-first", "erase-retype"].includes(mode))) {
          return new Promise(resolve => {finishDrop = (reply = result) => resolve(reply);});
        }
        return result;
      };
      let reload;
      if (schedule) {
        home.mode = "visits";
        slot = sandbox.el("div");
        host.append(slot);
        sandbox.scheduleWorkDay(DAY, [{slot, visit: {visit_id: 1, patient_id: 1}, same: () => true}]);
        await settle();
        const visible = require("../runtime").listeners.visibilitychange.at(-1);
        reload = () => {
          document.hidden = true; visible();
          document.hidden = false; visible();
        };
      } else {
        const panel = sandbox.todayChangeWork(signal, null, null, sandbox.todayBoardPlace);
        slot = panel.box;
        host.append(slot);
        reload = () => panel.load(DAY);
        await reload();
      }
      const group = slot.querySelector(".change-action");
      button(group, "評価を開く").click();
      await group.details.ontoggle();
      button(group, "再評価を記録").click();
      await settle();
      form = group.querySelector("form");
      // The synthetic DOM only implements attribute equality, and gives all controls options.
      const matches = form.matches.bind(form);
      form.matches = selector => selector === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : matches(selector);
      for (const input of form.querySelectorAll("textarea")) {
        Object.defineProperty(input, "options", {value: undefined});
        input.hasAttribute = name => input.getAttribute(name) !== null;
      }
      const field = form.querySelector('[name="evidence"]');
      const emit = type => field.dispatchEvent(new sandbox.Event(type, {bubbles: true}));
      const readAgain = outcome => {
        h.answers[route] = () => new Promise((resolve, reject) => {
          release = () => outcome === "failed" ? reject(new Error("合成の通信失敗")) :
            resolve(reply([outcome === "revised" ? {...row, version: 2} : row]));
        });
        return reload();
      };
      emit("focusin");
      if (mode === "restore-erase") {
        await settle();
        field.value = "今回の入力";
        emit("input");
        const refresh = readAgain("verified");
        field.value = "";
        emit("input");
        release(); await refresh; await settle();
        assert.deepEqual(h.posts.map(([, body]) => body.op), ["read"]);
        return;
      }
      if (mode === "restore-pending") {
        await settle();
        const restore = form.querySelector(".editor-draft-actions").querySelector("button");
        sandbox.trackEditor(form, true);
        const reload = readAgain("verified");
        await restore.onclick();
        assert.equal(h.posts.length, 1);
        assert.equal(field.value, "");
        release(); await reload; await settle();
        assert.ok(group.verified && !restore.disabled && restore.isConnected);
        await restore.onclick();
        assert.equal(h.posts.length, 2);
        assert.equal(field.value, "合成の旧入力");
        return;
      }
      if (mode === "restore") {
        await settle();
        const button = form.querySelector(".editor-draft-actions").querySelector("button");
        const restoring = button.onclick();
        await settle();
        home.assignmentRevision = "changed";
        finish();
        await restoring;
        assert.equal(field.value, "");
        assert.match(content(form), /復元を止めました/);
        return;
      }
      field.value = "合成の聴取";
      emit("input"); emit("focusout");
      await settle();
      assert.equal(saves, 1);
      if (mode === "erase-first") {
        finish(); await settle();
        field.value = "";
        emit("input");
        await settle();
        // A drop already sent must still get its receipt during verification.
        assert.ok(finishDrop);
        const refresh = readAgain("verified");
        emit("change");
        release(); await refresh; await settle();
        assert.ok(sandbox.hasEditors(group));
        finishDrop(); await settle();
        assert.deepEqual(h.posts.map(([, body]) => body.op), ["read", "save", "drop"]);
        assert.ok(!sandbox.hasEditors(group));
        return;
      }
      if (mode.startsWith("sent-")) {
        finish(); await settle();
        field.value = "";
        emit("input");
        await settle();
        assert.ok(finishDrop);
        const blur = () => {emit("change"); emit("focusout");};
        if (mode !== "sent-late-blur") blur();
        const refresh = readAgain(mode.includes("failed") ? "failed" : "revised");
        if (mode === "sent-late-blur") blur();
        if (mode.startsWith("sent-retype")) {
          field.value = "再入力した根拠";
          emit("input");
          if (mode !== "sent-retype-keep") {
            field.value = "";
            emit("input");
          }
          blur();
          assert.ok(sandbox.hasEditors(group));
        }
        if (mode.endsWith("-first")) {finishDrop(); await settle();}
        release(); await refresh;
        if (mode === "sent-retype-lost") finishDrop({ok: false, status: 503});
        else if (mode === "sent-retype-conflict") finishDrop({ok: false, status: 409});
        else if (!mode.endsWith("-first")) finishDrop();
        await settle();
        assert.deepEqual(h.posts.map(([, body]) => body.op), ["read", "save", "drop"]);
        if (mode === "sent-retype-lost" || mode === "sent-retype-conflict") {
          assert.ok(sandbox.hasEditors(group));
          assert.match(content(form), mode === "sent-retype-lost" ? /一時保存の結果を確認できません/ : /下書きの状態を確認できません/);
          return;
        }
        if (mode === "sent-retype-keep") {
          assert.equal(field.value, "再入力した根拠");
          assert.ok(sandbox.hasEditors(group));
          assert.doesNotMatch(content(form), /一時保存済み|削除を待って/);
          return;
        }
        assert.ok(!sandbox.hasEditors(group));
        assert.doesNotMatch(content(form), /削除を待って/);
        return;
      }
      if (mode.startsWith("waiting-")) {
        const outcome = mode.slice("waiting-".length);
        field.value = "";
        emit("input"); emit("focusout");
        const refresh = readAgain(outcome);
        const waiting = () => {
          assert.ok(sandbox.hasEditors(group) && !group.verified);
          assert.deepEqual(h.posts.map(([, body]) => body.op), ["read", "save"]);
        };
        if (outcome === "early") {finish(); await settle(); waiting();}
        release(); await refresh;
        if (outcome !== "early") finish();
        await settle();
        if (outcome === "revised" || outcome === "failed") {
          waiting();
          if (outcome === "revised") return;
          const retry = readAgain("verified");
          release(); await retry; await settle();
        }
        assert.deepEqual(h.posts.map(([, body]) => body.op), ["read", "save", "drop"]);
        assert.ok(!sandbox.hasEditors(group));
        return;
      }
      if (mode.startsWith("erase-")) {
        const late = mode === "erase-late";
        if (!late) {finish(); await settle();}
        const refresh = readAgain(mode === "erase-revised" ? "revised" : mode === "erase-failed" ? "failed" : "verified");
        field.value = "";
        emit("input"); emit("change"); emit("focusout");
        await settle();
        const ops = () => h.posts.map(([, body]) => body.op);
        assert.deepEqual(ops(), ["read", "save"]);
        assert.ok(sandbox.hasEditors(group));
        assert.doesNotMatch(content(form), /一時保存済み/);
        if (mode === "erase-retake") {
          field.value = "書き直した内容";
          emit("input");
        }
        if (mode === "erase-actor") home.actor = 2;
        release(); await refresh; await settle();
        if (late) {finish(); await settle();}
        if (mode === "erase-actor") {
          emit("focusout"); await settle();
          assert.deepEqual(ops(), ["read", "save"]);
          return;
        }
        if (mode === "erase-revised" || mode === "erase-failed") {
          assert.deepEqual(ops(), ["read", "save"]);
          assert.ok(sandbox.hasEditors(group) && !group.verified);
          if (mode === "erase-revised") return;
          const retry = readAgain("verified");
          release(); await retry; await settle();
        }
        if (mode === "erase-again") {
          assert.ok(finishDrop && sandbox.hasEditors(group));
          const again = readAgain("verified");
          release(); await again; await settle();
          finishDrop(); await settle();
        }
        if (mode === "erase-retype") {
          assert.ok(finishDrop && sandbox.hasEditors(group));
          field.value = "削除中の追記";
          emit("input");
          finishDrop(); await settle();
          emit("focusout"); await settle();
          assert.deepEqual(ops(), ["read", "save", "drop", "save"]);
          assert.match(h.posts.at(-1)[1].value, /削除中の追記/);
          assert.ok(sandbox.hasEditors(group));
          return;
        }
        emit("focusout"); await settle();
        if (mode === "erase-retake") {
          assert.deepEqual(ops(), ["read", "save", "save"]);
          assert.match(h.posts.at(-1)[1].value, /書き直した内容/);
          assert.ok(sandbox.hasEditors(group));
        } else {
          assert.deepEqual(ops(), ["read", "save", "drop"]);
          assert.ok(!sandbox.hasEditors(group));
          assert.equal(field.value, "");
        }
        return;
      }
      if (mode === "discard-pending") {
        finish(); await settle();
        const refresh = readAgain("verified");
        field.value += " 破棄する追記";
        emit("input");
        let left = false;
        const leaving = sandbox.leaveEditors(group, () => {left = true;}, {reloading: true});
        await settle();
        assert.ok(finishDrop && !left);
        release(); await refresh; await settle();
        finishDrop(); await leaving;
        emit("focusout"); await settle();
        assert.equal(left, true);
        assert.deepEqual(h.posts.map(([, body]) => body.op), ["read", "save", "drop"]);
        return;
      }
      if (["late", "pending", "queued", "pending-revised"].includes(mode)) {
        if (mode === "queued") {
          finish(); await settle();
          field.value += " 追記";
          emit("input");
        }
        const refresh = readAgain(mode === "late" ? "failed" : mode === "pending-revised" ? "revised" : "verified");
        if (mode === "late") {release(); await refresh; await settle();}
        if (mode !== "queued") {
          field.value += " 追記";
          emit("input");
          finish();
        }
        emit("focusout"); await settle();
        assert.equal(saves, 1);
        assert.doesNotMatch(content(form), /一時保存済み/);
        assert.match(content(form), /一時保存していません/);
        assert.equal(field.value, "合成の聴取 追記");
        if (mode === "late") {
          const retry = readAgain("verified");
          release(); await retry;
        } else {release(); await refresh;}
        await settle();
        emit("focusout"); await settle();
        if (mode === "pending-revised") {
          assert.equal(saves, 1);
          assert.doesNotMatch(content(form), /一時保存済み/);
        } else {
          assert.equal(saves, 2);
          assert.match(h.posts.at(-1)[1].value, /合成の聴取 追記/);
          assert.match(content(form), /一時保存済み（未登録）/);
          assert.doesNotMatch(content(form), /保存できていません/);
        }
        return;
      }
      const refresh = readAgain(mode);
      assert.ok(!group.verified);
      const moved = {actor: 2, patient: 9, csrf: "changed", assignmentRevision: "reassigned", page: sandbox.el("main"), staff: []};
      if (mode in moved) home[mode] = moved[mode];
      if (mode === "detached") form.remove();
      finish();
      await settle();
      release(); await refresh;
      if (mode in moved || mode === "detached") assert.doesNotMatch(content(form), /一時保存済み/);
      else assert.match(content(form), /一時保存済み/);
      field.value += " 追記";
      emit("input"); emit("focusout");
      await settle();
      assert.equal(saves, mode === "verified" ? 2 : 1);
      if (mode in moved || mode === "detached") return;
      assert.ok(sandbox.hasEditors(group));
      let left = false;
      await sandbox.leaveEditors(group, () => {left = true;}, {reloading: true});
      assert.ok(left && !sandbox.hasEditors(group));
      const ops = h.posts.map(([, body]) => body.op);
      assert.deepEqual(ops, mode === "verified" ? ["read", "save", "save", "drop"] : ["read", "save", "drop"]);
      assert.equal(new Set(h.posts.map(([, body]) => body.key)).size, 1);
    } finally {
      if (form) sandbox.trackEditor(form, false);
      slot?.refreshActorRead?.();
      sandbox.crypto = saved;
      h.restore();
    }
  });
}
for (const mode of ["verified", "revised", "failed", "actor", "patient", "staff", "assignmentRevision", "csrf", "page", "detached", "restore"]) {
  module.exports.push(whenPharmacy(collected("1588 作業照合中の再評価の一時保存 " + mode, () => draftDuringWorkRead(mode))));
}
for (const schedule of [false, true]) {
  for (const mode of ["restore-pending", "late", "pending", "queued", "pending-revised", "discard-pending",
    "erase-verified", "erase-late", "erase-failed", "erase-revised", "erase-retake", "erase-again", "erase-first",
    "restore-erase", "erase-actor", "erase-retype", "waiting-early", "waiting-verified", "waiting-revised", "waiting-failed",
    "sent-first", "sent-failed", "sent-revised", "sent-late-blur", "sent-retype-keep", "sent-retype-lost", "sent-retype-conflict",
    "sent-retype-failed", "sent-retype-failed-first", "sent-retype-revised", "sent-retype-revised-first"]) {
    module.exports.push(whenPharmacy(collected("1588 再照合中の追記 " + (schedule ? "予定 " : "今日 ") + mode,
      () => draftDuringWorkRead(mode, schedule))));
  }
}
