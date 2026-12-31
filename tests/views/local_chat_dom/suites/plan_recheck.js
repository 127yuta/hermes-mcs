"use strict";
const assert = require("node:assert/strict");
const {sandbox, content, button, document, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

async function planRecheck() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const plan = {patient_id: 1, plan_id: 3, status: "draft", version: 4,
    management: "🌱朝の希望\n職員の加筆", guidance: "指導の記入",
    hearing_review: [{field: "management", visit_id: 9, visit_date: "2026-12-12", fact_id: 5,
      fact_version: 1, target_version: 2, offset: 1, length: 4}]};
  const host = sandbox.el("div");
  document.body.append(host);
  try {
    const read = sandbox.planReading(plan, () => {}, true);
    host.append(read);
    assert.match(content(read), /薬剤の管理方法.*記録 5 第1版.*計画の第2版で使用/s);
    assert.doesNotMatch(content(read), /計画を確定する|下書きの書面を確認/);
    const input = sandbox.el("textarea", null, "", {value: plan.management});
    let range;
    input.setSelectionRange = (a, b) => {range = input.value.slice(a, b);};
    const review = sandbox.planHearingReview(plan, new Map([["management", input]]));
    host.append(review, input);
    const select = button(review, "引用箇所を選択");
    select.onclick();
    assert.equal(range, "朝の希望");
    input.value += "と追記"; range = null;
    select.onclick();
    assert.equal(range, null);
    assert.match(content(review), /入力を残しました/);
    assert.equal(input.value, plan.management + "と追記");
    input.value = plan.management;
    h.model.actor++;
    select.onclick();
    assert.equal(range, null);
    assert.equal(h.posts.length + h.reads.length, 0);
  } finally {host.remove(); h.restore();}
}

async function historyRead() {
  for (const change of ["patient", "actor", null]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const plan = {patient_id: 1, plan_id: 3, status: "draft", version: 5, management: "今の案"};
    const revision = {revision_id: 41, version: 2, actor: 1, created_at: 1796000000};
    let release;
    h.answers["hc/pharmacy/care-plan-revisions"] = params => {
      if (!params.revision_id) return {revisions: [revision]};
      return new Promise(resolve => {release = resolve;});
    };
    const history = sandbox.planHistory(plan, () => plan);
    document.body.append(history);
    try {
      await settle();
      assert.equal(h.reads.length, 1);
      const first = history.querySelector("details");
      first.open = true;
      const pending = first.ontoggle();
      assert.deepEqual(h.reads[1][1], {id: 3, patient_id: 1, version: 5, revision_id: 41});
      if (change) h.model[change]++;
      release({revision: {...revision, patient_id: 1, plan_id: 3, fields: {management: "以前の薬箱"}},
        outputs: [{output_id: 31, at: 1796000001, actor_staff_id: 1}]});
      await pending;
      if (change) assert.doesNotMatch(content(history), /以前の薬箱|発行記録 31/);
      else {
        assert.match(content(history), /以前の薬箱.*今の案/s);
        assert.match(content(history), /当時の書面を再現できません.*発行記録 31/s);
      }
      assert.equal(h.posts.length, 0);
    } finally {history.remove(); h.restore();}
  }
}

