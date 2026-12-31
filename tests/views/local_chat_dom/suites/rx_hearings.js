"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const BODY = "🌱自分で管理したい、来月から朝の準備が難しい。";
const event = {preventDefault() {}};
const change = (field, value) => {
  field.value = value;
  field.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
};
async function withHearing(test, setup = () => {}) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const visit = {visit_id: 7, patient_id: 1, kind: "pharmacy.home_visit", status: "planned", visit_date: "2026-12-10", version: 3};
  const source = {visit_id: 7, source_kind: "memo", source_id: 8, source_version: 8, field: "body", label: "訪問メモ",
    source_digest: "a".repeat(64), body: BODY, ranges: [[0, [...BODY].length]], recorded_at: 1796870000, written_by: 1};
  const data = {visit: {...visit}, patient_id: 1, sources: [source], items: []};
  setup(source, data);
  const before = {hearingOrganization: sandbox.hearingOrganization, navBadgesStale: sandbox.navBadgesStale};
  // Other suites can mount the shell. Its two badge reads after every write do not belong to a hearing.
  sandbox.navBadgesStale = () => {};
  sandbox.hearingOrganization = () => document.createElement("div");
  h.answers["hc/pharmacy/hearings"] = () => data;
  const panel = sandbox.hearingPanel(visit, () => true);
  document.body.append(panel);
  try {
    assert.deepEqual([h.reads.length, h.posts.length], [0, 0]);
    panel.open = true;
    await panel.ontoggle();
    const choices = panel.querySelector(".hearing-choices");
    assert.ok(choices, content(panel));
    choices.open = true;
    const select = (from, to) => {
      const original = choices.querySelector(".hearing-source");
      original.open = true;
      const text = original.querySelector("textarea");
      text.selectionStart = from;
      text.selectionEnd = to;
      button(original, "選択した部分を使う").onclick();
      return choices.querySelectorAll(".hearing-selection").at(-1);
    };
    const form = choices.querySelector("form");
    await test({h, panel, data, visit, source, select, form});
  } finally {
    for (const node of sandbox.editingControls(panel)) sandbox.trackEditor(node, false);
    panel.remove(); Object.assign(sandbox, before); h.restore();
  }
}

async function pickTwo() {
  await withHearing(async ({h, data, panel, select, form}) => {
    const first = select(2, BODY.indexOf("、")), second = select(BODY.indexOf("、") + 1, BODY.length - 1);
    change(first.querySelector('[name="speaker"]'), "patient");
    change(second.querySelector('[name="speaker"]'), "family");
    change(second.querySelector('[name="kind"]'), "plan");
    change(second.querySelector('[name="starts_on"]'), "2027-01-01");
    assert.ok(sandbox.hasEditors(panel));
    assert.equal(h.posts.length, 0);
    panel.open = false;
    await panel.ontoggle();
    panel.open = true;
    await panel.ontoggle();
    assert.equal(h.reads.length, 1, "folding or returning cannot discard a selection");
    const applied = [];
    h.writes["pharmacy/hearing.save"] = body => {
      applied.push(body);
      data.items = body.facts.map((r, i) => ({...r, patient_id: 1, visit_id: 7, fact_id: i + 1, version: 1,
        quote: [...BODY].slice(r.start, r.end).join("")}));
      return {ok: true, data: {record: {patient_id: 1, visit_id: 7, visit_version: 3, fact_ids: [1, 2]}}};
    };
    await Promise.all([form.onsubmit(event), form.onsubmit(event)]);
    await settle();
    assert.equal(applied.length, 1);
    const [a, b] = applied[0].facts;
    assert.deepEqual([a.start, a.end, a.speaker, b.speaker, b.kind, b.starts_on], [1, 9, "patient", "family", "plan", "2027-01-01"]);
    assert.ok(!JSON.stringify(applied[0]).includes("管理したい"), "only references are posted");
    assert.deepEqual(b.purposes, [], "no use is selected for a family statement");
    assert.match(content(panel), /自分で管理したい/);
    assert.ok(!sandbox.hasEditors(panel));
  });
}

