"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, settle, button} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");
const {visitParts} = require("./visit_parts");

async function withVisit(check) {
  const hc = vm.runInContext("hc", sandbox), previous = {...hc}, api = sandbox.api;
  const patient = {patient_id: 5, name: "合成 患者"};
  const visit = {patient_id: 5, staff_id: 3, visit_id: 4, visit_date: "2026-12-01", kind: "pharmacy.home_visit",
    status: "planned", version: 1};
  const item = {source: "observation", day: "2026-11-05", title: "寝室の予備袋", methods: ["physical"],
    physical: true, key: "a", version: 0, revision: "a", reason: "場所の確認"};
  const data = {visit, items: [item, {...item, key: "b", physical: false, title: "同席できる日", methods: ["undecided"]},
    {...item, key: "c", physical: false, title: "電話で聞く", methods: ["remote"]}], missing: ["state"]};
  Object.assign(hc, {user: {staff_id: 3}, actor: 3, patient: 5, enabled: true, scope: "all", resident: true,
    readOnly: false, staff: [{staff_id: 3, active: true, qualifications: ["pharmacy.pharmacist"]}],
    meta: {write_level: "clinical_confirm"}});
  const calls = [];
  const controller = sandbox.AbortController;
  sandbox.AbortController = AbortController;
  sandbox.api = async (route, args) => {calls.push([route, args]); return data;};
  const node = sandbox.pharmacyOnsiteChecks(patient, visit, () => true);
  document.body.append(node);
  try {await settle(); await check({hc, patient, visit, node, data, calls});}
  finally {node.remove(); sandbox.api = api; sandbox.AbortController = controller; Object.assign(hc, previous);}
}

async function group() {
  await withVisit(async ({node, calls}) => {
    assert.equal(calls.length, 1);
    assert.match(content(node), /支援状況を取得できません/);
    assert.match(content(node), /現地で確認.*寝室の予備袋.*方法未定.*同席できる日.*電話・薬局で可/s);
    assert.equal(node.querySelector("form"), null);
    const first = node.querySelector("details");
    first.open = true;
    first.ontoggle();
    assert.match(content(first.querySelector("summary")), /寝室の予備袋.*現物.*場所の確認/s);
    assert.match(content(first), /観察.*2026-11-05.*確認済みにはなりません/s);
    const mode = first.querySelector('[name="action"]');
    mode.value = "checked";
    mode.onchange();
    assert.match(content(first), /下書きは未登録/);
    assert.equal(first.querySelector("input").disabled, true);
    assert.equal(calls.length, 1);
  });
}

async function late() {
  await withVisit(async ({node, data, hc, patient, visit}) => {
    let resolve, signal;
    sandbox.api = (_route, _args, options) => new Promise(done => {resolve = done; signal = options.signal;});
    const pending = node.resumeChecks();
    assert.equal(signal.aborted, false);
    hc.actor = 6;
    node.refreshActorRead();
    assert.equal(signal.aborted, true);
    resolve(data);
    await pending;
    assert.equal(content(node), "");
    assert.equal(sandbox.pharmacyOnsiteChecks(patient, visit, () => true), null);
  });
}
async function reverseOrder() {
  await withVisit(async ({node, data}) => {
    const waiting = [], signals = [];
    sandbox.api = (_route, _args, options) => new Promise(resolve => {waiting.push(resolve); signals.push(options.signal);});
    const first = node.resumeChecks(), second = node.resumeChecks();
    assert.deepEqual(signals.map(signal => signal.aborted), [true, false]);
    const row = {...data.items[0], title: "電話で聞けること", methods: ["remote"], physical: false,
      phone: {valid: true, answer_kind: "direct", memo: "入替済み", recipient_name: "合成 家族", contacted_at: "2026-12-01T12:00"}};
    waiting[1]({...data, items: [{...row, revision: "c", phone: {valid: false}}]});
    await second;
    waiting[0]({...data, items: [{...row, revision: "b", answered: true}]});
    await first;
    assert.match(content(node), /失効しました/);
    assert.doesNotMatch(content(node), /入替済み|電話で回答済み/);
  });
}

