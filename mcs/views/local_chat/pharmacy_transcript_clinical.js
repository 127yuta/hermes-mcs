"use strict";
// 訪問会話の文字起こしに対する使い道分離（VA40）・異なる申告並列比較（VA41）・
// 残薬申告と訪問日以前の処方・現認の分離対比（VA42）・夜間頓用時系列照合（VA43）パネル。
// ui_kit.js と既存 CSS トークン・単方向依存のみで組み立て、ブラウザストレージを使わない。

const TRANSCRIPT_CLAIM_DECISIONS = {
  different_claim: "異なる申告として併記",
  same_event: "同一の出来事として扱う",
  separate_event: "別の出来事として分ける",
  deferred: "判断を保留する",
};

const TRANSCRIPT_NIGHT_CATEGORIES = {
  order: "指示",
  preparation: "準備・持参",
  usage_report: "実使用報告",
  symptom: "症状",
  evaluation: "使用後の変化・評価",
};

const TRANSCRIPT_NIGHT_LINK_STATES = {
  linked: "リンク済",
  repost: "再掲（回数外）",
  deferred: "同一回不明・保留",
  unlinked: "未リンク",
};

const TRANSCRIPT_TIME_CERTAINTY = {
  exact: "時刻確定",
  approximate: "おおよそ",
  unknown: "時刻不明",
};

const TRANSCRIPT_AMBIGUITY_LABELS = {
  edition_unavailable: "当時の版を確認できない処方があります",
  strength_unconfirmed: "申告と処方の規格が一致するか確認してください",
  no_matching_prescription: "訪問日以前に交付された処方に該当候補が見つかりません",
  same_drug_different_strength: "同薬の別規格が複数あり特定できません",
  multiple_candidates: "該当候補が複数あります",
  one_pack: "一包化のため個別の錠数・薬剤を特定できません",
  mixing: "混合・粉砕等のため個別残数を特定できません",
  prn: "頓用薬のため残数・使用回数を個別に現物確認してください",
  pack_unit_unconvertible: "包数の申告は錠数・日数へ逆算しません",
  old_bag_or_reserve: "旧袋・予備薬が含まれる可能性があります",
  family_managed: "家族管理分のため保管場所と現物を確認してください",
  storage_unconfirmed: "保管場所が未確認です",
};

const TRANSCRIPT_RESIDUAL_STATE_LABELS = {
  none: "残薬なし",
  unchecked: "未確認",
  present: "残薬あり",
};

const _TC_PEOPLE = {patient: "本人", family: "家族", staff: "職員", other: "その他", unknown: "不明"};
const _TC_KINDS = {statement: "発言", observation: "観察", plan: "今後の予定", assessment: "専門職の評価"};
const _TC_CERTAINTY = {direct: "直接確認", reported: "伝聞", unknown: "不明"};
const _TC_USES = {
  record: "訪問記録",
  profile: "患者情報",
  carryover: "次回確認",
  schedule: "訪問予定の見直し",
  dispensing: "調剤の見直し",
  plan: "計画書",
  doctor: "医師への報告",
  care_manager: "ケアマネへの報告",
  organize: "整理候補の作成",
};
const _TC_ANON_SPEAKER_RE = /^(?:s0*[1-9][0-9]*|speaker[\s_\-]*0*[1-9][0-9]*|spk[\s_\-]*0*[1-9][0-9]*|話者[\s_\-]*(?:[0-9a-zA-Z]+|[①-⑳])|仮話者[\s_\-]*[0-9a-zA-Z]*|不明話者|overlap|unknown)$/i;

let _tcOpCounter = 0;
function _tcOperationId(prefix) {
  if (typeof newRequestKey === "function") {
    const key = newRequestKey();
    if (key) return (prefix + "-" + key).slice(0, 80);
  }
  _tcOpCounter += 1;
  return `${prefix}-${Date.now()}-${_tcOpCounter}`.slice(0, 80);
}

function _tcWhoLabel(row, roleKey, nameKey) {
  const base = _TC_PEOPLE[row?.[roleKey]] || "不明";
  const name = (row?.[nameKey] || "").trim();
  return name ? `${base}（${name}）` : base;
}

function _tcSelect(name, labelText, choices, initialValue = "") {
  const select = el("select", null, "", {name});
  for (const [value, text] of Object.entries(choices)) {
    const opt = el("option", text, "", {value});
    if (value === initialValue) opt.selected = true;
    select.append(opt);
  }
  select.value = initialValue in choices ? initialValue : Object.keys(choices)[0] || "";
  return el("label", null, "hc-field", el("span", labelText), select);
}