async function compareTwo() {
  await withHearing(async ({h, form, select}) => {
    const first = select(2, BODY.indexOf("、"));
    change(first.querySelector('[name="speaker"]'), "patient");
    const doctor = first.querySelectorAll('[name="purpose"]').find(n => n.value === "doctor");
    doctor.checked = true;
    doctor.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    change(first.querySelector('[name="starts_on"]'), "2027-01-01");
    const end = first.querySelector('[name="ends_on"]');
    change(end, "2026-12-31");
    const second = select(BODY.indexOf("、") + 1, BODY.length - 1);
    const entries = form.querySelectorAll(".hearing-entry");
    assert.deepEqual(entries.map(node => node.open), [false, true]);
    const preview = content(entries[0].querySelector("summary"));
    assert.match(preview, /1件目/);
    assert.match(preview, /自分で管理したい/);
    assert.match(preview, /本人から/);
    assert.match(preview, /医師への報告/);
    assert.doesNotMatch(preview, /来月から|ケアマネ/);
    assert.equal(content(entries[0].querySelector("mark")), "自分で管理したい");
    assert.equal(content(entries[1].querySelector("mark")), "来月から朝の準備が難しい");
    change(second.querySelector('[name="speaker"]'), "family");
    await form.onsubmit(event);
    assert.equal(entries[0].open, true);
    assert.ok(document.activeElement === end);
    assert.match(content(form.querySelector(".form-problems")), /1件目.*開始日以降/);
    assert.equal(end.getAttribute("aria-invalid"), "true");
    assert.match(content(end.parentNode.querySelector(".field-problem")), /開始日以降/);
    assert.equal(second.values().speaker, "family");
    entries[0].open = false;
    button(second, "選択を外す").onclick();
    assert.equal(entries[0].open, true);
    assert.equal(end.value, "2026-12-31");
    assert.equal(form.querySelector(".form-problems").hidden, true);
    assert.equal(doctor.checked, true);
    assert.deepEqual([h.reads.length, h.posts.length], [1, 0]);
  });
}

async function missingReply() {
  await withHearing(async ({h, panel, data, select, form}) => {
    select(2, 5);
    h.writes["pharmacy/hearing.save"] = body => {
      data.items = [{...body.facts[0], patient_id: 1, visit_id: 7, fact_id: 8, version: 1, quote: "自分で"}];
      return {unknown: true};
    };
    await form.onsubmit(event);
    assert.match(content(panel), /保存結果が分かりません/);
    await form.onsubmit(event);
    assert.equal(h.posts.length, 1);
    button(panel, "保存結果の確認に戻る").onclick();
    assert.equal(document.activeElement, button(panel, "保存できたか確かめる"));
    await button(panel, "保存できたか確かめる").onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    assert.ok(!sandbox.hasEditors(panel));
  });
}

async function retireHearing() {
  for (const key of ["actor", "patient", "visit_id", "version"]) await withHearing(async ({h, panel, visit, select, form}) => {
    select(2, 5);
    let answer;
    h.writes["pharmacy/hearing.save"] = () => new Promise(resolve => {answer = resolve;});
    const waiting = form.onsubmit(event);
    await settle();
    if (key in visit) visit[key]++; else h.model[key]++;
    answer({ok: true, data: {record: {patient_id: 1, visit_id: 7, visit_version: 3, fact_ids: [1]}}});
    await waiting;
    assert.equal(panel.open, false);
    assert.doesNotMatch(content(panel), /自分で|準備|保存しました/);
    assert.equal(h.reads.length, 1, JSON.stringify(h.reads));
    assert.equal(h.posts.length, 1);
  });
}