async function releaseObservers() {
  await withVisit(async ({patient, visit, data}) => {
    const {getEventListeners} = require("node:events");
    const original = sandbox.MutationObserver, active = new Map(), screen = new AbortController();
    const current = Object.assign(() => !screen.signal.aborted, {signal: screen.signal});
    sandbox.MutationObserver = class {
      constructor(run) {this.run = run;}
      observe(owner) {active.set(this, owner);}
      disconnect() {active.delete(this);}
    };
    try {
      for (const stop of ["detach", "detach", "denied", "abort"]) {
        const fallback = sandbox.el("div");
        const panel = sandbox.pharmacyOnsiteChecks(patient, visit, current, {fallback});
        document.body.append(panel, fallback);
        try {
          sandbox.api = async () => data;
          await settle();
          assert.ok([...active.values()].includes(fallback));
          if (stop === "denied") {
            sandbox.api = async () => {throw Object.assign(new Error(), {code: "project_not_allowed"});};
            await panel.resumeChecks();
          } else {
            let finish, signal;
            sandbox.api = (_path, _params, options) => new Promise(resolve => {finish = resolve; signal = options.signal;});
            const read = panel.resumeChecks();
            if (stop === "detach") {
              panel.remove();
              for (const observer of [...active.keys()]) observer.run();
            } else screen.abort();
            assert.equal(signal.aborted, true);
            assert.equal(active.size, 0, "cleanup does not wait for the transport to finish");
            finish(data); await read;
          }
          assert.equal(active.size, 0, stop);
          assert.equal(getEventListeners(screen.signal, "abort").length, 0, stop);
        } finally {panel.remove(); fallback.remove();}
      }
    } finally {screen.abort(); sandbox.MutationObserver = original;}
  });
}

async function partialReply() {
  await withVisit(async ({node, data}) => {
    const item = {...data.items[0], revision: "d", reply: {status: "sent", candidates: {state: "ok", count: 1}}, phone: {valid: true, answer_kind: "partial", memo: "寝室だけ",
      recipient_name: "合成 家族", contacted_at: "2026-12-01T12:00"}};
    sandbox.api = async () => ({...data, items: [item]});
    await node.resumeChecks();
    assert.match(content(node), /一部の回答.*寝室だけ.*未確認/);
    assert.match(content(node.querySelector("summary")), /照会の回答は未登録/);
    assert.match(content(node), /未採用の回答候補 1件/);
    const first = node.querySelector("details");
    first.open = true;
    first.ontoggle();
    const note = first.querySelector('[name="note"]');
    note.value = "手入力の残り";
    const form = first.querySelector("form");
    form.dispatchEvent(new sandbox.Event("input"));
    sandbox.api = async () => ({...data, items: [{...item, revision: "e", phone: {valid: false},
      reply: {status: "sent", answered_at: "2026-12-01", answer_source: "合成", answer: "返答あり"}}]});
    await node.resumeChecks();
    assert.equal(note.value, "手入力の残り");
    assert.match(content(node), /失効しました/);
    assert.doesNotMatch(content(node), /寝室だけ|照会の回答は未登録/);
    assert.match(content(node), /返答あり.*今回の確認は別に記録/);
    sandbox.trackEditor(form, false);
  });
}

