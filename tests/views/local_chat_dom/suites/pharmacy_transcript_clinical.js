"use strict";
// VA40-VA43 UI 契約チェック: 発言使い道分離・異なる申告並列比較・残薬申告分離対比・夜間頓用時系列照合。
const assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const event = {preventDefault() {}};

async function checkUsageContextPanel() {
  const posts = [];
  const saved = [];
  const context = {
    patient_id: 7,
    visit_id: 41,
    visit_date: "2026-12-10",
    visit_version: 3,
    audio_id: 5,
    transcript_version: 1,
    segment_n: 0,
    correction_version: 0,
    field: "seg:0:c:0",
    source_digest: "a".repeat(64),
    is_corrected: false,
    has_gap: true,
    clinical_actor: true,
    allowed_kinds: ["statement", "observation", "plan", "assessment"],
    allowed_purposes: ["record", "profile", "carryover", "schedule", "dispensing", "plan", "doctor", "care_manager", "organize"],
    items: [
      {
        index: 0,
        source_id: 5,
        source_version: 1,
        segment_n: 0,
        correction_version: 0,
        field: "seg:0:c:0",
        source_digest: "a".repeat(64),
        start: 0,
        end: 10,
        quote: "自分で管理したい。",
        usage_category: "wish",
        speaker: "patient",
        speaker_name: "",
        subject: "patient",
        subject_name: "",
        kind: "statement",
        certainty: "unknown",
        observed_on: "",
        starts_on: "",
        ends_on: "",
        purposes: ["record"],
        has_existing_overlap: true,
        existing_overlaps: [{fact_id: 12, exact_duplicate: true}],
      },
    ],
  };

  const panel = sandbox.transcriptUsageContextPanel(context, {
    post: async (op, body) => {
      posts.push({op, body});
      return {record: {count: 1, fact_ids: [12], created_fact_ids: [], reused_fact_ids: [12]}};
    },
    onSaved: rec => saved.push(rec),
  });
  document.body.append(panel);
  try {
    const text = content(panel);
    assert.match(text, /自分で管理したい/);
    assert.match(text, /録音時刻は服薬時刻や発生日に流用せず/);
    assert.match(text, /同一範囲・同一分類の聞き取りがすでに保存されています/);
    assert.match(text, /録音欠落区間あり/);

    // 匿名話者ラベル入力を送信前に拒否する。
    const nameInput = panel.querySelector('[name="speaker_name"]');
    nameInput.value = "S1";
    const form = panel.querySelector("form");
    await form.onsubmit(event);
    assert.equal(posts.length, 0);
    assert.match(content(panel), /匿名話者番号は氏名欄に入れられません/);

    // 正常値に戻して送信するとバッチ API が呼ばれる。
    nameInput.value = "";
    await form.onsubmit(event);
    await settle();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "pharmacy/transcript-facts.batch");
    assert.equal(posts[0].body.selections[0].observed_on, "");
    assert.equal(saved.length, 1);
    assert.match(content(panel), /既存記録をそのまま維持/);
  } finally {
    panel.remove();
  }
}

