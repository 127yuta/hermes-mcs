"use strict";
// VA44〜VA47（約束用件化・宛先別個別再利用・変更時影響再確認・次回訪問前質問戻し）の DOM 契約チェック。
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle, storageUses, StubEvent} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

function ensureLoaded() {
  if (typeof sandbox.pharmacyTranscriptPromisePanel === "function") return;
  const scriptPath = path.join(__dirname, "../../../../mcs/views/local_chat/pharmacy_transcript_followup.js");
  vm.runInContext(fs.readFileSync(scriptPath, "utf8"), sandbox, {filename: "pharmacy_transcript_followup.js"});
}

const VISIT = {visit_id: 41, patient_id: 7, visit_date: "2026-12-10", version: 2};
const TARGET_VISIT = {visit_id: 42, patient_id: 7, visit_date: "2026-12-24", version: 1};

function saveGlobals() {
  return {api: sandbox.api, hcPost: sandbox.hcPost, newRequestKey: sandbox.newRequestKey};
}
function restoreGlobals(saved) {
  sandbox.api = saved.api;
  sandbox.hcPost = saved.hcPost;
  sandbox.newRequestKey = saved.newRequestKey;
}

async function checkPromisePanelHearsayDedupeAndUnknownRecovery() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [], reads = [];
  let keySeq = 0;
  try {
    sandbox.newRequestKey = () => `synthetic-op-promise-${++keySeq}`;
    sandbox.api = async (route, params) => {
      reads.push({route, params: {...params}});
      return {
        items: [{
          promise_link_id: 91,
          target_kind: "carryover",
          target_id: 301,
          operation_id: posts[0]?.body?.operation_id,
        }],
      };
    };
    sandbox.hcPost = async (op, body) => {
      posts.push({op, body: {...body}});
      if (posts.length === 1) throw Object.assign(new Error("結果不明"), {code: "outcome_unknown"});
      return {record: {promise_link_id: 92, target_kind: "inquiry", target_id: 401, duplicate_prevented: true}};
    };

    const panel = sandbox.pharmacyTranscriptPromisePanel({
      patient: 7,
      visit: VISIT,
      fact: {fact_id: 11, speaker: "patient", kind: "statement", certainty: "reported"},
      guard: () => true,
    });
    document.body.append(panel);
    const text = content(panel);
    assert.match(text, /伝聞です。医師の指示として扱わず/);
    assert.match(text, /MCS投稿・電話発信・外部通知・予定変更は自動実行しません/);
    assert.doesNotMatch(text, /AI判定/);

    // 要点未入力では送信しない
    await button(panel, "既存の用件として登録").onclick();
    assert.equal(posts.length, 0);
    assert.match(content(panel), /用件の要点を入力してください/);

    // 送信 → outcome_unknown → 結果照会で完了確認（再送なし）
    panel.querySelector('[name="summary"]').value = "合成薬AAの服用状況を次回確認";
    panel.querySelector('[name="relative_hint"]').value = "来週火曜";
    await button(panel, "既存の用件として登録").onclick();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "pharmacy/transcript-followup.promise");
    assert.equal(posts[0].body.counterparty, "");
    assert.equal(posts[0].body.assignee_kind, "undecided");
    assert.match(content(panel), /登録結果が分かりません/);

    await button(panel, "保存結果を確認する").onclick();
    assert.equal(reads.length, 1);
    assert.equal(posts.length, 1, "保存確認済みのため再送しない");
    assert.match(content(panel), /登録済みです/);

    // 二重登録防止応答の表示
    panel.querySelector('[name="target_kind"]').value = "inquiry";
    await button(panel, "既存の用件として登録").onclick();
    assert.match(content(panel), /二重登録はしていません/);
    sandbox.hcPost = async () => {
      throw Object.assign(new Error("別の患者の処方"), {code: "copy_not_allowed"});
    };
    await button(panel, "既存の用件として登録").onclick();
    assert.match(content(panel), /登録できませんでした。.*次回確認への利用/);
    assert.doesNotMatch(content(panel), /別の患者の処方/);
    assert.ok(!sandbox.hasEditors(panel) && !button(panel, "既存の用件として登録").disabled);
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

