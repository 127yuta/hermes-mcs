"use strict";

// One disclosure travels with the editor. Its read never becomes a registration decision.
function rxNextRegularOutlook(form, comparison, capture, inspect, retryPreview) {
  const reasons = {
    composition_changed_by_stop: "中止で同包の組み合わせが変わりました", copack_member_departed: "同包する薬が変わりました",
    consecutive_or_missing_normal: "「今回だけ」が続いたか、通常の包装を確認できません",
    normal_superseded_or_voided: "通常の包装の参照元が変更または取り消されました",
    draft_superseded_or_stopped: "対象の処方が変更または中止されました", defaults_revision_changed: "いつもの調剤方法が変わりました",
    onetime_expired: "「今回だけ」の指定が失効しました", onetime_restore_blocked: "通常の包装に戻せるか確認が必要です",
    invalid_packaging: "包装の対象を確認できません", packaging_blocked: "包装の指示を確認してください",
    packaging_only_with_leftover: "残薬調整は引き継ぎません", medication_change_recheck: "薬の変更を確認してください",
    latest_strength_change: "規格が変わりました", crush_recheck_required: "粉砕の指示を確認してください",
    narcotic_continuous_sc_recheck_required: "麻薬の持続皮下注射の指示を確認してください",
    delivery_conflict: "交付記録が一致しません", copack_delivery_conflict: "同包する薬の交付記録を確認してください",
    delivery_missing: "手帳に明細なし", ambiguous_dispense_breakdown: "交付の内訳を確認してください",
    explicit_non_delivery: "非交付の記録を確認してください", history_unchecked: "調整の履歴を取得できません",
    residual_reserved: "手持ちが不足しています", residual_overallocated: "使用量が必要量を超えています",
    residual_allocation_unconfirmed: "手持ちの予定量を確認してください", residual_review: "手持ちの記録を確認してください",
    residual_duplicate: "手持ちの活用先を確認してください", allocation_review: "手持ちの活用先を確認してください",
    period_conflict: "服用期間を確認してください", in_use: "手持ちの活用先を確認してください",
    comparison_unknown: "前回との違いを確認できません", invalid_date: "日付を確認できません",
    insufficient_basis: "根拠が不足しています", previous_zero_dispense: "前回非交付のため確認のみ", transfer: "振替",
  };
  // These reasons are already in the server's sentence, label or period status.
  const described = new Set(["same_composition_candidate", "ordinary_carry", "onetime_restore_if_same_composition",
    "temporary_addition", "stopped", "latest_stop", "latest_transfer", "medication_change_stop", "ends_this_time",
    "period_unconfirmed", "period_origin_unknown", "confirmation_only", "zero_dispense_previous_not_dispensed"]);
  const periods = {unknown: "期間の根拠不明", unconfirmed: "期間未確定", insufficient: "期間の根拠不足",
    ends_this_time: "次回の期間なし", not_applicable: "期間の対象外"};
  const unavailable = "次回の見通しを取得できません。入力内容を確認し、もう一度開いてください。";
  const title = "次回の定期に何が残る？";
  const summary = el("summary", title);
  const status = el("p", "", "hc-quiet", {role: "status"});
  const rows = el("div");
  const node = el("details", null, "rx-next-regular", summary, status, rows);
  bindDisclosureEscape(node);
  const {grid} = form;
  let active = null, review = null, compared = null;
  const retry = el("button", "前回ともう一度比較する", "button", {type: "button", onclick: () => {
    if (review || !active?.mismatch || !active.current()) return;
    summary.focus();
    clear();
    return retryPreview();
  }});
  function place() {
    if (review) return;
    const inline = form.dataset.stage === "lines" && grid.onetime?.hasControls();
    if (inline && node.parentNode !== grid.legend.parentNode) grid.legend.after(node);
    if (!inline && node.parentNode !== comparison) comparison.append(node);
  }
  // A defaults or dispensing refresh retires the optional read, not the displayed
  // comparison. Only sync(data) and sync(null) replace or retire its basis.
  function clear() {
    active = null;
    summary.textContent = title;
    node.open = false;
    status.textContent = "";
    rows.replaceChildren();
  }
  function paint(data, {sent, medication}, followups) {
    const {current, details, reason, expanded, status: state} = data || {};
    const review = rxUnlistedReview(followups || {status: data?.zero_dispense_status, candidates: [], unresolved: []});
    const available = state === "ready" || state === "unknown" || state === "failed" && data.zero_dispense_status === "failed";
    if (!expanded || !available || !["edit", "registration"].includes(data.owner) || !Array.isArray(details) ||
        !details.length || details.length !== current?.length) {
      status.textContent = reason ? reason + "。次回の見通しは未判定です。" : unavailable;
      return;
    }
    // Only share an identical next-time sentence and evidence for the same stored line.
    // An unfamiliar sentence stays intact and separate, never inferred from its label.
    const groups = [], held = new Map(), reminders = new Map();
    // A transfer can have a source row without being a pending follow-up.
    const candidate = entry => entry.position == null && entry.reference === "previous_zero_dispense" &&
      entry.classification !== "ends_this_time";
    const match = entry => review.items.find(item => rxUnlistedKey(item) === rxUnlistedKey(entry.source_ref) &&
      item.revision === entry.source_ref.revision);
    // Fold names only to decide when to show row labels. Matching still uses the original name.
    const repeated = new Set(), seen = new Set();
    for (const {drug} of sent) {
      const key = rxSourceFold(drug.drug_name);
      if (seen.has(key)) repeated.add(key);
      seen.add(key);
    }
    details.forEach((entry, i) => {
      const line = current[i];
      if (!line?.drug_name || !line.text || !entry.label || !Array.isArray(entry.reasons) ||
          !["position", "drug_name", "timing", "source_ref"].every(key => rxEqual(entry[key], line[key]))) throw new Error();
      // A held or superseded source must not suppress another drug's valid outlook.
      if (candidate(entry) && followups && !match(entry)) {
        const key = rxUnlistedKey(entry.source_ref);
        const pending = key && review.held.filter(r => rxUnlistedKey(r) === key && entry.reasons.includes(r.reason) &&
          r.source_info?.drug_name === entry.drug_name);
        if (entry.classification !== "insufficient_basis" || pending?.length !== 1) return;
        held.set(key, pending[0]);
      }
      const {timing, ...basis} = entry;
      const parts = line.text.match(/^([^。]+)。(次回[^。]+)$/u);
      const known = Object.hasOwn(RX_TIMINGS, timing) && parts?.[1].startsWith("今回の" + RX_TIMINGS[timing] + "は");
      const mergeable = known && Number.isInteger(line.position) && line.position > 0;
      const previous = groups.at(-1);
      const now = {timing, text: parts?.[1] || line.text};
      const next = parts?.[2];
      if (mergeable && previous?.mergeable && previous.next === next && rxEqual(previous.basis, basis) &&
          !previous.instructions.some(item => item.timing === timing)) previous.instructions.push(now);
      else groups.push({basis, next, mergeable, instructions: [now]});
    });
    const {table, body} = rowTable(["薬・次回の扱い", "今回の指示", "次回の条件・根拠"],
      {className: "rx-forecast", label: "今回の指示と次回の定期の見通し"});
    const shown = new Set();
    for (const {basis: entry, instructions, next} of groups) {
      instructions.sort((a, b) => RX_DOSE_TIMING_ORDER.indexOf(a.timing) - RX_DOSE_TIMING_ORDER.indexOf(b.timing));
      const period = entry.period_confirmed ? "期間確定済み" : periods[entry.period_status] || "期間の確定状況不明";
      const pending = held.get(rxUnlistedKey(entry.source_ref));
      const notes = [...new Set(entry.reasons.filter(key => !described.has(key) &&
        !(key === "ambiguous_dispense_breakdown" && entry.reasons.some(k => ["delivery_conflict", "delivery_missing"].includes(k))) &&
        !(entry.position == null && ["stop", "transfer", "replace", "switch", "ended"].includes(key))).map(key => {
        if (pending?.reason === key) return rxUnlistedHeld([pending])[0].textContent.replace(/。$/, "");
        if (key === "care_transfer") {
          const day = entry.transfer_on;
          // The server can trace a copied row back to a previous transfer. Only a
          // decision on this very row supplies a local date to compare against.
          const local = medication?.medication_changes?.find(item => item?.relation === key && item.position === entry.position);
          if (!Number.isInteger(entry.position) || sent[entry.position - 1]?.drug.drug_name !== entry.drug_name ||
              entry.source_ref || entry.transfer_evidence !== "pharmacist" ||
              typeof day !== "string" || !isDayValue(day) || day.startsWith("0000") ||
              !Number.isFinite(dayOf(day).getTime()) || shiftDay(day, 0) !== day || local && local.starts_on !== day) throw new Error();
          return `転院（発効日 ${day}、薬剤師が指定）`;
        }
        return Object.hasOwn(reasons, key) ? reasons[key] : "変更の根拠を確認してください";
      }))];
      const stock = entry.stock;
      const amount = Number.isSafeInteger(stock?.days) && stock.days > 0 ? stock.days + "日分" : "";
      const stockText = stock?.status === "partial" ? "手持ちの一部を活用済み" :
        amount && (stock.status === "reserved" ? "手持ちから" + amount + "を予定" :
          stock.status === "used" ? amount + "を活用済み" : "");
      const ref = entry.source_ref;
      const key = rxUnlistedKey(ref);
      const found = candidate(entry) && key && match(entry);
      const evidence = found && !shown.has(key) ? el("details", null, "rx-evidence",
        el("summary", "元の薬を確認", "text-button"), rxUnlistedEvidence(found)) : null;
      if (found) shown.add(key);
      const source = ref ? `処方ID ${ref.source_prescription_id} 第${ref.source_prescription_version}版 ${ref.source_position}行目` : "";
      if (entry.label === "次回要確認") {
        const why = notes[0] || (entry.confirmation_only ? "前回の調整を確認" : period);
        reminders.set(key || entry.position, [entry.drug_name, why].join("　"));
      }
      const flags = [period, entry.recheck_required && "次回に再照合が必要", entry.confirmation_only && "確認のみ"];
      // Preview positions address the submitted draft. Show the editor's RP and drug labels,
      // never a stored position or an ordinal inferred from the timing groups.
      const target = Number.isInteger(entry.position) && sent[entry.position - 1];
      const location = target?.drug?.drug_name === entry.drug_name && repeated.has(rxSourceFold(entry.drug_name)) && target.row.drugLabel;
      const repeatsLabel = entry.label === "次回要確認" && next === "次回は要確認";
      body.append(plainRow([
        el("div", null, "", el("strong", entry.drug_name), location ? el("p", location, "hc-quiet") : null, el("span", entry.label)),
        el("div", null, "rx-now", ...instructions.map(item => el("span", item.text))),
        el("div", null, "", next && !repeatsLabel ? el("p", next) : null, notes.length ? el("p", notes.join("。") + "。") : null,
          stockText && el("p", (stock.scope === "previous" ? "前回の処方　" : "今回の処方　") + stockText),
          el("p", flags.filter(Boolean).join("・"), "hc-quiet"), source && el("p", source, "hc-quiet"), evidence),
      ], {rowHeader: true}));
    }
    rows.replaceChildren(...(groups.length ? [table] : []), ...rxUnlistedHeld(review.held.filter(r => held.get(rxUnlistedKey(r)) !== r)));
    if (reminders.size) active.reminder = [...reminders.values()][0] +
      (reminders.size > 1 ? "　ほか" + (reminders.size - 1) + "薬" : "");
    const note = followups || review.status !== "ok" ? rxUnlistedStatus(review, true) : "";
    status.textContent = [reason || "次回の処方や日付は確定しません。", note].filter(Boolean).join("　");
    return review.status === "ok" || review.status === "not_requested";
  }
  const basis = data => JSON.stringify([data.digest, data.comparison_state, data.previous,
    data.differences, data.instruction_comparison, data.three_layer?.dispensing_sources, data.regular_references,
    data.dispensing_link?.source, data.onetime_carry, data.zero_dispense?.status, data.zero_dispense?.revision]);
  function mismatch() {
    active.mismatch = true;
    summary.textContent = title;
    status.textContent = review ? "比較元が変わりました。入力に戻って、前回ともう一度比較してください。" :
      "比較元が変わりました。前回と比較し直してから、見通しを開いてください。";
    if (review) rows.replaceChildren();
    else if (rows.firstElementChild !== retry) rows.replaceChildren(retry);
  }
  function sync(data) {
    // null retires the displayed comparison. A scope check without data does not.
    if (data !== undefined) compared = data ? basis(data) : null;
    if (active && !active.current()) clear();
    if (active && (active.mismatch || compared && active.basis && active.basis !== compared)) mismatch();
    else if (active && compared) active.basis = compared;
    place();
  }
  node.ontoggle = async () => {
    if (!node.open) {
      if (!active?.loaded || active.mismatch || !active.current()) return clear();
      active.collapsed = true;
      if (active.reminder) summary.textContent = title + "　" + active.reminder;
      return;
    }
    summary.textContent = title;
    if (active?.collapsed && !active.mismatch && active.current() && (!review || review.current())) {
      active.collapsed = false;
      return;
    }
    const attempt = active = {current: () => false};
    rows.replaceChildren();
    status.textContent = "次回の見通しを確認しています…";
    try {
      const request = capture(review?.submission);
      if (!request || !request.current() || review && !review.current()) {
        status.textContent = "必要な欄を確認してから、もう一度開いてください。";
        return;
      }
      attempt.current = request.current;
      attempt.basis = compared;
      const panel = node.closest(".review-details");
      const initialScroll = panel?.scrollTop, focus = document.activeElement;
      const result = await inspect(request.submission, {entry_summary: true, next_regular_outlook: true});
      if (attempt !== active || attempt.mismatch || !node.open) return;
      if (!attempt.current() || review && !review.current()) return clear();
      attempt.basis = basis(result);
      if (compared && attempt.basis !== compared) return mismatch();
      // WebKit can reset the review's scroll position when the loading text is replaced.
      const scroll = panel?.scrollTop;
      attempt.loaded = paint(result.next_regular_outlook, request.submission.submitted, result.zero_dispense);
      if (!panel || !panel.contains(node) || !summary.offsetHeight) return;
      if (panel.scrollTop !== scroll) panel.scrollTop = scroll;
      if (scroll !== initialScroll || document.activeElement !== focus) return;
      // fitReview reserves the sticky patient and pager in the panel's scroll padding.
      const first = rows.querySelector("strong");
      if (first && first.getBoundingClientRect().bottom > panel.getBoundingClientRect().bottom) {
        summary.scrollIntoView({block: "start", inline: "nearest"});
      }
    } catch {
      if (active === attempt && !attempt.mismatch && node.open) status.textContent = unavailable;
    }
  };
  return {place, clear, sync,
    register(checked, submission, current) {
      review = {submission, current};
      sync(checked);
      return node;
    },
    back() {
      if (!review) return;
      review = null;
      sync();
    }};
}

