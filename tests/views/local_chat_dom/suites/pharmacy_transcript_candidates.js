"use strict";
// 訪問会話の確認候補パネル（#1707）の DOM 契約検証:
// 閲覧だけで確定・登録・送信 0、推論 OFF でも規則候補＋手動選択で完了可能、
// 個別採否（採用・範囲修正・保留・非採用）と待ち中の手入力保持、スコープ切替無効化。
const assert = require("node:assert/strict");
const {document, sandbox, content, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");

const READ_ROUTE = "hc/pharmacy/transcript-candidates";
const WRITE_OP = "pharmacy/transcript_candidate.decide";

const DIGEST_PROMISE = "a".repeat(64);
const DIGEST_DIFF = "b".repeat(64);

function samplePayload(overrides = {}) {
  return {
    patient_id: 1,
    visit_id: 21,
    audio_id: 7,
    transcript_version: 1,
    staff_id: 1,
    mode: "rule_only",
    inference_enabled: false,
    inference_ready: false,
    manual_selection_available: true,
    read_only_view: true,
    candidates: [
      {
        candidate_digest: DIGEST_PROMISE,
        candidate_kind: "promise",
        segment_n: 0,
        char_start: 0,
        char_end: 24,
        quote: "次回までに合成薬AAを確認しておきます。担当未定。",
        existing_target_kind: "",
        existing_target_id: null,
        hold_reason: "ambiguous_timing_or_owner",
        hold_label: "時期・担当が未定（補完せず保留）",
        inference_used: false,
      },
      {
        candidate_digest: DIGEST_DIFF,
        candidate_kind: "claim_diff",
        segment_n: 1,
        char_start: 0,
        char_end: 22,
        quote: "前回は3錠でしたが今回は12錠余っています。",
        existing_target_kind: "residual",
        existing_target_id: 301,
        hold_reason: "",
        hold_label: "",
        inference_used: false,
      },
    ],
    ...overrides,
  };
}

function findButton(root, text) {
  return root.querySelectorAll("button").find(btn => btn.textContent === text);
}

async function viewOnlyNoWritesAndRuleFallback() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const visit = {patient_id: 1, visit_id: 21, version: 1};
  const audioInfo = {audio_id: 7, transcript_version: 1};
  const navigated = [];
  const manualOpens = [];
  const externalInput = document.createElement("textarea");
  externalInput.value = "職員が手入力中のメモ";
  let resolveRead;
  h.answers[READ_ROUTE] = () => new Promise(resolve => {resolveRead = resolve;});

  const panel = sandbox.transcriptCandidatesPanel(1, visit, audioInfo, {
    current: () => h.model.patient === 1,
    onNavigate: (item, rec) => navigated.push({item, rec}),
    onManualSelect: info => manualOpens.push(info),
    segments: [
      {n: 0, text: "次回までに合成薬AAを確認しておきます。担当未定。"},
      {n: 1, text: "前回は3錠でしたが今回は12錠余っています。"},
    ],
  });
  document.body.append(externalInput, panel);
  try {
    // 初期状態は読取も書込も 0。
    assert.deepEqual(h.reads, []);
    assert.deepEqual(h.posts, []);
    assert.deepEqual(navigated, []);

    externalInput.focus();
    panel.open = true;
    const loading = panel.ontoggle();
    await settle();
    // 待ち中も外部の手入力とフォーカスを保持する。
    externalInput.value = "職員が手入力中のメモ（追記）";
    resolveRead(samplePayload());
    await loading;
    await settle();

    assert.equal(document.activeElement, externalInput);
    assert.equal(externalInput.value, "職員が手入力中のメモ（追記）");
    // 閲覧だけでは書込 0・画面遷移 0。
    assert.deepEqual(h.posts, []);
    assert.deepEqual(navigated, []);

    const text = content(panel);
    assert.match(text, /規則ベース表示/);
    assert.match(text, /時期・担当が未定/);
    assert.match(text, /既存の用件と重複の可能性: 残薬確認 #301/);
    assert.match(text, /発言 #0 ・ 0〜24文字/);

    // 推論 OFF でも手動選択ボタンで作業できる。
    findButton(panel, "会話の文字から手動で選ぶ").click();
    assert.equal(manualOpens.length, 1);
    assert.equal(manualOpens[0].audio_id, 7);
    assert.deepEqual(h.posts, []);
  } finally {
    externalInput.remove();
    panel.remove();
    h.restore();
  }
}

async function individualDecisionsAndAdoptNavigation() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const visit = {patient_id: 1, visit_id: 21, version: 1};
  const audioInfo = {audio_id: 7, transcript_version: 1};
  const navigated = [];
  h.answers[READ_ROUTE] = samplePayload();
  h.writes[WRITE_OP] = body => ({
    ok: true,
    data: {
      record: {
        decision_id: 500 + h.posts.length,
        patient_id: body.patient_id,
        visit_id: body.visit_id,
        audio_id: body.audio_id,
        transcript_version: body.transcript_version,
        candidate_digest: body.candidate_digest,
        decision: body.decision,
        adjusted_start: body.adjusted_start ?? null,
        adjusted_end: body.adjusted_end ?? null,
        operation_id: body.operation_id,
      },
    },
  });

  const panel = sandbox.transcriptCandidatesPanel(1, visit, audioInfo, {
    current: () => h.model.patient === 1,
    onNavigate: (item, rec) => navigated.push({item, rec}),
    segments: [
      {n: 0, text: "次回までに合成薬AAを確認しておきます。担当未定。"},
      {n: 1, text: "前回は3錠でしたが今回は12錠余っています。"},
    ],
  });
  document.body.append(panel);
  try {
    panel.open = true;
    await panel.ontoggle();
    await settle();

    const cards = panel.querySelectorAll(".card");
    assert.equal(cards.length, 2);

    // 1. 保留（defer）
    await findButton(cards[0], "保留にする").onclick();
    await settle();
    assert.equal(h.posts[0][0], "api/hc/" + WRITE_OP);
    assert.equal(h.posts[0][1].decision, "defer");
    assert.equal(h.posts[0][1].correction_version, 0, "a legacy uncorrected candidate starts at zero");
    assert.match(content(cards[0]), /保留中/);
    assert.equal(findButton(cards[0], "保留にする").disabled, true);
    assert.equal(navigated.length, 0);

    // 2. 範囲修正（adjust_range）
    findButton(cards[0], "範囲を修正").click();
    const inputs = cards[0].querySelectorAll("input");
    inputs[0].value = "0";
    inputs[1].value = "12";
    await findButton(cards[0], "修正範囲を保存").onclick();
    await settle();
    assert.equal(h.posts[1][1].decision, "adjust_range");
    assert.equal(h.posts[1][1].adjusted_start, 0);
    assert.equal(h.posts[1][1].adjusted_end, 12);
    assert.match(content(cards[0]), /0〜12文字へ修正しました/);
    assert.equal(navigated.length, 0);

    // 3. 非採用（reject）→ カードが消え、再掲されない
    await findButton(cards[0], "非採用にする").onclick();
    await settle();
    assert.equal(h.posts[2][1].decision, "reject");
    assert.equal(panel.querySelectorAll(".card").length, 1);
    assert.equal(navigated.length, 0);

    // 4. 採用（adopt）→ 選んで初めて対応画面へ遷移する
    await findButton(cards[1], "採用して対応へ進む").onclick();
    await settle();
    assert.equal(h.posts[3][1].decision, "adopt");
    assert.equal(navigated.length, 1);
    assert.equal(navigated[0].item.candidate_digest, DIGEST_DIFF);
    assert.equal(navigated[0].rec.decision, "adopt");
  } finally {
    panel.remove();
    h.restore();
  }
}

async function unicodeRangeAndCorrectionVersion() {
  for (const full of [true, false]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const text = "𠮷田さんは朝1錠です。";
    const candidate = {...samplePayload().candidates[0], quote: text, char_end: 11, correction_version: 3};
    if (!full) candidate.segment_length = 11;
    h.answers[READ_ROUTE] = samplePayload({correction_version: 8, candidates: [candidate]});
    h.writes[WRITE_OP] = body => ({ok: true, data: {record: {...body, decision_id: 1}}});
    const selected = [];
    const panel = sandbox.transcriptCandidatesPanel(1, {patient_id: 1, visit_id: 21}, {audio_id: 7, version: 1},
      {segments: full ? [{n: 0, text}] : null, onNavigate: item => selected.push(item)});
    document.body.append(panel);
    try {
      panel.open = true;
      panel.ontoggle();
      await settle();
      const card = panel.querySelector(".card");
      findButton(card, "範囲を修正").click();
      const [start, end] = card.querySelectorAll("input");
      const save = findButton(card, "修正範囲を保存");
      assert.deepEqual([start.max, end.max], ["10", "11"]);
      for (const [s, e] of [["5", "12"], ["5.5", "8"], ["", "8"]]) {
        start.value = s;
        end.value = e;
        await save.onclick();
        assert.deepEqual(h.posts, [], "do not submit a truncated or out-of-bounds range");
      }
      start.value = "5";
      end.value = "8";
      end.dispatchEvent(new sandbox.Event("input"));
      assert.match(content(card), /修正後の引用: 朝1錠/);
      await save.onclick();
      assert.equal(card.querySelector(".hc-memo-old").textContent, "朝1錠");
      await findButton(card, "採用して対応へ進む").onclick();
      assert.deepEqual(h.posts.map(([, body]) => [body.decision, body.correction_version]), [["adjust_range", 3], ["adopt", 3]]);
      assert.deepEqual(selected.map(item => [item.char_start, item.char_end, item.quote, item.correction_version]), [[5, 8, "朝1錠", 3]]);
    } finally {
      panel.remove();
      h.restore();
    }
  }
}

async function widenedRangeUsesTheServersQuote() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const navigated = [], opened = [];
  h.answers[READ_ROUTE] = samplePayload();
  h.writes[WRITE_OP] = body => ({ok: true, data: {
    record: {decision_id: 1, candidate_digest: body.candidate_digest, decision: body.decision,
      adjusted_start: body.adjusted_start ?? null, adjusted_end: body.adjusted_end ?? null},
    adjusted_quote: body.decision === "adjust_range" ? "広げた範囲の本文" : null,
  }});
  // The visit screen opens this panel without the statements.
  const panel = sandbox.transcriptCandidatesPanel(1, {patient_id: 1, visit_id: 21, version: 1},
    {audio_id: 7, transcript_version: 1}, {current: () => h.model.patient === 1, onNavigate: item => navigated.push(item),
      onOpenOriginal: ref => opened.push([ref.char_start, ref.char_end])});
  document.body.append(panel);
  try {
    panel.open = true;
    await panel.ontoggle();
    await settle();
    const card = panel.querySelector(".card");
    findButton(card, "元の発言を開く").click();
    findButton(card, "範囲を修正").click();
    card.querySelectorAll("input")[0].value = "2";
    card.querySelectorAll("input")[1].value = "30";
    await findButton(card, "修正範囲を保存").onclick();
    await settle();
    assert.equal(card.querySelector(".hc-memo-old").textContent, "広げた範囲の本文");
    findButton(card, "元の発言を開く").click();
    assert.deepEqual(opened, [[0, 24], [2, 30]], "the original opens at the range saved last");
    assert.match(content(card), /発言 #0 ・ 2〜30文字/);
    await findButton(card, "採用して対応へ進む").onclick();
    await settle();
    assert.deepEqual([navigated[0].char_start, navigated[0].char_end, navigated[0].quote], [2, 30, "広げた範囲の本文"]);
  } finally {
    panel.remove();
    h.restore();
  }
}

async function rulesInDraftWithSharedTranscript() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const host = document.createElement("div"), voice = document.createElement("div");
  const shared = document.createElement("div");
  shared.className = "visit-transcript";
  let opened;
  const open = (ref, active) => {opened = {ref, active};};
  shared.visitTranscript = {forDraft: (patient, visit) => patient === 1 && visit === 21 ? {box: shared, open} : null};
  voice.append(shared);
  document.body.append(host);
  const row = {patient_id: 1, visit_id: 21, version: 1, status: "planned",
    visit_date: "2026-12-24", actual_start_time: null, kind: "pharmacy.home_visit"};
  const limits = Object.fromEntries(h.run("PHARMACY_RECORD_FIELDS").map(([key]) => [key, 500]));
  h.answers["hc/visits"] = {items: [row]};
  h.answers["hc/transcript"] = {recordings: [{audio_id: 7, version: 1, state: "ready"}]};
  h.answers[READ_ROUTE] = samplePayload({correction_version: 9});
  h.answers[READ_ROUTE].candidates[0].correction_version = 3;
  h.writes[WRITE_OP] = body => ({ok: true, data: {record: {...body, decision_id: 1}}});
  const entry = editor => editor.querySelectorAll("details").find(node => node.firstChild.textContent === "会話から確認候補を見る");
  try {
    h.model.meta.ready_inferences = [];
    for (const make of [
      (visit, record) => sandbox.visitRecordForm(1, visit, record, limits, () => {}, null, voice),
      (visit, record) => sandbox.visitRecordChecklist(1, visit, record, limits, () => {}, null, {voice}),
    ]) {
      const show = (visit = row, record = null) => {
        host.replaceChildren(voice);
        const editor = make(visit, record);
        host.append(editor);
        assert.equal(host.querySelectorAll(".visit-transcript").length, 1);
        assert.equal(findButton(editor, "会話から下書きを作る"), undefined);
        return editor;
      };
      assert.equal(entry(show({...row, status: "cancelled"})), undefined);
      assert.equal(entry(show(row, {...row, status: "confirmed", record_id: 5, visit_version: 1})), undefined);
      h.model.meta.write_level = "clinical_draft";
      assert.equal(entry(show()), undefined);
      h.model.meta.write_level = "clinical_confirm";
      h.model.staff[0].qualifications = ["core.clerk"];
      assert.equal(entry(show()), undefined);
      h.model.staff[0].qualifications = ["pharmacy.pharmacist"];
      const editor = show(), toggle = entry(editor);
      assert.ok(toggle && !toggle.closest(".note-memo-draft").hidden);
      const before = h.posts.length;
      toggle.open = true;
      await toggle.ontoggle();
      const panel = toggle.querySelector("details");
      panel.open = true;
      await panel.reloadCandidates();
      findButton(panel, "元の発言を開く").click();
      assert.equal(opened.ref.correction_version, 3, "the selected statement's version, not the recording's maximum");
      assert.ok(opened.active());
      await panel.reloadCandidates();
      assert.ok(!opened.active(), "a reread drops an old pending jump");
      findButton(panel, "会話の文字から手動で選ぶ").click();
      assert.equal(opened.ref.correction_version, undefined);
      assert.equal(h.posts.length, before, "reading rule-based candidates performs no write");
      await findButton(panel, "採用して対応へ進む").onclick();
      assert.equal(h.posts[before][1].decision, "adopt");
      assert.equal(editor.querySelector('[name="points"]').value, samplePayload().candidates[0].quote);
      assert.match(content(toggle.closest(".note-memo-draft")), /欄へ転記しました/);
      for (const control of sandbox.editingControls(editor)) sandbox.trackEditor(control, false);
    }
  } finally {
    host.remove();
    h.restore();
  }
}

