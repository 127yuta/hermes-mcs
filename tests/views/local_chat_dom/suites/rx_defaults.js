"use strict";
const assert = require("node:assert/strict");
const {button, content, document, find, findAll, sandbox, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxDefaults() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord();
    const values = {packs: [{label: "指定", timings: ["morning"]}], holder: "BOX", print: ["氏名"], drugs: [
      {kind: "exclude", code_system: "mhlw_medicine", drug_code: "690000001", reason: "size", drug_name: "合成薬"},
      {kind: "exclude", code_system: "mhlw_material", drug_code: "690000002", reason: "size", drug_name: "合成材料"}]};
    const answer = {items: [{revision: 1, effective_on: "2020-01-01", values}]};
    const route = "hc/pharmacy/prep-defaults";
    for (const unreadable of [0, 1]) {
      const section = h.run("rxDefaultsSection")(1, () => true, async path => path === route ? answer :
        {items: [{kind: "prescription", date: "2020-01-03", text: "粉砕", reason: "合成理由"}], unreadable});
      await section.registerReady;
      const history = find(section, node => node.tagName === "details");
      history.open = true;
      await history.ontoggle();
      assert.match(content(history), /粉砕.*合成理由/);
      assert.equal(content(history).includes("読み取れない処方"), unreadable > 0);
    }
    h.answers["hc/pharmacy/prep-changes"] = {items: [
      {kind: "prescription", date: "2020-01-03", text: "粉砕", reason: "合成理由"}], unreadable: 1};
    const management = document.createElement("textarea");
    management.value = "記入済み";
    management.maxLength = 5;
    const evidence = h.run("planPrepChanges")(1, management);
    evidence.open = true;
    await evidence.ontoggle();
    assert.match(content(evidence), /読み取れない処方が1件/);
    assert.equal(management.value, "記入済み");
    const copy = button(evidence, "管理方法に追記");
    copy.click();
    assert.equal(management.value, "記入済み");
    management.maxLength = 200;
    copy.click();
    copy.click();
    assert.equal(management.value, "記入済み\n2020-01-03 処方 粉砕（理由 合成理由）");
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const open = async result => {
      h.answers[route] = result;
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      await settle();
      return form;
    };
    const form = await open(answer);
    const draft = form.grid.collect();
    assert.equal(draft.lines[0].pack_exclusion, "size");
    assert.equal(JSON.stringify(draft.prep_groups[0].positions), "[2]");
    assert.match(draft.prep_groups[0].note, /BOX.*氏名/);
    assert.match(content(form), /見当たらない薬.*合成材料/);
    assert.equal(draft.mixes.length, 1);
    button(form, "前回の調剤方法に戻す").click();
    assert.equal(form.grid.collect().prep_groups[0].label, "包A");
    assert.equal(form.grid.collect().lines[0].pack_exclusion, "");
    assert.match(content(await open({items: []})), /未登録/);
    assert.match(content(await open(() => {throw new Error();})), /読めません/);
    let finish;
    const pending = await open(() => new Promise(resolve => {finish = resolve;}));
    h.type(pending, "2026-12-10", pending.querySelector('[name="issued_on"]'));
    finish(answer);
    await settle();
    assert.match(content(pending), /入れていません/);
    assert.equal(pending.grid.collect().prep_groups[0].label, "包A");
    const manual = h.run("rxForm")(1, source, () => {}, {copiedFrom: {id: 7, version: 3, patient: h.patient}});
    h.answers[route] = answer;
    await button(manual, "いつもの調剤方法を入れる").onclick();
    assert.equal(manual.grid.collect().lines[0].pack_exclusion, "size");
    const unknown = h.run("rxDefaultPlan")({
      rows: () => manual.grid.rows(), collect: () => ({lines: manual.grid.collect().lines.map(line =>
        ({...line, timings: [], direction: {...line.direction, code: ""}}))}),
      rpOf: () => ({directions: {selected: () => null}}),
    }, values);
    assert.ok(unknown.warnings.some(text => text.includes("区切りを決められない薬")));
    assert.ok(unknown.warnings.some(text => text.includes("写せませんでした")));
    assert.equal(h.created().length, 0);
    assert.equal(h.run("rxForm")(1, source, () => {}).querySelector(".rx-default-bar"), null);
  } finally {h.restore();}
}
const prepRoute = "hc/pharmacy/prep-defaults", historyRoute = "hc/pharmacy/prescriptions";
const copyTitle = "直近の処方から写して作る";
const prepPage = (label, version = 3) => {
  const rx = rxPreviousRecord({version, prep_groups: [{kind: "one_pack", label, timings: ["morning"], positions: [1, 2]}]});
  return {items: [rxPreviousRecord({prescription_id: 9, voided_at: 1797000000, void_kind: "other"}), rx],
    previous: [{patient_id: rx.patient_id, prescription_id: rx.prescription_id, version}], more: false, history_revision: String(version)};
};