async function resumeVisitStage() {
  await withVisit(async ({hc, patient, visit, data}) => {
    hc.modules = {pharmacy: {onsiteChecks: sandbox.pharmacyOnsiteChecks}};
    hc.meta.modules = [{name: "pharmacy"}];
    hc.meta.visit_purposes = {};
    hc.meta.visit_kinds = {};
    const start = sandbox.visitRunButton({...visit, patient_name: patient.name}, () => {}, patient);
    const host = sandbox.el("div", null, "", start), parts = visitParts();
    document.body.append(host);
    const answers = [];
    sandbox.api = async route => {
      if (route !== "hc/pharmacy/onsite-checks") return {items: []};
      answers.push(route);
      return {...data, items: answers.length === 1 ? data.items : []};
    };
    try {
      await start.onclick();
      parts.keep(host.querySelector(".visit-voice"));
      const tap = async label => {await button(host, label).onclick(); await settle();};
      await tap("訪問中へ");
      assert.match(content(host), /寝室の予備袋/);
      await tap("訪問を終える");
      await tap("戻る");
      assert.equal(answers.length, 2, "returning from follow-up rechecks the open questions");
      assert.doesNotMatch(content(host), /寝室の予備袋/);
      assert.match(content(document.activeElement), /訪問中/);
    } finally {
      try {await button(host, "閉じる")?.onclick();}
      finally {host.remove(); parts.close();}
    }
  });
}

// #1979 訪問を終える手前に、現地でしか確かめられない未解決の用件だけを1行で知らせる。
async function onsiteReminder() {
  await withVisit(async ({hc, patient, visit, data}) => {
    hc.modules = {pharmacy: {onsiteChecks: sandbox.pharmacyOnsiteChecks}};
    hc.meta.modules = [{name: "pharmacy"}];
    hc.meta.visit_purposes = {};
    hc.meta.visit_kinds = {};
    const start = sandbox.visitRunButton({...visit, patient_name: patient.name}, () => {}, patient);
    const host = sandbox.el("div", null, "", start), parts = visitParts();
    document.body.append(host);
    sandbox.api = async route => route === "hc/pharmacy/onsite-checks" ? data : {items: []};
    try {
      await start.onclick();
      parts.keep(host.querySelector(".visit-voice"));
      const tap = async label => {await button(host, label).onclick(); await settle();};
      const previousConnectionMode = globalThis.connectByParent;
      globalThis.connectByParent = true;
      try {await tap("訪問中へ");}
      finally {globalThis.connectByParent = previousConnectionMode;}
      const reminder = host.querySelector(".visit-onsite-reminder");
      assert.ok(reminder, "the reminder sits in front of the finish button");
      assert.equal(reminder.hidden, false);
      assert.match(reminder.textContent, /寝室の予備袋　1件/);
      assert.doesNotMatch(reminder.textContent, /電話で聞く|同席できる日/, "phone-able and undecided items stay out");
      reminder.click();
      await settle();
      const panel = host.querySelector(".onsite-checks");
      assert.ok(panel.contains(document.activeElement), "the reminder moves focus to the pending item");
      assert.match(content(document.activeElement), /寝室の予備袋/);
      panel.refreshActorRead();
      assert.equal(reminder.hidden, true);
      assert.equal(reminder.textContent, "");
      await panel.resumeChecks();
      await settle();
      assert.equal(reminder.hidden, false);
      assert.equal(host.querySelector(".visit-onsite-choices").hidden, true, "one question needs no list");
      // 複数あるときは先頭へ移らず、該当する用件だけを並べて選んでもらう。
      const second = {...data.items[0], key: "d", revision: "d", title: "冷蔵庫の注射薬"};
      const several = {...data, items: [...data.items, second]};
      sandbox.api = async route => route === "hc/pharmacy/onsite-checks" ? several : {items: []};
      await panel.resumeChecks();
      await settle();
      const list = host.querySelector(".visit-onsite-choices");
      assert.match(reminder.textContent, /2件/);
      assert.equal(list.hidden, true);
      reminder.focus();
      reminder.click();
      assert.ok(document.activeElement === reminder, "several questions do not move to the first one");
      assert.equal(reminder.getAttribute("aria-expanded"), "true");
      assert.ok(list.id);
      assert.equal(reminder.getAttribute("aria-controls"), list.id);
      assert.deepEqual(list.querySelectorAll("button").map(node => node.textContent), ["寝室の予備袋", "冷蔵庫の注射薬"],
        "phone-able and undecided items stay out");
      const choice = list.querySelectorAll("button")[1];
      await panel.resumeChecks();
      assert.ok(list.querySelectorAll("button")[1] === choice && !list.hidden, "an unchanged read keeps the open list");
      choice.click();
      assert.ok(panel.contains(document.activeElement));
      assert.match(content(document.activeElement), /冷蔵庫の注射薬/);
      // 1件に減れば一覧は消え、残った用件へ直接移る。
      sandbox.api = async route => route === "hc/pharmacy/onsite-checks" ? {...data, items: [second]} : {items: []};
      await panel.resumeChecks();
      await settle();
      assert.equal(list.hidden, true);
      assert.equal(reminder.getAttribute("aria-expanded"), null);
      assert.equal(reminder.getAttribute("aria-controls"), null);
      reminder.click();
      assert.match(content(document.activeElement), /冷蔵庫の注射薬/);
      // 確認できるものが無くなれば行は消え、終了の操作はそのまま進む。
      sandbox.api = async route => route === "hc/pharmacy/onsite-checks" ? {...data, items: [], missing: []} : {items: []};
      await panel.resumeChecks();
      await settle();
      assert.equal(reminder.hidden, true);
      assert.equal(reminder.textContent, "");
      assert.ok(button(host, "訪問を終える"), "nothing blocks finishing the visit");
    } finally {
      try {await button(host, "閉じる")?.onclick();}
      finally {host.remove(); parts.close();}
    }
  });
}

