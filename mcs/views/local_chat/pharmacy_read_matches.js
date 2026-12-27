"use strict";

// The input date can still be blank on a medication book. Label each candidate's own
// dates and never infer an issue date from a dispensing date or a matching medicine.
function rxMatchSummary(match, issued) {
  const reasons = {
    same_source: "交付日と処方元が同じ",
    same_institution: "交付日と医療機関が同じ（診療科は未確認）",
    recent_source: "同じ処方元の処方（調剤日以前）",
    same_drugs: issued ? "交付日と薬が同じ" : "調剤日と同じ日に交付・薬が同じ",
    same_dispensed_on: "調剤日が同じ",
  };
  const groups = {different: [], unknown: [], same: []};
  for (const [key, label] of [["drug", "薬"], ["usage", "用法"], ["days", "日数"]]) {
    const state = match.differences?.[key];
    groups[Object.hasOwn(groups, state) ? state : "unknown"].push(label);
  }
  const differences = [[groups.different, "は異なる"], [groups.unknown, "は比較できません"], [groups.same, "は同じ"]]
    .filter(([fields]) => fields.length).map(([fields, text]) => fields.join("・") + text);
  const dates = [match.date_basis === "issued" && "交付日 " + dayLabel(match.issued_on),
    match.dispensed_on && "調剤日 " + dayLabel(match.dispensed_on)].filter(Boolean);
  const kind = match.kind === "dispensing" ? "調剤資料" : "処方";
  const reason = Object.hasOwn(reasons, match.reason) ? reasons[match.reason] : "理由を確認できません";
  return el("span", null, "lookup-name",
    el("strong", dates.join(" ／ ") + "　" + rxSourceName(match)),
    el("span", (match.conflict ? "要確認" : "参考") + "　" + reason),
    el("span", differences.join(" ／ ")),
    el("small", kind + "ID " + match.id + "・第" + match.version + "版"));
}

function rxMatchScope(patientId, trigger, current) {
  const scope = careScopeGuard();
  return () => trigger.isConnected && !document.hidden && current() && scope() &&
    hc.patient === patientId && scopeAllowsPatient(patientId) && hc.staff.some(row => row.staff_id === hc.actor && row.active);
}

function rxMatchButton(patientId, data, current) {
  if (!Array.isArray(data?.matches) || !data.matches.length) return null;
  const trigger = el("button", null, "text-button rx-match-button", {type: "button", "aria-haspopup": "dialog"});
  // A preview may arrive while the operator is reading. Keep the owner and the open
  // comparison intact. Only the next click uses the new candidates and their scope.
  trigger.updateMatches = next => {
    const matches = Array.isArray(next?.matches) ? next.matches : [];
    const comparison = {matches, more: next?.more_matches, reading: Boolean(next?.record),
      issued: Boolean(next?.record?.issued_on || next?.header?.issued_on)};
    trigger.hidden = !matches.length;
    trigger.textContent = matches.some(match => match?.conflict) ? "候補を確認" : "候補を見る";
    const valid = rxMatchScope(patientId, trigger, current);
    trigger.onclick = () => {
      if (!trigger.hidden && valid()) rxMatchDialog(patientId, comparison, trigger, valid);
    };
  };
  trigger.updateMatches(data);
  return trigger;
}