// Only the explicit create review can choose a second registration. Its opaque
// review covers *all* conflicts, including those outside the displayed sample.
function rxRegistrationReview(patientId, checked, current, {sourceVersions, patientCaution, submission, pharmacist}) {
  // The review belongs to the submitted rows. A book proposal has no period decision until its pairs are chosen.
  function reviewPeriods() {
    const {input: {lines}, periods: {period_origins: origins, period_context: context}} = submission;
    const missing = lines.filter(line => !line.started_on);
    const complete = !missing.length;
    const box = pharmacist && complete ? el("input", null, "", {type: "checkbox", name: "confirm_periods"}) : null;
    const summary = el("p", "", "hc-quiet rx-period-summary", {role: "status"});
    const node = el("div", null, "", summary);
    const label = box && el("label", null, "rx-confirm-periods", box, el("span", "服用期間も確定する（薬剤師）"));
    if (label) node.append(label);
    let shown;
    function apply(review) {
      if (!review || typeof review.digest !== "string" || !/^[a-f0-9]{64}$/.test(review.digest) ||
          ![review.can_register, review.can_confirm, review.initial_checked].every(value => typeof value === "boolean") ||
          ![review.previous_rps, review.individual_rps].every(n => Number.isSafeInteger(n) && n >= 0 && n <= lines.length) ||
          !Array.isArray(review.periods) || review.periods.length !== lines.length ||
          review.periods.some((p, i) => !p || p.origin !== origins[i].origin || p.rp_no !== lines[i].rp_no ||
            (p.started_on || null) !== (lines[i].started_on || null) || (p.ended_on || null) !== (lines[i].ended_on || null))) {
        throw new Error("服用期間を照合できません。入力を残しています。もう一度確認してください。");
      }
      if (!review.can_register) throw new Error("登録できません。職員の権限と処方の入力内容を確認してください。");
      const first = !shown;
      if (box) {
        box.disabled = label.hidden = !review.can_confirm;
        if (first) box.checked = review.can_confirm && review.initial_checked && !context.auto_used &&
          origins.every(item => item.origin === "manual");
        else if (!review.can_confirm || review.digest !== shown.digest) box.checked = false;
      }
      shown = review;
      const ends = new Map();
      for (const {previous_end: day, origin, rp_no} of review.periods) {
        if (!day || !["auto", "batch_reference"].includes(origin)) continue;
        if (!ends.has(day)) ends.set(day, new Set());
        ends.get(day).add("剤" + rp_no);
      }
      const unknown = review.periods.some(p => p.started_on && p.origin === "unknown_draft");
      const state = !complete ? "処方全体の期間は未確定で登録します。" :
        !box || box.disabled ? "服用期間は未確定で登録します。" : "";
      summary.textContent = [state,
        !complete && "開始日が空欄の薬　" + missing.map(line => {
          const position = lines.indexOf(line) + 1;
          const pending = Array.isArray(checked.medication_changes) && checked.medication_changes.some(item =>
            item?.position === position && item.role === "temporary" && item.confirmation === "pending");
          return `剤${line.rp_no} ${line.drug_name}` + (pending ? "　臨時・未確認" : "");
        }).join("、"),
        !complete && !pharmacist && review.previous_rps > 0 && "開始日の確認と期間の確定は薬剤師に引き継いでください。",
        unknown && "由来が不明な開始日があります。原本で確認してください。",
        `服用開始日　前回由来 ${review.previous_rps}剤・個別指定 ${review.individual_rps}剤`,
        ...[...ends].map(([day, rps]) => `前回${day}まで　${[...rps].join("、")}`)].filter(Boolean).join("\n");
    }
    if (checked.digest !== null) apply(checked.period_review);
    else {
      if (box) box.disabled = label.hidden = true;
      summary.textContent = "調剤資料との対応を選ぶと、服用期間を確認できます。";
    }
    return {node, box, apply, get review() {return shown;}};
  }

  const periods = reviewPeriods();
  const {registration, matches = [], more_matches: more, header} = checked;
  const legacy = Array.isArray(matches) && matches.some(match => match?.reason === "legacy_projection_only");
  const invalid = () => {
    const subject = legacy ? "登録済みの処方" : "同じ交付日の処方";
    throw new Error(subject + "を照合できません。入力を残しています。もう一度確認してください。");
  };
  if (!Array.isArray(matches)) invalid();
  const conflicts = matches.filter(match => {
    const conflict = ["same_source", "same_institution", "legacy_projection_only"].includes(match?.reason);
    if (!match || conflict !== match.conflict) invalid();
    return conflict;
  });
  if (!conflicts.length && registration === undefined) return {periods, decision: null};

  const {count, review, digests} = registration || {};
  // A hidden candidate may also be a paper registered under a corrected issue date.
  const sameDay = !legacy && count === conflicts.length;
  const reasons = {additional: "追加処方", other_department: "別診療科", distinct: sameDay ? "同日交付の別処方" : "別の処方箋"};
  const choices = Object.keys(reasons).map(key => digests?.[key]);
  const digest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  const validDay = day => isDayValue(day) && Number.isFinite(dayOf(day).getTime()) && shiftDay(day, 0) === day;
  if (!Number.isSafeInteger(count) || count < 1 || conflicts.length !== Math.min(count, 5) ||
      (count > conflicts.length && more !== true) || !digest(review) || !validDay(header?.issued_on) ||
      !choices.every(digest) || new Set(choices).size !== choices.length ||
      new Set(conflicts.map(match => match.id)).size !== conflicts.length ||
      conflicts.some(match => match.kind !== "prescription" || match.date_basis !== "issued" ||
        (match.reason === "legacy_projection_only" ? !validDay(match.issued_on) : match.issued_on !== header.issued_on) ||
        ![match.id, match.version].every(id => Number.isSafeInteger(id) && id > 0))) invalid();

  const reason = rxSelect("registration_reason", {"": "理由を選択", ...reasons});
  reason.required = true;
  const field = rxLabeled("別処方の理由", reason, "rx-registration-reason");
  const active = rxMatchScope(patientId, field, current);
  const total = count === conflicts.length ? count + "件" : count + "件のうち" + conflicts.length + "件を表示";
  const summary = el("p", null, "rx-registration-count",
    el("strong", (sameDay ? "同じ交付日の処方" : "登録済みの処方") + "　要確認 " + total),
    el("span", "別処方として登録すると処方と調剤作業が各1件増えます。"));
  if (conflicts.some(item => item.read_source_kind === "techo")) summary.append(el("span",
    "電子お薬手帳QRから登録済みの処方があります。同じ処方なら「既存を開く」で比較し、訂正は処方履歴から行ってください。", "hc-caution"));
  let viewer = null;
  const selected = () => !viewer?.open && !reason.disabled && Object.hasOwn(reasons, reason.value);
  const stale = () => {
    reason.disabled = true;
    for (const row of rows) row.setAttribute("aria-disabled", "true");
    reason.onchange();
    field.replaceChildren(el("span", "確認内容を照合できません。「中止」で入力に戻り、もう一度確認してください。", "hc-caution", {role: "alert"}));
  };
  const rows = conflicts.map(match => {
    const row = el("button", null, "lookup-row rx-registration-match", {type: "button", "aria-haspopup": "dialog"},
      rxMatchSummary(match, header.issued_on), el("span", "既存を開く", "lookup-id"));
    row.onclick = () => {
      if (viewer?.open || reason.disabled) return;
      if (!active()) {stale(); return;}
      // Reading is not an approval. A fresh, explicit choice must follow it.
      reason.value = "";
      reason.onchange();
      viewer = rxMatchDialog(patientId, {target: match, onMismatch: stale, sourceVersions, patientCaution}, row, active);
    };
    return row;
  });
  const decision = {
    evidence: [summary, ...rows], field, cancel: "中止",
    dismissMatches() {
      if (viewer?.open) viewer.close();
    },
    bind(send, changed) {
      reason.onchange = () => {send.disabled = !selected(); changed?.();};
      reason.onchange();
    },
    // No registration data lives in values, the QR draft or the next review.
    collect() {
      if (!selected()) return null;
      if (!active()) {stale(); return null;}
      const choice = reason.value;
      return {registration_choice: {action: "separate", reason: choice, review}};
    },
  };
  return {periods, decision};
}

