"use strict";

function memoVersion(version) {
  const staff = hc.staff.find(row => row.staff_id === version?.written_by);
  const name = staff ? staffOptionLabel(staff) : version?.written_by ? `職員ID ${version.written_by}` : "";
  return [version?.written_at && postTime(version.written_at), name].filter(Boolean).join("　");
}
function memoHistory(memo) {
  if (!memo?.versions?.length) return null;
  const details = el("details", null, "hc-expand memo-history",
    el("summary", `前の版を確認（${memo.versions.length}件）`));
  for (const version of [...memo.versions].reverse()) {
    details.append(el("p", memoVersion(version), "hc-quiet"), el("p", version.body, "hc-memo-old"));
  }
  return details;
}

function memoEditor(visit, onSaved, changed = () => {}, owner = null) {
  const box = el("div", null, "hc-memo");
  if (visit.status === "cancelled") {
    if (visit.memo?.latest) {
      box.append(el("h4", "中止前のメモ"), el("p", visit.memo.latest.body, "hc-memo-old"));
      const older = memoHistory(visit.memo);
      if (older) box.append(older);
    }
    return box;
  }
  const save = el("button", "メモを保存", "button button-primary", {type: "button"});
  const state = el("span", "", "memo-state", {role: "status"});
  const area = el("textarea", null, "hc-memo-text", {rows: 4, maxLength: 4000, autocomplete: "off"});
  let label = visit.visit_date ? `${visitWhen(visit)}の訪問メモ` : "訪問メモ";
  area.setAttribute("aria-label", label);
  const status = el("div", null, "memo-result", {role: "status", tabIndex: -1});
  const history = el("div", null, "memo-versions"), stamp = el("span", "", "hc-quiet");
  const heading = el("h4", "訪問のメモ");
  box.append(el("div", null, "memo-heading", heading, stamp), area, el("div", null, "memo-actions", save, state), status, history);
  let savedText = visit.memo?.latest?.body || "", inFlight = null, checking = false;
  area.value = savedText;
  const versions = () => {
    stamp.textContent = memoVersion(visit.memo?.latest);
    const old = memoHistory(visit.memo);
    history.replaceChildren(...(old ? [old] : []));
  };
  if (!canWriteNonclinical()) {
    area.readOnly = true;
    save.remove();
    state.textContent = "訪問メモは閲覧のみです。書き込みが許可されたら、ページを再読み込みしてください。";
    versions();
    return box;
  }
  const valid = error => !owner || owner.current(error);
  function display() {
    const dirty = area.value.trim() !== savedText;
    const pending = inFlight !== null;
    // This editor stays writable during the request. Only the comparison result belongs in the DOM.
    if (pending && area.value !== inFlight) area.dataset.editedAfterSend = "true";
    else delete area.dataset.editedAfterSend;
    trackEditor(area, pending || dirty || checking, label);
    area.setAttribute("aria-busy", String(pending));
    box.dataset.unsaved = String(dirty || pending || checking);
    save.disabled = checking || pending || !dirty || !area.value.trim();
    state.textContent = pending ? "保存中…" : checking ? "保存結果を確認" : dirty ? "未保存" : savedText ? "保存済み" : "4,000文字以内";
    if (!pending && !checking && dirty && !area.value.trim()) state.textContent = "未保存　空欄では保存できません。";
    const unsettled = pending || checking;
    changed(dirty || unsettled, unsettled);
  }
  area.addEventListener("input", () => {
    if (!checking) status.replaceChildren();
    display();
  });
  versions();
  function setLatest(memo, submitted) {
    visit.memo = memo;
    savedText = memo?.latest?.body || "";
    if (area.value === submitted) area.value = savedText;
    owner?.saved(memo?.latest);
    checking = false;
    versions();
    display();
    // A successful save or an explicit reconciliation changes the version the next edit is based on.
    Promise.resolve(clearEditorDraft(box)).then(() => {
      if (box.isConnected && visit.memo === memo && valid()) bindMemo();
    });
  }
  let target = visit;
  const bindMemo = () => bindEditorDraft(box, [visit.memo?.latest ? "visitMemoEdit" : "visitMemoCreate",
    target.patient_id, target.visit_id, target.version, visit.memo?.latest?.memo_id || 0], valid);
  bindMemo();
  function readAgain(submitted, reason) {
    checking = true;
    const read = el("button", "最新のメモを確認", "button", {type: "button"});
    const problem = el("p", reason, "hc-caution");
    status.replaceChildren(problem, read);
    read.onclick = async () => {
      if (!valid()) return;
      read.disabled = true;
      problem.textContent = "メモを確認しています…";
      let latest;
      try {
        const page = await api("hc/visits", {patient: target.patient_id, visit: target.visit_id});
        latest = page.items.find(item => item.visit_id === target.visit_id && item.patient_id === target.patient_id);
      } catch (error) {
        if (!valid(error)) return;
        read.disabled = false;
        problem.textContent = "メモを取得できません。入力は残っています。もう一度確認してください。";
        return;
      }
      if (!box.isConnected || !valid()) return;
      if (!latest || latest.status === "cancelled") {
        problem.textContent = latest ? "中止した訪問です。下書きは残していますが、メモは保存できません。" : "この患者の訪問を確認できません。下書きは残しています。";
        read.remove(); status.focus(); return;
      }
      if (owner && latest.version !== target.version) {
        problem.textContent = "訪問の内容が変わりました。入力を確認してから画面を更新してください。";
        read.remove(); status.focus(); return;
      }
      const stored = latest.memo?.latest;
      const sameText = stored?.body === submitted.trim();
      const moved = target.version !== latest.version;
      if (!moved && sameText) {
        setLatest(latest.memo, submitted);
        problem.textContent = area.value === savedText ? "送信した内容と保存済みのメモが一致しました。" : "送信した内容は保存されています。その後の入力は未保存です。";
        read.remove(); status.focus(); return;
      }
      const compare = el("div", null, "memo-compare",
        el("strong", "現在の訪問"), el("p", [visitWhen(latest), kindLabel(latest.kind), VISIT_STATUS[latest.status], latest.staff_name || "担当未定"].join("　")),
        el("strong", "最新のメモ"), el("span", memoVersion(stored), "hc-quiet"), el("p", stored?.body || "記録なし", "hc-memo-old"));
      const resume = el("button", "確認して入力を続ける", "button", {type: "button"});
      const reset = el("button", "下書きを破棄して最新のメモに戻す", "button", {type: "button"});
      const continueEditing = discard => {
        if (!valid()) return;
        target = latest;
        label = `${visitWhen(target)}の訪問メモ`;
        heading.textContent = label;
        area.setAttribute("aria-label", heading.textContent);
        setLatest(latest.memo, discard ? area.value : null);
        status.replaceChildren();
        area.focus();
      };
      resume.onclick = () => continueEditing(false);
      reset.onclick = async () => {
        if (await reviewAction({title: "下書きを破棄しますか", fields: [["訪問", visitWhen(latest)]],
          description: "この訪問のメモを最新の内容に戻します。", accept: "破棄して最新のメモに戻す"})) continueEditing(true);
      };
      problem.textContent = moved ? "訪問の内容が変更されています。現在の訪問と下書きを確認してください。"
        : "下書きは上の入力欄に残っています。保存する前に最新のメモと見比べてください。";
      status.replaceChildren(problem, compare, el("div", null, "memo-actions", resume, reset)); status.focus();
    };
  }
  save.onclick = async () => {
    if (inFlight !== null || checking || save.disabled || !valid() || owner && !owner.ready()) return;
    const submitted = area.value;
    if (visit.patient_id && !hc.actor) {
      status.replaceChildren(el("p", HC_ERRORS.actor_required, "hc-caution"));
      focusOperator();
      return;
    }
    const previous = visit.memo?.latest;
    inFlight = submitted;
    status.replaceChildren();
    display();
    let result, failure;
    try {
      result = await hcPost("visit_memo.add", {visit: visit.visit_id, body: submitted,
        expected_memo_id: previous?.memo_id || 0, expected_visit_version: target.version}, {quiet: true});
    } catch (error) {failure = error;}
    inFlight = null;
    // Do not signal a clean memo until the receipt is verified. That signal can
    // refresh the entire visit, including the reply check and any newer input.
    if (!box.isConnected || !valid(failure)) return;
    if (failure) {
      if (["version_conflict", "outcome_unknown", "visit_cancelled"].includes(failure.code)) {
        readAgain(submitted, failure.code === "outcome_unknown" ? "保存結果が分かりません。再送する前に最新のメモを確認してください。"
          : "ほかの画面で訪問かメモが変わりました。下書きは保存していません。");
      } else {
        status.replaceChildren(el("p", failure.message, "hc-caution"));
        fail(failure);
      }
      display();
      return;
    }
    const old = visit.memo?.versions || [];
    if (!result?.record?.memo_id || result.record.visit_id !== visit.visit_id || typeof result.record.body !== "string" ||
        owner && (result.record.patient_id !== visit.patient_id || result.record.body !== submitted.trim() ||
          result.record.written_by !== hc.actor || result.record.supersedes !== (previous?.memo_id || null))) {
      readAgain(submitted, "保存した内容を確認できません。もう一度最新のメモを確認してください。");
      display(); return;
    }
    setLatest({latest: result.record, versions: previous ? [...old, previous] : old}, submitted);
    if (area.value !== savedText) status.append(el("p", "送信後の入力が残っています。追記を保存してください。", "hc-caution"));
    if (onSaved) await refreshAfterWrite(onSaved);
  };
  display();
  return box;
}
