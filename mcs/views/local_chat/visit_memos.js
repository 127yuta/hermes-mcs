"use strict";
// Drafts live only on the editing controls. A different tab, patient or screen must not silently lose them.
const changedEditors = new Map();
const closedEditors = typeof MutationObserver === "undefined" ? null : new MutationObserver(() => {
  for (const control of changedEditors.keys()) if (!control.isConnected) trackEditor(control, false);
});
function hasEditors(root) {return changedEditors.size > 0 && editingControls(root).length > 0;}
function editingControls(root) {
  for (const control of changedEditors.keys()) if (!control.isConnected) changedEditors.delete(control);
  return [...changedEditors.keys()].filter(control => root?.contains?.(control));
}
function guardPageLeave(event) {
  if (editingControls(document.body).length) {event.preventDefault(); event.returnValue = "";}
}
function trackEditor(control, dirty, label) {
  if (dirty) {
    if (!changedEditors.size) closedEditors?.observe(document.body, {childList: true, subtree: true});
    changedEditors.set(control, label);
  }
  else changedEditors.delete(control);
  if (!globalThis.window?.addEventListener) return;
  if (changedEditors.size) window.addEventListener("beforeunload", guardPageLeave);
  else {closedEditors?.disconnect(); window.removeEventListener("beforeunload", guardPageLeave);}
}
async function leaveEditors(root, proceed, cancel = null) {
  const controls = editingControls(root);
  if (!controls.length) return proceed();
  const active = controls.some(control => control.getAttribute("aria-busy") === "true");
  const labels = [...new Set(controls.map(control => changedEditors.get(control)))];
  const decision = await reviewAction({
    title: active ? "保存結果を確認しています" : "未保存の入力があります",
    fields: [["入力中", labels.join("、")], ["未保存", `${controls.length}か所`]],
    description: active ? "送信済みの内容は取り消せません。結果を確認するには「戻る」を押してください。" : "このまま移動すると入力中の内容は失われます。「戻る」で編集を続けられます。",
    accept: active ? "結果を待たずに移動" : "入力を破棄して移動",
  });
  if (!decision) {
    cancel?.();
    const first = controls.find(control => control.isConnected);
    if (first && !first.closest("[inert]")) {
      for (let parent = first.parentElement; parent; parent = parent.parentElement) if (parent.tagName === "DETAILS") parent.open = true;
      const row = first.closest(".hc-form-row");
      if (row?.hidden) row.previousElementSibling.querySelector(".hc-toggle").click();
      first.focus();
    }
    return false;
  }
  if (!root.isConnected) return false;
  for (const control of controls) trackEditor(control, false);
  return proceed();
}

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

function memoEditor(visit, onSaved, changed = () => {}) {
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
  let savedText = visit.memo?.latest?.body || "", pending = false, checking = false;
  area.value = savedText;
  const versions = () => {
    stamp.textContent = memoVersion(visit.memo?.latest);
    const old = memoHistory(visit.memo);
    history.replaceChildren(...(old ? [old] : []));
  };
  function display() {
    const dirty = area.value.trim() !== savedText;
    trackEditor(area, pending || dirty || checking, label);
    area.setAttribute("aria-busy", String(pending));
    box.dataset.unsaved = String(dirty || pending || checking);
    save.disabled = checking || pending || !dirty || !area.value.trim();
    state.textContent = pending ? "保存中…" : checking ? "保存結果を確認" : dirty ? "未保存" : savedText ? "保存済み" : "4,000文字以内";
    if (!pending && !checking && dirty && !area.value.trim()) state.textContent = "未保存　空欄では保存できません。";
    changed(dirty || pending || checking);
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
    checking = false;
    versions();
    display();
  }
  let target = visit;
  function readAgain(submitted, reason) {
    checking = true;
    const read = el("button", "最新のメモを確認", "button", {type: "button"});
    const problem = el("p", reason, "hc-caution");
    status.replaceChildren(problem, read);
    read.onclick = async () => {
      read.disabled = true;
      problem.textContent = "メモを確認しています…";
      let latest;
      try {
        const page = await api("hc/visits", {patient: target.patient_id, visit: target.visit_id});
        latest = page.items.find(item => item.visit_id === target.visit_id && item.patient_id === target.patient_id);
      } catch {
        read.disabled = false;
        problem.textContent = "メモを取得できません。入力は残っています。もう一度確認してください。";
        return;
      }
      if (!box.isConnected) return;
      if (!latest || latest.status === "cancelled") {
        problem.textContent = latest ? "中止した訪問です。下書きは残していますが、メモは保存できません。" : "この患者の訪問を確認できません。下書きは残しています。";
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
      const reset = el("button", "下書きを破棄して読み直す", "button", {type: "button"});
      const continueEditing = discard => {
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
          description: "この訪問のメモを最新の内容に戻します。", accept: "破棄して読み直す"})) continueEditing(true);
      };
      problem.textContent = moved ? "訪問の内容が変更されています。現在の訪問と下書きを確認してください。"
        : "下書きは上の入力欄に残っています。保存する前に最新のメモと見比べてください。";
      status.replaceChildren(problem, compare, el("div", null, "memo-actions", resume, reset)); status.focus();
    };
  }
  save.onclick = async () => {
    if (pending || checking || save.disabled) return;
    const submitted = area.value;
    if (visit.patient_id && !hc.actor) {
      status.replaceChildren(el("p", HC_ERRORS.actor_required, "hc-caution"));
      $("hc-actor").focus();
      return;
    }
    const previous = visit.memo?.latest;
    pending = true;
    status.replaceChildren();
    display();
    let result;
    try {
      result = await hcPost("visit_memo.add", {visit: visit.visit_id, body: submitted,
        expected_memo_id: previous?.memo_id || 0, expected_visit_version: target.version}, {quiet: true});
    } catch (error) {
      if (!box.isConnected) return;
      if (["version_conflict", "outcome_unknown", "visit_cancelled"].includes(error.code)) {
        readAgain(submitted, error.code === "outcome_unknown" ? "保存結果が分かりません。再送する前に最新のメモを確認してください。"
          : "ほかの画面で訪問かメモが変わりました。下書きは保存していません。");
      } else {
        status.replaceChildren(el("p", error.message, "hc-caution"));
        fail(error);
      }
      return;
    } finally {
      pending = false;
      display();
    }
    if (!box.isConnected) return;
    const old = visit.memo?.versions || [];
    if (!result?.record?.memo_id || result.record.visit_id !== visit.visit_id || typeof result.record.body !== "string") {
      readAgain(submitted, "保存した内容を確認できません。もう一度最新のメモを確認してください。");
      display(); return;
    }
    setLatest({latest: result.record, versions: previous ? [...old, previous] : old}, submitted);
    if (area.value !== savedText) status.append(el("p", "送信後の入力が残っています。追記を保存してください。", "hc-caution"));
    if (onSaved) await refreshAfterWrite(onSaved);
  };
  display(); versions();
  return box;
}