async function checkPromiseTargetNumberIsNotCarriedToAnotherKind() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [];
  try {
    sandbox.newRequestKey = () => "synthetic-op-promise-kind";
    sandbox.hcPost = async (op, body) => {
      posts.push({...body});
      return {record: {promise_link_id: 93, target_kind: body.target_kind, target_id: 9, duplicate_prevented: false}};
    };
    const panel = sandbox.pharmacyTranscriptPromisePanel({patient: 7, visit: VISIT, fact: {fact_id: 11}, guard: () => true});
    document.body.append(panel);
    const kind = panel.querySelector('[name="target_kind"]'), number = panel.querySelector('[name="target_id"]');
    const change = value => {kind.value = value; kind.dispatchEvent(new StubEvent("change"));};
    panel.querySelector('[name="summary"]').value = "合成薬AAの服用状況を次回確認";
    change("contact");
    number.value = "17";
    change("task");
    await button(panel, "既存の用件として登録").onclick();
    assert.equal(posts[0].target_kind, "task");
    assert.equal("target_id" in posts[0], false, "連絡記録の番号を別の種類へ送らない");
    change("contact");
    number.value = "18";
    await button(panel, "既存の用件として登録").onclick();
    assert.equal(posts[1].target_id, 18);
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

async function checkPromiseTaskSummaryKeepsTheDraftAndChecksBeforeSending() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [];
  const panel = sandbox.pharmacyTranscriptPromisePanel({patient: 7, visit: VISIT, fact: {fact_id: 11}});
  const other = sandbox.pharmacyTranscriptPromisePanel({patient: 7, visit: VISIT, fact: {fact_id: 11}});
  document.body.append(panel, other);
  try {
    sandbox.hcPost = async (op, body) => {
      posts.push(body);
      return {record: {target_kind: body.target_kind, target_id: 9}};
    };
    const kind = panel.querySelector('[name="target_kind"]');
    const summary = panel.querySelector('[name="summary"]');
    const error = document.getElementById(summary.getAttribute("aria-describedby"));
    const otherError = document.getElementById(other.querySelector('[name="summary"]').getAttribute("aria-describedby"));
    assert.ok(panel.contains(error) && other.contains(otherError), "同じ聞き取りの複数の入力欄は個別のエラーを参照する");
    assert.equal(summary.getAttribute("aria-label"), "用件の要点");
    const change = value => {kind.value = value; kind.dispatchEvent(new StubEvent("change"));};
    const type = value => {summary.value = value; summary.dispatchEvent(new StubEvent("input"));};
    const submit = () => button(panel, "既存の用件として登録").onclick();
    const draft = "合".repeat(200);
    type(draft);
    change("task");
    assert.match(content(panel), /160文字以内・改行なし/);
    assert.equal(summary.getAttribute("aria-label"), "用件の要点（160文字以内・改行なし）");
    assert.equal(summary.getAttribute("aria-label"), summary.parentElement.firstElementChild.textContent);
    assert.match(error.textContent, /160文字以内に短く/);
    assert.equal(otherError.textContent, "");
    assert.equal(summary.value, draft);
    assert.equal(summary.getAttribute("aria-invalid"), "true");
    await submit();
    assert.equal(document.activeElement, summary);
    change("inquiry");
    assert.equal(summary.getAttribute("aria-label"), "用件の要点");
    assert.equal(error.textContent, "");
    assert.equal(summary.value, draft);
    assert.equal(summary.maxLength, 200);
    assert.doesNotMatch(content(panel), /160文字/);
    await submit();
    assert.deepEqual(posts.map(p => p.summary), [draft]);

    change("task");
    type("合成の確認\n次回に持参");
    assert.match(error.textContent, /改行とタブを取り除いて/);
    await submit();
    summary.value = "合".repeat(161); // 入力イベントを経なくても送信前に検査する。
    await submit();
    assert.equal(posts.length, 1);
    type("合".repeat(159) + "𠮷");
    assert.equal(summary.getAttribute("aria-invalid"), null);
    assert.equal(error.textContent, "");
    await submit();
    assert.equal(posts[1].summary, summary.value);
    change("carryover");
    type("合成の確認\n次回に持参");
    await submit();
    assert.equal(posts[2].summary, summary.value);
  } finally {
    panel.remove();
    other.remove();
    restoreGlobals(saved);
  }
}

async function checkSelectiveReusePanelNoBulkAndIndividualOps() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [], reads = [];
  let keySeq = 0;
  try {
    sandbox.newRequestKey = () => `synthetic-op-reuse-000${++keySeq}`;
    sandbox.api = async (route, params) => {
      reads.push({route, params: {...params}});
      if (params.part === "selective-receipt") {
        return {found: true, status: "saved", operation_id: params.operation_id,
          record: {use_id: 55, status: "saved", operation_id: params.operation_id}};
      }
      return {
        patient_id: 7,
        visit_id: 41,
        all_default_selected: false,
        bulk_confirm_allowed: false,
        bulk_provide_allowed: false,
        items: [{
          fact_id: 12,
          available: true,
          default_selected: false,
          quote: "合成薬AAを朝食後に継続します。",
          risk_flags: ["personal_wish", "family_private", "unconfirmed", "duplicate_utterance"],
          destinations: [
            {purpose: "carryover", allowed: true, default_selected: false, ranges: [[0, 15]],
              targets: [{target_id: 41, target_version: 6, label: "次回確認（新しく登録）", fields: [{field: "body", label: "本文"}]}]},
            {purpose: "doctor", allowed: true, default_selected: false, confirmed_record_id: 88, ranges: [[0, 15]],
              targets: [{target_id: 501, target_version: 3, label: "合成医院 宛ての下書き", fields: [{field: "key_message", label: "要点"}]}]},
            {purpose: "care_manager", allowed: false, default_selected: false, reason: "raw_transcript_excerpt_forbidden", ranges: []},
          ],
        }],
      };
    };
    sandbox.hcPost = async (op, body) => {
      posts.push({op, body: {...body}});
      if (posts.length === 1) throw Object.assign(new Error("結果不明"), {code: "outcome_unknown"});
      return {record: {use_id: 56, status: "saved", confirmed: false, provided: false}};
    };

    const {panel} = sandbox.pharmacyTranscriptSelectiveReusePanel({
      patient: 7, visit: VISIT, factIds: [12], recordId: 88, guard: () => true,
    });
    document.body.append(panel);
    await settle();

    const text = content(panel);
    assert.match(text, /初期選択はありません/);
    assert.match(text, /本人希望（初期未選択）/);
    assert.match(text, /家族の私事（初期未選択）/);
    assert.match(text, /未確認（初期未選択）/);
    assert.match(text, /重複発話（初期未選択）/);
    assert.match(text, /会話原文の直送は禁止されています/);

    // 一括確定・一括提供ボタンは存在しないこと
    const buttons = findAll(panel, node => node.tagName === "button");
    assert.equal(buttons.some(b => /一括|すべて確定|すべて提供|全選択/.test(b.textContent)), false);

    // すべてのチェックボックスが初期未選択（外部5項目）
    const checks = findAll(panel, node => node.tagName === "input" && node.type === "checkbox");
    assert.equal(checks.length, 5);
    assert.ok(checks.every(c => c.checked === false));

    // 外部宛先（医師への報告）は5項目すべて揃わないと送信不可
    await button(panel, "医師への報告へ個別保存").onclick();
    assert.equal(posts.length, 0);
    assert.match(content(panel), /再確認チェックを付けてください/);
    checks[0].checked = true;
    await button(panel, "医師への報告へ個別保存").onclick();
    assert.equal(posts.length, 0);

    // 5項目すべてチェック後に個別保存 → outcome_unknown → 結果照会
    for (const chk of checks) chk.checked = true;
    await button(panel, "医師への報告へ個別保存").onclick();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].body.purpose, "doctor");
    assert.deepEqual([posts[0].body.target_id, posts[0].body.target_version, posts[0].body.field], [501, 3, "key_message"]);
    assert.deepEqual({...posts[0].body.reselect}, {
      confirmed_record: true,
      human_selected: true,
      recipient_reverified: true,
      purpose_reverified: true,
      procedure_reverified: true,
    });
    await button(panel, "保存結果を確認する").onclick();
    assert.ok(reads.some(r => r.params.part === "selective-receipt"));
    assert.match(content(panel), /医師への報告へ保存済みです/);

    // 別宛先（次回確認）は別個の operation_id で個別保存
    await button(panel, "次回確認へ個別保存").onclick();
    assert.equal(posts.length, 2);
    assert.notEqual(posts[0].body.operation_id, posts[1].body.operation_id);
    assert.deepEqual([posts[1].body.target_id, posts[1].body.target_version, posts[1].body.field], [41, 6, "body"]);
    sandbox.hcPost = async () => {
      throw Object.assign(new Error("別の患者の処方"), {code: "copy_not_allowed"});
    };
    await button(panel, "医師への報告へ個別保存").onclick();
    assert.match(content(panel), /保存できませんでした。.*引用する範囲と反映先/);
    assert.doesNotMatch(content(panel), /別の患者の処方/);
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