async function withPrepRegister(test) {
  const h = rxWorkspaceHarness();
  const saved = {drawPatientData: sandbox.drawPatientData, registerSection: sandbox.registerSection};
  const root = document.createElement("div");
  document.body.append(root);
  try {
    const reload = {};
    sandbox.registerSection = (title, fill, add) => saved.registerSection(title, (box, again, ...args) => {
      reload[title] = again;
      return fill(box, again, ...args);
    }, add);
    sandbox.drawPatientData = (data, {patientId, current}) => {
      const register = h.run("registerView")(patientId, data, current);
      root.replaceChildren(register);
      return find(register, node => node.dataset?.registerSection === "prescriptions");
    };
    const open = async () => {
      const section = await h.run("drawPatient")(1, "edit", () => true);
      await settle();
      return section;
    };
    const state = {page: prepPage("合成の初回"), support: ["pack", "calendar"], params: {patient: "1", offset: "0", previous: "1"}};
    h.answers["hc/patient"] = params => ({mcs: {project_id: null}, team: [], candidates: [], history: [], absences: [],
      patient: {...h.patient, conditions: [], keypersons: [], ...(params.profile === "1" ? {profile: {support: state.support}} : {})},
      register: state.page ? {"pharmacy/prescriptions": {params: state.params, data: state.page}} : {}});
    h.answers[prepRoute] = {items: []};
    await test({h, open, state, reload, reads: path => h.reads.filter(([route]) => route === path).map(([, params]) => params)});
  } finally {
    root.remove();
    Object.assign(sandbox, saved);
    h.restore();
  }
}

async function checkPrepRegisterReferences() {
  await withPrepRegister(async ({open, reads, state}) => {
    const first = await open();
    assert.match(content(first), /プロフィールの服薬支援（参考）　一包化・カレンダー/);
    assert.deepEqual(reads("hc/patient"), [{patient: 1, register: "1", profile: "1"}]);
    assert.deepEqual(reads(historyRoute), []);
    assert.deepEqual(reads(prepRoute), [{patient_id: 1}]);
    button(first, copyTitle).click();
    assert.equal(first.querySelector('[name="pack_label"]').value, "合成の初回");
    state.page = prepPage("合成の再表示", 4);
    state.support = ["box", "crush"];
    const next = await open();
    assert.match(content(next), /BOX・粉砕/);
    button(next, copyTitle).click();
    assert.equal(next.querySelector('[name="pack_label"]').value, "合成の再表示");
    assert.equal(reads("hc/patient").length, 2);
    assert.equal(reads(historyRoute).length, 0);
  });
}

async function checkPrepRegisterMissingPage() {
  await withPrepRegister(async ({h, open, state, reads}) => {
    state.params.patient = "2";
    h.answers[historyRoute] = prepPage("合成の別取得");
    const section = await open();
    assert.deepEqual(reads(historyRoute), [{patient: 1, offset: 0, previous: "1"}]);
    button(section, copyTitle).click();
    assert.equal(section.querySelector('[name="pack_label"]').value, "合成の別取得");
    state.page = null;
    h.answers[historyRoute] = {items: [rxPreviousRecord({patient_id: 2})], previous: []};
    const wrong = await open();
    assert.equal(button(wrong, copyTitle), null);
    assert.match(content(wrong), /処方の記録を読み込めませんでした/);
    assert.equal(reads(historyRoute).length, 2);
  });
}

async function checkPrepRegisterHistoryUpdates() {
  await withPrepRegister(async ({h, open, reload, reads}) => {
    const section = await open();
    const pending = [];
    h.answers[historyRoute] = () => new Promise(resolve => pending.push(resolve));
    const older = reload["処方"](), newer = reload["処方"]();
    assert.equal(button(section, copyTitle), null, "the previous page is no longer a source during refresh");
    pending[1](prepPage("合成の訂正後", 5));
    await newer;
    pending[0](prepPage("合成の旧版", 4));
    await older;
    button(section, copyTitle).click();
    const label = section.querySelector('[name="pack_label"]');
    assert.equal(label.value, "合成の訂正後");
    h.type(label.closest("form"), "合成の書きかけ", label);
    h.answers[historyRoute] = {items: [], previous: [], more: false};
    await reload["処方"]();
    assert.equal(section.querySelector('[name="pack_label"]').value, "合成の書きかけ");
    assert.ok(button(section, "直近の処方を読み直す"));
    await button(section, "直近の処方を読み直す").onclick();
    assert.equal(button(section, copyTitle), null);
    assert.equal(reads(historyRoute).length, 3);
  });
}

