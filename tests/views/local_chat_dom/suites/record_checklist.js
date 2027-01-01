"use strict";
// The visit's draft record as a list of questions that saves by itself (pharmacy_record_checklist.js).
const assert = require("node:assert/strict"), vm = require("node:vm");
const {document, sandbox, content, button, settle, runTimers} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {visitParts, assertPendingVisitDraft} = require("./visit_parts");

const VISIT = {visit_id: 3, patient_id: 4, kind: "pharmacy.home_visit", status: "planned", visit_date: "2026-12-02", version: 2};

// One checklist on the page, with every write recorded. ``answer`` decides what the ledger says to a write.
async function withChecklist(test, {record = null, choiceData = null, extras = {}} = {}) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const old = {actor: hc.actor, meta: hc.meta};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, visitRecordDraft: sandbox.visitRecordDraft, setTimeout: sandbox.setTimeout};
  const host = document.createElement("div"), parts = visitParts(), posts = [];
  document.body.append(host);
  const h = {host, posts, reads: 0, answer: null, ledger: undefined, decision: null, delays: []};
  try {
    hc.actor = 1;
    hc.meta = {visit_kinds: {"pharmacy.home_visit": "合成訪問"}};
    // ``ledger`` is what a read after a lost answer finds: undefined fails the read.
    sandbox.api = async route => {
      if (route === "hc/pharmacy/visit-choices" && h.ledger) {
        return {patient_id: 4, visit_id: 3, visit_version: VISIT.version, record_version: h.ledger.version, choices: h.choices};
      }
      if (h.ledger === undefined) throw new Error("合成の読取り失敗");
      return {records: h.ledger ? [h.ledger] : [], saved_by_actor: true};
    };
    // The draft panels are checked in their own suite. Here they only report what became of a candidate.
    sandbox.visitRecordDraft = (visit, patient, fields, none, limits, conversation) => ({box: document.createElement("div"),
      related: document.createElement("div"), decision: () => conversation ? null : h.decision,
      transcriptRefs: () => conversation ? h.refs || [] : []});
    const schedule = sandbox.setTimeout;
    sandbox.setTimeout = (step, delay) => {h.delays.push(delay); return schedule(step, delay);};
    sandbox.hcPost = async (op, body, options) => {
      posts.push([op, JSON.parse(JSON.stringify(body))]);
      if (h.answer) return h.answer(op, body, options);
      // The ledger answers with the version after the one the write expected.
      const data = {record: {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: (body.expected_version || 0) + 1, ...body.values}};
      assert.ok(options.quiet && options.verify(data), "the saved draft is checked against this visit and the next version");
      return data;
    };
    const limits = Object.fromEntries(run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
    h.list = parts.keep(sandbox.visitRecordChecklist(4, VISIT, record, limits, () => {h.reads++;}, choiceData, extras));
    host.append(h.list);
    await settle();
    h.field = name => h.list.querySelector(`[name="${name}"]`);
    h.type = (name, value, kind = "input") => {
      const input = h.field(name);
      if (input.type === "checkbox") input.checked = value; else input.value = value;
      input.dispatchEvent(new sandbox.Event(kind, {bubbles: true}));
    };
    h.status = () => content(h.list.querySelector(".record-check-status"));
    h.rows = () => h.list.querySelectorAll(".record-check").map(row => content(row.querySelector("summary")));
    await test(h);
  } finally {
    await runTimers();
    for (const control of sandbox.editingControls(host)) sandbox.trackEditor(control, false);
    parts.close();
    host.remove();
    Object.assign(hc, old); Object.assign(sandbox, saved);
  }
}