function rxMatchDialog(patientId, {matches = [], more, reading, issued, target, onMismatch}, trigger, valid) {
  // In a registration review the candidates are already listed. Open one directly for reading only.
  const title = target ? "既存の処方" : reading ? "読み取り時の内容と比較" : "入力内容と比較";
  const dialog = el("dialog", null, "action-review patient-lookup rx-match-dialog", {"aria-label": title});
  const close = el("button", target ? "登録確認に戻る" : "閉じる", "text-button", {type: "button", onclick: () => dialog.close()});
  const patient = rxPatient(patientId)[1];
  const head = el("div", null, "lookup-head", el("h2", title), el("p", patient, "state-note"), close);
  const list = el("div", null, "lookup-list", {role: "group", "aria-label": "候補一覧"});
  const detail = el("div", null, "lookup-list", {hidden: true});
  const reads = sectionRuntime({turn: 0}, "turn");
  const active = () => {
    if (!dialog.open) return false;
    if (valid()) return true;
    dialog.close();
    return false;
  };

  const open = (match, row) => {
    if (!active() || list.hidden) return;
    const back = target ? null : el("button", "候補一覧に戻る", "text-button", {type: "button", onclick: () => {
      if (!active()) return;
      reads.cancel();
      detail.hidden = true;
      detail.replaceChildren();
      list.hidden = false;
      row.focus();
    }});
    const view = el("div");
    const load = async () => {
      if (!active() || detail.hidden) return;
      const {signal, current: fresh} = reads.begin(active);
      view.replaceChildren(el("p", "処方を読み込んでいます…", "state-note", {role: "status"}));
      try {
        const data = await api("hc/pharmacy/prescriptions", {patient: patientId, id: match.id}, {signal});
        if (!fresh()) return;
        const rx = data?.items?.[0];
        if (!Array.isArray(data?.items) || data.items.length !== 1 || rx?.patient_id !== patientId ||
            rx.prescription_id !== match.id || rx.version !== match.version || rx.voided_at !== null ||
            rx.issued_on !== match.issued_on || (rx.dispensed_on ?? null) !== (match.dispensed_on ?? null)) {
          onMismatch?.();
          view.replaceChildren(readProblem("候補の処方を照合できません。最新の処方歴を確認してください。"));
          return;
        }
        view.replaceChildren(rxReadView(rx));
      } catch {
        if (fresh()) view.replaceChildren(readProblem("処方を読み込めませんでした。", null, load, active));
      }
    };
    list.hidden = true;
    detail.hidden = false;
    detail.replaceChildren(el("div", null, "hc-inline", back,
      el("h3", "処方ID " + match.id + "　" + rxSourceName(match), "lookup-name")), view);
    detail.scrollTop = 0;
    (back || close).focus();
    load();
  };

  if (more) list.append(el("p", "候補の一部を表示しています。ほかの処方は処方歴で確認できます。", "state-note"));
  for (const match of matches) {
    if (![match?.id, match?.version].every(n => Number.isSafeInteger(n) && n > 0) ||
        !(match.kind === "prescription" && match.date_basis === "issued" && match.issued_on ||
          match.kind === "dispensing" && match.date_basis === "dispensed" && match.dispensed_on)) {
      list.append(readProblem("候補の情報を確認できません。最新の処方歴を確認してください。"));
      continue;
    }
    const summary = rxMatchSummary(match, issued);
    if (match.kind === "dispensing") {
      list.append(el("div", null, "lookup-row", summary));
    } else {
      const row = el("button", null, "lookup-row", {type: "button"}, summary, el("span", "処方を見る", "lookup-id"));
      row.onclick = () => open(match, row);
      list.append(row);
    }
  }
  dialog.append(head, list, detail);
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  document.body.append(dialog);
  dialog.showModal();
  const watch = watchReviewOwner(trigger, dialog, null);
  dialog.onclose = () => {
    watch?.disconnect();
    reads.cancel();
    dialog.remove();
    if (!valid() || (document.activeElement !== document.body && !dialog.contains(document.activeElement))) return;
    // A preview with no candidates may have hidden the opener while the dialog was open.
    const form = trigger.closest("form");
    restoreFocus(trigger, form?.querySelector('[name="issued_on"]'), form?.querySelector(".rx-next"));
  };
  if (target) open(target, trigger);
  else (list.querySelector("button") || close).focus();
  return dialog;
}

// Q18: 既存処方を開く（純粋閲覧）・調剤資料として保留・既存処方へ照合記録・資料履歴からの解除/取消/復元を
// 同じ画面の権限境界の中で実行する。新規処方の登録や調剤作業は増やさない。
function rxReconcileActions({patientId, patientVersion, readId = null, source = null, match = null,
    canClinical = false, onDone = null, isCurrent = () => true}) {
  const box = el("div", null, "rx-reconcile-actions");
  const status = el("p", "", "hc-quiet", {role: "status"});
  const run = async (action, extra = {}) => {
    if (!isCurrent()) return;
    status.textContent = "確認しています…";
    try {
      const base = {patient_id: patientId, expected_patient_version: patientVersion, action, ...extra};
      if (readId) base.read_id = readId;
      else if (source) {
        base.read_source_id = source.read_source_id;
        base.expected_version = source.version;
      }
      const preview = await hcPost("pharmacy/prescription.reconcile-preview", base);
      if (!isCurrent()) return;
      if (!preview?.digest) {
        status.textContent = "組合せを確定してから記録してください。";
        return;
      }
      const key = `${Date.now()}-${Math.random().toString(16).slice(2).padEnd(16, "0")}`;
      const saved = await hcPost("pharmacy/prescription.reconcile",
        {...base, expected_digest: preview.digest, request_key: key});
      if (!isCurrent()) return;
      status.textContent = action === "hold" ? "調剤資料として保留しました（処方・調剤作業は増えていません）。" :
        action === "link" ? "既存の処方へ調剤資料を関連付けました。" :
        action === "unlink" ? "調剤資料の関連付けを解除しました。" :
        action === "void" ? "調剤資料を取り消しました。" : "調剤資料を復元しました。";
      onDone?.(saved?.record || null, action);
    } catch (error) {
      if (!isCurrent()) return;
      status.textContent = error?.message || "操作を完了できませんでした。最新の状態を確認してください。";
    }
  };
  if (readId) {
    box.append(el("button", "調剤資料として保留", "text-button", {type: "button", onclick: () => run("hold")}));
  }
  if (canClinical && match && match.kind === "prescription") {
    box.append(el("button", "この処方と照合して記録", "text-button", {
      type: "button",
      onclick: () => run("link", {prescription_id: match.id, prescription_version: match.version,
        pairs: match.pairs || []}),
    }));
  }
  if (canClinical && source) {
    if (source.state === "linked") {
      box.append(el("button", "関連を解除", "text-button", {type: "button",
        onclick: () => run("unlink", {reason: "wrong_link"})}));
    }
    if (source.state !== "voided") {
      box.append(el("button", "資料を取り消す", "text-button", {type: "button",
        onclick: () => run("void", {reason: "duplicate"})}));
    } else {
      box.append(el("button", "資料を復元", "text-button", {type: "button",
        onclick: () => run("restore", {reason: "voided_in_error"})}));
    }
  }
  box.append(status);
  return box;
}