async function memoChanged() {
  await withHearing(async ({h, panel}) => {
    let release;
    h.writes["visit_memo.add"] = body => new Promise(resolve => {
      release = () => resolve({ok: true, data: {record: {memo_id: 9, supersedes: 8, visit_id: 7, patient_id: 1,
        written_by: 1, body: body.body}}});
    });
    const area = panel.querySelector(".hc-memo-text");
    change(area, "合成の訂正");
    panel.querySelector(".hearing-choices").ontoggle();
    assert.equal(panel.querySelector(".hearing-memo").open, true);
    const saving = button(panel, "メモを保存").onclick();
    h.review(() => false);
    const checkLeaving = async edited => {
      await sandbox.leaveEditors(panel, () => assert.fail("戻る must keep the editor"), {reloading: true});
      const {fields, description} = h.reviews.at(-1);
      const counts = Object.fromEntries(fields);
      assert.equal(counts["結果待ち"], "1か所");
      assert.equal(counts["未保存"], edited ? "1か所" : undefined);
      assert.equal(description.includes("未保存の入力は失われます"), edited);
    };
    await checkLeaving(false);
    change(area, BODY);
    await checkLeaving(true);
    change(area, "合成の訂正");
    await checkLeaving(false);
    change(area, "合成の訂正中の加筆");
    await checkLeaving(true);
    release();
    await saving;
    assert.equal(area.value, "合成の訂正中の加筆");
    assert.match(content(panel), /追記を保存/);
    assert.ok(sandbox.hasEditors(panel));
    assert.equal(panel.querySelector(".hearing-source"), null);
    assert.equal(h.reads.length, 1, JSON.stringify(h.reads));
    assert.equal(h.posts[0][1].expected_memo_id, 8);
    assert.equal(h.posts[0][1].expected_visit_version, 3);
    // Returning the text to the previous edition during the next write must not
    // reload the sources before its receipt has been checked.
    let finish;
    h.writes["visit_memo.add"] = () => new Promise(resolve => {finish = resolve;});
    const writing = button(panel, "メモを保存").onclick();
    change(area, "合成の訂正");
    finish({ok: true, data: {record: {memo_id: 10, supersedes: 8, visit_id: 7, patient_id: 1,
      written_by: 1, body: "合成の訂正中の加筆"}}});
    await writing;
    await settle();
    assert.equal(h.reads.length, 1, "an unverified receipt must not refresh a hearing");
    assert.ok(button(panel, "最新のメモを確認"));
    assert.ok(sandbox.hasEditors(panel));
    assert.equal(panel.querySelector(".hearing-choices").hidden, true);
    assert.equal(h.posts[1][1].expected_memo_id, 9);
  });
}

async function memoOwnsSources() {
  for (const result of ["saved", "retry", "unknown", "changed", "moved"]) await withHearing(async ({h, panel, source, select, visit}) => {
    const choices = panel.querySelector(".hearing-choices");
    const memo = panel.querySelector(".hc-memo-text");
    const body = "更新した本人の希望";
    const latest = {memo_id: 9, supersedes: 8, visit_id: 7, patient_id: 1, written_by: 1, body};
    let release;
    h.writes["visit_memo.add"] = () => new Promise(resolve => {release = resolve;});
    change(memo, body);
    const saving = button(panel, "メモを保存").onclick();
    assert.equal(choices.hidden, true, "do not begin editing a superseded source while saving its replacement");
    assert.equal(select(2, 5), undefined);
    assert.equal(h.posts.length, 1);
    if (result === "moved") h.model.actor = 2;
    if (result === "retry") {
      release({ok: false, data: {error: "invalid_fields"}});
      await saving;
      assert.equal(choices.hidden, false);
      assert.ok(select(2, 5));
      await button(panel, "メモを保存").onclick();
      assert.equal(h.posts.length, 1, "an unsaved selection blocks a second memo write");
      return;
    }
    Object.assign(source, {body, source_id: 9, source_version: 9, ranges: [[0, body.length]]});
    if (result === "unknown" || result === "changed") {
      release({unknown: true});
      await saving;
      const again = button(panel, "最新のメモを確認");
      assert.equal(choices.hidden, true);
      h.answers["hc/visits"] = () => {throw Error("unavailable");};
      await again.onclick();
      assert.equal(choices.hidden, true, "a failed reconciliation cannot release the old source");
      assert.equal(select(2, 5), undefined);
      h.answers["hc/visits"] = {items: [{...visit, memo: {latest: result === "changed" ? {...latest, body: "さらに訂正"} : latest}}]};
      await again.onclick();
      if (result === "changed") {
        assert.equal(choices.hidden, true);
        button(panel, "確認して入力を続ける").onclick();
        assert.equal(memo.value, body);
        assert.equal(panel.querySelector(".hearing-source"), null);
        assert.ok(sandbox.hasEditors(panel));
        return;
      }
    } else {
      release({ok: true, data: {record: latest}});
      await saving;
    }
    await settle();
    assert.equal(h.posts.length, 1);
    if (result === "moved") {
      assert.equal(panel.open, false);
      assert.equal(panel.querySelector(".hc-memo-text"), null);
      return;
    }
    assert.equal(panel.querySelector(".hearing-source").querySelector("textarea").value, body);
    assert.ok(!sandbox.hasEditors(panel));
  });
}