async function checkPrepRegisterOlderSource() {
  await withPrepRegister(async ({h, state, open, reads}) => {
    const latest = state.page.items.pop();
    state.page.more = true;
    h.answers[historyRoute] = {items: [latest], more: false, history_revision: state.page.history_revision};
    const page = await open();
    assert.deepEqual(reads(historyRoute), [{patient: 1, id: 7, revision: "1"}], "only this lookup verifies the first page's revision");
    button(page, copyTitle).click();
    assert.equal(page.querySelector('[name="pack_label"]').value, "合成の初回");
    for (const changed of [{version: 4}, {patient_id: 2}, {prescription_id: 8}, {voided_at: 1797000000}]) {
      h.answers[historyRoute] = {items: [{...latest, ...changed}], more: false, history_revision: state.page.history_revision};
      const wrong = await open();
      assert.equal(button(wrong, copyTitle), null);
      assert.match(content(wrong), /直近の処方を確認できません/);
    }
    const before = reads(historyRoute).length;
    h.answers[prepRoute] = {items: [{revision: 1, effective_on: "2026-11-19", values: {packs: [], drugs: [], print: [], holder: "BOX"}}]};
    const registered = await open();
    assert.equal(reads(historyRoute).length, before, "an existing default never needs an older source");
    assert.equal(button(registered, copyTitle), null);
    assert.doesNotMatch(content(registered), /プロフィールの服薬支援/);
  });
}

async function checkPrepRegisterOlderSourceRevision() {
  await withPrepRegister(async ({h, state, open, reads}) => {
    const latest = state.page.items.pop();
    state.page.more = true;
    for (const revision of [undefined, "4"]) {
      let failed = false;
      h.answers[historyRoute] = ({id}) => {
        if (id) return {items: [latest], more: false, history_revision: revision};
        if (!failed) {
          failed = true;
          throw new Error("合成の一時失敗");
        }
        return prepPage("新しい処方", 4);
      };
      const section = await open();
      assert.equal(button(section, copyTitle), null);
      const warning = find(section, node => node.matches(".read-problem") && /先頭から読み直し/.test(content(node)));
      assert.ok(warning, "the visible prescription alone cannot establish whether a newer one arrived");
      await button(warning, "もう一度読み込む").onclick();
      await settle();
      assert.equal(button(section, copyTitle), null);
      const retry = find(section, node => node.matches(".read-problem") && /先頭から読み直し/.test(content(node)));
      assert.ok(retry, "a failed first-page refresh must keep a local retry");
      await button(retry, "もう一度読み込む").onclick();
      await settle();
      assert.deepEqual(reads(historyRoute).at(-1), {patient: 1, offset: 0, previous: "1"});
      button(section, copyTitle).click();
      assert.equal(section.querySelector('[name="pack_label"]').value, "新しい処方");
    }
  });
}

async function checkPrepRegisterPaginationDuringRefresh() {
  await withPrepRegister(async ({h, state, open, reload}) => {
    state.page.more = true;
    const section = await open();
    let finish;
    h.answers[historyRoute] = ({offset}) => offset ? {items: [], history_revision: "4", more: false}
      : new Promise(resolve => {finish = resolve;});
    const reading = reload["処方"]();
    await button(section, "以前の処方を表示").onclick();
    assert.match(content(section), /表示中に履歴が変わりました/);
    finish(prepPage("合成の最新", 4));
    await reading;
    assert.ok(button(section, copyTitle), "an old page must not cancel the new first page");
    button(section, copyTitle).click();
    assert.equal(section.querySelector('[name="pack_label"]').value, "合成の最新");
  });
}

async function checkPrepRegisterScope() {
  await withPrepRegister(async ({h, open, reads}) => {
    h.model.readOnly = true;
    const readOnly = await open();
    assert.match(content(readOnly), /プロフィールの服薬支援/);
    assert.equal(button(readOnly, copyTitle), null);
    assert.equal(button(readOnly, "新しく作る"), null);
    h.model.readOnly = false;
    let finish;
    h.answers[prepRoute] = () => new Promise(resolve => {finish = resolve;});
    const pending = await open();
    h.model.actor = 2;
    finish({items: []});
    await settle();
    assert.equal(button(pending, copyTitle), null);
    assert.doesNotMatch(content(pending), /プロフィールの服薬支援/);
    h.model.meta.modules = [];
    await open();
    assert.deepEqual(reads("hc/patient").at(-1), {patient: 1, register: "1"});
  });
}

