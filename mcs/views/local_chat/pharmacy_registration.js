"use strict";

// Only the explicit create review can choose a second registration. Its opaque
// review covers *all* conflicts, including those outside the displayed sample.
function rxRegistrationReview(patientId, checked, current) {
  const {registration, matches = [], more_matches: more, header} = checked;
  const invalid = () => {throw new Error("同じ交付日の処方を照合できません。入力を残しています。もう一度確認してください。");};
  if (!Array.isArray(matches)) invalid();
  const conflicts = matches.filter(match => {
    const conflict = ["same_source", "same_institution"].includes(match?.reason);
    if (!match || conflict !== match.conflict) invalid();
    return conflict;
  });
  if (!conflicts.length && registration === undefined) return null;

  const reasons = {additional: "追加処方", other_department: "別診療科", distinct: "同日交付の別処方"};
  const {count, review, digests} = registration || {};
  const choices = Object.keys(reasons).map(key => digests?.[key]);
  const digest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  if (!Number.isSafeInteger(count) || count < 1 || conflicts.length !== Math.min(count, 5) ||
      (count > conflicts.length && more !== true) || !digest(review) ||
      !choices.every(digest) || new Set(choices).size !== choices.length ||
      new Set(conflicts.map(match => match.id)).size !== conflicts.length ||
      conflicts.some(match => match.kind !== "prescription" || match.date_basis !== "issued" ||
        !header.issued_on || match.issued_on !== header.issued_on ||
        ![match.id, match.version].every(id => Number.isSafeInteger(id) && id > 0))) invalid();

  const reason = rxSelect("registration_reason", {"": "理由を選択", ...reasons});
  reason.required = true;
  const field = rxLabeled("別処方の理由", reason, "rx-registration-reason");
  const active = rxMatchScope(patientId, field, current);
  const total = count === conflicts.length ? count + "件" : count + "件のうち" + conflicts.length + "件を表示";
  const summary = el("p", null, "rx-registration-count",
    el("strong", "同じ交付日の処方　要確認 " + total),
    el("span", "別処方として登録すると処方と調剤作業が各1件増えます。"));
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
      rxMatchSummary(match, true), el("span", "既存を開く", "lookup-id"));
    row.onclick = () => {
      if (viewer?.open || reason.disabled) return;
      if (!active()) {stale(); return;}
      // Reading is not an approval. A fresh, explicit choice must follow it.
      reason.value = "";
      reason.onchange();
      viewer = rxMatchDialog(patientId, {target: match, onMismatch: stale}, row, active);
    };
    return row;
  });
  return {
    evidence: [summary, ...rows], field, cancel: "中止",
    bind(send) {
      reason.onchange = () => {send.disabled = !selected();};
      reason.onchange();
    },
    // No registration data lives in values, the QR draft or the next review.
    collect() {
      if (!selected()) return null;
      if (!active()) {stale(); return null;}
      const choice = reason.value;
      return {registration_choice: {action: "separate", reason: choice, review}, expected_digest: digests[choice]};
    },
  };
}

// Q17/Q18: 処方の新規受付（prescription.preview/create）へ任意の dispensing_link を束ねる際の
// 共通確認・送信契約ヘルパー。pharmacy_editor.js の確認経路へそのまま差し込める。
function rxDispensingLinkReview(patientId, checked, linkSpec, current) {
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
    {initialPairs: Array.isArray(linkSpec.pairs) && linkSpec.pairs.length ? linkSpec.pairs : linked.pairs},
  );
  const summary = el("p", null, "rx-dispensing-link-summary",
    el("strong", "新規処方と調剤資料を同時に確定します"),
    el("span", fromRead
      ? "処方 +1 ／ 調剤作業 +1 ／ 調剤資料 +1（確定後に読取を消費します）"
      : `処方 +1 ／ 調剤作業 +1 ／ 調剤資料 +0（調剤資料ID ${linkSpec.read_source_id} の版を更新します）`));
  const active = rxMatchScope(patientId, summary, current);
  return {
    evidence: [summary, editor.node],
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
      return {dispensing_link};
    },
  };
}
