"use strict";
const assert = require("node:assert/strict");
const {settle, content, button, document, sandbox, find} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxUpcoming() {
  const h = rxWorkspaceHarness(), original = sandbox.setScreen, applyScope = sandbox.applyScope, page = h.model.page;
  const assignment = h.model.assignmentRevision;
  try {
    const record = rxPreviousRecord({effective_source_id: 8});
    const paper = {kind: "refill", refill_count: 3};
    const source = {patient_id: 1, prescription_id: 7, version: 3, issued_on: record.issued_on, effective_source_id: 8,
      institution: record.institution, department: record.department, fill_basis: {revision: "r1", same_day_count: 1, paper}};
    const choice = {...source, fill_basis: {revision: "r1", same_day: [{prescription_id: 6}], review: true, paper}};
    const row = {patient_id: 1, name: "合成 花子", source, expected: "2026-12-19"};
    h.answers["hc/pharmacy/prescriptions"] = {items: [record], previous: [choice], more: false};
    const offer = async (change = {}, past = false, fields = {}) => {
      const item = {...row, source: {...source, ...change}, ...fields};
      h.answers["hc/pharmacy/expected-overdue"] = {overdue: {patients: [], uncomputable: [],
        upcoming: past ? [] : [item], past_by_source: past ? [{...item, days_past: 1}] : []}};
      const cards = h.run("overdueCard")(() => true);
      await settle();
      return cards[past ? 1 : 0];
    };
    const label = "前回の内容で受け付ける";
    let history, beforeShown;
    h.model.page = {querySelector: () => history};
    sandbox.setScreen = (mode, options) => {
      assert.equal(options.section, "prescriptions");
      h.model.mode = mode;
      history = h.run("rxHistory")(1, () => true);
      beforeShown?.();
      options.onShown("edit");
    };
    const open = async (card, action = label) => {
      history = null;
      await button(card.querySelector(".rx-reception-source"), action).onclick();
      await settle();
      return history?.querySelector(".rx-workspace");
    };
    for (const past of [false, true]) {
      const card = await offer({}, past);
      assert.match(content(card), /合成クリニック.*リフィル 総使用3回.*処方ID 7・同日交付のほかの処方1件/);
      const form = await open(card);
      assert.equal(form.grid.collect().lines.length, 4);
      assert.equal(form.querySelector('[name="issued_on"]').value, "");
    }
    for (const change of [{version: 4}, {effective_source_id: 9}, {prescription_id: 10},
                          {fill_basis: undefined}, {fill_basis: {...source.fill_basis, revision: "r2"}}]) {
      const stale = await open(await offer(change));
      assert.equal(stale.grid.collect().lines.length, 0);
      assert.match(content(stale), /前回の処方が変わりました/);
    }
    for (const patient_id of [2, undefined]) {
      const card = await offer({patient_id});
      assert.doesNotMatch(content(card), /前回の内容で受け付ける|合成クリニック/);
    }
    const select = "前回Doの写し元を選ぶ", switchAll = "全体に切り替えて開く";
    const basis = {prescription_id: 6, issued_on: source.issued_on, days: 28, end: "2026-12-16"};
    const calculation = {prescription_id: 6, fill_basis: {revision: "earlier", same_day_count: 1}};
    const chosenReads = () => h.reads.filter(([path, params]) => path === "hc/pharmacy/prescriptions" && params.id);
    for (const past of [false, true]) {
      const card = await offer(calculation, past, {basis, previous: source});
      assert.match(content(card), /計算のもと　処方ID 6（28日分）[\s\S]*前回Doの写し元.*処方ID 7/);
      const before = chosenReads().length;
      const form = await open(card, select);
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(chosenReads().length, before);
      assert.match(content(document.activeElement), /合成クリニック.*リフィル 総使用3回.*処方ID 7/);
      h.press(form, "Enter");
      await settle();
      assert.equal(chosenReads().at(-1)[1].id, 7);
      assert.equal(form.grid.collect().lines.length, 4);
      assert.equal(document.activeElement.name, "issued_on");
    }
    const foreign = await offer(calculation, false, {basis, previous: {...source, patient_id: 2}});
    assert.doesNotMatch(content(foreign), /写し元|合成クリニック/);
    const mismatch = await open(await offer({...calculation, effective_source_id: 9}, false, {basis, previous: source}), select);
    assert.match(content(mismatch), /前回の処方が変わりました/);
    assert.equal(mismatch.grid.collect().lines.length, 0);
    sandbox.applyScope = async scope => {
      assert.equal(scope, "all");
      Object.assign(h.model, {scope, scopeResolved: null});
      return true;
    };
    const outside = async past => {
      Object.assign(h.model, {scope: "mine", scopeResolved: {patients: [], projects: []}});
      const card = await offer({}, past);
      assert.doesNotMatch(content(card), /合成クリニック|リフィル|同日交付|処方ID 7/);
      const before = chosenReads().length;
      const form = await open(card, switchAll);
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(chosenReads().length, before);
      assert.match(content(document.activeElement), /合成クリニック.*リフィル 総使用3回.*同日交付/);
      return form;
    };
    const switched = await outside(false);
    h.press(switched, "Enter");
    await settle();
    assert.equal(switched.grid.collect().lines.length, 4);
    const cancelled = await outside(true);
    h.press(cancelled, "Escape");
    assert.equal(document.activeElement, cancelled.querySelector(".rx-do"));
    assert.equal(cancelled.grid.collect().lines.length, 0);
    const changed = await outside(false);
    h.answers["hc/pharmacy/prescriptions"].previous = [{...choice, fill_basis: {...choice.fill_basis, revision: "r2"}}];
    h.press(changed, "1");
    await settle();
    assert.match(content(changed), /前回の処方が変わったため写していません/);
    assert.equal(changed.grid.collect().lines.length, 0);
    h.answers["hc/pharmacy/prescriptions"].previous = [choice];
    for (const change of [{actor: 2}, {patient: 2}, {patientIdentity: {patient_id: 2}}, {readOnly: true},
                          {assignmentRevision: 2}, {scope: "mine"}, {meta: {...h.model.meta, write_level: "read_only"}}]) {
      const form = await outside(true);
      const before = chosenReads().length;
      const state = Object.fromEntries(Object.keys(change).map(key => [key, h.model[key]]));
      Object.assign(h.model, change);
      h.press(form, "Enter");
      await settle();
      assert.equal(chosenReads().length, before);
      assert.equal(form.grid.collect().lines.length, 0);
      Object.assign(h.model, state);
    }
    const near = await offer();
    for (const change of [{actor: 2}, {patient: 2}, {patientIdentity: {patient_id: 2}}, {readOnly: true}, {scope: "mine"}]) {
      const originalState = Object.fromEntries(Object.keys(change).map(key => [key, h.model[key]]));
      beforeShown = () => Object.assign(h.model, change);
      assert.ok(!await open(near));
      Object.assign(h.model, originalState);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    sandbox.setScreen = original;
    sandbox.applyScope = applyScope;
    h.model.assignmentRevision = assignment;
    h.model.page = page;
    h.restore();
  }
}

// --- #1840. 休日準備の理由つき一覧: なぜ候補に上がったかを先に読む ---
async function checkHolidayPrepReasons() {
  const h = rxWorkspaceHarness();
  try {
    // 次回1/4・薬切れ1/2・1/4訪問: 12/31〜1/3では薬切れだけが期間内。次回日は期間外と明記し、1/4の訪問は期間内の予定に入れない。
    const row = {patient_id: 1, name: "合成 花子", expected: "2027-01-04", adjusted: null, label: "", pairs: null,
      basis: {prescription_id: 41, institution: "合成医院", issued_on: "2026-12-01", end: "2027-01-03", derivation: "entered_end"},
      first_runout: null, first_date: "2027-01-02",
      reasons: [{kind: "runout", date: "2027-01-02", basis: "institution", corrected: false,
        source: {prescription_id: 41, version: 2, institution: "合成医院", department: "合成科"}}],
      visits_in_period: []};
    const both = {patient_id: 2, name: "合成 同日", expected: "2027-01-02", adjusted: null, label: "", pairs: null, basis: null,
      first_runout: {date: "2027-01-02"}, first_date: "2027-01-02",
      reasons: [{kind: "next", date: "2027-01-02", basis: "institution", corrected: false},
        {kind: "runout", date: "2027-01-02", basis: "correction", corrected: true}],
      visits_in_period: [{visit_id: 9, visit_date: "2027-01-02", start_time: "10:00", status: "planned"}]};
    const noNext = {patient_id: 3, name: "合成 次回なし とても長い名前の患者さま 姓と名のあいだも長く続く", expected: null, adjusted: null, label: "", pairs: null,
      basis: null, first_runout: null, first_date: "2027-01-03",
      reasons: [{kind: "runout", date: "2027-01-03", basis: "institution", corrected: false}],
      visits_in_period: [{visit_id: 10, visit_date: "2027-01-03", start_time: null, status: "planned"}]};
    const prep = {patients: [row, both, noNext], uncomputable: [{patient_id: 4, name: "合成 不明"}]};
    h.answers["hc/pharmacy/holiday-prep"] = params => ({prep: {...prep, start: params.start, end: params.end}});
    const cards = h.run("holidayPrepCard")(() => true, {start: "2026-12-31", end: "2027-01-03"});
    document.body.append(cards);
    await settle();
    assert.equal(h.reads.filter(([kind]) => kind === "hc/pharmacy/holiday-prep").length, 1);
    assert.equal(h.reads[0][1].detail, "reasons", "拡張形式を要求する");
    const text = content(cards);
    // 理由と日付が行に出る: 薬切れ見込み 1/2、次回処方見込みは期間外と明記。
    assert.match(text, /薬切れ見込み[\s\S]{0,30}2027年1月2日/);
    assert.match(text, /次回処方見込み[\s\S]{0,40}1月4日[\s\S]{0,30}（期間外）/);
    // 同日の両理由は両方示す。補正の印は薬剤師が補正と出る。
    assert.match(text, /次回処方見込み[\s\S]{0,30}2027年1月2日/);
    assert.match(text, /薬剤師が補正/);
    // 期間内の訪問予定: 1/2 10:00 は入る。1/4 の訪問は期間外なので入らない（backend が期間内だけを返す）。
    assert.match(text, /10:00/);
    assert.doesNotMatch(text, /訪問予定 2027年1月4日/);
    // 次回日なしの行も薬切れの理由で並ぶ。長い名前もそのまま出る。
    assert.match(text, /合成 次回なし とても長い名前の患者さま/);
    // 計算不能は別に数え、単純加算しない。
    assert.match(text, /見込み日を計算できない患者が 1 人います/);
    assert.match(text, /見込み日を計算できない患者（1人）/);
    // 行の詳細: 休業帯と両日・訪問予定を比較する。
    const detail = find(cards, node => node.className === "rx-holiday-detail");
    assert.ok(detail, "row detail compares the band with the days");
    const detailText = content(detail);
    assert.match(detailText, /薬切れ見込み 2027年1月2日.土.（休みの期間内）/);
    assert.match(detailText, /次回処方見込み 2027年1月4日.月.（期間外・休みの後）/);
    // 訪問より前に薬が切れる見込みの注意: noNext の行では薬切れ1/3・訪問1/3なので出ない。both の行では同日。row は訪問なし。
    // 見込み日を依頼期限にしない: 自動連絡・前倒し依頼・日程登録の操作は無い。
    assert.doesNotMatch(text, /前倒し|連絡する|日程を登録/);

    // 訪問より前に薬が切れる行では注意を示す。
    const early = {...noNext, patient_id: 5, name: "合成 早切れ", first_date: "2027-01-01",
      reasons: [{kind: "runout", date: "2027-01-01", basis: "institution", corrected: false}],
      visits_in_period: [{visit_id: 11, visit_date: "2027-01-03", start_time: "09:00", status: "planned"}]};
    h.answers["hc/pharmacy/holiday-prep"] = params => ({prep: {...prep, patients: [early], start: params.start, end: params.end}});
    const second = h.run("holidayPrepCard")(() => true, {start: "2026-12-31", end: "2027-01-03"});
    document.body.append(second);
    await settle();
    const detail2 = find(second, node => node.className === "rx-holiday-detail");
    assert.match(content(detail2), /訪問より前に薬が切れる見込みです/);
    second.remove();

    // 旧形式（reasons のない応答）では未対応を明示し、全員問題なしとしない。
    const legacy = {patients: [{patient_id: 1, name: "合成 花子", expected: "2027-01-02", adjusted: null, label: "",
      pairs: null, basis: null, first_runout: null, visits_in_period: []}], uncomputable: []};
    h.answers["hc/pharmacy/holiday-prep"] = params => ({prep: {...legacy, start: params.start, end: params.end}});
    const old = h.run("holidayPrepCard")(() => true, {start: "2026-12-31", end: "2027-01-03"});
    document.body.append(old);
    await settle();
    assert.match(content(old), /理由つきの休日準備を読み込めませんでした/);
    assert.match(content(old), /訪問予定を読み込めていません/);
    assert.doesNotMatch(content(old), /この期間に見込み日が来る患者はいません/);
    old.remove();

    // 通信失敗と再試行。
    let fail = true;
    h.answers["hc/pharmacy/holiday-prep"] = params => {
      if (fail) return Promise.reject(new Error("合成の失敗"));
      return {prep: {...prep, start: params.start, end: params.end}};
    };
    const third = h.run("holidayPrepCard")(() => true, {start: "2026-12-31", end: "2027-01-03"});
    document.body.append(third);
    await settle();
    assert.match(content(third), /休日準備を読み込めませんでした/);
    fail = false;
    await button(third, "もう一度読み込む").onclick();
    await settle();
    assert.match(content(third), /薬切れ見込み/);
    third.remove();
    cards.remove();
  } finally {
    h.restore();
  }
}

// --- #1840. 二つの期間の逆順応答: 先に要求した応答が後着しても表示は新しい期間のまま ---
async function checkHolidayPrepDropsStalePeriods() {
  const h = rxWorkspaceHarness();
  try {
    const holds = new Map();
    h.answers["hc/pharmacy/holiday-prep"] = params => new Promise(resolve => holds.set(`${params.start}~${params.end}`, () =>
      resolve({prep: {patients: [], uncomputable: [], start: params.start, end: params.end}})));
    const cards = h.run("holidayPrepCard")(() => true, {start: "2026-12-31", end: "2027-01-03"});
    document.body.append(cards);
    await settle();
    // 期間を変えて再表示: 先の応答を後から返しても捨てる。
    const inputs = [...cards.querySelectorAll("input")];
    inputs[0].value = "2027-02-01";
    inputs[0].oninput();
    inputs[1].value = "2027-02-10";
    inputs[1].oninput();
    assert.match(content(cards.parentNode || cards), /期間を表示/);
    const form = cards.querySelector ? null : null;
    const submit = find(document.body, node => node.tagName === "button" && node.textContent === "期間を表示");
    submit.onclick ? submit.onclick() : submit.dispatchEvent ? null : null;
    // form submit は onsubmit で処理されるため直接呼ぶ。
    const forms = [...document.body.querySelectorAll("form")];
    const target = forms[forms.length - 1];
    target.onsubmit({preventDefault: () => {}});
    await settle();
    assert.equal(h.reads.filter(([kind]) => kind === "hc/pharmacy/holiday-prep").length, 2);
    // 古い期間の応答を後から返す: 破棄され、入力を確かめる表示も新しい期間の結果も崩れない。
    holds.get("2026-12-31~2027-01-03")();
    await settle();
    holds.get("2027-02-01~2027-02-10")();
    await settle();
    assert.match(content(cards), /この期間に見込み日が来る患者はいません/);
    assert.equal(h.reads.length, 2, "古い応答では再読取しない");
    cards.remove();
  } finally {
    h.restore();
  }
}

module.exports = [whenPharmacy(collected("1423 checkRxUpcoming", checkRxUpcoming)),
  whenPharmacy(collected("1840 checkHolidayPrepReasons", checkHolidayPrepReasons)),
  whenPharmacy(collected("1840 checkHolidayPrepDropsStalePeriods", checkHolidayPrepDropsStalePeriods))];