async function checkFollowupRetryKeepsTheOriginalOperation() {
  ensureLoaded();
  const saved = saveGlobals();
  try {
    for (const promise of [false, true]) {
      const posts = [], outcomes = [];
      let checks = 0, keys = 0;
      sandbox.newRequestKey = () => `synthetic-recovery-${++keys}`;
      sandbox.hcPost = async (op, body) => {
        posts.push({...body});
        const code = posts.length === 1 ? "outcome_unknown" : "copy_not_allowed";
        throw Object.assign(new Error(code), {code});
      };
      sandbox.api = async (route, params) => {
        if (params.part === "selective-plan") return {items: [{fact_id: 12, available: true, quote: "合成の用件",
          destinations: [{purpose: "carryover", allowed: true, ranges: [[0, 5]],
            targets: [{target_id: 41, target_version: 6, label: "次回確認", fields: [{field: "body", label: "本文"}]}]}]}]};
        const {operation_id} = posts[0];
        assert.equal(params.part, promise ? "promises" : "selective-receipt");
        if (!promise) assert.equal(params.operation_id, operation_id);
        checks++;
        if (checks === 1) throw new Error("合成の通信失敗");
        if (checks === 2) return promise ? {items: []} : {found: false, status: "unknown", operation_id, record: null};
        if (promise) return {items: [{operation_id, target_kind: "carryover", target_id: 301}]};
        if (checks === 3) return {found: true, status: "saved", operation_id, record: {operation_id: "other", status: "saved"}};
        return {found: true, status: "saved", operation_id, record: {operation_id, use_id: 65, status: "saved"}};
      };
      const options = {patient: 7, visit: VISIT, guard: () => true, onSaved: rec => outcomes.push(rec)};
      const panel = promise ? sandbox.pharmacyTranscriptPromisePanel({...options, fact: {fact_id: 12}})
        : sandbox.pharmacyTranscriptSelectiveReusePanel({...options, factIds: [12]}).panel;
      document.body.append(panel);
      await settle();
      const submit = button(panel, promise ? "既存の用件として登録" : "次回確認へ個別保存");
      const input = panel.querySelector("textarea");
      input.value = "合成の追記";
      const verify = () => button(panel, "保存結果を確認する").onclick();
      await submit.onclick();
      assert.ok(submit.disabled && input.disabled);
      if (!promise) assert.ok(button(panel, "次回確認は見送る").disabled);
      await submit.onclick();
      assert.equal(keys, 1);
      await verify();
      assert.equal(button(panel, "同じ内容を再送する"), null, "照会失敗は未保存を意味しない");
      await verify();
      const retry = button(panel, "同じ内容を再送する");
      await retry.onclick();
      assert.equal(posts.length, 2);
      assert.deepEqual(posts[1], posts[0]);
      assert.match(content(panel), /結果が分かりません/);
      assert.doesNotMatch(content(panel), /できませんでした/);
      assert.ok(submit.disabled && input.disabled);
      if (!promise) {
        await verify();
        assert.equal(outcomes.length, 0, "別の操作の控えで完了にしない");
      }
      await verify();
      assert.deepEqual(outcomes.map(rec => rec.operation_id), [posts[0].operation_id]);
      assert.ok(!submit.disabled && !input.disabled);
      await retry.onclick();
      assert.equal(posts.length, 2, "結果確認済みの再送を受け付けない");
      panel.remove();
    }
  } finally {
    restoreGlobals(saved);
  }
}