async function scopeChangeDiscardsLateResponse() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const visit = {patient_id: 1, visit_id: 21, version: 1};
  const audioInfo = {audio_id: 7, transcript_version: 1};
  let resolveRead;
  h.answers[READ_ROUTE] = () => new Promise(resolve => {resolveRead = resolve;});

  const panel = sandbox.transcriptCandidatesPanel(1, visit, audioInfo, {
    current: () => h.model.patient === 1,
  });
  document.body.append(panel);
  try {
    panel.open = true;
    const pending = panel.ontoggle();
    await settle();
    // 患者が切り替わった後に届いた旧応答は描画しない。
    h.model.patient = 2;
    resolveRead(samplePayload());
    await pending;
    await settle();
    assert.equal(panel.querySelectorAll(".card").length, 0);
    assert.doesNotMatch(content(panel), /合成薬AA/);
  } finally {
    panel.remove();
    h.restore();
  }
}

module.exports = [
  whenPharmacy(collected("1707 確認候補は閲覧だけで書込0・推論OFFでも規則候補と手動選択で完了でき手入力を保持する", viewOnlyNoWritesAndRuleFallback)),
  whenPharmacy(collected("1707 確認候補の保留・範囲修正・非採用と採用時の遷移を個別に記録する", individualDecisionsAndAdoptNavigation)),
  whenPharmacy(collected("1707 補助平面の文字を含む引用の範囲と発言ごとの訂正版がプレビューから採用まで一致する", unicodeRangeAndCorrectionVersion)),
  whenPharmacy(collected("1707 広げた引用範囲は位置と本文がそろったまま採用される", widenedRangeUsesTheServersQuote)),
  whenPharmacy(collected("1707 会話欄のある下書きでは薬剤師が推論なしで確認候補を開いて採用できる", rulesInDraftWithSharedTranscript)),
  whenPharmacy(collected("1707 患者切替後の遅着応答で旧候補を描画しない", scopeChangeDiscardsLateResponse)),
];