async function foldedUncertainSave() {
  await withHearing(async ({h, panel, form, select}) => {
    select(2, 5);
    let release;
    h.writes["pharmacy/hearing.save"] = () => new Promise(resolve => {release = resolve;});
    const waiting = form.onsubmit(event);
    await settle();
    panel.open = false; await panel.ontoggle();
    release({unknown: true}); await waiting;
    panel.open = true; await panel.ontoggle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.reads.length, 1);
    assert.match(content(panel), /保存結果が分かりません/);
    assert.ok(sandbox.hasEditors(panel));
  });
}

async function correctionPurposes() {
  await withHearing(async ({h, source, form}) => {
    const prior = {...source, version: 2, fact_id: 11, start: 1, end: 9, speaker: "family", subject: "patient",
      certainty: "direct", kind: "statement", purposes: ["record", "doctor"]};
    const make = (start, operation = "supersedes") => {
      const card = sandbox.hearingSelection(source, start, 9, prior, operation, () => {});
      form.append(card);
      return card;
    };
    const card = make(1);
    assert.deepEqual([...card.values().purposes], prior.purposes);
    assert.match(content(card), /訂正前.*訪問記録、医師への報告/s);
    change(card.querySelector('[name="reason"]'), "日付の確認");
    assert.deepEqual([...card.values().purposes], prior.purposes);
    for (const input of card.querySelectorAll('[name="purpose"]')) input.checked = ["record", "plan"].includes(input.value);
    assert.match(card.review()[1], /外す使い道.*医師への報告/s);
    assert.match(card.review()[1], /追加する使い道.*計画書/s);
    change(card.querySelector('[name="speaker"]'), "patient");
    assert.deepEqual([...card.values().purposes], []);
    assert.match(card.review()[1], /閲覧のみ/);
    assert.match(card.review()[1], /外す使い道.*訪問記録、医師への報告/s);
    assert.deepEqual([...make(2).values().purposes], []);
    assert.deepEqual([...make(1, "supplements").values().purposes], []);
    h.model.staff[0].qualifications = ["core.clerk"];
    assert.deepEqual([...make(1).values().purposes], ["record"]);
    assert.equal(h.posts.length, 0);
  });
}

async function peopleScopeAndReturn() {
  await withHearing(async ({h, panel, select, form}) => {
    const choices = panel.querySelector(".hearing-choices");
    choices.ontoggle();
    assert.equal(panel.querySelector(".hearing-memo").open, false);
    const card = select(2, 5);
    const speaker = card.querySelector('[name="speaker"]'), subject = card.querySelector('[name="subject"]');
    assert.equal(document.activeElement, speaker);
    assert.equal(choices.querySelector(".hearing-source").open, false);
    assert.match(content(card.querySelector(".hearing-scope")), /閲覧のみ/);
    change(speaker, "patient");
    change(subject, "patient");
    const aliases = card.querySelector(".hearing-names");
    assert.equal(aliases.open, false);
    change(speaker, "family");
    assert.equal(aliases.open, true);
    change(card.querySelector('[name="speaker_name"]'), "母");
    change(subject, "other");
    change(subject, "patient");
    assert.equal(card.values().speaker_name, "母");
    assert.equal(card.values().subject_name, "");
    const doctor = card.querySelectorAll('[name="purpose"]').find(i => i.value === "doctor");
    doctor.checked = true;
    doctor.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    assert.match(content(card.querySelector(".hearing-scope")), /医師への報告/);
    assert.doesNotMatch(content(card.querySelector(".hearing-scope")), /ケアマネ/);
    const end = card.querySelector('[name="ends_on"]');
    change(card.querySelector('[name="starts_on"]'), "2027-03-01");
    change(end, "2027-02-01");
    await form.onsubmit(event);
    assert.equal(document.activeElement, end);
    assert.match(content(form), /開始日以降/);
    speaker.focus();
    button(form, "未保存の入力に戻る").onclick();
    assert.equal(document.activeElement, end);
    assert.deepEqual([h.reads.length, h.posts.length], [1, 0]);
  });
}