// Q17/Q18: 処方の新規受付（prescription.preview/create）へ任意の dispensing_link を束ねる際の
// 共通確認・送信契約ヘルパー。pharmacy_editor.js の確認経路へそのまま差し込める。
function rxDispensingLinkReview(patientId, checked, linkSpec, current, onChange) {
  const linked = checked?.dispensing_link;
  if (!linked || !linkSpec) return null;
  const fromRead = typeof linkSpec.read_id === "string" && linkSpec.read_id.length > 0;
  const fromSource = Number.isSafeInteger(linkSpec.read_source_id) && linkSpec.read_source_id > 0 &&
    Number.isSafeInteger(linkSpec.expected_version) && linkSpec.expected_version > 0;
  if (fromRead === fromSource) {
    throw new Error("調剤資料の関連付け指定を確認できません。もう一度やり直してください。");
  }
  const rxLines = (checked.lines || []).map((line, index) => ({...line, position: index + 1}));
  const editor = rxDispensingCompareEditor(
    {...linked, prescription: {lines: rxLines}},
    {initialPairs: Array.isArray(linkSpec.pairs) && linkSpec.pairs.length ? linkSpec.pairs : linked.pairs, onChange},
  );
  const summary = el("p", null, "rx-dispensing-link-summary",
    el("strong", "処方と調剤資料を一緒に登録します。"),
    el("span", fromRead
      ? "処方 +1 ／ 調剤作業 +1 ／ 調剤資料 +1"
      : `処方 +1 ／ 調剤作業 +1 ／ 調剤資料 +0（調剤資料ID ${linkSpec.read_source_id} の版を更新します）`));
  const active = rxMatchScope(patientId, summary, current);
  return {
    evidence: [summary, editor.node], differences: editor.differences,
    collect(problems = null) {
      if (!active()) return null;
      const {pairs, errors} = editor.collect();
      if (errors.length) {
        problems?.show?.(errors.map(text => ({input: editor.node.querySelector("select, input"), text})));
        return null;
      }
      const dispensing_link = fromRead
        ? {read_id: linkSpec.read_id, ...(linkSpec.patient_confirmed ? {patient_confirmed: true} : {}), pairs}
        : {read_source_id: linkSpec.read_source_id, expected_version: linkSpec.expected_version, pairs};
      if (linkSpec.paper_patient_confirmed) dispensing_link.paper_patient_confirmed = true;
      return {dispensing_link};
    },
  };
}
const RX_EARLY_DISPENSING = "調剤日が交付日より前です。原本で日付を確かめ、調剤資料を選び直してください。";
// Keep the paper as the only prescription draft. A book can be chosen once, never by list order.
function rxDispensingChoice(patientId, draft, reads, issued, changed) {
  const books = reads?.books;
  const book = draft?.source_kind === "techo", canLink = rxCanConfirmDispensing();
  const container = el("div", null, "rx-field rx-field-wide", {"data-no-draft": "true"});
  const actor = hc.actor, scope = careScopeGuard();
  const active = () => scope() && hc.patient === patientId && scopeAllowsPatient(patientId) && rxCanConfirmDispensing();
  const advice = el("div", "", "hc-quiet", {role: "status"});
  const choices = new Map();
  const select = rxSelect("dispensing_choice", {"": "処方のみ登録"});
  select.className = "rx-dispensing-choice";
  const searchLabel = "保留中の調剤資料を探す";
  const load = el("option", searchLabel, "", {value: "load"});
  const searches = sectionRuntime({turn: 0}, "turn");
  let offset = 0, revision;
  const confirmations = el("div");
  const checks = new Map();
  const unavailable = link => link.read_id ? !books.has(link.read_id) && "linked" : reads?.unavailable(link);
  function registered(link, source) {
    if (link.read_id) books?.delete(link.read_id);
    reads?.observe([source]);
  }
  function expired() {
    const choice = choices.get(select.value);
    const state = choice && unavailable(choice.link);
    if (!state) return "";
    if (state === "linked") return "選んだ手帳は登録済みです。対象を選び直してください。";
    if (state === "voided") return "選んだ手帳は取り消されました。対象を選び直してください。";
    return "選んだ手帳の版が変わりました。対象を選び直してください。";
  }
  function identify(name, source) {
    const input = el("input", null, "", {type: "checkbox", name});
    input.onchange = () => changed();
    checks.set(name, input);
    confirmations.append(el("label", null, "rx-confirm-periods", input, el("span", `原本でこの患者の${source}と確認しました`)));
  }
  if (book) {
    if (draft.patient === "unknown") identify("patient_confirmed", "電子お薬手帳QR");
    advice.textContent = canLink ? "処方と調剤内容を登録" : "処方のみ登録します。調剤資料との照合は薬剤師が行います。";
  } else {
    if (!canLink && !books?.size) return null;
    if (canLink) container.append(rxLabeled("一緒に登録する調剤資料", select));
    select.append(el("option", "資料を選択", "", {value: "choose", disabled: true, hidden: true}), load);
    const add = (key, label, link, date, unknown = false) => {
      const option = el("option", label, "", {value: key});
      select.insertBefore(option, load);
      choices.set(key, {option, label, link, date, unknown});
    };
    for (const [id, {draft: item, label}] of books || []) {
      if (!canLink || ![item.patient, draft?.patient].every(value => ["match", "unknown"].includes(value))) continue;
      const key = "scan-" + choices.size;
      const text = `資料${choices.size + 1}　${label}　${item.record.lines[0]?.drug_name || "薬品名なし"}`;
      add(key, text, {read_id: id}, item.dispensed_on, item.patient === "unknown");
    }
    if (!canLink) advice.textContent = "参照のみ（照合は薬剤師が行います）　" + [...books.values()].map(x => x.label).join(" ／ ");
    else if (books?.size) advice.textContent = "選ばなかった電子お薬手帳QRは保存しません。";
    const clearHeld = () => {
      for (const [key, choice] of choices) {
        if (choice.link.read_id) continue;
        choice.option.remove();
        choices.delete(key);
      }
    };
    const restartSearch = () => {
      clearHeld();
      refresh(true);
    };
    select.onchange = async () => {
      checks.clear();
      confirmations.replaceChildren();
      const choice = choices.get(select.value);
      if (choice && draft?.patient === "unknown") identify("paper_patient_confirmed", "処方せんQR");
      if (choice?.unknown) identify("patient_confirmed", "電子お薬手帳QR");
      changed();
      if (select.value !== "load") {
        describe();
        return;
      }
      // Leave the search action selectable again without choosing prescription-only registration.
      select.value = "choose";
      select.disabled = true;
      const {signal, current} = searches.begin();
      advice.textContent = "保留中の調剤資料を確認しています。";
      try {
        const start = offset;
        const data = await api("hc/pharmacy/dispensing-sources", {patient: patientId, actor,
          ...(start ? {offset: start, revision} : {})}, {signal});
        if (!current() || !active() || !container.isConnected) return;
        if (!Array.isArray(data.items) || !data.revision || data.items.some(row => row.patient_id !== patientId)) throw new Error();
        if (start && data.revision !== revision) return restartSearch();
        if (!start) clearHeld();
        reads?.observe(data.items);
        // This page may itself reveal a restoration. Keep a fresh first page, never append to a retired list.
        if (start && !current()) return;
        for (const row of data.items) {
          const link = {read_source_id: row.read_source_id, expected_version: row.version};
          if (row.state !== "pending" || unavailable(link)) continue;
          const key = "held-" + row.read_source_id;
          const label = `調剤日 ${row.dispensed_on}　${row.source_institution}　資料ID ${row.read_source_id}・第${row.version}版`;
          add(key, label, link, row.dispensed_on);
        }
        offset += data.items.length;
        revision = data.revision;
        load.textContent = data.more ? "続きを探す" : searchLabel;
        load.disabled = !data.more;
        advice.textContent = "対象を選んでください。該当する資料がなければ「処方のみ登録」を選べます。";
      } catch (error) {
        if (!current() || !active() || !container.isConnected) return;
        if (error?.status === 409 && error.code === "version_conflict") return restartSearch();
        advice.textContent = "調剤資料を確認できません。選び直してください。";
      } finally {
        if (current()) select.disabled = false;
      }
    };
    issued.addEventListener("input", () => {if (choices.has(select.value)) describe();});
  }
  function describe() {
    const choice = choices.get(select.value);
    advice.textContent = expired() || (choice ? choice.label + (choice.date < issued.value ? "　" + RX_EARLY_DISPENSING : "") :
      "調剤資料は保存しません。");
  }
  container.append(advice, confirmations);
  const selected = () => {
    const link = book ? canLink && {read_id: draft.read_id} : choices.get(select.value)?.link;
    if (!link) return !book && select.value ? undefined : null;
    if (!book && unavailable(link)) return undefined;
    const result = {...link};
    for (const [name, input] of checks) {
      if (!input.checked) return undefined;
      result[name] = true;
    }
    return result;
  };
  const problem = () => {
    const reason = expired();
    if (reason) return {input: select, text: reason};
    if (choices.get(select.value)?.date < issued.value) return {input: select, text: RX_EARLY_DISPENSING};
    for (const input of checks.values()) {
      if (!input.checked) return {input, text: "原本で患者を確認してください。"};
    }
    if (selected() === undefined) return {input: select, text: "登録する調剤資料か「処方のみ登録」を選んでください。"};
    if (selected() && !active()) return {input: book ? container : select, text: "薬剤師と患者を確認できません。登録を中止しました。"};
    return null;
  };
  const refresh = (restartList = false) => {
    for (const [key, choice] of choices) {
      const {link, option} = choice;
      const state = unavailable(link);
      if (!state || choice.expired === state) continue;
      choice.expired = state;
      option.disabled = true;
      if (link.read_source_id) {
        option.textContent = `資料ID ${link.read_source_id}（選択不可）`;
        restartList = true;
      }
      if (select.value === key) {
        checks.clear();
        confirmations.replaceChildren();
        describe();
        changed();
      }
    }
    // A restored edition can be absent from a previously exhausted list. Never select it automatically.
    if (restartList) {
      searches.cancel();
      select.disabled = false;
      if (select.value === "choose") advice.textContent = "調剤資料が更新されました。保留中の調剤資料をもう一度探してください。";
      offset = 0;
      revision = undefined;
      load.disabled = false;
      load.textContent = searchLabel;
    }
  };
  const reviewState = () => {
    if (book) {
      if (!canLink) return null;
      const unchecked = [...checks.values()].find(input => !input.checked);
      return {label: "電子お薬手帳QRとの登録",
        detail: draft.patient === "unknown" ? "QR未登録　原本で患者を確認" : "電子お薬手帳QR",
        target: () => unchecked || null, signature: JSON.stringify(["book", draft.read_id, unchecked ? "unchecked" : "confirmed"])};
    }
    const choice = choices.get(select.value);
    if (!choice) return null;
    const unchecked = [...checks.values()].find(input => !input.checked);
    const qr = choice.unknown || draft?.patient === "unknown" ? "QR未登録　" : "";
    return {label: "一緒に登録する調剤資料", detail: qr + choice.label + (unchecked ? "　原本で患者を確認" : ""),
      target: () => unchecked || select, signature: JSON.stringify(["choice", choice.link, !unchecked])};
  };
  return {container, selected, problem, refresh, expired, registered, reviewState};
}

