"use strict";
// 訪問会話の確認候補（約束・質問・申告の違い・確認事項）の閲覧と個別採否パネル（#1707）。
// 閲覧だけで確定・登録・送信は一切行わず、推論が無効でも規則候補と手動選択で作業を完了できる。

const TRANSCRIPT_CANDIDATE_KINDS = {
  promise: {label: "約束", tone: "planned"},
  question: {label: "質問", tone: "warn"},
  claim_diff: {label: "申告の違い", tone: "warn"},
  check_item: {label: "確認事項", tone: "info"},
};

const TRANSCRIPT_CANDIDATE_HOLD_LABELS = {
  cancelled_or_negated: "取り消し・否定のため対象外",
  third_party_medication: "別人の薬・話題の可能性",
  ambiguous_timing_or_owner: "時期・担当が未定（補完せず保留）",
  resolved_later: "後続の発言で解決済み",
  hearsay_or_uncertain: "伝聞・不確実な発言（原文確認が必要）",
  self_corrected: "言い直し・訂正あり",
  prompt_injection_ignored: "命令文のため操作対象外",
  unresolved_ambiguity: "原文での追加確認が必要",
};

const TRANSCRIPT_CANDIDATE_TARGET_LABELS = {
  inquiry: "処方・照会",
  residual: "残薬確認",
  problem: "薬学的課題",
  carryover: "申し送り",
  task: "タスク",
};

let transcriptCandidateOpSeq = 0;