async function reservedRecord() {
  await withHearing(async ({form, select}) => {
    select(BODY.indexOf("、") + 1, BODY.length - 1);
    const context = form.querySelector(".hearing-context");
    assert.doesNotMatch(content(context), /自分で管理したい/);
    assert.match(content(context), /来月から朝の準備が難しい/);
  }, source => Object.assign(source, {source_kind: "record", reserved: [[1, 9]]}));
  await withHearing(async ({h, form, select}) => {
    const original = form.querySelector(".hearing-source");
    assert.equal(original.querySelector("textarea").value, BODY);
    assert.doesNotMatch(content(original), /この文を使う/);
    assert.match(content(original), /この部分を使う　🌱/);
    assert.match(content(original), /この部分を使う　、来月/);
    assert.equal(select(0, 3), undefined);
    assert.equal(select(BODY.indexOf("、") - 1, BODY.length), undefined);
    assert.equal(document.activeElement, original.querySelector("textarea"));
    button(form, "使い道を訂正").onclick();
    assert.match(content(document.activeElement), /元の聞き取り/);
    assert.equal(form.querySelectorAll(".hearing-selection").length, 0);
    assert.equal(select(0, 2).values().end, 1);
    button(form, "使う箇所を選び直す").onclick();
    select(2, BODY.indexOf("、"));
    assert.equal(form.querySelectorAll(".hearing-selection").length, 1);
    const card = select(BODY.indexOf("、"), BODY.length);
    assert.equal(card.values().start, 9);
    assert.equal(card.values().supersedes, 11);
    assert.deepEqual([h.reads.length, h.posts.length], [1, 0]);
  }, (source, data) => {
    Object.assign(source, {source_kind: "record", reserved: [[4, 9], [1, 5]]});
    data.items.push({...source, patient_id: 1, fact_id: 11, version: 2, start: 1, end: 9, quote: "自分で管理したい",
      speaker: "patient", subject: "patient", kind: "statement", certainty: "direct", purposes: []});
  });
  await withHearing(async ({form}) => {
    const original = form.querySelector(".hearing-source");
    assert.equal(original.querySelector("textarea").value, BODY);
    assert.equal(original.querySelectorAll("button").length, 0);
  }, source => Object.assign(source, {source_kind: "record", reserved: [[0, 8], [8, [...BODY].length]]}));
}

async function reservedDuringReview() {
  await withHearing(async ({h, select, source, form}) => {
    select(2, 5);
    const before = sandbox.reviewAction;
    try {
      sandbox.reviewAction = async () => {source.reserved = [[1, 9]]; return true;};
      await form.onsubmit(event);
      assert.equal(h.posts.length, 0);
      assert.match(content(form), /1件目の選択を外して/);
    } finally {sandbox.reviewAction = before;}
  }, source => {source.source_kind = "record";});
}

async function reservedAfterRead() {
  await withHearing(async ({h, form, data, source, select, panel}) => {
    const first = select(2, 5), second = select(BODY.indexOf("、"), BODY.length);
    change(second.querySelector('[name="speaker"]'), "family");
    h.writes["pharmacy/hearing.save"] = () => ({unknown: true});
    await form.onsubmit(event);
    h.answers["hc/pharmacy/hearings"] = () => ({...data, sources: [{...source, reserved: [[1, 9]]}]});
    await button(panel, "保存できたか確かめる").onclick();
    assert.match(content(panel), /1件目の選択を外して/);
    await form.onsubmit(event);
    assert.deepEqual([h.reads.length, h.posts.length], [2, 1]);
    button(first, "選択を外す").onclick();
    select(2, 5);
    assert.equal(form.querySelectorAll(".hearing-selection").length, 1);
    assert.equal(second.values().speaker, "family");
    await form.onsubmit(event);
    assert.equal(h.posts.length, 2);
  }, source => {source.source_kind = "record";});
}

async function clearDateErrorOnStartChange() {
  await withHearing(async ({h, form, select}) => {
    const first = select(2, BODY.indexOf("、")), second = select(BODY.indexOf("、") + 1, BODY.length - 1);
    const firstStart = first.querySelector('[name="starts_on"]'), firstEnd = first.querySelector('[name="ends_on"]');
    const secondStart = second.querySelector('[name="starts_on"]'), secondEnd = second.querySelector('[name="ends_on"]');
    change(firstStart, "2027-03-01");
    change(firstEnd, "2027-02-01");
    change(secondStart, "2027-05-01");
    change(secondEnd, "2027-04-01");
    await form.onsubmit(event);
    const summary = form.querySelector(".form-problems");
    assert.equal(summary.hidden, false);
    assert.match(content(summary), /2か所/);
    assert.equal(firstEnd.getAttribute("aria-invalid"), "true");
    assert.equal(secondEnd.getAttribute("aria-invalid"), "true");
    // Still inverted: keep the error on the first card.
    change(firstStart, "2027-02-15");
    assert.equal(firstEnd.getAttribute("aria-invalid"), "true");
    assert.match(content(summary), /2か所/);
    // Valid order on the first card: clear only the first card's error.
    change(firstStart, "2027-01-01");
    assert.equal(firstEnd.getAttribute("aria-invalid"), null);
    assert.equal(secondEnd.getAttribute("aria-invalid"), "true");
    assert.match(content(summary), /1か所/);
    // Clearing the start date on the second card removes the remaining error.
    change(secondStart, "");
    assert.equal(secondEnd.getAttribute("aria-invalid"), null);
    assert.equal(summary.hidden, true);
    assert.deepEqual([h.reads.length, h.posts.length], [1, 0]);
  });
}