// 保存先の番号と版は応答のものだけを使い、下書きが複数あれば職員が選ぶ。
async function checkSelectiveReuseTargetsAreChosenNotGuessed() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [];
  try {
    const fields = [{field: "guidance", label: "指導の内容"}, {field: "adherence", label: "服薬状況"}];
    const record = {purpose: "record", allowed: true, ranges: [[0, 5]], targets: [
      {target_id: 88, target_version: 4, label: "この訪問の記録の下書き", fields},
      {target_id: 90, target_version: 1, label: "この訪問の記録の下書き", fields}]};
    sandbox.api = async () => ({patient_id: 7, visit_id: 41, items: [
      {fact_id: 12, available: true, quote: "合成薬AAを朝食後に継続します。", risk_flags: [],
        destinations: [record, {purpose: "plan", allowed: true, ranges: [[0, 5]], targets: []}]},
      {fact_id: 13, available: true, quote: "合成薬BBを夕食後に継続します。", risk_flags: [], destinations: [record]},
    ]});
    sandbox.hcPost = async (op, body) => {
      posts.push({...body});
      return {record: {use_id: 60, status: "saved", target_id: body.target_id, target_version: body.target_version + 1}};
    };
    const {panel} = sandbox.pharmacyTranscriptSelectiveReusePanel({patient: 7, visit: VISIT, factIds: [12, 13], guard: () => true});
    document.body.append(panel);
    await settle();
    assert.match(content(panel), /保存先の下書きがありません/);
    assert.equal(findAll(panel, node => node.tagName === "input" && ["target_id", "target_version"].includes(node.name)).length, 0);
    const selects = name => findAll(panel, node => node.tagName === "select" && node.name === name);
    const saves = () => findAll(panel, node => node.tagName === "button" && /へ個別保存$/.test(node.textContent));
    assert.equal(saves().length, 2, "a destination without a draft offers no saving");
    assert.match(content(selects("target_id")[0]), /番号 88[\s\S]*番号 90/, "drafts of the same name are told apart");
    await saves()[0].onclick();
    assert.equal(posts.length, 0, "nothing is sent until a draft is chosen");
    assert.match(content(panel), /保存先と保存先の欄を選んでください/);
    for (const select of selects("target_id")) select.value = "88";
    for (const select of selects("field")) select.value = "guidance";
    await saves()[0].onclick();
    await saves()[1].onclick();
    assert.deepEqual(posts.map(post => [post.fact_id, post.target_id, post.target_version, post.field]),
      [[12, 88, 4, "guidance"], [13, 88, 5, "guidance"]], "the next save to the same draft uses its new version");
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

// 元の訪問が決まらない画面では追加の欄を出さず、結果が分からない保存を「できなかった」と言い切らない。
async function checkQuestionNeedsAVisitAndUnknownOutcomeIsNotAFailure() {
  ensureLoaded();
  const saved = saveGlobals();
  try {
    sandbox.api = async () => ({patient_id: 7, items: []});
    const none = sandbox.pharmacyTranscriptNextQuestionsPanel({patient: 7}).panel;
    document.body.append(none);
    await settle();
    assert.equal(button(none, "質問を追加"), null);
    assert.match(content(none), /「訪問を始める」から開くと、ここで追加できます/);
    none.remove();
    sandbox.hcPost = async () => {throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});};
    const {panel} = sandbox.pharmacyTranscriptNextQuestionsPanel({patient: 7, targetVisit: TARGET_VISIT});
    document.body.append(panel);
    await settle();
    findAll(panel, node => node.name === "question_summary")[0].value = "合成の質問";
    await button(panel, "質問を追加").onclick();
    assert.match(content(panel), /保存できたか確認できません/);
    assert.doesNotMatch(content(panel), /保存できませんでした/);
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

async function checkReconfirmationPanelShowsBothReasonsAndExpirySafety() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [];
  try {
    sandbox.api = async () => ({
      patient_id: 7,
      visit_id: 41,
      audio_id: 5,
      audio_retention_expired: true,
      invalidates_confirmed_facts: false,
      excluded_view_only_count: 2,
      items: [{
        segment_n: 0,
        target_kind: "record",
        target_id: 88,
        target_field: "adherence",
        target_version: 2,
        handling_mode: "confirmed_correction",
        handling_label: "確定済み：自動上書きせず訂正経路で再確認",
        reasons: ["prescription_changed", "transcript_corrected"],
        reason_labels: ["関連する処方が変更されました", "会話の文字が訂正されました"],
        queue_status: "pending",
      }],
    });
    sandbox.hcPost = async (op, body) => {
      posts.push({op, body: {...body}});
      return {record: {reconfirm_id: 7, status: body.status}};
    };

    const {panel} = sandbox.pharmacyTranscriptReconfirmationPanel({
      patient: 7, visit: VISIT, audioId: 5, guard: () => true,
    });
    document.body.append(panel);
    await settle();

    const text = content(panel);
    assert.match(text, /通常の音声保存期限が過ぎています。確定済みの記録・事実は否定されません/);
    assert.match(text, /表示しただけの箇所（2件）は対象外です/);
    assert.match(text, /確定済み：自動上書きせず訂正経路で再確認/);
    assert.match(text, /関連する処方が変更されました/);
    assert.match(text, /会話の文字が訂正されました/);

    await button(panel, "確認済みにする").onclick();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "pharmacy/transcript-followup.reconfirm");
    assert.equal(posts[0].body.status, "resolved");
    assert.deepEqual(posts[0].body.reasons, ["prescription_changed", "transcript_corrected"]);
    assert.match(content(panel), /確認済みとして記録しました/);
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

const CONTACT_FOUND = {
  question_id: 301,
  auto_closed: false,
  candidates: [{source_kind: "contact_log", source_id: 9, matched_terms: ["合成薬BB"], record: {
    contacted_at: "2026-12-11T13:00", recipient_name: "合成 家族", channel_label: "電話", direction_label: "相手から",
    result_label: "返事があった", actor_name: "合成 職員", memo: "合成薬BBは3本残っています",
  }}],
  checked: {source_kind: "contact_log", since: "2026-12-10", count: 2, omitted: false},
  unchecked: ["mcs_reply", "rx_change"],
};

async function openDetails(root, label) {
  const details = findAll(root, node => node.tagName === "details")
    .find(node => label.test(content(node.querySelector("summary"))));
  assert.ok(details, `${label} is shown`);
  details.open = true;
  await details.ontoggle();
  await settle();
  return details;
}

// 2回の訪問から登録した同じ質問。確認方法・理由・対象の訪問・メモは、それぞれ違う。
const MEMBER = {drug_name: "合成薬BB", storage_location: "冷蔵庫", question_summary: "合成薬BBの残数を確認", state: "open",
  state_label: "未確認", fact_id: null, target_visit_id: null, target_visit_date: "", resolution_note: ""};
const MEMBERS = [
  {...MEMBER, question_id: 301, source_visit_id: 41, source_visit_date: "2026-12-10", method: "physical",
    method_label: "現物を確認", reason: "薬箱が見つからない", target_visit_id: 42, target_visit_date: "2026-12-24"},
  {...MEMBER, question_id: 300, source_visit_id: 40, source_visit_date: "2026-11-26", method: "phone_ok",
    method_label: "電話で確認可", reason: "家族が不在", state: "partial", state_label: "一部回答", resolution_note: "本数だけ確認"},
];
const groupOf = members => ({...members[0], topic_key: "topic-bb", merged_question_ids: members.map(row => row.question_id),
  source_visit_ids: [...new Set(members.map(row => row.source_visit_id))]});

async function withQuestions(check, {members = MEMBERS} = {}) {
  ensureLoaded();
  const saved = saveGlobals();
  const h = {members, reads: [], posts: [], extra: [], live: true, answers: {}};
  try {
    let key = 0;
    sandbox.newRequestKey = () => `synthetic-op-question-${++key}`;
    sandbox.api = async (route, params) => {
      h.reads.push({...params});
      if (h.answers[params.part]) return h.answers[params.part](params);
      if (params.part === "question-members") return {items: h.members};
      return {patient_id: 7, items: [...(h.members.length ? [groupOf(h.members)] : []), ...h.extra]};
    };
    sandbox.hcPost = async (op, body) => {
      h.posts.push(body);
      if (h.save) return h.save(body);
      return {record: {question_id: 400, state: body.state, superseded_ids: body.supersedes_ids || [body.supersedes]}};
    };
    h.panel = sandbox.pharmacyTranscriptNextQuestionsPanel({
      patient: 7, visit: VISIT, targetVisit: TARGET_VISIT, guard: () => h.live,
    }).panel;
    document.body.append(h.panel);
    await settle();
    h.press = async label => {await button(h.panel, label).onclick(); await settle();};
    h.choose = (index, checked) => {
      const box = findAll(h.panel, node => node.tagName === "input" && node.type === "checkbox")[index];
      box.checked = checked;
      box.onchange();
    };
    h.note = () => find(h.panel, node => node.name === "resolution_note");
    h.write = text => {h.note().value = text; h.note().oninput();};
    h.parts = () => h.reads.map(read => read.part);
    await check(h);
    h.panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}
const versionConflict = () => {throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});};