async function checkClaimComparePanelReadyAndHeld() {
  const posts = [];
  const carryovers = [];
  const inquiries = [];
  const readyData = {
    patient_id: 7,
    visit_id: 41,
    fact_ids: [10, 11],
    comparison_state: "ready",
    visible: true,
    claims: [
      {fact_id: 10, version: 1, speaker: "patient", speaker_name: "", subject: "patient", subject_name: "",
        certainty: "direct", observed_on: "", quote: "昨夜飲みました"},
      {fact_id: 11, version: 1, speaker: "family", speaker_name: "長女", subject: "patient", subject_name: "",
        certainty: "reported", observed_on: "2026-12-09", quote: "棚にそのまま残っていました"},
    ],
    latest_resolution: null,
    handoff_refs: {
      carryover_ref: {kind: "carryover", patient_id: 7, visit_id: 41, fact_ids: [10, 11]},
      inquiry_ref: {kind: "inquiry", patient_id: 7, visit_id: 41, fact_ids: [10, 11], auto_generated_proposal: false},
    },
  };
  const panel = sandbox.transcriptClaimComparePanel(readyData, {
    post: async (op, body) => {posts.push({op, body}); return {record: {resolution_id: 99, decision: body.decision}};},
    onCarryover: ref => carryovers.push(ref),
    onInquiry: ref => inquiries.push(ref),
  });
  document.body.append(panel);
  try {
    const text = content(panel);
    assert.match(text, /昨夜飲みました/);
    assert.match(text, /棚にそのまま残っていました/);
    assert.match(text, /最後の発言・職種・多数決で正解は決めません/);
    assert.doesNotMatch(text, /AI判定/);

    button(panel, "次回確認へ渡す").onclick();
    button(panel, "既存の問い合わせへ渡す").onclick();
    assert.equal(carryovers.length, 1);
    assert.equal(inquiries.length, 1);

    const form = panel.querySelector("form");
    await form.onsubmit(event);
    await settle();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "pharmacy/transcript-claim.resolve");
    assert.equal(posts[0].body.decision, "different_claim");
  } finally {
    panel.remove();
  }

  // 片方が撤回・閲覧不可のときは非表示・保留となり、発言本文を出さない。
  const heldPanel = sandbox.transcriptClaimComparePanel({
    patient_id: 7,
    visit_id: 41,
    fact_ids: [10, 11],
    comparison_state: "held",
    visible: false,
    claims: [],
    latest_resolution: {resolution_id: 99, version: 2, decision: "different_claim"},
    handoff_refs: {carryover_ref: {kind: "carryover", patient_id: 7, visit_id: 41, fact_ids: [10, 11], held: true}, inquiry_ref: null},
  }, {
    post: async (op, body) => {posts.push({op, body}); return {record: {resolution_id: 100, decision: "deferred"}};},
  });
  document.body.append(heldPanel);
  try {
    assert.equal(heldPanel.dataset.comparisonState, "held");
    const heldText = content(heldPanel);
    assert.match(heldText, /保留・非表示/);
    assert.doesNotMatch(heldText, /昨夜飲みました/);
    await button(heldPanel, "保留として記録").onclick();
    await settle();
    assert.equal(posts.at(-1).body.decision, "deferred");
    assert.deepEqual([posts.at(-1).body.supersedes, posts.at(-1).body.expected_version], [99, 2]);
  } finally {
    heldPanel.remove();
  }
}

async function checkLeftoverLinkCardSeparation() {
  const carryovers = [];
  const card = sandbox.transcriptLeftoverLinkCard({
    patient_id: 7,
    visit_id: 41,
    visit_date: "2026-12-10",
    target_status: "undetermined",
    prescription_as_of: "recording",
    ambiguity_reasons: ["same_drug_different_strength", "one_pack", "pack_unit_unconvertible", "storage_unconfirmed", "edition_unavailable"],
    speaker_claim: {
      fact_id: 20, speaker: "family", speaker_name: "長男", certainty: "reported",
      observed_on: "", quote: "合成薬AAが5包余っています", storage_location_mentioned: "",
    },
    staff_verified: {
      visit_check: {state: "present"},
      residual_items: [{drug_name: "合成薬AA 5mg", quantity: 3, unit: "錠", storage: "居間ボックス"}],
      home_observations: [],
    },
    prescriptions_at_visit: [
      {
        prescription_id: 3, version: 1, issued_on: "2026-12-01", institution: "合成在宅クリニック", edition_status: "archived",
        matched_lines: [{position: 3, line_no: 2, drug_name: "合成薬AA 5mg", dose: "1錠", usage: "朝食後", one_pack: true, mixing: false, prn: false}],
      },
      {prescription_id: 4, version: null, edition_status: "unavailable", matched_lines: []},
    ],
    carryover_ref: {kind: "carryover", patient_id: 7, visit_id: 41, fact_id: 20, unconfirmed_storage: true},
  }, {onCarryover: ref => carryovers.push(ref)});
  document.body.append(card);
  try {
    assert.equal(card.dataset.targetStatus, "undetermined");
    const claimSide = find(card, n => n.dataset?.side === "speaker-claim");
    const staffSide = find(card, n => n.dataset?.side === "staff-verified");
    assert.ok(claimSide && staffSide, "申告と職員現認を別セクションに分離する");
    assert.match(content(claimSide), /発言者の申告/);
    assert.match(content(claimSide), /合成薬AAが5包余っています/);
    assert.match(content(staffSide), /職員の現認・保存値/);
    assert.match(content(staffSide), /合成薬AA 5mg：3錠/);
    assert.match(content(staffSide), /録音開始時点の処方/);
    assert.match(content(staffSide), /第1版/);
    assert.match(content(staffSide), /2行目.*合成薬AA 5mg/);
    assert.match(content(staffSide), /1件は当時の版を確認できません/);
    assert.doesNotMatch(content(staffSide), /第null版|現在の登録内容|訂正後の内容/);
    assert.match(content(card), /包数の申告は錠数・日数へ逆算しません/);
    assert.match(content(card), /残数・処方は自動変更しません/);
    button(card, "未確認場所を次回確認へ渡す").onclick();
    assert.equal(carryovers.length, 1);
  } finally {
    card.remove();
  }
}