async function keepFollowupReceiptOnOtherSave() {
  for (const late of [false, true]) await withHearing(async ({h, panel, visit}) => {
    const reads = () => h.reads.filter(([route]) => route === "hc/pharmacy/hearings").length;
    const view = panel.querySelector(".hearing-reuse");
    h.answers["hc/pharmacy/hearing-reuse"] = {patient_id: 1, visit, fact_id: 11, version: 1, history: [], targets: []};
    let operation, finish;
    h.answers["hc/pharmacy/transcript-followup"] = params => {
      if (params.part === "promises") return {items: [{target_kind: "carryover", target_id: 71, operation_id: operation}]};
      return {items: [{fact_id: 11, available: true, quote: "合成の連絡", destinations: [
        {purpose: "record", allowed: true, ranges: [[0, 5]], targets: [{target_id: 41, target_version: 2,
          label: "訪問記録", fields: [{field: "guidance", label: "指導"}]}]},
      ]}]};
    };
    h.writes["pharmacy/transcript-followup.promise"] = body => {
      operation = body.operation_id;
      return late ? new Promise(resolve => {finish = () => resolve({unknown: true});}) : {unknown: true};
    };
    h.writes["pharmacy/transcript-followup.reuse"] = body =>
      ({ok: true, data: {record: {...body, use_id: 11, status: "saved", target_version: 3}}});
    view.open = true;
    await view.ontoggle();
    const open = async label => {
      const part = view.querySelectorAll("details").find(node => node.querySelector("summary")?.textContent === label);
      part.open = true;
      part.ontoggle();
      await settle();
    };
    await open("約束を既存用件として登録");
    await open("宛先別に必要範囲を個別再利用");
    const summary = view.querySelector('[name="summary"]');
    summary.value = "合成の要点";
    const saving = button(view, "既存の用件として登録").onclick();
    await settle();
    assert.ok(sandbox.hasEditors(panel));
    await button(view, "訪問記録へ個別保存").onclick();
    await settle();
    assert.equal(reads(), 1);
    assert.match(content(panel), /ほかの保存結果を確認してから更新/);
    h.review(() => false);
    await button(panel, "保存した内容を確認する").onclick();
    const decision = h.reviews.at(-1);
    assert.equal(decision.title, "保存結果が未確認です");
    assert.equal(decision.accept, "結果を待たずに閉じる");
    assert.match(decision.description, /送信済みの内容は取り消せません/);
    assert.match(decision.description, /画面を離れるとここで結果を確認できなく/);
    assert.deepEqual([...decision.fields].map(([key]) => key), ["対象", "結果待ち"]);
    const memo = panel.querySelector("textarea"), savedMemo = memo.value;
    change(memo, "合成の未保存メモ");
    await button(panel, "保存した内容を確認する").onclick();
    const combined = h.reviews.at(-1);
    assert.deepEqual([...combined.fields].map(([key]) => key), ["対象", "結果待ち", "未保存"]);
    assert.match(combined.description, /未保存の入力は失われます/);
    change(memo, savedMemo);
    assert.equal(reads(), 1, "戻る keeps the original receipt");
    if (late) finish();
    await saving;
    assert.ok(view.isConnected && sandbox.hasEditors(panel));
    assert.equal(view.querySelector('[name="summary"]').value, "合成の要点");
    await button(view, "保存結果を確認する").onclick();
    await settle();
    assert.equal(h.posts.length, 2);
    assert.equal(reads(), 2, "the parent reloads only after both operations have settled");
    assert.ok(!sandbox.hasEditors(panel));
  }, (source, data) => {
    data.items = [{fact_id: 11, version: 1, patient_id: 1, visit_id: 7, visit_date: "2026-12-10",
      source_kind: "transcript", source_id: 8, source_version: 1, field: "seg:0:c:0", start: 0, end: 5,
      quote: "合成の連絡", speaker: "patient", subject: "patient", kind: "statement", certainty: "direct",
      purposes: ["record", "carryover"], withdrawn: 0, targets: []}];
  });
}