async function checkGroupedQuestionRecordsOnlyTheShownOne() {
  await withQuestions(async h => {
    assert.match(content(h.panel), /同じ質問 2件・元訪問2回/);
    assert.match(content(h.panel), /記録の対象：この1件（元訪問 2026-12-10/);
    assert.deepEqual(h.parts(), ["questions"], "details are not read before they are opened");
    for (const [label, state] of [["回答済みを記録", "answered"], ["一部回答を記録", "partial"], ["次回へ持越す", "carried_over"]]) {
      await h.press(label);
      const body = h.posts.at(-1);
      assert.deepEqual([body.state, body.supersedes, body.supersedes_ids], [state, 301, undefined]);
      assert.match(content(h.panel), /として1件を記録しました/);
    }
  });
}

async function checkGroupedQuestionBreakdownAndChoice() {
  await withQuestions(async h => {
    const details = await openDetails(h.panel, /同じ質問 2件/);
    assert.deepEqual(h.reads.at(-1), {part: "question-members", patient: 7, target_visit: 42, record_id: 301});
    const text = content(details);
    for (const own of [/2026-12-10 ・ 現物を確認 ・ 未確認/, /理由：薬箱が見つからない/, /対象の訪問：2026-12-24/,
      /2026-11-26 ・ 電話で確認可 ・ 一部回答/, /理由：家族が不在/, /対象の訪問：指定なし/, /前回のメモ：本数だけ確認/]) assert.match(text, own);
    const boxes = findAll(details, node => node.type === "checkbox");
    assert.deepEqual(boxes.map(box => Boolean(box.checked)), [true, false], "the others are never chosen in advance");
    assert.equal(h.posts.length, 0);

    h.choose(1, true);
    assert.match(content(h.panel), /記録の対象：選択した2件/);
    h.choose(0, false);
    assert.match(content(h.panel), /記録の対象：この1件（元訪問 2026-11-26/);
    assert.equal(h.note().value, "本数だけ確認", "the note belongs to the chosen question");
    await h.press("一部回答を記録");
    assert.deepEqual([h.posts[0].supersedes, h.posts[0].source_visit_id, h.posts[0].method, h.posts[0].reason, h.posts[0].supersedes_ids],
      [300, 40, "phone_ok", "家族が不在", undefined]);

    await openDetails(h.panel, /同じ質問 2件/);
    h.choose(0, false);
    assert.match(content(h.panel), /記録の対象を選んでください/);
    assert.ok(button(h.panel, "回答済みを記録").disabled);
    h.choose(0, true);
    h.choose(1, true);
    h.write("両方を確認");
    await h.press("回答済みを記録");
    assert.deepEqual([h.posts[1].supersedes, h.posts[1].supersedes_ids, h.posts[1].resolution_note], [301, [301, 300], "両方を確認"]);
    assert.match(content(h.panel), /回答済みとして2件を記録しました/);
  });
}