// A closed row already says what is written in it, in the words of the record itself.
async function checkRowsSayWhatIsWritten() {
  const leftover = document.createElement("div");
  leftover.textContent = "合成の残薬の数";
  await withChecklist(async h => {
    const rows = h.list.querySelectorAll(".record-check");
    assert.equal(rows.length, 9);
    assert.deepEqual([...h.list.querySelectorAll("textarea, select")].map(input => input.name).sort(),
      Array.from(vm.runInContext("PHARMACY_RECORD_FIELDS", sandbox), ([key]) => key).sort(), "every field of the record, once");
    assert.match(content(h.list), /0 \/ 9 項目に記入/);
    assert.ok(h.rows().slice(0, 8).every(text => /未記入/.test(text)));
    assert.match(h.rows()[8], /確定時に必須.*患者個別の確認結果・今後の留意点/s);
    assert.match(content(rows[2]), /残薬・残薬の調整の要否[\s\S]*合成の残薬の数/, "the count sits with the question about leftovers");
    assert.equal(h.list.querySelector("form"), null, "a part with a form of its own can sit inside a row");
    h.type("adherence", "合成の\n服用状況");
    h.type("leftover_adjustment", "needed", "change");
    h.type("patient_specific", "合成の確認");
    assert.match(h.rows()[1], /記入あり.*合成の 服用状況/s);
    assert.match(h.rows()[2], /記入あり.*要る/s);
    assert.match(h.rows()[8], /記入あり.*合成の確認/s);
    assert.match(content(h.list), /3 \/ 9 項目に記入/);
    h.type("leftover_none", true, "change");
    assert.match(h.rows()[2], /残薬なし/);
    for (const key of ["condition_change", "storage", "concurrent", "support", "guidance", "consultation", "points"])
      h.type(key, "合成の下書き");
    h.type("patient_specific", "");
    assert.match(content(h.list), /9 \/ 9 項目に記入/);
    assert.match(content(h.list), /記入数は下書きの目安/);
    assert.match(h.rows()[8], /確定時に必須/);
    await h.list.saveNow();
    assert.deepEqual(h.posts.map(([op]) => op), ["pharmacy/visit-record.create"]);
    assert.equal(h.posts[0][1].values.patient_specific, "");
    assert.equal(h.posts[0][1].values.interactions, "");
  }, {extras: {leftover}});
}

// A change is saved as a draft by itself: first a create, then updates against the version just saved.
async function checkChangesSaveByThemselves() {
  await withChecklist(async h => {
    assert.equal(h.status(), "");
    h.type("adherence", "合成の服用状況");
    assert.match(h.status(), /自動で保存します/);
    assert.ok(sandbox.hasEditors(h.host), "the change counts as unsaved until the ledger has it");
    assert.deepEqual(h.posts, [], "typing waits for a pause");
    await runTimers();
    assert.equal(h.posts.length, 1);
    const [op, body] = h.posts[0];
    assert.equal(op, "pharmacy/visit-record.create");
    assert.deepEqual([body.values.visit_id, body.values.patient_id, body.expected_visit_version], [3, 4, 2]);
    assert.equal(body.values.adherence, "合成の服用状況");
    assert.equal(body.values.leftover_none, 0);
    assert.ok(!("inference_request" in body) && !("id" in body));
    assert.match(h.status(), /下書き保存済み/);
    assert.ok(!sandbox.hasEditors(h.host));
    assert.equal(h.reads, 0, "saving never redraws the list under the writer");
    assert.equal(h.field("adherence").value, "合成の服用状況");

    h.type("guidance", "合成の指導", "change");
    await runTimers();
    assert.deepEqual(h.posts[1][0], "pharmacy/visit-record.update");
    assert.deepEqual([h.posts[1][1].id, h.posts[1][1].expected_version], [9, 1]);
    h.type("guidance", "合成の指導 2");
    await sandbox.settleDrafts(h.host, () => {});
    assert.deepEqual([h.posts[2][1].expected_version, h.posts[2][1].values.guidance], [2, "合成の指導 2"]);
    await runTimers();
    assert.equal(h.posts.length, 3, "nothing is sent when nothing has changed");

    // A sentence still being converted is not sent.
    h.field("points").dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    h.type("points", "ごうせい");
    await runTimers();
    assert.equal(h.posts.length, 3);
    h.field("points").value = "合成";
    h.field("points").dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await runTimers();
    assert.equal(h.posts[3][1].values.points, "合成");
  });
}