async function comparesOnlyTwoOrMoreStatements() {
  for (const [facts, expected] of [[[31], []], [[31, 32], ["31,32"]]]) {
    await withHearing(async ({h, panel, visit}) => {
      const compared = [];
      let firstRequest = true;
      h.answers["hc/pharmacy/transcript-claims"] = params => {compared.push(String(params.fact_ids)); return null;};
      h.answers["hc/pharmacy/transcript-usage-context"] = () => null;
      h.answers["hc/pharmacy/transcript-leftover"] = params => {
        if (facts.length < 2) return null;
        if (Number(params.fact) === 31 && firstRequest) {
          firstRequest = false;
          throw new Error("version_conflict");
        }
        return {patient_id: 1, visit_id: 7, visit_date: visit.visit_date,
          speaker_claim: {fact_id: Number(params.fact), version: 1, quote: "再選択した合成の発言"}};
      };
      h.answers["hc/pharmacy/transcript-night-prn"] = () => null;
      const details = [...panel.querySelectorAll("details")].find(node => content(node).trim().startsWith("会話からの臨床整理"));
      details.open = true;
      await details.ontoggle();
      await settle();
      assert.deepEqual(compared, expected);
      assert.doesNotMatch(content(details), /読み込めませんでした/);
      const pick = details.querySelector('[name="leftover_claim"]');
      if (facts.length === 1) assert.equal(pick, null);
      else {
        assert.match(content(details), /別の発言も選べます/);
        assert.match(content(pick), /再確認が必要/);
        await button(details, "もう一度照合する").onclick();
        assert.doesNotMatch(content(pick), /再確認が必要/);
        assert.match(content(pick), /再選択した合成の発言/);
        pick.value = "1";
        await pick.onchange();
        assert.match(content(details.querySelector('[data-side="speaker-claim"]')), /再選択した合成の発言/);
      }
    }, (source, data) => {
      data.items = facts.map(id => ({fact_id: id, version: 1, visit_id: 7, patient_id: 1, visit_date: "2026-12-10",
        source_kind: "transcript", source_id: 8, source_version: 1, field: "seg:0:c:0", quote: "合成の発言", start: 0, end: 5,
        speaker: "patient", speaker_name: "", subject: "patient", subject_name: "", kind: "statement", certainty: "direct",
        observed_on: "", starts_on: "", ends_on: "", purposes: ["record"], withdrawn: 0, targets: []}));
      // The read also returns earlier versions, which cannot be compared any more.
      const old = {fact_id: 21, version: 1, visit_id: 7, patient_id: 1, source_kind: "transcript", source_id: 8,
        source_version: 1, field: "seg:0:c:0", start: 0, end: 5, withdrawn: 0, stale: true};
      data.items.push({...old, replaced_by: 31}, {...old, fact_id: 22, replaced_by: null});
    });
  }
}

async function selectLeftoverStatement() {
  await withHearing(async ({h, panel, visit, data}) => {
    const requested = [];
    let release;
    h.answers["hc/pharmacy/transcript-claims"] = () => null;
    h.answers["hc/pharmacy/transcript-usage-context"] = () => null;
    h.answers["hc/pharmacy/transcript-night-prn"] = () => null;
    h.answers["hc/pharmacy/transcript-leftover"] = params => {
      const item = data.items.find(row => row.fact_id === Number(params.fact));
      requested.push(item.fact_id);
      const result = {patient_id: 1, visit_id: 7, visit_date: visit.visit_date,
        target_status: "undetermined", speaker_claim: item, prescription_as_of: "recording"};
      if (requested.length === 2) return new Promise(resolve => {release = () => resolve(result);});
      if (requested.length === 4) return {...result, speaker_claim: {...item, version: 2}};
      return result;
    };
    const details = [...panel.querySelectorAll("details")].find(node => content(node).trim().startsWith("会話からの臨床整理"));
    details.open = true;
    await details.ontoggle();
    await settle();
    const selection = details.querySelector('[name="leftover_claim"]');
    assert.equal(selection.querySelectorAll("option").length, 2);
    const visible = () => content(details.querySelector('[data-side="speaker-claim"]'));
    assert.match(visible(), /合成の朝の申告/);
    selection.value = "1";
    const late = selection.onchange();
    await settle();
    assert.equal(details.querySelector('[data-side="speaker-claim"]'), null);
    selection.value = "0";
    await selection.onchange();
    release();
    await late;
    assert.match(visible(), /合成の朝の申告/);
    selection.value = "1";
    await selection.onchange();
    assert.equal(details.querySelector('[data-side="speaker-claim"]'), null);
    await button(details, "もう一度照合する").onclick();
    assert.match(visible(), /合成の別室の申告/);
    assert.deepEqual(requested, [31, 32, 31, 32, 32]);
    assert.equal(h.posts.length, 0);
  }, (source, data) => {
    const fact = {version: 1, visit_id: 7, patient_id: 1, visit_date: "2026-12-10", source_kind: "transcript",
      source_id: 8, source_version: 1, field: "seg:0:c:0", start: 0, end: 5, speaker: "patient", subject: "patient",
      kind: "statement", certainty: "direct", purposes: ["record"], withdrawn: 0, targets: []};
    data.items = [{...fact, fact_id: 31, quote: "合成の朝の申告"}, {...fact, fact_id: 32, quote: "合成の別室の申告"},
      {...fact, fact_id: 33, stale: true}, {...fact, fact_id: 34, replaced_by: 31}, {...fact, fact_id: 35, withdrawn: 1}];
  });
}