async function fallbackRefresh() {
  await withVisit(async ({patient, visit, data}) => {
    const fallback = sandbox.el("div"), original = sandbox.el("div", "未確認の申し送り");
    original.setAttribute("data-onsite-carryover", "12");
    // The small DOM implements only a subset of CSS attribute selectors.
    const matches = original.matches.bind(original);
    original.matches = selector => selector === "[data-onsite-carryover]" ? original.dataset.onsiteCarryover != null : matches(selector);
    fallback.append(original);
    const item = {...data.items[0], source: "carryover", id: "12", revision: "v1"};
    const empty = sandbox.pharmacyOnsiteChecks(patient, visit, () => true, {handoff: true, fallback});
    document.body.append(empty, fallback);
    sandbox.api = async () => ({...data, items: [], missing: []});
    await settle();
    assert.equal(original.hidden, true, "the initial list predates another device completing the check");
    await empty.resumeChecks();
    assert.equal(original.hidden, true);
    empty.remove();
    fallback.remove();
    const panel = sandbox.pharmacyOnsiteChecks(patient, visit, () => true, {handoff: true, fallback});
    const mount = sandbox.el("div", null, "", panel, sandbox.el("h4", "前回の申し送り"), fallback);
    document.body.append(mount);
    const good = {...data, items: [item], missing: []};
    sandbox.api = async () => good;
    try {
      await settle();
      assert.equal(original.hidden, true);
      sandbox.api = async () => ({...good, items: [], missing: ["carryover"]});
      await panel.resumeChecks();
      assert.equal(original.hidden, false);
      assert.equal(fallback.hidden, false);
      sandbox.api = async () => good;
      await panel.resumeChecks();
      assert.equal(original.hidden, true);
      sandbox.api = async () => {throw new Error("synthetic");};
      await panel.resumeChecks();
      assert.equal(original.hidden, false);
      sandbox.api = async () => good;
      await panel.resumeChecks();
      assert.equal(original.hidden, true);
      sandbox.api = async () => ({...good, items: []});
      await panel.resumeChecks();
      assert.equal(original.hidden, true, "a completed item must not return as an open checkbox");
      assert.equal(fallback.hidden, true);
      sandbox.api = async () => {throw new Error("offline");};
      await panel.resumeChecks();
      assert.equal(original.hidden, true, "a later failure cannot undo a known completion");
      sandbox.api = async () => ({...good, items: [{...item, action: "checked", previous_day: "2026-11-30",
        recorded_by: "合成 担当", recorded_at: 1796000000, revision: "v2", note: "朝だけ確認"}]});
      await panel.resumeChecks();
      assert.match(content(panel), /前の訪問で確認済み.*2026-11-30の訪問.*朝だけ確認/s);
      assert.doesNotMatch(content(panel), /今回確認済み/);
      const actions = sandbox.carryoverActions({separate_checks: true, from_visit_id: 1}, visit, () => {});
      assert.doesNotMatch(content(actions), /確かめた/);
      assert.match(content(actions), /範囲ごと/);
      sandbox.api = async () => {throw Object.assign(new Error(), {status: 403, code: "project_not_allowed"});};
      await panel.resumeChecks();
      assert.doesNotMatch(content(mount), /未確認の申し送り|朝だけ確認|前の訪問で確認済み/);
      assert.equal(fallback.hidden, true);
      assert.equal(mount.querySelector("h4").hidden, true);
      sandbox.api = async () => good;
      await panel.resumeChecks();
      assert.equal(fallback.hidden, true);
      assert.doesNotMatch(content(mount), /未確認の申し送り/);
    } finally {mount.remove();}
  });
}