// A contradiction is not saved, and a write whose result is unknown or stale is never sent again.
async function checkRefusedAndLostSaves() {
  await withChecklist(async h => {
    h.type("leftover", "合成の残薬");
    h.type("leftover_none", true, "change");
    await runTimers();
    assert.deepEqual(h.posts, []);
    assert.match(h.status(), /保存できていません。残薬を記入する場合は「残薬なしを確認」を外してください。/);
    h.type("leftover_none", false, "change");
    h.answer = async () => {throw Object.assign(new Error("合成の通信失敗"), {code: "network", fields: []});};
    await runTimers();
    assert.equal(h.posts.length, 1);
    assert.match(h.status(), /保存できていません（合成の通信失敗）。入力は残しています。/);
    assert.ok(sandbox.hasEditors(h.host));
    assert.equal(h.field("leftover").value, "合成の残薬");
    h.answer = null;
    await button(h.list, "もう一度保存").onclick();
    assert.equal(h.posts.length, 2);
    assert.match(h.status(), /下書き保存済み/);
  });
  for (const [code, text] of [["version_conflict", /記録がほかで変わったため保存していません/]]) {
    await withChecklist(async h => {
      h.answer = async () => {throw Object.assign(new Error("合成"), {code, fields: []});};
      h.type("support", "合成の支援", "change");
      await runTimers();
      assert.match(h.status(), text);
      assert.ok(button(h.list, "画面を更新する"));
      assert.ok(h.list.querySelectorAll("fieldset").every(set => set.disabled), "the input stays to be read, not to be sent");
      assert.equal(h.field("support").value, "合成の支援");
      h.type("support", "合成の支援 2", "change");
      await runTimers();
      await sandbox.settleDrafts(h.host, () => {});
      assert.equal(h.posts.length, 1);
      assert.ok(sandbox.hasEditors(h.host));
    }, {record: {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 5, visit_version: 2}});
  }
}

// A tap is saved with its code beside the prose, as the register's form does.
async function checkTapsAreSavedWithTheirCodes() {
  const choiceData = {fields: {adherence: [{code: "ok", label: "飲めている"}, {code: "missed", label: "飲み忘れあり"}]},
    choices: {}, single: [], conflicts: {}, previous: null};
  await withChecklist(async h => {
    button(h.list, "飲み忘れあり").onclick();
    assert.equal(h.field("adherence").value, "飲み忘れあり");
    assert.match(h.rows()[1], /記入あり.*飲み忘れあり/s);
    await runTimers();
    assert.deepEqual(h.posts[0][1].choices, {adherence: ["missed"]});
    assert.equal(h.posts[0][1].values.adherence, "飲み忘れあり");
  }, {choiceData});
}

// What changed while a write was under way is sent next, even when it went back to what the ledger held before.
async function checkChangeDuringAWrite() {
  await withChecklist(async h => {
    let release;
    h.answer = (op, body) => new Promise(resolve => {
      release = () => resolve({record: {...body.values, record_id: 9, version: 1, status: "draft"}});
    });
    h.type("support", "合成の支援");
    await runTimers();
    const area = h.field("support");
    area.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    h.type("support", "合成の支援を追記");
    release();
    await settle();
    assertPendingVisitDraft(h.list, area, "合成の支援を追記");
    assert.equal(h.posts.length, 1);
    h.answer = null;
    area.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await runTimers();
    assert.equal(h.posts[1][1].values.support, "合成の支援を追記");
    assert.match(h.status(), /下書き保存済み/);
  });
  await withChecklist(async h => {
    let release;
    h.answer = (op, body) => new Promise(resolve => {
      release = () => resolve({record: {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: h.posts.length, ...body.values}});
    });
    h.type("adherence", "合成の誤入力", "change");
    await runTimers();
    assert.equal(h.posts.length, 1);
    h.type("adherence", "", "change");
    assert.ok(sandbox.hasEditors(h.host), "a write under way is not yet a saved draft");
    const settled = sandbox.settleDrafts(h.host, () => "moved on");
    assert.equal(typeof settled?.then, "function", "leaving waits for the write");
    release();
    await settle();
    assert.equal(h.posts.length, 2, "the field emptied meanwhile is sent, not left as the mistaken text");
    assert.deepEqual([h.posts[1][1].values.adherence, h.posts[1][1].expected_version], ["", 1]);
    release();
    assert.equal(await settled, "moved on");
    assert.ok(!sandbox.hasEditors(h.host));

    // A sentence that is being converted when a write ends is left alone until the conversion ends.
    const area = h.field("guidance");
    h.type("guidance", "合成の文。", "change");
    await runTimers();
    assert.equal(h.posts.length, 3);
    area.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    h.type("guidance", "合成の文。つぎのb");
    assert.equal(h.list.getAttribute("aria-busy"), "true", "a write under way is marked for the screen's own leave question");
    // A write that gets no answer does not hold the screen for ever.
    const waiting = sandbox.settleDrafts(h.host, () => "asked");
    release();
    await runTimers();
    assert.equal(await waiting, "asked");
    assert.equal(h.posts.length, 3, "leaving cannot commit the conversion after a previous write finishes");
    assert.equal(h.posts.at(-1)[1].values.guidance, "合成の文。");
    assertPendingVisitDraft(h.list, area, "合成の文。つぎのb");
    h.type("points", "合成の留意点", "change");
    await runTimers();
    const sent = h.posts.length;
    h.type("guidance", "合成の文。つぎのぶ");
    await runTimers();
    await settle();
    assert.equal(h.posts.length, sent, "a save by the clock never carries on into a conversion");
    h.field("guidance").value = "合成の文。次の文";
    area.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await runTimers();
    release();
    await settle();
    assert.equal(h.posts.length, sent + 1);
    assert.equal(h.posts.at(-1)[1].expected_version, 3);
    assert.equal(h.posts.at(-1)[1].values.points, "合成の留意点");
    assert.equal(h.posts.at(-1)[1].values.guidance, "合成の文。次の文");
    assert.equal(h.list.getAttribute("aria-busy"), null);
  });
}