async function usageFollowsTheLatestCorrection() {
  await withHearing(async ({h, panel}) => {
    const asked = [];
    h.answers["hc/pharmacy/transcript-usage-context"] = params => {asked.push(params); return null;};
    const details = [...panel.querySelectorAll("details")].find(node => content(node).trim().startsWith("会話からの臨床整理"));
    details.open = true;
    await details.ontoggle();
    await settle();
    assert.equal(asked.length, 1);
    assert.deepEqual([asked[0].audio, asked[0].version, asked[0].segment], [8, 1, 0]);
    const [selection] = JSON.parse(asked[0].selections);
    assert.deepEqual([selection.start, selection.end, selection.correction_version], [0, 4, 10]);
  }, (source, data) => {
    // The read lists the recognized text first, then each correction of it, then the next statement.
    const spoken = (field, body) => ({...source, source_kind: "transcript", source_id: 8, source_version: 1, field, body,
      ranges: [[0, [...body].length]]});
    data.sources = [spoken("seg:0:c:0", "合成の長い発言です"), spoken("seg:0:c:9", "合成の発言です"),
      spoken("seg:0:c:10", "𠮷の発言"), spoken("seg:1:c:0", "次の合成の発言です")];
  });
}

async function unavailableNightFactIsReadAgain() {
  await withHearing(async ({h, panel}) => {
    h.answers["hc/pharmacy/transcript-leftover"] = () => null;
    h.answers["hc/pharmacy/transcript-night-prn"] = () => ({timeline: [], unavailable: [{fact_id: 31, reason: "source_unavailable"}]});
    const details = [...panel.querySelectorAll("details")].find(node => content(node).trim().startsWith("会話からの臨床整理"));
    details.open = true;
    await details.ontoggle();
    await settle();
    const lists = () => h.reads.filter(read => JSON.stringify(read).includes('"hc/pharmacy/hearings"')).length;
    const before = lists();
    await button(details, "最新の内容を読み込む").onclick();
    await settle();
    assert.equal(lists(), before + 1);
  }, (source, data) => {
    data.items = [{fact_id: 31, version: 1, visit_id: 7, patient_id: 1, visit_date: "2026-12-10",
      source_kind: "transcript", source_id: 8, source_version: 1, field: "seg:0:c:0", quote: "合成の発言", start: 0, end: 5,
      speaker: "patient", speaker_name: "", subject: "patient", subject_name: "", kind: "statement", certainty: "direct",
      observed_on: "", starts_on: "", ends_on: "", purposes: ["record"], withdrawn: 0, targets: []}];
  });
}

module.exports = [unavailableNightFactIsReadAgain, usageFollowsTheLatestCorrection, comparesOnlyTwoOrMoreStatements, selectLeftoverStatement, reservedRecord, reservedDuringReview, reservedAfterRead, peopleScopeAndReturn, clearDateErrorOnStartChange, pickTwo, compareTwo,
  correctionPurposes, missingReply, retireHearing, memoChanged, memoOwnsSources, foldedUncertainSave, keepFollowupReceiptOnOtherSave].map(test =>
  whenPharmacy(collected("聞き取りの部分選択・再確認 " + test.name, test)));