// The same dialog owns the correspondence, the optional separate-registration reason,
// the period choice and the one approval. An earlier response can never enable a later choice.
function rxJoinedDecision(patientId, checked, link, registration, periods, current, inspect, equal, prepConflict) {
  const {box} = periods;
  const status = el("span", "", "hc-quiet", {role: "status"});
  const layers = el("div"), cancel = registration?.cancel || "戻る";
  let send, turn = 0, approved = null, expired = false, conflict = null, reviewedLink;
  const review = rxDispensingLinkReview(patientId, checked, link, current, () => refresh());
  const comparison = el("section", null, "rx-joined-review", ...review.evidence);
  const inputs = problems => {
    const separate = registration?.collect();
    if (registration && !separate) return null;
    const chosen = review.collect(problems);
    if (!chosen) return null;
    return {...chosen, ...(separate ? {registration_choice: separate.registration_choice} : {}),
      ...(box?.checked ? {confirm_periods: true} : {})};
  };
  function clear() {
    send.disabled = true;
    approved = null;
    layers.replaceChildren();
    review.differences.replaceChildren();
    return ++turn;
  }
  async function refresh() {
    if (!send) return;
    const token = clear();
    if (expired) return;
    const pending = inputs();
    if (!pending) {
      status.textContent = "行の対応と、必要な理由を選んでください。";
      return;
    }
    status.textContent = "処方と調剤資料を照合しています。";
    try {
      const data = await inspect(pending);
      if (token !== turn || !send.isConnected) return;
      const dl = data.dispensing_link;
      const same = ["header", "lines", "prep_groups", "mixes", "instructions", "paper_origin", "matches",
        "registration", "previous", "differences", "remember", "duplicate", "unverified_products"];
      if (!equal(inputs(), pending) || !same.every(k => equal(data[k], checked[k])) ||
          !equal(dl.source, checked.dispensing_link.source) || !data.three_layer?.layers?.dispensed?.present) {
        throw new Error("照合中に対象が変わりました。入力に戻り、もう一度確認してください。");
      }
      const prior = periods.review;
      if (prior && (!equal(prior.periods, data.period_review?.periods) ||
          equal(reviewedLink, pending.dispensing_link) && !equal(prior, data.period_review))) {
        throw new Error("服用期間の根拠が変わりました。入力に戻り、もう一度確認してください。");
      }
      periods.apply(data.period_review);
      reviewedLink = pending.dispensing_link;
      // The combined digest includes the checkbox, but the first pairs were checked without it.
      if (box && box.checked !== Boolean(pending.confirm_periods)) return box.onchange();
      review.differences.replaceChildren(rxDispensingDifferences(dl));
      layers.replaceChildren(rxThreeLayerView(data.three_layer, true, data));
      approved = {pending, digest: data.digest, period: periods.review.digest};
      status.textContent = "処方と調剤資料の対応を確認してください。";
      send.disabled = false;
    } catch (error) {
      if (token !== turn || !send.isConnected) return;
      const preparation = error.code === "invalid_fields" && current() && prepConflict?.(error);
      if (error.code === "version_conflict" || preparation) {
        conflict = error;
        invalidate(preparation || error.message);
      } else status.textContent = error.message || "照合できません。入力に戻ってください。";
    }
  }
  function invalidate(reason) {
    if (!send || expired) return;
    const focused = document.activeElement === send || comparison.contains(document.activeElement);
    expired = true;
    clear();
    comparison.replaceChildren(el("strong", "調剤資料との照合を中止しました。", "hc-caution"));
    status.textContent = reason + `「${cancel}」で入力に戻れます。`;
    if (focused) send.previousElementSibling?.focus();
  }
  return {
    evidence: [...(registration?.evidence || []), comparison, layers],
    field: el("div", null, "", ...(registration ? [registration.field] : []), status),
    cancel,
    invalidate,
    get conflict() {return conflict;},
    bind(button) {
      send = button;
      if (box) {
        const update = box.onchange;
        box.onchange = () => {update(); refresh();};
      }
      // reviewAction attaches the dialog immediately after binding its controls.
      button.disabled = true;
      if (registration) registration.bind(button, refresh);
      else Promise.resolve().then(refresh);
    },
    collect(problems) {
      if (!approved || !equal(approved.pending, inputs(problems))) return null;
      return {...approved.pending, expected_digest: approved.digest, expected_period_digest: approved.period};
    },
  };
}