function _tcInput(name, labelText, {type = "text", value = "", maxLength = null, placeholder = ""} = {}) {
  const attrs = {name, type, value, autocomplete: "off"};
  if (maxLength != null) attrs.maxLength = maxLength;
  if (placeholder) attrs.placeholder = placeholder;
  return el("label", null, "hc-field", el("span", labelText), el("input", null, "", attrs));
}

function _tcPost(op, body, options = {}) {
  if (typeof options.post === "function") return options.post(op, body);
  if (typeof hcPost === "function") return hcPost(op, body, {quiet: true});
  return Promise.reject(new Error("保存経路が接続されていません。"));
}

// ---- VA40 (#1699): 発言から希望/家族報告/予定の分離・使い道振り分けパネル ----

function transcriptUsageContextPanel(context, options = {}) {
  const guard = typeof options.guard === "function" ? options.guard : () => true;
  const clinical = Boolean(context?.clinical_actor);
  const allowedKinds = Array.isArray(context?.allowed_kinds) && context.allowed_kinds.length
    ? context.allowed_kinds
    : Object.keys(_TC_KINDS).filter(k => clinical || k !== "assessment");
  const allowedPurposes = Array.isArray(context?.allowed_purposes) && context.allowed_purposes.length
    ? context.allowed_purposes
    : Object.keys(_TC_USES).filter(p => clinical || !["plan", "doctor", "care_manager", "organize"].includes(p));

  const form = el("form", null, "visit-task-form hearing-work transcript-usage-panel");
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const intro = el(
    "p",
    "未確認の日付や伝聞区分は空欄・不明のままにできます。録音時刻は服薬時刻や発生日に流用せず、保存だけで担当者や状態は変更しません。",
    "hc-quiet",
  );
  const metaChips = el("div", null, "chips",
    chip("文字起こし出典", "info"),
    context?.is_corrected ? chip("訂正版", "planned") : chip("認識原文", "muted"),
    context?.has_gap ? chip("録音欠落区間あり", "warn") : null,
  );
  const list = el("div", null, "hearing-selections");
  const itemCards = [];

  for (const [index, item] of (context?.items || []).entries()) {
    const fs = el("fieldset", null, "hc-field hearing-selection");
    fs.append(el("legend", `${index + 1}件目 ・ 範囲 ${item.start}〜${item.end}`));
    fs.append(el("p", item.quote || "", "hc-memo-old"));

    if (item.has_existing_overlap && Array.isArray(item.existing_overlaps) && item.existing_overlaps.length) {
      const dupText = item.existing_overlaps.some(o => o.exact_duplicate)
        ? "同一範囲・同一分類の聞き取りがすでに保存されています（再送しても1件のまま保ちます）。"
        : `既存の聞き取り（記録 ${item.existing_overlaps.map(o => o.fact_id).join("・")}）と範囲が重なります。`;
      fs.append(el("p", null, "hc-caution", chip("重複確認", "warn"), " ", dupText));
    }

    const kindChoices = Object.fromEntries(allowedKinds.filter(k => k in _TC_KINDS).map(k => [k, _TC_KINDS[k]]));
    const speaker = _tcSelect("speaker", "誰の発言か", _TC_PEOPLE, item.speaker || "unknown");
    const speakerName = _tcInput("speaker_name", "話者の続柄・呼び名（任意）", {
      value: item.speaker_name || "",
      maxLength: 60,
      placeholder: "未確認なら空欄（匿名番号不可）",
    });
    const subject = _tcSelect("subject", "誰についてか", _TC_PEOPLE, item.subject || "unknown");
    const subjectName = _tcInput("subject_name", "対象者の続柄・呼び名（任意）", {
      value: item.subject_name || "",
      maxLength: 60,
    });
    const kind = _tcSelect("kind", "記録区分", kindChoices, item.kind && item.kind in kindChoices ? item.kind : "statement");
    const certainty = _tcSelect("certainty", "直接／伝聞", _TC_CERTAINTY, item.certainty || "unknown");
    const observedOn = _tcInput("observed_on", "発生日（未確認は空欄）", {type: "date", value: item.observed_on || ""});
    const startsOn = _tcInput("starts_on", "適用開始日（任意）", {type: "date", value: item.starts_on || ""});
    const endsOn = _tcInput("ends_on", "適用終了日（任意）", {type: "date", value: item.ends_on || ""});

    const fieldsBox = el(
      "div",
      null,
      "hearing-fields",
      el("div", null, "work-fields", kind, certainty),
      el("div", null, "work-fields", speaker, speakerName),
      el("div", null, "work-fields", subject, subjectName),
      el("div", null, "work-fields", observedOn, startsOn, endsOn),
    );

    const usesBox = el(
      "fieldset",
      null,
      "hearing-uses",
      el("legend", "使い道（選んだ範囲のみ利用許可）"),
      el("p", "選ばずに保存すると閲覧のみになります。", "hc-quiet"),
    );
    const checksWrap = el("div", null, "hc-checks");
    const checkboxes = [];
    const initialPurposes = new Set(item.purposes || []);
    for (const key of allowedPurposes) {
      if (!(key in _TC_USES)) continue;
      const box = el("input", null, "", {type: "checkbox", name: "purpose", value: key});
      box.checked = initialPurposes.has(key);
      checkboxes.push(box);
      checksWrap.append(el("label", null, "", box, el("span", _TC_USES[key])));
    }
    usesBox.append(checksWrap);
    fs.append(fieldsBox, usesBox);

    const readValues = () => ({
      audio_id: item.source_id ?? context.audio_id,
      transcript_version: item.source_version ?? context.transcript_version,
      segment_n: item.segment_n ?? context.segment_n,
      correction_version: item.correction_version ?? context.correction_version ?? 0,
      field: item.field ?? context.field,
      source_digest: item.source_digest ?? context.source_digest,
      start: item.start,
      end: item.end,
      speaker: speaker.querySelector("select").value,
      speaker_name: speakerName.querySelector("input").value.trim(),
      subject: subject.querySelector("select").value,
      subject_name: subjectName.querySelector("input").value.trim(),
      kind: kind.querySelector("select").value,
      certainty: certainty.querySelector("select").value,
      observed_on: observedOn.querySelector("input").value,
      starts_on: startsOn.querySelector("input").value,
      ends_on: endsOn.querySelector("input").value,
      purposes: checkboxes.filter(c => c.checked).map(c => c.value),
    });

    fs.readValues = readValues;
    itemCards.push({fs, readValues});
    list.append(fs);
  }

  const saveBtn = el("button", "使い道をまとめて保存", "button button-primary", {type: "submit"});
  if (!itemCards.length) saveBtn.disabled = true;

  let pending = false;
  form.onsubmit = async event => {
    event.preventDefault();
    if (!guard() || pending || !itemCards.length) return;
    const selections = itemCards.map(entry => entry.readValues());
    for (const [i, sel] of selections.entries()) {
      if (_TC_ANON_SPEAKER_RE.test(sel.speaker_name) || _TC_ANON_SPEAKER_RE.test(sel.subject_name)) {
        status.textContent = `${i + 1}件目：S1 や 話者1 などの匿名話者番号は氏名欄に入れられません。`;
        status.focus();
        return;
      }
      if (sel.starts_on && sel.ends_on && sel.ends_on < sel.starts_on) {
        status.textContent = `${i + 1}件目：適用終了日は開始日以降の日付を選んでください。`;
        status.focus();
        return;
      }
    }
    pending = true;
    saveBtn.disabled = true;
    form.setAttribute("aria-busy", "true");
    status.textContent = "保存しています…";
    try {
      const payload = {
        patient: context.patient_id,
        visit: context.visit_id,
        expected_visit_version: context.visit_version,
        operation_id: _tcOperationId("va40-batch"),
        selections,
      };
      const res = await _tcPost("pharmacy/transcript-facts.batch", payload, options);
      if (!guard()) return;
      const rec = res?.record || res;
      const count = rec?.count ?? selections.length;
      const reused = rec?.reused_fact_ids?.length || 0;
      status.textContent = reused
        ? `${count}件を保存しました（同一範囲・同一用途の再送 ${reused}件は既存記録をそのまま維持）。`
        : `${count}件の使い道を保存しました。`;
      options.onSaved?.(rec);
    } catch (error) {
      if (!guard()) return;
      status.textContent = saveProblemText(error, "保存");
    } finally {
      pending = false;
      form.removeAttribute("aria-busy");
      saveBtn.disabled = false;
    }
  };

  form.append(metaChips, intro, list, el("div", null, "hearing-actions", saveBtn), status);
  const headingHelp = typeof actionHelp === "function"
    ? actionHelp("発言の使い道振り分け", "選択した発言を本人希望・家族報告・予定変更として整理し、利用を許可する範囲を選んで保存します。")
    : null;
  const panel = card("発言から使い道を振り分け", [form], {actions: headingHelp ? [headingHelp] : []});
  panel.dataset.panelKind = "transcript-usage-context";
  return panel;
}