async function checkLeavingDuringConversion() {
  await withChecklist(async h => {
    const area = h.field("guidance"), row = h.list.querySelectorAll(".record-check")[6];
    const review = sandbox.reviewAction;
    const questions = [];
    let moved = false;
    try {
      sandbox.reviewAction = async request => {questions.push(request.title); return false;};
      area.focus();
      area.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
      h.type("guidance", "合成のしどう");
      row.open = false;
      row.dispatchEvent(new sandbox.Event("toggle"));
      await sandbox.leaveEditors(h.host, () => {moved = true;});
      assert.equal(moved, false);
      assert.deepEqual(questions, ["未保存の入力があります"]);
      assert.equal(h.posts.length, 0);
      assert.equal(document.activeElement, area);
      assertPendingVisitDraft(h.list, area, "合成のしどう");
      area.value = "合成の指導";
      area.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
      h.type("guidance", "合成の指導");
      await sandbox.leaveEditors(h.host, () => {moved = true;});
      await runTimers();
      assert.equal(moved, true);
      assert.equal(questions.length, 1);
      assert.deepEqual(h.posts.map(([, body]) => body.values.guidance), ["合成の指導"]);
      assert.ok(!sandbox.hasEditors(h.host));
      area.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
      assert.ok(h.list.needsSave(), "conversion may begin before the browser updates the field value");
      area.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
      assert.ok(!h.list.needsSave(), "cancelling the conversion leaves the saved draft intact");
      assert.equal(h.posts.length, 1);
    } finally {
      sandbox.reviewAction = review;
      document.activeElement = null;
    }
  });
}

// A candidate's text never reaches the ledger without the request it came from.
async function checkCandidatesAreSavedWithTheirRequest() {
  await withChecklist(async h => {
    h.decision = {request: 2, fields: {storage: "accepted"}};
    h.type("storage", "合成の候補", "input");
    await runTimers();
    assert.deepEqual(h.posts[0][1].inference_request, [{request: 2, fields: {storage: "accepted"}}]);
    assert.equal(h.posts[0][1].values.storage, "合成の候補");
    // A candidate turned down leaves no text behind; leaving still records it.
    h.decision = {request: 2, fields: {storage: "accepted", guidance: "rejected"}};
    await sandbox.settleDrafts(h.host, () => {});
    assert.equal(h.posts.length, 2);
    assert.equal(h.posts[1][1].inference_request[0].fields.guidance, "rejected");
    // Filling a closed row from outside the field opens it: the writer sees where the text went.
    assert.ok(h.list.querySelectorAll(".record-check")[3].open);
    assert.ok(!h.list.querySelectorAll(".record-check")[0].open);
  });
}