async function scopedStateOriginal() {
  const changes = ["version_conflict", "view_key", "first_version", "cursor_scope_or_generation_changed", "cancel", "resume_cursor"];
  const failures = ["initial", "detail", "close_initial", "close_detail", "resume", ...changes];
  for (const failure of failures) await withVisit(async ({hc, patient, visit, data}) => {
    const nested = ["detail", "version_conflict", "view_key", "close_detail"].includes(failure);
    const changed = changes.includes(failure);
    hc.scope = "mine";
    hc.scopeResolved = {patients: [5], projects: [11]};
    const rows = ["朝の支援", "夕方の支援", "夜の支援"].map((title, i) =>
      ({...data.items[0], source: "state", key: String(i), revision: String(i), title}));
    const observation = {text: "合成の支援抜粋", key: "a".repeat(64), label: "食事", needs_review: true,
      source: {project_id: 11, revision: 1}};
    const answer = {patient_id: 5, view_key: "first", available: true, status: "ok", items: [observation], rooms: {}};
    const calls = [];
    let denied = false, later, rejectRead;
    sandbox.api = async (route, params) => {
      if (route === "hc/pharmacy/onsite-checks") {
        if (denied && failure === "resume_cursor") throw Object.assign(new Error(), {code: "cursor_scope_or_generation_changed"});
        if (denied && failure === "resume") throw Object.assign(new Error(), {code: "project_not_allowed"});
        return {...data, items: denied && failure === "cancel" ? rows.slice(0, 2) : rows, missing: []};
      }
      assert.equal(route, "hc/pharmacy/state-review");
      calls.push({...params});
      if (denied && failure.startsWith("close_")) return new Promise((_ok, reject) => {rejectRead = reject;});
      if (denied && ["view_key", "first_version"].includes(failure)) return {...answer, key: params.detail, view_key: "second", original: {body_text: "別の版"}};
      if (denied && ["version_conflict", "cursor_scope_or_generation_changed"].includes(failure)) throw Object.assign(new Error(), {code: failure});
      if (denied && params.scope === "mine") throw Object.assign(new Error(), nested ?
        {status: 403, code: "project_not_allowed"} : {code: "bad_scope"});
      if (params.detail) return {...answer, key: params.detail, original: {body_text: "合成の原文"}};
      if (calls.length === 3) return new Promise(resolve => {later = resolve;});
      return answer;
    };
    const fallback = sandbox.el("div", "以前の申し送り");
    const panel = sandbox.pharmacyOnsiteChecks(patient, visit, () => true, {fallback});
    const mount = sandbox.el("div", null, "visit-run", panel, fallback);
    let expired = false;
    mount.expireVisit = () => {expired = true;};
    document.body.append(mount);
    try {
      await settle();
      const refs = panel.querySelectorAll(".review-evidence");
      const read = ref => {ref.open = true; return ref.ontoggle();};
      await read(refs[0]);
      assert.deepEqual(calls[0], {patient: 5, scope: "mine", actor: 3});
      await button(refs[0], "原文を開く").onclick();
      assert.match(content(panel), /合成の原文/);
      const detail = panel.querySelector(".onsite-line").querySelector("details");
      detail.open = true;
      detail.ontoggle();
      const note = detail.querySelector('[name="note"]');
      note.value = "合成の未保存入力";
      const pending = read(refs[1]);
      if (nested) await read(refs[2]);
      denied = true;
      if (failure === "cancel" || failure.startsWith("resume")) {
        sandbox.trackEditor(note, true, "現地確認");
        try {await panel.resumeChecks();}
        finally {sandbox.trackEditor(note, false);}
      } else {
        const opening = nested ? button(refs[2], "原文を開く").onclick() : read(refs[2]);
        if (failure.startsWith("close_")) {
          await settle();
          refs[2].open = false;
          await refs[2].ontoggle();
          rejectRead(Object.assign(new Error(), {code: "bad_scope"}));
        }
        await opening;
      }
      assert.ok(calls.every(p => p.scope === "mine" && p.actor === 3 && p.patient === 5));
      if (changed) {
        assert.doesNotMatch(content(mount), /合成の原文|支援抜粋|別の版/);
        later(answer);
        await pending;
        assert.doesNotMatch(content(mount), /合成の原文|支援抜粋|別の版/);
        assert.match(content(mount), /朝の支援/);
        assert.equal(panel.querySelector('[name="note"]'), note);
        assert.equal(note.value, "合成の未保存入力");
        denied = false;
        await read(refs[0]);
        assert.match(content(panel), /合成の支援抜粋/);
        return;
      }
      assert.ok(expired, failure);
      assert.match(content(panel), /画面を更新してください/);
      assert.doesNotMatch(content(mount), /合成の原文|支援抜粋|朝の支援|以前の申し送り|3件/);
      later(answer);
      await pending;
      await panel.resumeChecks();
      assert.doesNotMatch(content(mount), /合成の原文|支援抜粋|朝の支援|以前の申し送り|3件/);
    } finally {mount.remove();}
  });
}