// ---- VA41 (#1700): 異なる申告の並列比較・判断選択パネル ----

function transcriptClaimComparePanel(data, options = {}) {
  const guard = typeof options.guard === "function" ? options.guard : () => true;
  const body = [];
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});

  // A new decision always follows the latest one this panel was drawn with.
  const latest = data?.latest_resolution || null;
  const follows = latest ? {supersedes: latest.resolution_id, expected_version: latest.version} : {};
  const held = !data?.visible || data?.comparison_state === "held";
  if (held) {
    body.push(
      el("div", null, "chips", chip("保留・非表示", "warn")),
      el(
        "p",
        "比較対象の一部が撤回されたか閲覧できないため、残った片方だけを事実として表示せず保留にしています。",
        "hc-caution",
      ),
    );
    const holdBtn = el("button", "保留として記録", "button", {type: "button"});
    let holdPending = false;
    holdBtn.onclick = async () => {
      if (!guard() || holdPending) return;
      holdPending = true;
      holdBtn.disabled = true;
      status.textContent = "保留を記録しています…";
      try {
        const res = await _tcPost("pharmacy/transcript-claim.resolve", {
          patient: data.patient_id,
          visit: data.visit_id,
          fact_ids: data.fact_ids,
          decision: "deferred",
          hold_reason: "比較対象の一部が撤回または閲覧不可のため保留",
          operation_id: _tcOperationId("va41-hold"),
          ...follows,
        }, options);
        if (!guard()) return;
        status.textContent = "保留として記録しました。";
        options.onSaved?.(res?.record || res);
      } catch (error) {
        if (!guard()) return;
        status.textContent = saveProblemText(error, "記録");
      } finally {
        holdPending = false;
        holdBtn.disabled = false;
      }
    };
    const actions = el("div", null, "hearing-actions", holdBtn);
    if (data?.handoff_refs?.carryover_ref && typeof options.onCarryover === "function") {
      actions.append(el("button", "次回確認へ渡す", "button", {
        type: "button",
        onclick: () => options.onCarryover(data.handoff_refs.carryover_ref),
      }));
    }
    body.push(actions, status);
    const heldCard = card("異なる申告の並列比較", body, {tone: "warn"});
    heldCard.dataset.panelKind = "transcript-claim-compare";
    heldCard.dataset.comparisonState = "held";
    return heldCard;
  }

  body.push(
    el("div", null, "chips", chip("人の判断が必要", "info"), chip(`${(data.claims || []).length}件を並列比較`, "muted")),
    el("p", "最後の発言・職種・多数決で正解は決めません。両方の根拠を見比べて扱いを選んでください。", "hc-quiet"),
  );

  const compareGrid = el("div", null, "hearing-compare");
  for (const [idx, claim] of (data.claims || []).entries()) {
    const col = el(
      "section",
      null,
      "hearing-selection",
      el("h4", `申告 ${idx + 1} ・ ${_tcWhoLabel(claim, "speaker", "speaker_name")}`),
      el("div", null, "chips",
        chip(_TC_CERTAINTY[claim.certainty] || "不明", "muted"),
        claim.observed_on ? chip(`発生日 ${claim.observed_on}`, "muted") : chip("日付不明", "warn"),
        claim.is_corrected ? chip("訂正版", "planned") : null,
      ),
      el("p", claim.quote || "", "hc-memo-old"),
      el("p", `対象: ${_tcWhoLabel(claim, "subject", "subject_name")} ・ 記録 ${claim.fact_id} ・ 第${claim.version}版`, "hc-quiet"),
    );
    col.dataset.claimFactId = String(claim.fact_id);
    compareGrid.append(col);
  }
  body.push(compareGrid);

  if (latest) {
    body.push(el(
      "p",
      `現在の判断（第${latest.version}版）: ${TRANSCRIPT_CLAIM_DECISIONS[latest.decision] || latest.decision}`
        + (latest.confirm_target ? ` ・ 確認先: ${latest.confirm_target}` : "")
        + (latest.hold_reason ? ` ・ 補足: ${latest.hold_reason}` : ""),
      "state-note",
    ));
  }

  const form = el("form", null, "visit-task-form hearing-work");
  const decisionField = _tcSelect("decision", "扱いを選ぶ（必須）", TRANSCRIPT_CLAIM_DECISIONS, latest?.decision || "different_claim");
  const drugField = _tcInput("drug_name", "対象薬剤（任意）", {value: latest?.drug_name || "", maxLength: 120});
  const dateField = _tcInput("event_date", "出来事の日付（任意）", {type: "date", value: latest?.event_date || ""});
  const targetField = _tcInput("confirm_target", "次回確認先（任意）", {value: latest?.confirm_target || "", maxLength: 80});
  const reasonField = _tcInput("hold_reason", "保留理由・判断メモ（任意）", {value: latest?.hold_reason || "", maxLength: 200});
  const saveBtn = el("button", latest ? "判断を更新記録" : "判断を記録", "button button-primary", {type: "submit"});

  const actionRow = el("div", null, "hearing-actions", saveBtn);
  if (data.handoff_refs?.carryover_ref && typeof options.onCarryover === "function") {
    actionRow.append(el("button", "次回確認へ渡す", "button", {
      type: "button",
      onclick: () => options.onCarryover(data.handoff_refs.carryover_ref),
    }));
  }
  if (data.handoff_refs?.inquiry_ref && typeof options.onInquiry === "function") {
    actionRow.append(el("button", "既存の問い合わせへ渡す", "button", {
      type: "button",
      onclick: () => options.onInquiry(data.handoff_refs.inquiry_ref),
    }));
  }

  let pending = false;
  form.onsubmit = async event => {
    event.preventDefault();
    if (!guard() || pending) return;
    pending = true;
    saveBtn.disabled = true;
    form.setAttribute("aria-busy", "true");
    status.textContent = "判断を記録しています…";
    try {
      const payload = {
        patient: data.patient_id,
        visit: data.visit_id,
        fact_ids: data.fact_ids,
        decision: decisionField.querySelector("select").value,
        drug_name: drugField.querySelector("input").value.trim(),
        event_date: dateField.querySelector("input").value,
        confirm_target: targetField.querySelector("input").value.trim(),
        hold_reason: reasonField.querySelector("input").value.trim(),
        operation_id: _tcOperationId("va41-res"),
        ...follows,
      };
      const res = await _tcPost("pharmacy/transcript-claim.resolve", payload, options);
      if (!guard()) return;
      status.textContent = "判断を記録しました。";
      options.onSaved?.(res?.record || res);
    } catch (error) {
      if (!guard()) return;
      status.textContent = saveProblemText(error, "記録");
    } finally {
      pending = false;
      form.removeAttribute("aria-busy");
      saveBtn.disabled = false;
    }
  };

  form.append(
    el("fieldset", null, "hc-field",
      el("legend", "人の判断を記録"),
      el("div", null, "work-fields", decisionField, drugField, dateField),
      el("div", null, "work-fields", targetField, reasonField),
    ),
    actionRow,
    status,
  );
  body.push(form);

  const panel = card("異なる申告の並列比較", body);
  panel.dataset.panelKind = "transcript-claim-compare";
  panel.dataset.comparisonState = "ready";
  return panel;
}