async function checkPrepRegisterProfileFallback() {
  await withPrepRegister(async ({h, open, reads}) => {
    const primary = h.answers["hc/patient"];
    let fallback = {patient: {...h.patient, profile: {support: ["suspension"]}}};
    h.answers["hc/patient"] = params => params.register ? primary({patient: 1}) : fallback;
    const section = await open();
    assert.deepEqual(reads("hc/patient")[1], {patient: 1, profile: "1"});
    assert.match(content(section), /服薬支援（参考）　簡易懸濁/);
    fallback = {patient: {patient_id: 2, profile: {support: ["suspension"]}}};
    const wrong = await open();
    assert.doesNotMatch(content(wrong), /服薬支援（参考）/);
    assert.match(content(wrong), /服薬支援を読み込めません/);
    fallback = {patient: {patient_id: 1}, clinical_restricted: true};
    const denied = await open();
    assert.equal(button(denied, copyTitle), null);
    assert.equal(button(denied, "新しく作る"), null);
  });
}

// The register stays mounted when the operator changes with no draft, or when the first operator is selected.
async function changePrepActor(h, section, actor) {
  h.model.actor = actor;
  for (const control of findAll(section, node => node.classList.contains("actor-restricted") || node.matches(".actor-restricted"))) {
    control.refreshActor();
  }
  await settle();
}

async function checkPrepRegisterChangesActor() {
  await withPrepRegister(async ({h, open, state}) => {
    h.model.staff.push({staff_id: 2, name: "合成 二郎", active: true, qualifications: ["core.clerk"]});
    h.writes["pharmacy/prep-default.save"] = body => {
      const record = {patient_id: 1, revision: body.expected_revision + 1, effective_on: body.effective_on, values: body.values};
      h.answers[prepRoute] = {items: [record]};
      return {ok: true, data: {record}};
    };
    const save = async (section, expectedActor, reason) => {
      const form = button(section, "いつもの調剤方法を保存").closest("form");
      h.type(form, reason, form.querySelector('[name="reason"]'));
      const before = h.posts.length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.posts.length, before + 1, reason);
      assert.equal(h.posts.at(-1)[1].actor, expectedActor);
    };
    const section = await open();
    await changePrepActor(h, section, 2);
    button(section, copyTitle).click();
    assert.ok(section.querySelector('[name="pack_label"]'), "the new operator can copy the shown prescription");
    await save(section, 2, "合成の写し");
    await changePrepActor(h, section, 1);
    button(section, "変更する").click();
    await save(section, 1, "合成の変更");
    h.model.actor = null;
    h.answers[prepRoute] = {items: []};
    const latest = state.page.items.pop();
    state.page.more = true;
    let finish;
    h.answers[historyRoute] = () => new Promise(resolve => {finish = resolve;});
    const unselected = await open();
    button(unselected, "新しく作る").click();
    const note = unselected.querySelector(".rx-prep-editor").querySelector('[name="note"]');
    h.type(note.closest("form"), "選択前の合成入力", note);
    h.answers[historyRoute] = {items: [latest], more: false, history_revision: "4"};
    await changePrepActor(h, unselected, 2);
    finish({items: [latest], more: false, history_revision: state.page.history_revision});
    await settle();
    assert.equal(button(unselected, copyTitle), null, "the old lookup cannot replace the new operator's result");
    assert.match(content(unselected), /先頭から読み直し/);
    assert.ok(unselected.contains(note));
    await save(unselected, 2, "合成の新規");
    assert.equal(h.posts.at(-1)[1].values.note, "選択前の合成入力");
  });
}

async function checkPrepRegisterPendingActorChange() {
  await withPrepRegister(async ({h, open}) => {
    let finish;
    h.answers[prepRoute] = () => new Promise(resolve => {finish = resolve;});
    const pending = await open();
    h.answers[prepRoute] = {items: []};
    await changePrepActor(h, pending, 2);
    finish({items: [{revision: 1, effective_on: "2026-11-19", values: {packs: [], drugs: [], print: [], note: "合成の旧応答"}}]});
    await settle();
    assert.doesNotMatch(content(pending), /合成の旧応答/);
    assert.ok(button(pending, copyTitle));
    button(pending, "新しく作る").click();
    const form = button(pending, "いつもの調剤方法を保存").closest("form");
    h.review(() => {h.model.actor = 1; return true;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.equal(h.posts.length, 0, "a review does not carry over to a different operator");
    h.model.actor = 2;
    h.model.scope = "assigned";
    h.model.scopeResolved = {patients: [1], projects: []};
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1, "a different scope cannot use the previous form even for the same patient");
    assert.equal(h.posts.length, 0);
  });
}

module.exports = [checkRxDefaults, checkPrepRegisterReferences, checkPrepRegisterMissingPage,
  checkPrepRegisterHistoryUpdates, checkPrepRegisterOlderSource, checkPrepRegisterOlderSourceRevision,
  checkPrepRegisterPaginationDuringRefresh, checkPrepRegisterScope, checkPrepRegisterProfileFallback,
  checkPrepRegisterChangesActor, checkPrepRegisterPendingActorChange]
  .map(test => whenPharmacy(collected("1426 " + test.name, test)));