async function movedVisit() {
  await withVisit(async ({node, data, calls}) => {
    const row = {...data.items[0], origin: 12, origin_day: "2026-11-05", current_visit_day: "2026-12-03",
      current_visit_version: 2, revision: "after-move", stale: true};
    data.items = [row];
    await node.resumeChecks();
    const outer = node.querySelector("details");
    outer.open = true;
    outer.ontoggle();
    assert.match(content(outer), /記録時の訪問日.*2026-11-05.*現在の訪問を確認.*2026-12-03/s);
    const reference = outer.querySelector("details");
    assert.equal(calls.length, 2);
    const visit = {visit_id: 12, patient_id: 5, version: 2, visit_date: row.current_visit_day, status: "planned",
      purpose_note: "合成の訪問目的"};
    for (const mismatch of [{visit_id: 13}, {patient_id: 6}, {version: 3}, {visit_date: "2026-12-04"}, {status: "cancelled"}, null]) {
      sandbox.api = async (route, args) => {
        assert.equal(route, "hc/visits");
        assert.deepEqual({...args}, {patient: 5, visit: 12});
        return {items: [{...visit, ...mismatch}]};
      };
      reference.open = true;
      await reference.ontoggle();
      if (mismatch) {
        assert.match(content(reference), /該当する訪問を確認できません/);
        assert.doesNotMatch(content(reference), /合成の訪問目的/);
      } else assert.match(content(reference), /合成の訪問目的/);
      reference.open = false;
      await reference.ontoggle();
      assert.equal(outer.open, true);
      assert.doesNotMatch(content(outer), /合成の訪問目的/);
    }
    sandbox.api = async () => {throw Object.assign(new Error(), {status: 403, code: "project_not_allowed"});};
    reference.open = true;
    await reference.ontoggle();
    assert.doesNotMatch(content(node), /合成の訪問目的|寝室の予備袋|2026-12-03/);
    assert.match(content(node), /担当や訪問の内容を確認できません/);
  });
}