// ---- VA42 (#1701): 残薬申告と訪問日以前の処方・現認の分離対比カード ----

function transcriptLeftoverLinkCard(data, options = {}) {
  const undetermined = data?.target_status !== "matched_candidate";
  const claim = data?.speaker_claim || {};
  const verified = data?.staff_verified || {};
  const visitCheck = verified.visit_check || {};
  const reasons = Array.isArray(data?.ambiguity_reasons) ? data.ambiguity_reasons : [];

  const statusChips = el("div", null, "chips",
    undetermined ? chip("対象未確定（要現物確認）", "warn") : chip("照合候補（未確定・要確認）", "info"),
    chip("残数・処方は自動変更しません", "muted"),
  );

  const ambiguityList = reasons.length
    ? el("ul", null, "hc-caution", reasons.map(code => el("li", TRANSCRIPT_AMBIGUITY_LABELS[code] || code)))
    : null;

  // 左側：発言者の申告（未確認）
  const claimSide = el(
    "section",
    null,
    "hearing-selection",
    el("h4", "発言者の申告（未確認・残数未反映）"),
    el("p", claim.quote || "", "hc-memo-old"),
    kv([
      ["発言者", _tcWhoLabel(claim, "speaker", "speaker_name")],
      ["確認方法", _TC_CERTAINTY[claim.certainty] || "不明"],
      ["発言内の発生日", claim.observed_on || "未確認"],
      ["申告された保管場所", claim.storage_location_mentioned || "未確認"],
      ["包数からの逆算", "行いません（現物で個別に確認）"],
    ]),
  );
  claimSide.dataset.side = "speaker-claim";

  // 職員が保存した値と、申告の出典に対応する処方を分けて示す。
  const residualItems = verified.residual_items || [];
  const residualSection = residualItems.length
    ? el("ul", null, "", residualItems.map(item => el(
      "li",
      `${item.drug_name}：${item.quantity == null ? "未計数" : `${item.quantity}${item.unit}`}`
        + (item.storage ? `（保管: ${item.storage}）` : ""),
    )))
    : el("p", "この訪問で職員が現認・保存した残薬明細はまだありません。", "hc-quiet");

  const rxNodes = [];
  let unavailable = 0;
  for (const rx of data?.prescriptions_at_visit || []) {
    if (rx.edition_status === "unavailable") {
      unavailable++;
      continue;
    }
    const lineSummary = (rx.matched_lines || []).length
      ? el("ul", null, "", rx.matched_lines.map(line => el(
        "li",
        null,
        "",
        (line.line_no ? `${line.line_no}行目　` : "") + `${line.drug_name} ${line.dose || ""} ${line.usage || ""}`.trim(),
        line.one_pack ? el("span", null, "", " ", chip("一包化", "warn")) : null,
        line.mixing ? el("span", null, "", " ", chip("混合", "warn")) : null,
        line.prn ? el("span", null, "", " ", chip("頓用", "warn")) : null,
      )))
      : el("p", "申告と一致する薬剤行はありません。", "hc-quiet");
    rxNodes.push(el(
      "div",
      null,
      "",
      el("strong", `${rx.issued_on || "交付日不明"} ・ ${rx.institution || "医療機関未登録"}（第${rx.version}版）`),
      lineSummary,
    ));
  }
  if (unavailable) rxNodes.push(el("p", `${unavailable}件は当時の版を確認できません。照合から外しました。`, "hc-quiet"));
  if (!rxNodes.length) rxNodes.push(el("p", "訪問日以前に交付された有効な処方は見つかりません。", "hc-quiet"));
  const timing = {recording: "録音開始時点", source: "記録時点"}[data?.prescription_as_of];

  const staffSide = el(
    "section",
    null,
    "hearing-selection",
    el("h4", "職員の現認・保存値と処方"),
    kv([
      ["訪問日の残薬確認状態", TRANSCRIPT_RESIDUAL_STATE_LABELS[visitCheck.state] || "未確認"],
      ["確認対象の訪問日", data?.visit_date || "不明"],
      ["現物セット観察件数", `${(verified.home_observations || []).length}件`],
    ]),
    el("strong", "職員が現認・保存した残薬明細"),
    residualSection,
    el("strong", timing ? `${timing}の処方` : "訪問日以前に交付された処方（現在の登録内容）"),
    ...rxNodes,
  );
  staffSide.dataset.side = "staff-verified";

  const nodes = [statusChips];
  if (ambiguityList) nodes.push(ambiguityList);
  nodes.push(el("div", null, "hearing-compare", claimSide, staffSide));

  if (data?.carryover_ref && typeof options.onCarryover === "function") {
    nodes.push(el("div", null, "hearing-actions", el("button", "未確認場所を次回確認へ渡す", "button", {
      type: "button",
      onclick: () => options.onCarryover(data.carryover_ref),
    })));
  }

  const panel = card("残薬申告と処方・現認の分離対比", nodes, {tone: undetermined ? "warn" : ""});
  panel.dataset.panelKind = "transcript-leftover-link";
  panel.dataset.targetStatus = data?.target_status || "undetermined";
  return panel;
}