async function checkNightPrnTimelinePanel() {
  const posts = [];
  const panel = sandbox.transcriptNightPrnPanel({
    patient_id: 7,
    visit_id: 41,
    visit_date: "2026-12-10",
    usage_summary: {reported_usage_count: 1, repost_count: 1, deferred_count: 1, unlinked_count: 0},
    timeline: [
      {fact_id: 30, link_id: 12, speaker: "patient", speaker_name: "", quote: "午前2時に合成頓用BBを1錠飲んだ",
        category: "usage_report", link_state: "linked", event_key: "night-1", drug_name: "合成頓用BB",
        event_time_text: "02:00頃", time_certainty: "approximate", hold_reason: "", counts_as_usage: true},
      {fact_id: 31, speaker: "family", speaker_name: "長女", quote: "家族からも午前2時に飲んだと再掲",
        category: "usage_report", link_state: "repost", event_key: "night-1", drug_name: "合成頓用BB",
        event_time_text: "02:00頃", time_certainty: "approximate", hold_reason: "", counts_as_usage: false},
    ],
    evaluations: [
      {link_id: 4, fact_id: 32, event_key: "night-1", event_time_text: "02:30", quote: "30分で入眠"},
      {link_id: 5, fact_id: 33, event_key: "night-2", event_time_text: "06:00", quote: "朝まで眠れず"},
    ],
  }, {
    post: async (op, body) => {posts.push({op, body}); return {record: {link_id: 88}};},
  });
  document.body.append(panel);
  try {
    const text = content(panel);
    assert.match(text, /実使用報告（リンク済）[\s\S]*1回/);
    assert.match(text, /再掲（回数に加算しない）[\s\S]*1件/);
    assert.match(text, /同一回不明・保留（加算外）[\s\S]*1件/);
    assert.match(text, /録音後の確認は緊急連絡に使いません/);
    const evalBox = find(panel, n => n.dataset?.evaluationsMerged === "false");
    assert.ok(evalBox);
    assert.equal(findAll(evalBox, n => n.tagName === "li").length, 2);

    const form = panel.querySelector("form");
    await form.onsubmit(event);
    await settle();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "pharmacy/transcript-night-link.save");
    assert.equal(posts[0].body.fact_id, 30);
    assert.equal(posts[0].body.expected_link_id, 12, "the link this screen was showing");
    await form.onsubmit(event);
    await settle();
    assert.equal(posts[1].body.expected_link_id, 88, "a second save follows the first one");
    await panel.querySelectorAll("form")[1].onsubmit(event);
    await settle();
    assert.equal(posts[2].body.expected_link_id, null, "a statement without a link");
  } finally {
    panel.remove();
  }
}

async function checkNightPanelTellsUnavailableFromEmpty() {
  let refreshed = 0;
  const night = (timeline, unavailable) => sandbox.transcriptNightPrnPanel({
    patient_id: 7, visit_id: 41, timeline, unavailable,
    usage_summary: {reported_usage_count: timeline.length, repost_count: 0, deferred_count: 0, unlinked_count: 0},
  }, {onRefresh: () => {refreshed++;}});
  const row = {fact_id: 30, link_id: 12, speaker: "patient", quote: "午前2時に合成頓用BBを1錠飲んだ",
    category: "usage_report", link_state: "linked", event_key: "night-1", time_certainty: "unknown", counts_as_usage: true};
  const gone = [{fact_id: 31, reason: "source_unavailable"}];

  const none = night([], gone);
  assert.match(content(none), /確認できない聞き取りが1件あります/);
  assert.doesNotMatch(content(none), /まだありません|0回/);
  button(none, "最新の内容を読み込む").onclick();
  assert.equal(refreshed, 1);

  const some = content(night([row], gone));
  assert.match(some, /確認できない聞き取りが1件あります[\s\S]*含まれていません[\s\S]*1回/);

  const empty = content(night([], []));
  assert.match(empty, /0回[\s\S]*まだありません/);
  assert.doesNotMatch(empty, /確認できない聞き取り/);
}

module.exports = [
  whenPharmacy(collected("VA43 transcriptNightPrnPanel unavailable facts", checkNightPanelTellsUnavailableFromEmpty)),
  whenPharmacy(collected("VA40 transcriptUsageContextPanel", checkUsageContextPanel)),
  whenPharmacy(collected("VA41 transcriptClaimComparePanel ready and held", checkClaimComparePanelReadyAndHeld)),
  whenPharmacy(collected("VA42 transcriptLeftoverLinkCard separation", checkLeftoverLinkCardSeparation)),
  whenPharmacy(collected("VA43 transcriptNightPrnPanel timeline", checkNightPrnTimelinePanel)),
];