// The history tab unmounts the original reader. Only the original operator may reconcile that edition.
async function receiptAfterHistory() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const host = sandbox.el("div");
  document.body.append(host);
  const plan = {patient_id: 1, plan_id: 11, version: 7, status: "draft", updated_at: 1796000000};
  const digest = "c".repeat(64), issue_key = "f".repeat(32);
  const preview = {...plan, confirmed: false, digest, issue_key, watermark: "下書き", title: "合成の計画書",
    fields: [["患者", "合成 花子"]], review: {digest, notices: [], issues: []}};
  const mount = () => {
    const entry = sandbox.planEntry({...plan}, false, {}, () => {}, () => true);
    host.replaceChildren(entry);
    entry.open = true;
    entry.ontoggle();
  };
  const issue = () => button(host, "下書きの書面を確認");
  const check = () => button(host, "発行記録を確認");
  let release, answer = () => ({receipt: null});
  h.answers["hc/pharmacy/care-plan-revisions"] = {revisions: []};
  h.answers["hc/pharmacy/care-plan-document"] = query => query.issue_key ? answer() : {document: preview};
  h.writes["pharmacy/care-plan-document.issue"] = () => new Promise(done => {release = done;});
  try {
    mount();
    const pending = issue().onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    await button(host, "確定履歴").onclick();
    await button(host, "計画の内容").onclick();
    await check().onclick();
    assert.match(content(host), /発行処理が続いています/);
    await issue().onclick();
    assert.equal(h.posts.length, 1);
    release({unknown: true});
    await pending;
    h.model.actor = 2;
    mount();
    assert.equal(check(), null);
    h.model.actor = 1;
    plan.version++;
    mount();
    answer = () => {throw Error("offline");};
    await check().onclick();
    assert.match(content(host), /もう一度確認/);
    answer = () => ({receipt: {output_id: 31, digest: "e".repeat(64)}});
    await check().onclick();
    assert.doesNotMatch(content(host), /発行済み|記録 31/);
    answer = () => new Promise(done => {release = done;});
    const lookup = check().onclick();
    await settle();
    h.model.meta.write_level = "read_only";
    release({receipt: {output_id: 31, digest}});
    await lookup;
    assert.doesNotMatch(content(host), /発行済み|記録 31/);
    h.model.meta.write_level = "clinical_confirm";
    mount();
    answer = () => ({receipt: {output_id: 31, digest}});
    await check().onclick();
    assert.deepEqual(h.reads.at(-1)[1], {patient_id: 1, plan_id: 11, version: 7, actor: 1, issue_key});
    assert.match(content(host), /第7版は発行済み.*記録 31/);
    assert.equal(h.posts.length, 1);
    assert.equal(h.reviews.length, 1);
  } finally {host.remove(); h.restore();}
}

async function printAuthority() {
  const h = rxWorkspaceHarness({pharmacist: true}), host = sandbox.el("div");
  document.body.append(host);
  const {navLoaded, navCounts} = h.model;
  // Exercise the same path as an already open schedule. Issuing a plan changes no task or visit.
  Object.assign(h.model, {navLoaded: true, navCounts: {today: 3, visits: 5}});
  const prior = sandbox.showPrintPreview;
  const plan = {patient_id: 1, plan_id: 22, version: 4, status: "confirmed"};
  const digest = "d".repeat(64);
  const paper = {...plan, confirmed: true, watermark: "", title: "合成の計画書",
    fields: [["患者", "合成 花子"]], digest, issue_key: digest.slice(0, 32), review: {digest, notices: [], issues: []}};
  let check, answer = {document: paper, print_actor: 1};
  sandbox.showPrintPreview = () => ({requirePrintCheck: fn => {check = fn;}});
  h.answers["hc/pharmacy/care-plan-document"] = query => query.print_actor ? answer : {document: paper};
  h.writes["pharmacy/care-plan-document.issue"] = () => ({ok: true, data: {document: {...paper, output_id: 18}}});
  try {
    const issue = async () => {
      host.replaceChildren(sandbox.planDocumentAction(1, plan, () => {}));
      await button(host, "書面を確認").onclick();
    };
    await issue();
    assert.equal(await check(), true);
    assert.deepEqual(h.reads.at(-1)[1], {patient_id: 1, plan_id: 22, version: 4, draft: "0", print_actor: 1});
    assert.deepEqual(h.reads.map(([route]) => route), ["hc/pharmacy/care-plan-document", "hc/pharmacy/care-plan-document"]);
    assert.deepEqual(h.model.navCounts, {today: 3, visits: 5});
    for (answer of [{document: paper}, {document: paper, print_actor: 2},
      {document: {...paper, fields: [["患者", "異なる記載"]]}, print_actor: 1}]) {
      assert.equal(await check(), false);
    }
    assert.equal(h.posts.length, 1);
    check = null;
    h.writes["pharmacy/care-plan-document.issue"] = () => ({ok: true, data: {
      document: {...paper, output_id: 19, fields: [["患者", "別の発行控え"]]}}});
    await issue();
    assert.equal(check, null);
    assert.ok(button(host, "発行記録を確認"));
    h.answers["hc/pharmacy/care-plan-document"] = {receipt: {output_id: 19, digest}};
    await button(host, "発行記録を確認").onclick();
  } finally {
    Object.assign(h.model, {navLoaded, navCounts});
    host.remove(); sandbox.showPrintPreview = prior; h.restore();
  }
}