// ---- VA43 (#1702): 夜間頓用・症状・変化の時系列照合パネル ----

function transcriptNightPrnPanel(data, options = {}) {
  const guard = typeof options.guard === "function" ? options.guard : () => true;
  const summary = data?.usage_summary || {};
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});

  const summaryBox = kv([
    ["実使用報告（リンク済）", `${summary.reported_usage_count ?? 0}回`],
    ["再掲（回数に加算しない）", `${summary.repost_count ?? 0}件`],
    ["同一回不明・保留（加算外）", `${summary.deferred_count ?? 0}件`],
    ["未リンク・未分類", `${summary.unlinked_count ?? 0}件`],
  ]);

  const safetyNote = el(
    "p",
    "実施確定・因果関係・投与可否・次回量・緊急性は自動判定しません。録音後の確認は緊急連絡に使いません。",
    "hc-quiet",
  );

  const {table, body} = rowTable(
    ["時刻・確度", "区分", "リンク状態", "発言・出典", "照合リンク"],
    {label: "夜間頓用・症状・変化の時系列"},
  );

  for (const row of data?.timeline || []) {
    const timeCell = el("div", null, "",
      el("strong", row.event_time_text || "時刻不明"),
      el("span", null, "", " ", chip(TRANSCRIPT_TIME_CERTAINTY[row.time_certainty] || "時刻不明", row.time_certainty === "exact" ? "done" : "muted")),
    );
    const catLabel = row.category ? (TRANSCRIPT_NIGHT_CATEGORIES[row.category] || row.category) : "未分類";
    const catTone = row.category === "usage_report" ? "planned" : row.category === "symptom" ? "warn" : "muted";
    const stateLabel = TRANSCRIPT_NIGHT_LINK_STATES[row.link_state] || "未リンク";
    const stateTone = row.link_state === "linked" ? "done" : row.link_state === "deferred" ? "warn" : "muted";

    const quoteCell = el("div", null, "",
      el("p", row.quote || "", "hc-memo-old"),
      el("p", [
        _tcWhoLabel(row, "speaker", "speaker_name"),
        row.drug_name && `薬剤: ${row.drug_name}`,
        row.event_key && `回キー: ${row.event_key}`,
        row.hold_reason && `保留理由: ${row.hold_reason}`,
      ].filter(Boolean).join(" ・ "), "hc-quiet"),
    );

    const editorDetails = el("details", null, "hc-details", el("summary", "リンクを設定"));
    const editorForm = el("form", null, "visit-task-form");
    const catSel = _tcSelect("category", "区分", TRANSCRIPT_NIGHT_CATEGORIES, row.category || "usage_report");
    const stateSel = _tcSelect("link_state", "リンク状態", TRANSCRIPT_NIGHT_LINK_STATES, row.link_state || "linked");
    const keyInput = _tcInput("event_key", "同一回の識別子（任意）", {value: row.event_key || "", maxLength: 80});
    const drugInput = _tcInput("drug_name", "薬剤名（任意）", {value: row.drug_name || "", maxLength: 120});
    const timeInput = _tcInput("event_time_text", "出来事の時刻（任意）", {value: row.event_time_text || "", maxLength: 40, placeholder: "例: 02:30頃"});
    const certSel = _tcSelect("time_certainty", "時刻の確度", TRANSCRIPT_TIME_CERTAINTY, row.time_certainty || "unknown");
    const holdInput = _tcInput("hold_reason", "保留理由（任意）", {value: row.hold_reason || "", maxLength: 200});
    const saveLinkBtn = el("button", "リンクを保存", "button button-primary", {type: "submit"});

    let linkPending = false, linkId = row.link_id ?? null;
    editorForm.onsubmit = async event => {
      event.preventDefault();
      if (!guard() || linkPending) return;
      linkPending = true;
      saveLinkBtn.disabled = true;
      editorForm.setAttribute("aria-busy", "true");
      status.textContent = "時系列リンクを保存しています…";
      try {
        const res = await _tcPost("pharmacy/transcript-night-link.save", {
          patient: data.patient_id,
          visit: data.visit_id,
          fact_id: row.fact_id,
          category: catSel.querySelector("select").value,
          link_state: stateSel.querySelector("select").value,
          event_key: keyInput.querySelector("input").value.trim(),
          drug_name: drugInput.querySelector("input").value.trim(),
          event_time_text: timeInput.querySelector("input").value.trim(),
          time_certainty: certSel.querySelector("select").value,
          hold_reason: holdInput.querySelector("input").value.trim(),
          expected_link_id: linkId,
          operation_id: _tcOperationId("va43-link"),
        }, options);
        if (!guard()) return;
        linkId = res?.record?.link_id ?? linkId;
        status.textContent = `記録 ${row.fact_id} の時系列リンクを保存しました。`;
        editorDetails.open = false;
        options.onSaved?.(res?.record || res);
      } catch (error) {
        if (!guard()) return;
        status.textContent = saveProblemText(error, "保存");
      } finally {
        linkPending = false;
        editorForm.removeAttribute("aria-busy");
        saveLinkBtn.disabled = false;
      }
    };

    editorForm.append(
      el("div", null, "work-fields", catSel, stateSel),
      el("div", null, "work-fields", keyInput, drugInput),
      el("div", null, "work-fields", timeInput, certSel),
      holdInput,
      saveLinkBtn,
    );
    editorDetails.append(editorForm);

    const tr = plainRow([timeCell, chip(catLabel, catTone), chip(stateLabel, stateTone), quoteCell, editorDetails]);
    tr.dataset.nightFactId = String(row.fact_id);
    tr.dataset.countsAsUsage = String(Boolean(row.counts_as_usage));
    body.append(tr);
  }

  const unavailableCount = (data?.unavailable || []).length;
  const hasRows = Boolean((data?.timeline || []).length);
  const nodes = [];
  if (unavailableCount) {
    // 確認できない聞き取りを「0回」「記録なし」と見せない。
    nodes.push(el("div", null, "state-note", {role: "status"},
      el("p", `確認できない聞き取りが${unavailableCount}件あります。訂正・撤回されたか、元の会話を確認できません。${hasRows ? "次の回数と件数には含まれていません。" : ""}`),
      typeof options.onRefresh === "function"
        ? el("button", "最新の内容を読み込む", "text-button", {type: "button", onclick: () => options.onRefresh()})
        : null));
  }
  if (hasRows || !unavailableCount) nodes.push(summaryBox);
  nodes.push(safetyNote, status);
  if (hasRows) {
    nodes.push(table);
  } else if (!unavailableCount) {
    nodes.push(el("p", "照合対象の夜間頓用・症状記録はまだありません。", "hc-quiet"));
  }

  const evaluations = data?.evaluations || [];
  if (evaluations.length) {
    const evalList = el("ul", null, "", evaluations.map(ev => el(
      "li",
      `[${ev.event_key || `記録 ${ev.fact_id}`}] ${ev.event_time_text || "時刻不明"} ・ ${ev.quote || ""}`,
    )));
    const evalBox = el("section", null, "hearing-selection",
      el("h4", `使用後の変化・評価（${evaluations.length}件を個別に保持）`),
      evalList,
    );
    evalBox.dataset.evaluationsMerged = "false";
    nodes.push(evalBox);
  }

  const panel = card("夜間頓用・症状・変化の時系列照合", nodes);
  panel.dataset.panelKind = "transcript-night-prn";
  return panel;
}