async function completeCarryover() {
  await withVisit(async ({patient, visit, data}) => {
    const saved = {csrfPost: sandbox.csrfPost, reviewAction: sandbox.reviewAction, newRequestKey: sandbox.newRequestKey};
    let current, writes = 0, accepted = 0, reviews = 0;
    sandbox.api = async () => ({...data, items: current, missing: []});
    const item = {...data.items[0], source: "carryover", title: "合成の申し送り", id: "12", order: "earlier",
      action: "checked", previous_day: "2026-11-30", scope: {use_id: 31}, multiple: true, can_complete: true, check_id: 9,
      recorded_at: 1796000000, recorded_by: "合成 担当", revision: "all-current"};
    const second = {...item, key: "b", scope: {use_id: 32}, revision: "another", can_complete: false};
    current = [item, second];
    const panel = sandbox.pharmacyOnsiteChecks(patient, visit, () => true, {onSaved: () => accepted++});
    document.body.append(panel);
    try {
      sandbox.newRequestKey = () => "synthetic";
      sandbox.reviewAction = async ({fields}) => {
        assert.match(JSON.stringify(fields), /使用回31.*使用回32/);
        reviews++;
        return true;
      };
      sandbox.csrfPost = async (route, body) => {
        assert.equal(route, "api/hc/pharmacy/onsite.save");
        assert.deepEqual({...body.values}, {action: "complete", note: "同日の訪問順と両方の確認内容を照合"});
        writes++;
        current = [];
        return {ok: true, data: {record: {visit_id: visit.visit_id, patient_id: patient.patient_id,
          version: item.version, action: "complete", carryover_id: 12, check_id: 9, mark_id: 14}}};
      };
      await settle();
      assert.match(content(panel), /申し送り全体の確認待ち/);
      const fields = panel.querySelectorAll(".onsite-line").map(line => {
        const detail = line.querySelector("details");
        detail.open = true;
        detail.ontoggle();
        return detail.querySelector("form");
      });
      const [form, other] = fields;
      assert.equal(other.querySelector('[name="action"]').value, "reopen");
      assert.doesNotMatch(content(other), /全体の確認を記録/);
      const mode = form.querySelector('[name="action"]');
      assert.equal(mode.value, "complete");
      mode.value = "reopen"; mode.onchange();
      assert.match(content(form), /未確認に戻す理由/);
      mode.value = "complete"; mode.onchange();
      const send = () => form.onsubmit({preventDefault() {}});
      await send();
      const note = form.querySelector('[name="note"]');
      assert.equal(document.activeElement, note);
      assert.equal(reviews, 0);
      note.value = "同日の訪問順と両方の確認内容を照合";
      current = [{...item, can_complete: false, revision: "changed"}, second];
      await send();
      await send();
      assert.equal(writes, 0, "a changed contributor must block even repeated submissions");
      current = [item, second];
      await send();
      assert.deepEqual([reviews, writes, accepted], [1, 1, 1]);
      assert.doesNotMatch(content(panel), /申し送り全体の確認待ち/);
    } finally {panel.remove(); Object.assign(sandbox, saved);}
  });
}