// After a lost answer the ledger is read before anything is sent again.
async function checkLostAnswerIsReadBack() {
  const lost = async () => {throw Object.assign(new Error("合成"), {code: "outcome_unknown", fields: []});};
  // A timer may start a read before conversion begins. Its reply cannot commit a partial sentence.
  await withChecklist(async h => {
    h.answer = lost;
    h.type("support", "合成の支援");
    await h.list.saveNow();
    h.answer = null;
    let reply;
    sandbox.api = () => new Promise(resolve => {reply = resolve;});
    h.type("support", "合成の支援を");
    await runTimers();
    const area = h.field("support");
    area.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    h.type("support", "合成の支援をへん");
    reply({records: []});
    await settle();
    assert.equal(h.posts.length, 1, "the read did not authorize sending text under conversion");
    assert.ok(sandbox.hasEditors(h.host));
    area.value = "合成の支援を変更";
    area.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await runTimers();
    await sandbox.settleDrafts(h.host, () => {});
    assert.deepEqual(h.posts.map(([, body]) => body.values.support), ["合成の支援", "合成の支援を変更"]);
    assert.ok(!sandbox.hasEditors(h.host));
  });
  // The first read failed. A new operator or assignment arrives while checking whether the write reached the ledger.
  const hc = vm.runInContext("hc", sandbox);
  const hadRevision = Object.hasOwn(hc, "assignmentRevision"), previous = hc.assignmentRevision;
  try {
    hc.assignmentRevision = 1;
    for (const key of ["actor", "assignmentRevision"]) await withChecklist(async h => {
      const initial = hc[key];
      assert.equal(initial, 1);
      try {
        h.answer = lost;
        h.type("guidance", "合成の指導");
        await h.list.saveNow();
        let release;
        sandbox.api = () => new Promise(resolve => {release = resolve;});
        const pending = button(h.list, "保存できたか確かめる").onclick();
        hc[key] = 2;
        assert.notEqual(hc[key], initial);
        release({records: []});
        await pending;
        assert.equal(h.posts.length, 1);
        assert.match(content(h.list), /再送を止めました/);
        assert.equal(h.field("guidance"), null);
        assert.ok(!sandbox.hasEditors(h.host));
      } finally {
        hc[key] = initial;
      }
    });
  } finally {
    if (hadRevision) hc.assignmentRevision = previous;
    else delete hc.assignmentRevision;
  }
  // Out of reach neither the write nor the read answers. The fields stay open and nothing is sent blind.
  await withChecklist(async h => {
    h.answer = lost;
    h.type("support", "合成の支援", "change");
    await runTimers();
    assert.match(h.status(), /保存できたか確認できていません。入力は残しています。/);
    assert.ok(h.list.querySelectorAll("fieldset").every(set => !set.disabled), "the visit goes on without a signal");
    h.answer = null;
    h.type("support", "合成の支援 2", "change");
    await runTimers();
    assert.equal(h.posts.length, 1, "nothing more is sent until the ledger has been read");
    assert.ok(sandbox.hasEditors(h.host));
    h.ledger = null;
    await button(h.list, "保存できたか確かめる").onclick();
    assert.deepEqual(h.posts.map(([op, body]) => [op, body.values.support]),
      [["pharmacy/visit-record.create", "合成の支援"], ["pharmacy/visit-record.create", "合成の支援 2"]]);
    assert.match(h.status(), /下書き保存済み/);
    assert.ok(!sandbox.hasEditors(h.host));
  });
  // Going back to the old text does not settle a write whose result is unknown: the ledger may hold the other text.
  await withChecklist(async h => {
    h.answer = lost;
    h.type("support", "合成の誤入力", "change");
    await runTimers();
    h.type("support", "元の文", "change");
    await runTimers();
    assert.doesNotMatch(h.status(), /下書き保存済み|自動で保存します/);
    assert.match(h.status(), /保存できたか確かめる/, "the way to check stays on the screen");
    assert.ok(sandbox.hasEditors(h.host), "leaving still asks");
    assert.equal(h.posts.length, 1);
    h.answer = null;
    h.ledger = {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 6, leftover_none: 0, support: "合成の誤入力"};
    await sandbox.settleDrafts(h.host, () => {});
    assert.deepEqual([h.posts.length, h.posts[1][1].values.support, h.posts[1][1].expected_version], [2, "元の文", 6],
      "the text taken back is sent as the next version");
    assert.match(h.status(), /下書き保存済み/);
    assert.ok(!sandbox.hasEditors(h.host));
  }, {record: {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 5, visit_version: 2, support: "元の文"}});
  // The same when the write never arrived: nothing is sent, and the draft is the saved one again.
  await withChecklist(async h => {
    h.answer = lost;
    h.type("support", "合成の誤入力", "change");
    await runTimers();
    h.type("support", "元の文", "change");
    h.answer = null;
    h.ledger = {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 5, leftover_none: 0, support: "元の文"};
    await sandbox.settleDrafts(h.host, () => {});
    assert.equal(h.posts.length, 1);
    assert.match(h.status(), /下書き保存済み/);
    assert.ok(!sandbox.hasEditors(h.host));
  }, {record: {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 5, visit_version: 2, support: "元の文"}});
  await withChecklist(async h => {
    // Nothing arrived: the same draft can be sent again, guarded by the ledger's version.
    h.answer = lost;
    h.ledger = null;
    h.type("support", "合成の支援", "change");
    await runTimers();
    assert.match(h.status(), /保存できていません（応答がありませんでした）。入力は残しています。/);
    assert.ok(h.list.querySelectorAll("fieldset").every(set => !set.disabled));
    h.answer = null;
    await button(h.list, "もう一度保存").onclick();
    assert.deepEqual(h.posts.map(([op]) => op), ["pharmacy/visit-record.create", "pharmacy/visit-record.create"]);
    assert.match(h.status(), /下書き保存済み/);
    // It did arrive: go on from the version the ledger holds, without a second copy.
    h.answer = lost;
    h.type("support", "合成の支援 2", "change");
    h.ledger = {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 2, leftover_none: 0, support: "合成の支援 2"};
    await runTimers();
    assert.match(h.status(), /下書き保存済み/);
    assert.ok(!sandbox.hasEditors(h.host));
    h.answer = null;
    h.type("support", "合成の支援 3", "change");
    await runTimers();
    assert.deepEqual([h.posts.length, h.posts.at(-1)[1].expected_version], [4, 2]);
    // Another writer's text at that version is not taken for ours.
    h.answer = lost;
    h.type("support", "合成の支援 4", "change");
    h.ledger = {...h.ledger, version: 4, support: "合成の別の人の文"};
    await runTimers();
    assert.match(h.status(), /保存した内容が台帳の記録と一致しません/);
    assert.ok(h.list.querySelectorAll("fieldset").every(set => set.disabled));
  });
}