// ---- 統合コンテナ（pharmacy_hearings.js 配線用） ----

function transcriptClinicalWorkspace(config = {}) {
  const root = el("section", null, "hearing-panel transcript-clinical-panel", {
    "aria-label": "訪問会話の整理・比較・照合",
  });
  const shared = typeof config.onSaved === "function" ? {onSaved: config.onSaved} : {};
  if (config.usageContext) root.append(transcriptUsageContextPanel(config.usageContext, {...shared, ...(config.usageOptions || {})}));
  if (config.claimCompare) root.append(transcriptClaimComparePanel(config.claimCompare, {...shared, ...(config.claimOptions || {})}));
  if (config.leftoverLink || config.leftoverOptions?.claims?.length > 1) {
    const options = {...shared, ...config.leftoverOptions};
    const {claims, readClaim, guard} = options;
    const first = config.leftoverLink ? transcriptLeftoverLinkCard(config.leftoverLink, options) : null;
    if (claims?.length > 1 && readClaim) {
      const label = (item, index) => `${index + 1}　${_tcWhoLabel(item, "speaker", "speaker_name")}　${item.quote || ""}`;
      const field = _tcSelect("leftover_claim", "残薬を照合する発言",
        Object.fromEntries(claims.map((item, index) => [String(index), label(item, index)])), "0");
      const select = field.querySelector("select");
      const entries = select.querySelectorAll("option");
      const result = el("div", null, "", first);
      let request = 0;
      const failed = () => {
        entries[select.value].textContent = `${Number(select.value) + 1}　再確認が必要な発言`;
        const retry = el("button", "もう一度照合する", "text-button", {type: "button", onclick: () => {
          select.focus();
          return update();
        }});
        result.replaceChildren(el("div", null, "state-note", {role: "status"},
          el("p", "選んだ発言の残薬を照合できませんでした。別の発言も選べます。"), retry));
      };
      const update = async () => {
        if (!result.isConnected || !guard()) return;
        const ticket = ++request;
        const item = claims[select.value];
        const current = error => ticket === request && result.isConnected && guard(error);
        result.replaceChildren(el("p", "選んだ発言を照合しています…", "hc-quiet", {role: "status"}));
        try {
          const data = await readClaim(item);
          if (!data) throw new Error("not_found");
          if (!current()) return;
          entries[select.value].textContent = label(data.speaker_claim, Number(select.value));
          result.replaceChildren(transcriptLeftoverLinkCard(data, options));
        } catch (error) {
          if (current(error)) failed();
        }
      };
      select.onchange = update;
      if (!first) failed();
      root.append(field, result);
    } else if (first) {
      root.append(first);
    }
  }
  if (config.nightTimeline) root.append(transcriptNightPrnPanel(config.nightTimeline, {...shared, ...(config.nightOptions || {})}));
  return root;
}