async function checkGroupedQuestionConflictKeepsTheNoteForAnotherChoice() {
  await withQuestions(async h => {
    await openDetails(h.panel, /同じ質問 2件/);
    h.choose(1, true);
    h.note().value = "未保存のメモ";
    h.save = versionConflict;
    // 別の担当が代表の質問を先に更新し、代表の番号が変わる。
    h.members = [{...MEMBERS[0], question_id: 305, state: "partial", state_label: "一部回答"}, MEMBERS[1]];
    await h.press("回答済みを記録");
    assert.equal(h.posts.length, 1, "nothing is sent again by itself");
    assert.match(content(h.panel), /記録していません。ほかの操作で質問が更新されたため、最新の内容を読み直しました。記録の対象を選び直してください/);
    assert.equal(h.note().value, "未保存のメモ");
    assert.deepEqual(h.reads.at(-1), {part: "question-members", patient: 7, target_visit: 42, record_id: 305});
    assert.ok(button(h.panel, "回答済みを記録").disabled);
    assert.match(content(h.panel), /記録の対象を選んでください/);
    h.choose(0, true);
    assert.match(content(h.panel), /記録の対象：この1件/);
    h.members = [];
    await h.press("回答済みを記録");
    assert.match(content(h.panel), /記録していないメモ：未保存のメモ/);
  });
  await withQuestions(async h => {
    h.write("書きかけ");
    h.write("");
    h.save = versionConflict;
    h.members = [];
    await h.press("回答済みを記録");
    assert.doesNotMatch(content(h.panel), /記録していないメモ/, "an emptied note is not a note to keep");
  });
  await withQuestions(async h => {
    h.write("301だけのメモ");
    h.save = versionConflict;
    h.members = [MEMBERS[1]];
    await h.press("回答済みを記録");
    assert.equal(h.note().value, "301だけのメモ");
    for (const label of ["回答済みを記録", "一部回答を記録", "次回へ持越す"]) {
      assert.ok(button(h.panel, label).disabled);
      await h.press(label);
    }
    assert.equal(h.posts.length, 1, "残った別の質問へ自動でメモを付けない");
    await h.press("この質問を選ぶ");
    h.save = null;
    h.write("300について確認");
    await h.press("一部回答を記録");
    assert.deepEqual([h.posts[1].supersedes, h.posts[1].resolution_note], [300, "300について確認"]);
  });
}

// 読み直した後も競合が続くとき、開き直しは1回で止め、選び直しは人に任せる。
async function checkRepeatedQuestionConflictStopsAfterOneReopening() {
  const answers = {
    "競合": versionConflict,
    "件数不足": () => ({items: [MEMBERS[0]]}),
    "代表なし": () => ({items: MEMBERS.map(row => ({...row, question_id: row.question_id + 90}))}),
    "別の行に入替": () => ({items: [MEMBERS[0], {...MEMBERS[1], question_id: 299}]}),
  };
  for (const [name, answer] of Object.entries(answers)) {
    for (const refused of [true, false]) await withQuestions(async h => {
      h.answers["question-members"] = params => {
        if (h.reads.length > 12) h.live = false;  // 止まらない不具合でも、試験は終わらせる
        return answer(params);
      };
      h.write("未保存のメモ");
      h.save = versionConflict;
      if (refused) await h.press("回答済みを記録");
      else await openDetails(h.panel, /同じ質問 2件/);
      for (let i = 0; i < 12; i++) await settle();
      assert.deepEqual(h.parts(), ["questions", ...(refused ? ["questions"] : []), "question-members", "questions"], name);
      assert.equal(h.posts.length, refused ? 1 : 0, `${name}: nothing is sent again by itself`);
      assert.equal(h.note().value, "未保存のメモ", name);
      assert.match(content(h.panel), /最新の内容を読み直しました。記録の対象を選び直してください/, name);
      assert.equal(/記録していません。ほかの操作で/.test(content(h.panel)), refused, `${name}: a refused record is still said to be unsaved`);

      // 競合が収まれば、手動で開き直して選び、残したメモで記録できる。
      delete h.answers["question-members"];
      h.save = null;
      await openDetails(h.panel, /同じ質問 2件/);
      h.choose(0, true);
      h.choose(1, true);
      await h.press("回答済みを記録");
      assert.deepEqual([h.posts.at(-1).supersedes_ids, h.posts.at(-1).resolution_note], [[301, 300], "未保存のメモ"], name);
    });
  }
}