// A matching record and taps cannot prove whose candidate decisions the audit recorded.
async function checkLostCandidateProvenance() {
  const lost = async () => {throw Object.assign(new Error("合成"), {code: "outcome_unknown"});};
  const choiceData = {fields: {}, choices: {}, single: [], conflicts: {}};
  const before = {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 5, visit_version: 2, leftover_none: 0};
  for (const record of [null, before]) {
    await withChecklist(async h => {
      h.choices = {};
      h.answer = lost;
      h.decision = record ? {request: 3, fields: {guidance: "rejected"}} :
        {request: 2, fields: {guidance: "accepted"}, inserted: true};
      const guidance = record ? "" : "合成の候補";
      h.ledger = {...before, version: record ? 6 : 1, guidance};
      h.type("guidance", guidance);
      await runTimers();
      assert.deepEqual(h.posts[0][1].inference_request, [h.decision]);
      assert.doesNotMatch(h.status(), /下書き保存済み/);
      assert.match(h.status(), /出典と採否/);
      assert.ok(button(h.list, "画面を更新する"));
      assert.equal(h.field("guidance").value, guidance);
      await h.list.saveNow();
      assert.equal(h.posts.length, 1);
      assert.ok(sandbox.hasEditors(h.host));
      assert.equal(h.list.dataset.unsaved, "true");
    }, {record, choiceData});
  }
  // A quoted statement's mark is not shown by a record read either.
  await withChecklist(async h => {
    h.answer = lost;
    h.refs = [{field: "guidance", audio_id: 5}];
    h.ledger = {...before, version: 6, guidance: "合成の引用"};
    h.type("guidance", "合成の引用");
    await runTimers();
    assert.deepEqual(h.posts[0][1].transcript_refs, h.refs);
    assert.match(h.status(), /出典と採否/);
    assert.equal(h.list.dataset.unsaved, "true");
  }, {record: before});
  // A change back to the initial text while offline does not resolve the earlier send.
  await withChecklist(async h => {
    h.answer = lost;
    h.decision = {request: 2, fields: {guidance: "accepted"}};
    h.type("guidance", "合成の候補");
    await runTimers();
    h.decision = null;
    h.type("guidance", "");
    h.ledger = {...before, version: 6, guidance: "合成の候補"};
    await h.list.saveNow();
    assert.equal(h.posts.length, 1);
    assert.match(h.status(), /出典と採否/);
    assert.ok(sandbox.hasEditors(h.host));
  }, {record: before});
  // When the old version is still present, the guarded retry retains the decision.
  await withChecklist(async h => {
    h.answer = lost;
    h.ledger = before;
    h.decision = {request: 4, fields: {guidance: "edited"}};
    h.type("guidance", "合成の修正");
    await runTimers();
    h.answer = null;
    await button(h.list, "もう一度保存").onclick();
    assert.deepEqual(h.posts[1], h.posts[0]);
    assert.ok(!sandbox.hasEditors(h.host));
    assert.match(h.status(), /下書き保存済み/);
  }, {record: before, choiceData});
}

