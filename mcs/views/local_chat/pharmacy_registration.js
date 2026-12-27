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