function rxDispensingReceipt(source, record, link) {
  return Number.isSafeInteger(source?.read_source_id) && source.read_source_id > 0 &&
    (!link.read_source_id || source.read_source_id === link.read_source_id) &&
    source.patient_id === record.patient_id && source.prescription_id === record.prescription_id &&
    source.prescription_version === record.version && source.state === "linked" &&
    source.version === (link.expected_version ?? 1) + 1;
}

function rxCheckedDispensing(data, link, equal) {
  const source = data?.source;
  if (source?.read_source_kind !== "techo" || !source.dispensed_on || !Array.isArray(source.lines) ||
      !source.lines.length || source.lines.some((line, index) => line.position !== index + 1) ||
      !["pairs", "proposals", "unmatched", "comparisons"].every(key => Array.isArray(data[key]))) return false;
  if (link.read_id ? source.state !== "preview" || source.read_source_id !== null || source.version !== null :
      !["pending", "stale"].includes(source.state) || source.read_source_id !== link.read_source_id ||
      source.version !== link.expected_version) return false;
  if (!link.pairs) return !data.pairs.length;
  const sorted = pairs => [...pairs].sort((a, b) => (a.source_position || 0) - (b.source_position || 0) ||
    (a.prescription_position || 0) - (b.prescription_position || 0));
  return equal(sorted(data.pairs), sorted(link.pairs));
}