// Typing waits for a pause; a finished answer is saved at once. Another operator's hands never send this draft.
async function checkWhenADraftIsSent() {
  await withChecklist(async h => {
    const area = h.field("guidance");
    document.activeElement = area;
    h.type("guidance", "合成の指導");
    assert.equal(h.delays.at(-1), 1500);
    h.type("guidance", "合成の指導。", "change");
    assert.equal(h.delays.at(-1), 0, "leaving the field");
    document.activeElement = null;
    h.type("guidance", "合成の指導。\n合成の選択肢");
    assert.equal(h.delays.at(-1), 0, "a tap fills the field from outside it");
    await runTimers();
    const sent = h.posts.length;
    // Closing a row ends that question.
    const row = h.list.querySelectorAll(".record-check")[6];
    document.activeElement = area;
    h.type("guidance", "合成の指導 2");
    row.open = false;
    row.dispatchEvent(new sandbox.Event("toggle"));
    await settle();
    assert.equal(h.posts.length, sent + 1);
    assert.equal(h.posts.at(-1)[1].values.guidance, "合成の指導 2");
    vm.runInContext("hc", sandbox).actor = 2;
    h.type("guidance", "合成の指導 3", "change");
    await runTimers();
    assert.equal(h.posts.length, sent + 1);
    assert.match(h.status(), /操作者が変わったため保存していません/);
    document.activeElement = null;
  });
}

async function checkNestedComposition() {
  const unit = document.createElement("input");
  await withChecklist(async h => {
    h.type("guidance", "合成の指導", "change");
    unit.dispatchEvent(new sandbox.Event("compositionstart", {bubbles: true}));
    unit.value = "ほ";
    unit.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    await runTimers();
    assert.equal(h.posts.length, 1, "a count's unit cannot cancel the pending save of a separate answer");
    unit.value = "包";
    unit.dispatchEvent(new sandbox.Event("compositionend", {bubbles: true}));
    await runTimers();
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].values.guidance, "合成の指導");
    assert.equal(h.list.needsSave(), false);
  }, {extras: {leftover: unit}});
}

async function checkLostDraftWriter() {
  const before = {record_id: 9, visit_id: 3, patient_id: 4, status: "draft", version: 5, visit_version: 2};
  for (const record of [null, before]) {
    for (const proof of [false, undefined]) await withChecklist(async h => {
      const reads = [];
      h.answer = async () => {throw Object.assign(new Error("合成の通信断"), {code: "outcome_unknown"});};
      sandbox.api = async (kind, params) => {
        reads.push([kind, {...params}]);
        h.type("guidance", "合成の追記");
        // The visit is assigned to us, but a different staff member saved the very same answer.
        const row = {...before, staff_id: 1, version: record ? 6 : 1, guidance: "合成の指導", leftover_none: 0};
        return {records: [row], saved_by_actor: proof};
      };
      h.type("guidance", "合成の指導");
      await h.list.saveNow();
      await runTimers();
      assert.deepEqual(reads, [["hc/pharmacy/visit-records", {patient_id: 4, visit: 3, verify_writer: 1}]]);
      assert.equal(h.posts.length, 1, "the next edit cannot overwrite a version of uncertain authorship");
      assert.match(h.status(), /操作者[\s\S]*再送を止めました/);
      assert.doesNotMatch(h.status(), /保存済み/);
      assert.equal(h.field("guidance").value, "合成の追記");
      assert.ok(sandbox.hasEditors(h.host));
      assert.ok(h.list.querySelectorAll("fieldset").every(set => set.disabled));
    }, {record});
  }
}