function transcriptCandidateOperationId(audioId, digest, decision) {
  transcriptCandidateOpSeq += 1;
  const tail = String(digest || "").slice(0, 10) || "0000000000";
  const rand = typeof window !== "undefined" && window.crypto && typeof window.crypto.randomUUID === "function"
    ? window.crypto.randomUUID().replace(/-/g, "").slice(0, 12)
    : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`.slice(0, 12);
  return `tc-${audioId}-${String(decision || "op").slice(0, 8)}-${transcriptCandidateOpSeq}-${rand}-${tail}`.slice(0, 80);
}

function canReviewTranscriptCandidates() {
  return Boolean(hc.actor) && rxProfession() && canConfirmClinical();
}

function transcriptCandidatesPanel(patient, visit, audioInfo, options = {}) {
  const {
    current = options.guard || (() => true),
    onOpenOriginal = null,
    onNavigate = null,
    onManualSelect = null,
    segments = null,
  } = options;
  if (!audioInfo || !Number.isSafeInteger(audioInfo.audio_id) || audioInfo.audio_id <= 0) {
    return el("p", "確認候補を表示できる文字化済みの録音がありません。", "hc-quiet");
  }
  const visitId = visit.visit_id;
  const audioId = audioInfo.audio_id;
  const transcriptVersion = audioInfo.transcript_version ?? audioInfo.version ?? 1;
  const scope = careScopeGuard();
  const reads = panelReads();
  const initialActor = hc.actor;

  const heading = el(
    "summary",
    null,
    "hc-note",
    el("strong", "会話から確認が必要な候補"),
    " ",
    actionHelp(
      "会話から確認が必要な候補",
      "約束・質問・申告の違い・確認事項の候補を原文位置つきで表示します。見るだけでは確定・登録・送信されません。採用を選んだ候補だけ対応画面へ進めます。"
    )
  );
  const body = el("div", null, "care-reviews");
  const statusLine = el("p", "", "hc-quiet", {role: "status"});
  const listHost = el("div", null, "cards");
  const actionsBar = el("div", null, "card-actions");
  const manualButton = el("button", "会話の文字から手動で選ぶ", "button", {type: "button"});
  const reloadButton = el("button", "候補を再読み込み", "text-button", {type: "button"});
  actionsBar.append(manualButton, reloadButton);
  body.append(statusLine, actionsBar, listHost);

  const panel = el("details", null, "hc-details actor-restricted", heading, body);
  if (typeof bindDisclosureEscape === "function") bindDisclosureEscape(panel);

  let generation = 0;
  let invalid = false;
  let lastData = null;
  const decidedDigests = new Map();

  const isAuthorized = () => hc.actor === initialActor && canReviewTranscriptCandidates();

  const isActive = (gen = generation) =>
    !invalid &&
    gen === generation &&
    panel.isConnected &&
    scope() &&
    isAuthorized() &&
    visit.visit_id === visitId &&
    (visit.patient_id ?? patient) === patient &&
    audioInfo.audio_id === audioId &&
    (audioInfo.transcript_version ?? audioInfo.version ?? 1) === transcriptVersion &&
    current();

  const clear = () => {
    generation += 1;
    reads.cancel();
    listHost.replaceChildren();
    statusLine.textContent = "";
  };

  panel.invalidateCandidates = () => {
    invalid = true;
    clear();
    panel.hidden = true;
  };
  panel.refreshActor = panel.refreshActorRead = () => {
    if (!isAuthorized() || !scope()) panel.invalidateCandidates();
  };

  manualButton.onclick = () => {
    if (!isActive()) return;
    if (typeof onManualSelect === "function") {
      onManualSelect({patient_id: patient, visit_id: visitId, audio_id: audioId, transcript_version: transcriptVersion});
    } else if (typeof onOpenOriginal === "function") {
      onOpenOriginal({segment_n: 0, char_start: 0, char_end: 0, manual: true});
    } else {
      statusLine.textContent = "会話の文字を開いて該当箇所を手動で選択してください。";
    }
  };

  function segmentTextFor(segN) {
    if (!Array.isArray(segments)) return null;
    const found = segments.find(item => item && item.n === segN);
    return found && typeof found.text === "string" ? found.text : null;
  }

  function renderCandidateCard(item, gen) {
    const kindMeta = TRANSCRIPT_CANDIDATE_KINDS[item.candidate_kind] || {label: "確認事項", tone: "muted"};
    const digest = item.candidate_digest;
    const isDeferred = Boolean(item.deferred || decidedDigests.get(digest) === "defer");
    const hasAdjusted = item.adjusted_start != null && item.adjusted_end != null;
    // The range in use now; a saved adjustment changes it while the card stays on screen.
    const currentRange = () => [item.adjusted_start ?? item.char_start, item.adjusted_end ?? item.char_end];
    const [shownStart, shownEnd] = currentRange();
    const rangeChip = chip(`発言 #${item.segment_n} ・ ${shownStart}〜${shownEnd}文字`, "muted");

    const badges = el(
      "div",
      null,
      "chips",
      chip(kindMeta.label, kindMeta.tone),
      rangeChip,
      item.inference_used ? chip("承認済み推論補助", "info") : chip("規則ベース", "muted")
    );
    if (isDeferred) badges.append(chip("保留中", "warn"));

    const quoteEl = el("p", item.quote || "", "hc-memo-old");
    const baseQuote = item.original_quote ?? item.quote ?? "";
    item.original_quote = baseQuote;
    // The server counts Unicode code points. The visit editor has the original quote and
    // the confirmed statement's length, even when the entire statement is not on this page.
    const full = segmentTextFor(item.segment_n);
    const chars = full == null ? null : Array.from(full);
    const segmentLength = chars?.length ?? item.segment_length;
    const baseChars = Array.from(baseQuote);
    const sliceQuoteForRange = (s, e) => {
      if (chars && s >= 0 && e > s && e <= chars.length) return chars.slice(s, e).join("");
      const relStart = s - item.char_start;
      const relEnd = e - item.char_start;
      if (relStart >= 0 && relEnd > relStart && relEnd <= baseChars.length) {
        return baseChars.slice(relStart, relEnd).join("");
      }
      return null;
    };
    const initialSliced = hasAdjusted ? item.adjusted_quote ?? sliceQuoteForRange(shownStart, shownEnd) : null;
    if (initialSliced != null) {
      item.quote = initialSliced;
      quoteEl.textContent = initialSliced;
    }
    const metaNodes = [badges, quoteEl];

    if (item.existing_target_id) {
      const targetLabel = TRANSCRIPT_CANDIDATE_TARGET_LABELS[item.existing_target_kind] || item.existing_target_kind || "既存用件";
      metaNodes.push(
        el("p", `既存の用件と重複の可能性: ${targetLabel} #${item.existing_target_id}`, "state-note")
      );
    }

    const holdText = item.hold_label || TRANSCRIPT_CANDIDATE_HOLD_LABELS[item.hold_reason] || "";
    if (holdText) {
      metaNodes.push(el("p", `判断保留理由: ${holdText}`, "state-note"));
    }

    const itemStatus = el("p", "", "hc-quiet", {role: "status"});
    const openOriginalBtn = el("button", "元の発言を開く", "text-button", {type: "button"});
    const adoptBtn = el("button", "採用して対応へ進む", "button button-primary", {type: "button"});
    const adjustBtn = el("button", "範囲を修正", "button", {type: "button"});
    const deferBtn = el("button", "保留にする", "button", {type: "button", disabled: isDeferred});
    const rejectBtn = el("button", "非採用にする", "text-button", {type: "button"});

    // 範囲修正のインライン入力（手入力を保持し、開いたときだけ表示する）
    const rangeBox = el("div", null, "care-reviews", {hidden: true});
    const startInput = el("input", null, "", {
      type: "number",
      min: "0",
      value: String(shownStart),
      "aria-label": "開始文字位置",
    });
    const endInput = el("input", null, "", {
      type: "number",
      min: "1",
      value: String(shownEnd),
      "aria-label": "終了文字位置",
    });
    if (segmentLength != null) {
      startInput.max = String(segmentLength - 1);
      endInput.max = String(segmentLength);
    }
    const previewEl = el("p", "", "hc-quiet", {role: "status"});
    const saveRangeBtn = el("button", "修正範囲を保存", "button button-primary", {type: "button"});
    const cancelRangeBtn = el("button", "閉じる", "text-button", {type: "button"});
    rangeBox.append(
      el("label", null, "review-reason", el("span", "開始位置"), startInput),
      el("label", null, "review-reason", el("span", "終了位置"), endInput),
      previewEl,
      el("div", null, "card-actions", saveRangeBtn, cancelRangeBtn)
    );

    const updatePreview = () => {
      const s = Number(startInput.value), e = Number(endInput.value);
      if (!startInput.value || !Number.isSafeInteger(s) || !Number.isSafeInteger(e) || s < 0 || e <= s) {
        previewEl.textContent = "開始位置は0以上、終了位置は開始位置より大きい整数で入力してください。";
        return null;
      }
      if (segmentLength != null && e > segmentLength) {
        previewEl.textContent = `発言は${segmentLength}文字です。終了位置は${segmentLength}以下にしてください。`;
        return null;
      }
      const quote = sliceQuoteForRange(s, e);
      previewEl.textContent = quote == null ? `指定範囲: ${s}〜${e}文字` : `修正後の引用: ${quote}`;
      return {adjusted_start: s, adjusted_end: e};
    };
    startInput.addEventListener("input", updatePreview);
    endInput.addEventListener("input", updatePreview);

    openOriginalBtn.onclick = () => {
      if (!isActive(gen)) return;
      const [start, end] = currentRange();
      if (typeof onOpenOriginal === "function") {
        return onOpenOriginal({...item, char_start: start, char_end: end}, () => isActive(gen));
      } else {
        itemStatus.textContent = `発言 #${item.segment_n} の ${start}〜${end}文字を参照してください。`;
      }
    };

    adjustBtn.onclick = () => {
      if (!isActive(gen)) return;
      rangeBox.hidden = !rangeBox.hidden;
      if (!rangeBox.hidden) updatePreview();
    };
    cancelRangeBtn.onclick = () => {
      rangeBox.hidden = true;
    };

    let busy = false;
    const setBusy = flag => {
      busy = flag;
      adoptBtn.disabled = flag;
      adjustBtn.disabled = flag;
      rejectBtn.disabled = flag;
      saveRangeBtn.disabled = flag;
      deferBtn.disabled = flag || decidedDigests.get(digest) === "defer" || Boolean(item.deferred);
    };

    const submitDecision = async (decision, extra = {}) => {
      if (busy || !isActive(gen)) return;
      setBusy(true);
      itemStatus.textContent = "判断を記録しています…";
      const opId = transcriptCandidateOperationId(audioId, digest, decision);
      const payload = {
        patient_id: patient,
        visit_id: visitId,
        audio_id: audioId,
        transcript_version: transcriptVersion,
        candidate_digest: digest,
        candidate_kind: item.candidate_kind,
        segment_n: item.segment_n,
        correction_version: item.correction_version ?? 0,
        char_start: item.char_start,
        char_end: item.char_end,
        decision,
        existing_target_kind: item.existing_target_kind || "",
        existing_target_id: item.existing_target_id ?? null,
        hold_reason: item.hold_reason || "",
        operation_id: opId,
        ...extra,
      };
      try {
        const res = await hcPost("pharmacy/transcript_candidate.decide", payload, {quiet: true});
        if (!isActive(gen)) return;
        const record = res?.record || res?.data?.record || res;
        if (!record || record.candidate_digest !== digest || record.decision !== decision) {
          itemStatus.textContent = "記録結果を確認できませんでした。再読み込みしてください。";
          setBusy(false);
          return;
        }
        decidedDigests.set(digest, decision);
        if (decision === "reject") {
          cardNode.remove();
          statusLine.textContent = "候補を非採用にしました（同じ版では再表示されません）。";
          return;
        }
        if (decision === "defer") {
          item.deferred = true;
          badges.append(chip("保留中", "warn"));
          itemStatus.textContent = "候補を保留にしました。";
          setBusy(false);
          return;
        }
        if (decision === "adjust_range") {
          item.adjusted_start = record.adjusted_start;
          item.adjusted_end = record.adjusted_end;
          rangeChip.textContent = `発言 #${item.segment_n} ・ ${record.adjusted_start}〜${record.adjusted_end}文字`;
          const sliced = (res?.data ?? res)?.adjusted_quote ?? sliceQuoteForRange(record.adjusted_start, record.adjusted_end);
          if (sliced != null) {
            item.quote = sliced;
            quoteEl.textContent = sliced;
          }
          rangeBox.hidden = true;
          itemStatus.textContent = `引用範囲を ${record.adjusted_start}〜${record.adjusted_end}文字へ修正しました。`;
          setBusy(false);
          return;
        }
        if (decision === "adopt") {
          const [curStart, curEnd] = currentRange();
          const adoptedItem = {
            ...item,
            char_start: curStart,
            char_end: curEnd,
            quote: quoteEl.textContent || item.quote || "",
          };
          if (typeof onNavigate === "function") {
            statusLine.textContent = "採用を記録しました。対応画面へ移動しました。";
            cardNode.remove();
            onNavigate(adoptedItem, record);
          } else {
            const handoffActions = el("div", null, "card-actions");
            if (typeof onOpenOriginal === "function") {
              handoffActions.append(el("button", "元の発言を開く", "button", {
                type: "button",
                onclick: () => openOriginalBtn.onclick(),
              }));
            }
            const handoff = card(
              `採用済み: ${kindMeta.label}（発言 #${item.segment_n}）`,
              [
                el("div", null, "chips", chip("採用済み", "done"), chip(`発言 #${item.segment_n} ・ ${curStart}〜${curEnd}文字`, "muted")),
                el("p", adoptedItem.quote, "hc-memo-old"),
                el("p", "採用を記録しました。対応する訪問記録・申し送り・タスク欄へ転記して確定してください。", "hc-quiet"),
                ...(handoffActions.childElementCount ? [handoffActions] : []),
              ],
              {tone: "done"}
            );
            handoff.dataset.candidateHandoff = digest;
            cardNode.replaceWith(handoff);
            statusLine.textContent = "採用を記録しました。下の引継ぎカードから内容を確認し、対応する欄へ転記してください。";
          }
        }
      } catch (error) {
        if (!isActive(gen)) return;
        itemStatus.textContent = error?.code === "version_conflict"
          ? "元の文字起こしまたは判断が更新されました。候補を再読み込みしてください。"
          : "判断を記録できませんでした。時間をおいて再度お試しください。";
        setBusy(false);
      }
    };

    adoptBtn.onclick = () => submitDecision("adopt");
    deferBtn.onclick = () => submitDecision("defer");
    rejectBtn.onclick = () => submitDecision("reject");
    saveRangeBtn.onclick = () => {
      const range = updatePreview();
      if (range) return submitDecision("adjust_range", range);
    };

    const actionRow = el("div", null, "card-actions", adoptBtn, adjustBtn, deferBtn, rejectBtn, openOriginalBtn);
    const cardNode = card(
      `${kindMeta.label}（発言 #${item.segment_n}）`,
      [...metaNodes, actionRow, rangeBox, itemStatus],
      {tone: holdText ? "warn" : ""}
    );
    cardNode.dataset.candidateDigest = digest;
    return cardNode;
  }

  function renderData(data, gen) {
    if (
      !data ||
      data.patient_id !== patient ||
      data.visit_id !== visitId ||
      data.audio_id !== audioId ||
      data.transcript_version !== transcriptVersion ||
      !Array.isArray(data.candidates)
    ) {
      statusLine.textContent = "元の記録が変わりました。候補を再読み込みしてください。";
      listHost.replaceChildren();
      return;
    }
    lastData = data;
    listHost.replaceChildren();

    const visible = data.candidates.filter(item => {
      const local = decidedDigests.get(item.candidate_digest);
      return local !== "reject" && local !== "adopt";
    });

    if (!visible.length) {
      statusLine.textContent = data.inference_ready
        ? "この録音に未処理の確認候補はありません。会話の文字から手動で選ぶこともできます。"
        : "この録音に未処理の確認候補はありません（推論は無効・規則ベースで確認済み）。手動選択も利用できます。";
      return;
    }

    statusLine.textContent = data.inference_ready
      ? `確認候補 ${visible.length} 件（承認済み推論補助・個別選択後にのみ対応画面へ進みます）。`
      : `確認候補 ${visible.length} 件（規則ベース表示・推論は無効でも確認と手動選択で完了できます）。`;

    for (const item of visible) {
      listHost.append(renderCandidateCard(item, gen));
    }
  }

  const load = async () => {
    const gen = ++generation;
    const read = reads.begin(() => isActive(gen));
    if (!read.current()) return;
    // 待ち中は外部の手入力やフォーカスを奪わず、ステータスのみ静かに更新する。
    statusLine.textContent = "確認候補を読み込んでいます…";
    try {
      const params = {
        patient,
        visit: visitId,
        audio: audioId,
        transcript_version: transcriptVersion,
      };
      const query = typeof scopeParams === "function" ? scopeParams(params) : params;
      const data = await api("hc/pharmacy/transcript-candidates", query, {signal: read.signal});
      if (!read.current()) return;
      renderData(data, gen);
    } catch (error) {
      if (!read.current()) return;
      if ([401, 403].includes(error?.status)) {
        panel.invalidateCandidates();
        return;
      }
      listHost.replaceChildren();
      if (error?.code === "version_conflict") {
        statusLine.textContent = "元の文字起こしが更新されました。画面を更新してください。";
        return;
      }
      statusLine.textContent = "";
      listHost.append(readProblem("確認候補を取得できませんでした。会話の文字から手動で選べます。", error, load));
    }
  };

  reloadButton.onclick = () => {
    if (isActive()) load();
  };
  panel.ontoggle = () => {
    if (panel.open) load();
    else reads.cancel();
  };
  panel.reloadCandidates = load;
  panel.lastLoadedData = () => lastData;
  return panel;
}