async function checkQuestionWithUnknownOutcomeIsCheckedBeforeResending() {
  for (const code of ["version_conflict", "visit_cancelled"]) for (const saved of [false, true]) await withQuestions(async h => {
    h.write("最初の質問のメモ");
    h.save = () => {throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});};
    await h.press("回答済みを記録");
    h.answers["question-receipt"] = params => ({operation_id: params.operation_id, record: null});
    await h.press("保存結果を確認する");
    // 取消済みの元訪問の質問も、未確認の一覧と内訳には残る。
    if (code === "version_conflict") h.members = [MEMBERS[1]];
    h.save = () => {throw Object.assign(new Error("合成の拒否"), {code});};
    await h.press("同じ内容を再送する");
    assert.deepEqual(h.posts[1], h.posts[0]);
    assert.equal(h.note().disabled, true, "再送の拒否だけでは最初の結果が分からない");
    h.answers["question-receipt"] = () => ({operation_id: "wrong", record: null});
    await h.press("保存結果を確認する");
    assert.equal(h.note().disabled, true, "別の操作番号では解除しない");
    h.answers["question-receipt"] = params => ({operation_id: params.operation_id,
      record: saved ? {question_id: 402, state: "answered", superseded_ids: [301]} : null});
    await h.press("保存結果を確認する");
    assert.equal(!!button(h.panel, "同じ内容を再送する"), false);
    assert.equal(h.posts.length, 2);
    if (saved) return assert.match(content(h.panel), /回答済みとして1件を記録しました/);
    assert.match(content(h.panel), /記録していません。.*選び直してください/);
    assert.equal(h.note().value, "最初の質問のメモ");
    assert.ok(!h.note().disabled && button(h.panel, "回答済みを記録").disabled);
    if (code === "visit_cancelled") {
      assert.match(content(h.panel), /訪問が取り消されました/);
      assert.equal(h.parts().at(-1), "question-members");
      h.choose(1, true);
    } else await h.press("この質問を選ぶ");
    assert.equal(button(h.panel, "回答済みを記録").disabled, false);
    h.save = null;
    await h.press("回答済みを記録");
    const next = h.posts[2];
    assert.notEqual(next.operation_id, h.posts[0].operation_id);
    assert.deepEqual([next.supersedes, next.supersedes_ids, next.source_visit_id, next.resolution_note],
      [300, undefined, 40, "最初の質問のメモ"]);
  });
  await withQuestions(async h => {
    h.save = () => {throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});};
    await h.press("回答済みを記録");
    const first = {...h.posts[0]};
    assert.match(content(h.panel), /記録結果が分かりません/);
    assert.ok(button(h.panel, "回答済みを記録").disabled);
    h.answers["question-receipt"] = params => ({operation_id: params.operation_id, record: null});
    await h.press("保存結果を確認する");
    assert.equal(h.posts.length, 1, "checking does not write");
    h.save = null;
    h.extra = [{...MEMBER, question_id: 310, source_visit_id: 41, method: "patient", question_summary: "別の合成の質問"}];
    await h.press("同じ内容を再送する");
    assert.deepEqual({...h.posts[1]}, first, "the same operation is sent again");
    assert.match(content(h.panel), /回答済みとして1件を記録しました/);

    // 結果の確認が残る質問は、別の質問を記録して一覧を読み直しても消えない。
    h.save = () => {throw Object.assign(new Error("合成の不明"), {code: "outcome_unknown"});};
    await h.press("一部回答を記録");
    h.save = null;
    const other = findAll(h.panel, node => node.tagName === "button" && content(node) === "回答済みを記録").at(-1);
    await other.onclick();
    await settle();
    assert.equal(h.posts.at(-1).supersedes, 310);
    assert.ok(button(h.panel, "保存結果を確認する"));
    h.answers["question-receipt"] = params => ({operation_id: params.operation_id,
      record: {question_id: 401, state: "partial", superseded_ids: [301]}});
    await h.press("保存結果を確認する");
    assert.match(content(h.panel), /一部回答として1件を記録しました/);
  });
}

async function checkQuestionEvidenceStatesAndLateAnswers() {
  await withQuestions(async h => {
    h.answers["question-evidence"] = () => ({...CONTACT_FOUND, question_id: 300});
    await openDetails(h.panel, /関連する連絡記録（未照合）/);
    assert.doesNotMatch(content(h.panel), /候補あり/);
    assert.match(content(h.panel), /質問が更新された/);
    assert.equal(h.posts.length, 0);
  });
  await withQuestions(async h => {
    h.answers["question-evidence"] = () => ({...CONTACT_FOUND, candidates: []});
    await openDetails(h.panel, /関連する連絡記録（未照合）/);
    assert.deepEqual(h.reads.at(-1), {part: "question-evidence", patient: 7, target_visit: 42, record_id: 301});
    assert.match(content(h.panel), /関連する連絡記録（候補なし）/);
    assert.match(content(h.panel), /2026-12-10以降の連絡記録2件を照合しました。MCSの返信と処方の変更は照合していません/);
    assert.doesNotMatch(content(h.panel), /対応なし|対応がありません/);
    assert.equal(h.posts.length, 0);
  });
  await withQuestions(async h => {
    h.answers["question-evidence"] = () => ({...CONTACT_FOUND, candidates: [], checked: {...CONTACT_FOUND.checked, omitted: true}});
    await openDetails(h.panel, /関連する連絡記録/);
    assert.match(content(h.panel), /関連する連絡記録（一部だけ照合・候補なし）/);
  });
  await withQuestions(async h => {
    h.answers["question-evidence"] = async () => {throw new Error("合成の失敗");};
    const details = await openDetails(h.panel, /関連する連絡記録/);
    assert.match(content(details), /未照合/);
    assert.match(content(details), /連絡記録を読み込めませんでした/);
    h.answers["question-evidence"] = () => CONTACT_FOUND;
    await button(details, "もう一度読み込む").onclick();
    await settle();
    for (const shown of [/2026-12-11 13:00/, /合成 家族/, /合成薬BBは3本残っています/]) assert.match(content(details), shown);
  });
  // 職員・患者を切り替えた後に届いた内訳と候補は表示しない。
  await withQuestions(async h => {
    const finish = {};
    for (const part of ["question-members", "question-evidence"]) {
      h.answers[part] = () => new Promise(resolve => {finish[part] = resolve;});
    }
    const opened = [/同じ質問 2件/, /関連する連絡記録/].map(label => {
      const details = findAll(h.panel, node => node.tagName === "details").find(node => label.test(content(node.querySelector("summary"))));
      details.open = true;
      return details.ontoggle();
    });
    h.live = false;
    finish["question-members"]({items: MEMBERS});
    finish["question-evidence"](CONTACT_FOUND);
    await Promise.all(opened);
    await settle();
    assert.doesNotMatch(content(h.panel), /家族が不在|3本残っています/);
  });
}