async function checkHearingReceipt() {
  await withChecklist(async h => {
    const prior = {target_id: 0, target_version: 0, value: "", field: "support"};
    const receipt = {target_id: 9, target_version: 1};
    assert.equal(h.list.receiveHearing(4, VISIT, prior, receipt, "合成の支援"), true);
    assert.equal(h.list.needsSave(), false);
    h.type("support", "手書きの追記");
    assert.equal(h.list.receiveHearing(4, VISIT, prior, receipt, "遅着"), false);
    await h.list.saveNow();
    assert.equal(h.posts[0][1].expected_version, 1);
    assert.equal(h.posts[0][1].values.support, "手書きの追記");
  });
}

async function checkRecordEntryReportButtonGuard() {
  const hc = vm.runInContext("hc", sandbox), before = {patient: hc.patient, actor: hc.actor, scope: hc.scope, meta: hc.meta};
  const savedApi = sandbox.api;
  const limits = Object.fromEntries(vm.runInContext("PHARMACY_RECORD_FIELDS", sandbox).map(([k]) => [k, 500]));
  const base = {record_id: 21, patient_id: 4, visit_id: 11, visit_version: 2, visit_date: "2026-12-31", start_time: "14:00",
    visit_created_at: 1798690000, visit_kind: "pharmacy.home_visit", visit_status: "done", status: "confirmed", version: 2,
    updated_at: 1798695000, confirmed_at: 1798695100, confirmed_by: 1, staff_name: "合成 薬剤師", patient_specific: "午後訪問の確認"};
  sandbox.api = async () => ({record: null});
  Object.assign(hc, {patient: 4, actor: 1, scope: "all", meta: {...hc.meta, write_level: "clinical_confirm", documents: {}}});
  try {
    const active = sandbox.pharmacyRecordEntry(base, limits, () => {});
    const cancelled = sandbox.pharmacyRecordEntry({...base, record_id: 22, visit_id: 12, visit_status: "cancelled"}, limits, () => {});
    document.body.append(active, cancelled);
    active.open = true; active.ontoggle();
    cancelled.open = true; cancelled.ontoggle();
    assert.ok(button(active, "報告書を開く"), "active confirmed visit offers report shortcut");
    assert.equal(button(cancelled, "報告書を開く"), null, "cancelled visit hides report shortcut");
    active.remove();
    cancelled.remove();
  } finally {
    sandbox.api = savedApi;
    Object.assign(hc, before);
  }
}

module.exports = [
  whenPharmacy(collected("RC-13 checkHearingReceipt", checkHearingReceipt)),
  whenPharmacy(collected("RC-14 checkRecordEntryReportButtonGuard", checkRecordEntryReportButtonGuard)),
  whenPharmacy(collected("RC-1 checkRowsSayWhatIsWritten", checkRowsSayWhatIsWritten)),
  whenPharmacy(collected("RC-2 checkChangesSaveByThemselves", checkChangesSaveByThemselves)),
  whenPharmacy(collected("RC-3 checkRefusedAndLostSaves", checkRefusedAndLostSaves)),
  whenPharmacy(collected("RC-4 checkTapsAreSavedWithTheirCodes", checkTapsAreSavedWithTheirCodes)),
  whenPharmacy(collected("RC-5 checkChangeDuringAWrite", checkChangeDuringAWrite)),
  whenPharmacy(collected("RC-6 checkCandidatesAreSavedWithTheirRequest", checkCandidatesAreSavedWithTheirRequest)),
  whenPharmacy(collected("RC-7 checkLostAnswerIsReadBack", checkLostAnswerIsReadBack)),
  whenPharmacy(collected("RC-8 checkWhenADraftIsSent", checkWhenADraftIsSent)),
  whenPharmacy(collected("RC-9 checkLostCandidateProvenance", checkLostCandidateProvenance)),
  whenPharmacy(collected("RC-10 checkNestedComposition", checkNestedComposition)),
  whenPharmacy(collected("RC-11 checkLostDraftWriter", checkLostDraftWriter)),
  whenPharmacy(collected("RC-12 checkLeavingDuringConversion", checkLeavingDuringConversion)),
];
