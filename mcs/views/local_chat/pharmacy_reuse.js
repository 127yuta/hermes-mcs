"use strict";
// Selection and staff additions only live on this panel. Leaving it follows the ordinary unsaved-editor guard.
function hearingReuse({patient, visit, fact, guard, invalidate, refresh, labels, button}) {
  const details = el("details", null, "hc-details hearing-reuse", el("summary", "使う欄を選ぶ"));
  const body = el("div"), status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  details.append(body, status);
  const current = error => guard(["not_qualified", "pharmacist_required", "actor_required"].includes(error?.code) ?
    {code: "auth_required"} : error) && details.isConnected;
  const params = {patient, visit: visit.visit_id, id: fact.fact_id};
  let loading = false, loaded = false;
  const dirty = input => {
    trackEditor(details, Boolean(input), "聞き取りの反映");
    if (input) changedField.set(details, input);
    else changedField.delete(details);
  };
  const describe = item => [labels[item.purpose], item.office, item.contact, item.label,
    item.valid_from && item.valid_from + "から", item.target_id ? "番号 " + item.target_id + " ・ 第" + item.target_version + "版" :
      "新規"].filter(Boolean).join("　");
  function compare(target, picker, editor, dataHistory) {
    const external = ["doctor", "care_manager"].includes(target.purpose);
    const source = el("textarea", null, "hc-memo-text", {value: fact.quote, readOnly: true, rows: 4,
      autocomplete: "off", "aria-label": "引用する原文"});
    const addition = el("textarea", null, "hc-memo-text", {rows: 2, maxLength: 500, autocomplete: "off", "aria-label": "職員の加筆"});
    const chosen = el("p", "", "hc-memo-old", {role: "status"});
    const result = el("p", "", "hc-memo-old");
    let range;
    const update = () => {
      const quote = range ? [...fact.quote].slice(...range).join("") : "";
      chosen.textContent = quote || "使う部分を原文から選んでください。";
      result.textContent = [target.value, quote, addition.value.trim()].filter(Boolean).join("\n") || "未入力";
      const changed = range || addition.value;
      picker.disabled = Boolean(changed);
      dirty(changed && (range ? addition : source));
    };
    const choose = (start, end) => {
      if (!current()) return;
      if (!target.ranges.some(([a, b]) => a <= start && start < end && end <= b) ||
          ![...fact.quote].slice(start, end).join("").trim()) {
        status.textContent = external ? "確定記録にある範囲から選んでください。" : "原文から使う部分を選んでください。";
        source.focus();
        return;
      }
      status.textContent = "";
      range = [start, end];
      update();
    };
    const pick = button("選択した範囲を引用", () =>
      choose(...[source.selectionStart, source.selectionEnd].map(n => [...fact.quote.slice(0, n)].length)));
    const choices = target.ranges.map(([a, b]) => button("引用する　" + [...fact.quote].slice(a, b).join(""), () => choose(a, b)));
    const left = el("div", null, "hearing-source", el("label", "原文", "hc-field", source), pick, ...choices);
    const right = el("div", null, "hearing-selection", el("strong", "現在の内容"),
      el("p", target.value || "未入力", "hc-memo-old"), el("strong", "引用する部分"), chosen,
      el("label", "職員の加筆", "hc-field", addition), el("strong", "反映後の内容"), result);
    addition.addEventListener("input", update);
    const reset = () => {
      if (pending || doubt) return;
      dirty(null);
      editor.replaceChildren();
      picker.value = "";
      picker.disabled = false;
      picker.focus();
      status.textContent = "";
    };
    const controls = el("div", null, "hearing-source", button("選択を取り消す", reset));
    editor.replaceChildren(el("p", describe(target), "hc-quiet"), el("div", null, "hearing-compare", left, right), controls);
    let pending = false, doubt = null;
    const notice = el("p", "", "state-note", {role: "status", tabIndex: -1});
    const checklist = () => details.closest(".visit-run")?.querySelector(".record-checklist");
    const locked = busy => {
      pending = busy;
      controls.inert = left.inert = addition.disabled = Boolean(pending || doubt);
      editor.setAttribute("aria-busy", String(busy));
    };
    const matches = (op, record) => record?.operation_id === op.operation_id && record.patient_id === patient &&
      record.visit_id === visit.visit_id && record.fact_id === fact.fact_id && record.fact_version === fact.version &&
      record.status === op.decision && record.field === target.field && record.purpose === target.purpose &&
      record.start === op.start && record.end === op.end && Number.isSafeInteger(record.target_id) &&
      record.target_version === (op.decision === "rejected" ? target.target_version : target.purpose === "carryover" ?
        1 : target.target_version + 1) && (target.purpose === "carryover" || !target.target_id ||
        record.target_id === target.target_id) && ["recipient_organization_id", "recipient_contact_id", "recipient_relation"]
        .every(k => (record[k] ?? null) === (target[k] ?? null));
    function finish(record) {
      if (!current()) return;
      doubt = null;
      const saved = record.status === "saved";
      const synced = !saved || target.purpose !== "record" ||
        (checklist()?.receiveHearing?.(patient, visit, target, record, result.textContent) ?? true);
      dirty(null);
      loaded = false;
      body.replaceChildren();
      status.className = "hc-quiet";
      status.replaceChildren((saved ? "保存済み" : "見送りを記録しました") + " ・ " + describe({...target, ...record}) +
        (synced ? "" : "。訪問記録の入力は残しています。画面を更新して内容を確かめてください。"),
        button("ほかの欄を確認する", load), button("元の記録に戻る", refresh));
      status.focus();
    }
    function unknown(op) {
      doubt = op;
      invalidate();
      notice.replaceChildren("保存結果が分かりません。入力は残しています。", button("保存結果を確認する", verify));
      notice.focus();
    }
    async function verify() {
      if (!current() || pending || !doubt) return;
      const op = doubt;
      locked(true);
      notice.textContent = "保存結果を確認しています。";
      try {
        const data = await api("hc/pharmacy/hearing-reuse", {...params, operation_id: op.operation_id});
        if (!current()) return;
        if (data.patient_id !== patient || data.visit?.visit_id !== visit.visit_id || data.fact_id !== fact.fact_id)
          throw new Error();
        if (matches(op, data.record)) finish(data.record);
        else if (data.status === "unknown" && !data.record) {
          notice.replaceChildren("保存結果をまだ確認できません。同じ内容だけを再送できます。",
            button("もう一度結果を確認する", verify), button("同じ内容を再送する", () => send(op)));
        } else unknown(op);
      } catch (error) {
        if (current(error)) unknown(op);
      } finally {locked(false);}
    }
    async function send(op) {
      if (!current() || pending || (doubt && doubt !== op) || !canDraftClinical()) return;
      if (!doubt && target.purpose === "record" && checklist()?.needsSave?.()) {
        notice.textContent = "訪問記録に未保存の入力があります。先に保存してください。";
        return;
      }
      const reject = op.decision === "rejected";
      locked(true);
      try {
        const label = reject ? "この欄では見送る" : target.purpose === "profile" ? "患者情報に追記する" :
          target.purpose === "carryover" ? "次回確認を追加する" : "下書きに追記する";
        if (!doubt && !await reviewAction({title: label, accept: label, fields: [rxPatient(patient),
          ["訪問日", visit.visit_date], ["使う欄", describe(target)], ["引用", chosen.textContent],
          ...reject ? [] : [["反映後", result.textContent]]], description: "この欄だけが対象です。確定・提供は行いません。"})) return;
        if (!current() || !canDraftClinical()) return;
        invalidate();
        notice.textContent = "保存しています。";
        const data = await hcPost("pharmacy/hearing-reuse.save", op, {quiet: true, verify: data => matches(op, data.record)});
        if (current()) finish(data.record);
      } catch (error) {
        if (!current(error)) return;
        if (error.code === "outcome_unknown") unknown(op);
        else if (error.code === "version_conflict") {
          doubt = null;
          notice.replaceChildren("元の記録か反映先が変わりました。入力は残しています。",
            button("画面を更新する", () => leaveEditors(details, refresh, {reloading: true, current})));
        } else if (doubt) unknown(op);
        else notice.textContent = "未保存です。" + error.message;
      } finally {locked(false);}
    }
    function decide(decision) {
      if (!current() || pending || doubt) return;
      if (!range) {notice.textContent = "原文から使う部分を選んでください。"; source.focus(); return;}
      const duplicate = (dataHistory || []).some(r => r.status === "saved" && r.purpose === target.purpose &&
        (target.purpose === "carryover" || r.target_id === target.target_id) && r.field === target.field &&
        r.start === range[0] && r.end === range[1]);
      if (duplicate) {notice.textContent = "この範囲はすでに保存済みです。"; return;}
      const operation = newRequestKey();
      if (!operation) {notice.textContent = "操作番号を作成できないため、保存していません。"; return;}
      return send({...params, expected_visit_version: visit.version, expected_version: fact.version, operation_id: operation,
        target: target.token, start: range[0], end: range[1], addition: decision === "saved" ? addition.value.trim() : "", decision});
    }
    controls.prepend(button(target.purpose === "profile" ? "患者情報に追記" : target.purpose === "carryover" ?
      "次回確認を追加" : "下書きに追記", () => decide("saved")), button("この欄では見送る", () => decide("rejected")));
    editor.append(notice);
    update();
    source.focus();
  }
  function display(data) {
    const targets = data.targets.filter(t => !t.link);
    const picker = el("select", null, "", {"aria-label": "使う欄"}, el("option", "欄と宛先を選択", "", {value: ""}),
      ...targets.map((item, i) => el("option", describe(item), "", {value: String(i)})));
    const editor = el("div", null, "hearing-reuse-editor");
    picker.onchange = () => {
      if (!current() || picker.disabled) return;
      editor.replaceChildren();
      status.textContent = "";
      if (picker.value !== "") compare(targets[Number(picker.value)], picker, editor, data.history);
    };
    body.replaceChildren();
    for (const row of data.history || []) {
      const field = targets.find(t => t.purpose === row.purpose && t.field === row.field)?.label || row.field;
      body.append(el("p", [labels[row.purpose], field, "番号 " + row.target_id, "第" + row.target_version + "版",
        row.status === "saved" ? "保存済み" : "見送り"].join(" ・ "), "hc-quiet"));
    }
    if (targets.length) body.append(el("label", "使う欄", "hc-field", picker), editor);
    for (const item of data.targets.filter(t => t.link)) body.append(button(labels[item.purpose], () => {
      if (!current()) return;
      const section = {visit: visit.visit_id, date: visit.visit_date};
      return item.purpose === "dispensing" ? pharmacyDispensingTarget({patient, ...section}) :
        setScreen("patients", {patient, tab: "visits", section});
    }));
    const unavailable = fact.purposes.filter(p => p !== "organize" && !data.targets.some(t => t.purpose === p));
    if (unavailable.length) body.append(el("p", unavailable.map(p => labels[p]).join("、") +
      "は今は使えません。対象期間、利用許可、保存先の状態を確認してください。" +
      (unavailable.some(p => ["doctor", "care_manager"].includes(p)) ?
        " 報告には確定した訪問記録と宛先別の下書きが必要です。" : ""), "hc-quiet"));
    if (!data.targets.length && !unavailable.length) body.append(el("p", "今使える欄はありません。", "hc-quiet"));
  }
  async function load() {
    if (!current() || loading || loaded || !details.open) return;
    loading = true;
    status.textContent = "使える欄を確認しています。";
    try {
      const data = await api("hc/pharmacy/hearing-reuse", params);
      if (!current()) return;
      if (data.patient_id !== patient || data.visit?.visit_id !== visit.visit_id || data.visit.version !== visit.version ||
          data.visit.visit_date !== visit.visit_date || data.fact_id !== fact.fact_id || data.version !== fact.version)
        throw new Error();
      display(data);
      loaded = true;
      status.textContent = "";
    } catch (error) {
      if (current(error)) status.replaceChildren("使える欄を確認できませんでした。", button("もう一度確認する", load));
    } finally {loading = false;}
  }
  details.ontoggle = load;
  return details;
}