async function checkNextQuestionsPanelManualResolutionWithoutAutoClose() {
  ensureLoaded();
  const saved = saveGlobals();
  const posts = [];
  try {
    sandbox.api = async (route, params) => params.part === "question-evidence" ? CONTACT_FOUND : ({
      patient_id: 7,
      target_visit_id: 42,
      recording_refused: true,
      manual_entry_available: true,
      items: [{
        question_id: 301,
        patient_id: 7,
        source_visit_id: 41,
        source_visit_date: "2026-12-10",
        method: "physical",
        method_label: "現物を確認",
        drug_name: "合成薬BB",
        storage_location: "冷蔵庫",
        question_summary: "合成薬BBの残数を確認",
        reason: "前回家族不在",
        state: "candidate_resolved",
        state_label: "解決候補あり（要確認）",
        audio_expired: true,
      }],
    });
    sandbox.hcPost = async (op, body) => {
      posts.push({op, body: {...body}});
      return {record: {question_id: 302, state: body.state}};
    };

    const {panel} = sandbox.pharmacyTranscriptNextQuestionsPanel({
      patient: 7, visit: VISIT, targetVisit: TARGET_VISIT, guard: () => true,
    });
    document.body.append(panel);
    await settle();

    const text = content(panel);
    assert.match(text, /過去録音の保存期限切れや今回訪問の録音拒否があっても、手入力で回答・一部回答・持越しを記録できます/);
    assert.match(text, /現物を確認/);
    assert.match(text, /関連する連絡記録（未照合）/);
    await openDetails(panel, /関連する連絡記録/);
    assert.match(content(panel), /関連する連絡記録（候補あり 1件）/);
    assert.match(text, /合成薬BBの残数を確認/);

    const note = find(panel, node => node.tagName === "input" && node.name === "resolution_note");
    note.value = "冷蔵庫で3本確認済み";
    await button(panel, "一部回答を記録").onclick();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].op, "pharmacy/transcript-followup.question");
    assert.equal(posts[0].body.state, "partial");
    assert.equal(posts[0].body.supersedes, 301);
    assert.equal(posts[0].body.resolution_note, "冷蔵庫で3本確認済み");

    // 手入力追加フォーム（fact_id なしでも追加可能）
    panel.querySelector('[name="question_summary"]').value = "朝薬のシート残数を確認";
    await button(panel, "質問を追加").onclick();
    assert.equal(posts.length, 2);
    assert.equal(posts[1].body.state, "open");
    assert.equal(posts[1].body.question_summary, "朝薬のシート残数を確認");
    assert.deepEqual(storageUses, [], "browser storage must not be used");
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

async function checkQuestionListIsReadAgainAfterRecording() {
  ensureLoaded();
  const saved = saveGlobals();
  try {
    const question = (id, summary, state = "open") => ({
      question_id: id, patient_id: 7, source_visit_id: 41, method: "physical", state, question_summary: summary,
    });
    let items = [question(301, "合成の質問1"), question(302, "合成の質問2")];
    const posts = [];
    sandbox.api = async () => ({patient_id: 7, target_visit_id: 42, items});
    sandbox.hcPost = async (op, body) => {
      posts.push({...body});
      items = body.state === "partial" ? [question(303, "合成の質問1", "partial"), items[1]] : [items[1]];
      return {record: {question_id: 303, state: body.state}};
    };
    const {panel} = sandbox.pharmacyTranscriptNextQuestionsPanel({
      patient: 7, visit: VISIT, targetVisit: TARGET_VISIT, guard: () => true,
    });
    document.body.append(panel);
    await settle();
    const notes = () => panel.querySelectorAll('[name="resolution_note"]');
    notes()[1].value = "まだ記録していないメモ";
    notes()[1].oninput();
    await button(panel, "一部回答を記録").onclick();
    await settle();
    assert.equal(notes()[1].value, "まだ記録していないメモ", "a note typed for another question stays");
    assert.ok(!button(panel, "回答済みを記録").disabled, "a partly answered question can be answered next");
    await button(panel, "回答済みを記録").onclick();
    await settle();
    assert.deepEqual(posts.map(post => [post.state, post.supersedes]), [["partial", 301], ["answered", 303]]);
    assert.doesNotMatch(content(panel), /合成の質問1/);
    assert.match(content(panel), /として記録しました/);
    panel.remove();
  } finally {
    restoreGlobals(saved);
  }
}

module.exports = [
  whenPharmacy(collected("va44_promise_panel", checkPromisePanelHearsayDedupeAndUnknownRecovery)),
  whenPharmacy(collected("va44_promise_target_number", checkPromiseTargetNumberIsNotCarriedToAnotherKind)),
  whenPharmacy(collected("va44_promise_task_summary", checkPromiseTaskSummaryKeepsTheDraftAndChecksBeforeSending)),
  whenPharmacy(collected("va45_selective_reuse_panel", checkSelectiveReusePanelNoBulkAndIndividualOps)),
  whenPharmacy(collected("va44_va45_retry_receipt", checkFollowupRetryKeepsTheOriginalOperation)),
  whenPharmacy(collected("va45_selective_reuse_targets", checkSelectiveReuseTargetsAreChosenNotGuessed)),
  whenPharmacy(collected("va47_question_needs_a_visit", checkQuestionNeedsAVisitAndUnknownOutcomeIsNotAFailure)),
  whenPharmacy(collected("va46_reconfirmation_panel", checkReconfirmationPanelShowsBothReasonsAndExpirySafety)),
  whenPharmacy(collected("va47_next_questions_panel", checkNextQuestionsPanelManualResolutionWithoutAutoClose)),
  whenPharmacy(collected("va47_questions_read_again_after_recording", checkQuestionListIsReadAgainAfterRecording)),
  whenPharmacy(collected("va47_group_records_the_shown_one", checkGroupedQuestionRecordsOnlyTheShownOne)),
  whenPharmacy(collected("va47_group_breakdown_and_choice", checkGroupedQuestionBreakdownAndChoice)),
  whenPharmacy(collected("va47_group_conflict_keeps_note", checkGroupedQuestionConflictKeepsTheNoteForAnotherChoice)),
  whenPharmacy(collected("va47_repeated_conflict_stops", checkRepeatedQuestionConflictStopsAfterOneReopening)),
  whenPharmacy(collected("va47_unknown_outcome_same_operation", checkQuestionWithUnknownOutcomeIsCheckedBeforeResending)),
  whenPharmacy(collected("va47_evidence_states", checkQuestionEvidenceStatesAndLateAnswers)),
];