async function onDemandReviewMaterials() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const host = sandbox.el("div");
  const savedSetScreen = sandbox.setScreen;
  const destinations = [];
  document.body.append(host);
  try {
    sandbox.setScreen = (screen, options) => destinations.push([screen, options]);
    const plan = {patient_id: 1, plan_id: 3, status: "confirmed", version: 2, updated_at: 1796000000,
      management: "合成の管理"};
    const form = sandbox.carePlanForm(1, plan, {management: 500}, () => {}, Object.assign(() => true, {signal: null}));
    host.append(form);
    // 計画単独で開始でき、開くまで P2 課題・O2 未評価介入は読み込まない
    assert.equal(h.reads.length, 0);
    const problemBox = [...form.querySelectorAll("details")].find(d => content(d.querySelector("summary")).includes("薬学的課題を参照"));
    const outcomeBox = [...form.querySelectorAll("details")].find(d => content(d.querySelector("summary")).includes("未評価の介入"));
    assert.ok(problemBox && outcomeBox);
    h.answers["hc/pharmacy/problems"] = {items: [{problem_id: 7, version: 1, title: "合成の残薬課題", started_on: "2026-12-01"}], closed_count: 0};
    problemBox.open = true;
    await problemBox.ontoggle();
    assert.deepEqual(h.reads[0], ["hc/pharmacy/problems", {patient: 1, status: "tracking"}]);
    assert.match(content(problemBox), /計画は変更・確定されません[\s\S]*合成の残薬課題/);
    button(problemBox, "課題を開く").onclick();
    assert.equal(destinations[0][0], "patients");
    assert.equal(destinations[0][1].section, "problems");

    const rows = ["A", "B", "C"].map((drug, i) => ({patient_id: 1, inquiry_id: 9 + i, inquiry_version: 2,
      status: "sent", content: "合成の提案" + i, target_drug: "合成薬" + drug, sent_at: "2026-12-1" + i + "T10:00"}));
    h.answers["hc/pharmacy/outcomes"] = ({offset}) => ({items: rows.slice(offset, offset + 2),
      count: 3, plans: [], more: !offset, history_revision: 3});
    outcomeBox.open = true;
    await outcomeBox.ontoggle();
    assert.deepEqual(h.reads[1], ["hc/pharmacy/outcomes", {patient: 1, filter: "pending", offset: 0}]);
    assert.match(content(outcomeBox), /未評価の介入 3件/);
    const titles = () => [...outcomeBox.querySelectorAll("summary")].map(content).filter(t => t.includes("実施確認・再評価"));
    assert.equal(titles().length, 2);
    assert.match(titles()[0], /2026-12-10.*合成薬A/);
    assert.match(titles()[1], /2026-12-11.*合成薬B/);
    assert.match(content(outcomeBox), /残り1件/);
    await outcomeBox.querySelector(".load-more").onclick();
    await settle();
    assert.match(titles()[2], /2026-12-12.*合成薬C/);
    assert.equal(h.reads.at(-1)[1].offset, 2);
    assert.doesNotMatch(content(outcomeBox), /残り1件/);
    button(outcomeBox, "提案・照会と再評価を開く").onclick();
    assert.equal(destinations[1][1].section, "inquiries");
    assert.equal(h.posts.length, 0);
  } finally {sandbox.setScreen = savedSetScreen; host.remove(); h.restore();}
}