async function accessAfterReview() {
  await withVisit(async ({node, patient, visit, calls}) => {
    const saved = {csrfPost: sandbox.csrfPost, reviewAction: sandbox.reviewAction, newRequestKey: sandbox.newRequestKey};
    const posts = [], receipts = [];
    const second = sandbox.pharmacyOnsiteChecks(patient, visit, () => true, {onSaved: (item, record) =>
      receipts.push([item.key, record.visit_id])});
    document.body.append(second);
    try {
      await settle();
      sandbox.newRequestKey = () => "synthetic";
      sandbox.reviewAction = async () => true;
      sandbox.csrfPost = async (route, body) => {
        posts.push(route);
        if (posts.length === 1) return {ok: false, status: 403, data: {error: "project_not_allowed"}};
        return {ok: true, data: {record: {visit_id: visit.visit_id, patient_id: patient.patient_id,
          version: 1, action: body.values.action}}};
      };
      const save = async panel => {
        const first = panel.querySelector("details");
        first.open = true;
        first.ontoggle();
        await first.querySelector("form").onsubmit({preventDefault() {}});
      };
      const before = calls.length;
      await save(node);
      assert.equal(calls.length, before + 1, "the last read before the POST succeeded");
      assert.deepEqual(posts, ["api/hc/pharmacy/onsite.save"]);
      assert.match(content(node), /この患者を見る権限がありません/);
      assert.doesNotMatch(content(node), /寝室の予備袋|同席できる日/);
      assert.equal(node.querySelector("form"), null);
      assert.deepEqual(receipts, []);
      await save(second);
      assert.deepEqual(receipts, [["a", visit.visit_id]]);
    } finally {second.remove(); Object.assign(sandbox, saved);}
  });
}
async function previsitCount() {
  await withVisit(async ({patient, visit, data}) => {
    const source = {patient_id: 5, from_visit_id: 3, from_visit_date: "2026-11-30", body: "合成の元の用件",
      target_id: 4, target_version: 1, order: "earlier", state: "open", carryover_id: 11};
    const item = {...data.items[0], source: "carryover", id: "11", revision: "open"};
    let reads = 0;
    sandbox.api = async route => {
      if (route === "hc/visit-carryovers") {reads++; return {items: [{...source}]};}
      return {...data, items: source.state === "open" ? [item] : [], missing: []};
    };
    const {box, ready} = sandbox.previsitCarryovers(5, visit, () => true, error => {throw error;});
    const panel = sandbox.pharmacyOnsiteChecks(patient, visit, () => true, {fallback: box});
    document.body.append(panel, box);
    try {
      await ready;
      await settle();
      assert.match(content(box), /合成の元の用件/);
      const sourceLink = panel.querySelectorAll("button").find(button => button.textContent === "元の申し送りと履歴");
      sourceLink.onclick();
      const back = box.querySelector(".onsite-return");
      assert.equal(document.activeElement, back);
      back.onclick();
      assert.equal(document.activeElement, sourceLink);
      assert.equal(box.querySelector(".onsite-return"), null);
      await panel.resumeChecks();
      assert.equal(reads, 1, "unchanged list does not trigger another request");
      source.state = "checked";
      await panel.resumeChecks();
      await settle();
      assert.equal(reads, 2);
      assert.match(content(box), /未確認の申し送りはありません/);
      assert.doesNotMatch(content(box), /合成の元の用件/);
      assert.equal((await sandbox.readCarryovers(5, visit)).length, 0);
      assert.equal((await sandbox.readCarryovers(5, visit, {includeClosed: true}))[0].state, "checked");
    } finally {box.remove(); panel.remove();}
  });
}

module.exports = [
  whenPharmacy(collected("onsite observers stop on removal, denial and navigation", releaseObservers)),
  whenPharmacy(collected("onsite state originals retain scope and retire all stale evidence on denial", scopedStateOriginal)),
  whenPharmacy(collected("whole carryover completion requires current checks, note and mark", completeCarryover)),
  whenPharmacy(collected("visit stage refreshes checks on return from follow-up", resumeVisitStage)),
  whenPharmacy(collected("the finish step announces only what must be checked on site", onsiteReminder)),
  whenPharmacy(collected("completed carryovers also refresh the previsit count when membership changes", previsitCount)),
  whenPharmacy(collected("onsite POST access failure after a successful read clears the panel", accessAfterReview)),
  whenPharmacy(collected("moved visit keeps the original observation date and reads only the same visit", movedVisit)),
  whenPharmacy(collected("onsite partial reads restore unresolved carryovers and protect split checks", fallbackRefresh)),
  whenPharmacy(collected("onsite reply reversal wins over old response", reverseOrder)),
  whenPharmacy(collected("onsite partial reply keeps evidence and typed residuals", partialReply)),
  whenPharmacy(collected("onsite grouped questions and single scoped read", group)),
  whenPharmacy(collected("onsite discards a reply after operator change", late)),
];