async function checkPaperDestinations() {
  const h = rxWorkspaceHarness(), hc = h.run("hc"), nav = h.run("hcNav");
  const saved = {setScreen: sandbox.setScreen, patientApi: sandbox.patientApi, registerCore: sandbox.registerCore};
  const previous = {page: hc.page, view: hc.view, screen: hc.mode, focus: nav.focusRegisterSection};
  const record = {patient_id: 1, inquiry_id: 14, version: 3, kind: "proposal", status: "sent",
    target_drug: "合成薬乙", content: "合成の提案", sent_at: "2026-12-02T10:00", lines: [], history: []};
  const route = "hc/pharmacy/inquiries", other = "hc/pharmacy/receipts";
  const count = key => h.reads.filter(([kind]) => kind === key).length;
  try {
    hc.mode = "patients";
    nav.focusRegisterSection = (card, target) => {
      target.getBoundingClientRect = () => ({top: 0});
      previous.focus(card, target);
    };
    let last, landed;
    sandbox.registerCore = () => [7, 4, 4].map(n => Array.from({length: n}, () => sandbox.card("合成の欄")));
    sandbox.patientApi = async (kind, params) => {
      if (kind !== "hc/patient") return sandbox.api(kind, params);
      last = params;
      return {patient: {patient_id: 1, version: 2, name: "合成 花子"}, register: {},
        register_entry: params.register_entry, register_focus: params.register_focus};
    };
    h.answers["hc/settings"] = {settings: {}};
    h.answers["hc/pharmacy/visit-records"] = {items: []};
    h.answers[route] = {items: [record], more: false};
    h.answers[other] = {items: [], more: false};
    sandbox.setScreen = (mode, opts) => {
      assert.equal(mode, "patients");
      landed = sandbox.showHcPatient(opts.patient, opts.tab, opts.section, opts.onShown, null, opts.workTarget);
    };
    const open = async (index, inquiry) => {
      hc.modules.pharmacy.contactTopicHandoffs({patient: {patient_id: 1}, inquiry, guard: () => true,
        place: inquiry ? "evidence" : "form"})[index].open();
      await landed;
      await settle();
      assert.equal(last.register_entry, "prescriptions");
      const panels = [...hc.page.querySelectorAll("details")].filter(d => d.dataset.registerChild);
      assert.deepEqual(panels.filter(d => d.open).map(d => d.dataset.registerChild), [index ? "receipts" : "inquiries"]);
      const panel = panels.find(d => d.open);
      assert.equal(document.activeElement, panel.querySelector("summary"));
      await panel.ontoggle();
      await settle();
      return panel;
    };
    await open(1);
    assert.deepEqual([count(other), count(route)], [1, 0]);
    await open(0);
    assert.deepEqual([count(other), count(route)], [1, 1]);
    const target = await open(0, record);
    assert.deepEqual(h.reads.filter(([key]) => key === route).at(-1)[1], {patient: 1, offset: 0, id: 14});
    const row = target.querySelector(".rx-record");
    assert.ok(row.open);
    assert.equal(document.activeElement, row.querySelector("summary"));
    h.answers[route] = {items: [{...record, version: 4}], more: false};
    const stale = await open(0, record);
    assert.equal(stale.querySelector(".rx-record"), null);
    assert.match(content(stale), /照合できません/);
    assert.deepEqual([count(other), count(route), h.posts.length], [1, 3, 0]);
    // The first response belongs to the old reader. Keep the shortcut, never that reader's selection.
    const firstActor = hc.actor, patientApi = sandbox.patientApi;
    nav.focusRegisterSection = () => {};
    try {
      for (const section of ["reports", "records"]) {
        const requests = [];
        let finish;
        sandbox.patientApi = async (kind, params) => {
          if (kind === "hc/patient") {
            requests.push({...params});
            if (requests.length === 1) await new Promise(resolve => {finish = resolve;});
          }
          return patientApi(kind, params);
        };
        hc.actor = 1;
        const original = sandbox.showHcPatient(1, "edit", section, () => assert.fail("old navigation ran"), null,
          {patient: 1, section, current: () => hc.actor === 1, visit: 77, reportReturn: {visit: 77}});
        await settle();
        assert.ok(hc.page.loadsForActor);
        hc.actor = 2;
        await hc.page.reloadForActor();
        finish();
        await original;
        assert.deepEqual(requests.map(q => [q.actor, q.register_entry, q.register_focus]), [[1, section, "work"], [2, section, "work"]]);
        const selected = document.getElementById("heading-actions").firstElementChild.patientTurn.workTarget;
        assert.equal(selected.section, section);
        assert.ok(selected.current() && !selected.visit && !selected.reportReturn);
      }
    } finally {hc.actor = firstActor;}
  } finally {
    hc.page?.remove();
    nav.focusRegisterSection = previous.focus;
    Object.assign(hc, {page: previous.page, view: previous.view, mode: previous.screen});
    Object.assign(sandbox, saved);
    h.restore();
  }
}

module.exports = [planRecheck, historyRead, receiptAfterHistory, printAuthority, onDemandReviewMaterials, checkPaperDestinations]
  .map(test => whenPharmacy(collected("計画の再点検と履歴 " + test.name, test)));
