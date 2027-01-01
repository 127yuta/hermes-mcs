"use strict";
// Keep only a submitted request and its receipt identifiers in this page's memory. Never cache
// the source or the destination text. A fresh panel must look up the request before offering a retry.
const hearingRequests = new Map();
function hearingRequestOwner(patient) {
  // An onsite visit can open from today's list, where no chart is selected.
  const scope = careScopeGuard(), selected = hc.patient, clinical = rxProfession(), resident = hc.resident;
  return () => scope() && hc.patient === selected && scopeAllowsPatient(patient) &&
    hc.resident === resident && canConfirmClinical() && rxProfession() === clinical;
}
function hearingReuse({patient, visit, fact, guard, invalidate, refresh, labels, button, onState}) {
  const details = el("details", null, "hc-details hearing-reuse", el("summary", "使う欄を選ぶ"));
  const body = el("div"), status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  details.append(body, status);
  if (fact?.source_kind === "transcript") {
    // 約束の登録先は「次回確認」への利用が許可された聞き取りだけで作れる（サーバーも確かめる）。
    if (typeof pharmacyTranscriptPromisePanel === "function" && fact.purposes?.includes("carryover")) {
      const wrap = el("details", null, "hc-details", el("summary", "約束を既存用件として登録"));
      const inner = el("div");
      wrap.append(inner);
      let mounted = false;
      wrap.ontoggle = () => {
        if (!wrap.open || mounted) return;
        mounted = true;
        inner.replaceChildren(pharmacyTranscriptPromisePanel({patient, visit, fact, guard: () => current(), onSaved: refresh}));
      };
      details.append(wrap);
    }
    if (typeof pharmacyTranscriptSelectiveReusePanel === "function") {
      const wrap = el("details", null, "hc-details", el("summary", "宛先別に必要範囲を個別再利用"));
      const inner = el("div");
      wrap.append(inner);
      let mounted = false;
      wrap.ontoggle = () => {
        if (!wrap.open || mounted) return;
        mounted = true;
        inner.replaceChildren(pharmacyTranscriptSelectiveReusePanel({patient, visit, factIds: [fact.fact_id], guard: () => current(), onSaved: refresh}).panel);
      };
      details.append(wrap);
    }
    if (typeof pharmacyTranscriptReconfirmationPanel === "function") {
      const wrap = el("details", null, "hc-details", el("summary", "変更時の影響範囲を再確認"));
      const inner = el("div");
      wrap.append(inner);
      let mounted = false;
      wrap.ontoggle = () => {
        if (!wrap.open || mounted) return;
        mounted = true;
        inner.replaceChildren(pharmacyTranscriptReconfirmationPanel({patient, visit, audioId: fact.source_id, guard: () => current()}).panel);
      };
      details.append(wrap);
    }
  }
  const params = {patient, visit: visit.visit_id, id: fact.fact_id};
  // A new visit version can still verify the old receipt. Only the submitting version may retry.
  const key = JSON.stringify([patient, visit.visit_id, visit.visit_date, fact.fact_id, fact.version]);
  const permitted = hearingRequestOwner(patient);
  const current = error => {
    const lost = !permitted() || visitAccessLost(error) || ["not_qualified", "pharmacist_required", "actor_required"].includes(error?.code);
    if (lost && (permitted() || hearingRequests.get(key)?.permitted === permitted)) hearingRequests.delete(key);
    return details.isConnected && guard(lost ? {code: "auth_required"} : error) && !lost;
  };
  for (const [id, entry] of hearingRequests) {
    if (!entry.permitted() || entry.op.id === fact.fact_id && id !== key) hearingRequests.delete(id);
  }
  const restrictToReceipt = entry => {
    if (!entry || entry.historyOnly) return;
    const {id, operation_id, expected_visit_version, expected_version, decision, start, end} = entry.op;
    entry.op = {id, operation_id, expected_visit_version, expected_version, decision, start, end};
    entry.historyOnly = true;
  };
  const prior = hearingRequests.get(key);
  if (prior && prior.op.expected_visit_version !== visit.version) restrictToReceipt(prior);
  const clear = op => {
    if (hearingRequests.get(key)?.op === op) hearingRequests.delete(key);
  };
  let loading = false, loaded = false;
  const dirty = (input, state = "未保存") => {
    trackEditor(details, Boolean(input), "聞き取りの反映");
    if (input) changedField.set(details, input);
    else changedField.delete(details);
    onState?.(input ? state : "");
  };
  const describe = item => [labels[item.purpose], item.office, item.contact, item.label,
    item.valid_from && item.valid_from + "から", item.target_id ? "番号 " + item.target_id + " ・ 第" + item.target_version + "版" :
      "新規"].filter(Boolean).join("　");
  const matches = (target, op, record) => record?.operation_id === op.operation_id && record.patient_id === patient &&
      record.visit_id === visit.visit_id && record.visit_version === op.expected_visit_version &&
      record.fact_id === fact.fact_id && record.fact_version === fact.version &&
      record.status === op.decision && record.field === target.field && record.purpose === target.purpose &&
      record.start === op.start && record.end === op.end && Number.isSafeInteger(record.target_id) &&
      record.target_version === (op.decision === "rejected" ? target.target_version : target.purpose === "carryover" ?
        1 : target.target_version + 1) && (target.purpose === "carryover" || !target.target_id ||
        record.target_id === target.target_id) && ["recipient_organization_id", "recipient_contact_id", "recipient_relation"]
        .every(k => (record[k] ?? null) === (target[k] ?? null));
  const verifyReceipt = async op => {
    const data = await api("hc/pharmacy/hearing-reuse", {...params, operation_id: op.operation_id,
      actor: hc.actor, version: op.expected_visit_version});
    if (data.patient_id !== patient || data.visit?.visit_id !== visit.visit_id ||
        !Number.isSafeInteger(data.visit.version) || data.visit.version < visit.version ||
        data.visit.version < op.expected_visit_version || data.visit.visit_date !== visit.visit_date ||
        data.fact_id !== fact.fact_id || fact.version !== op.expected_version) throw new Error();
    return data;
  };
  function receiptOnly(entry, data) {
    if (!entry.historyOnly && data.visit.version === entry.op.expected_visit_version) return false;
    restrictToReceipt(entry);
    dirty(null);
    loaded = true;
    body.replaceChildren();
    if (matches(entry.target, entry.op, data.record)) {
      clear(entry.op);
      const outcome = data.record.status === "saved" ? "保存済み" : "見送りを記録しました";
      status.className = "hc-quiet";
      status.replaceChildren(labels[entry.target.purpose] + " ・ 訪問の更新前に" + outcome,
        el("span", null, "hc-inline", button("元の記録に戻る", refresh)));
    } else if (data.status === "not_applied" && data.record === null && data.operation_id === entry.op.operation_id &&
        data.version === entry.op.expected_version && data.requested_version === entry.op.expected_visit_version &&
        data.visit.version > data.requested_version) {
      clear(entry.op);
      const chooseAgain = button("最新の訪問で選び直す", async () => {
        if (!current() || loading || hearingRequests.has(key)) return;
        loaded = false;
        await load();
        if (current() && details.open) body.querySelector("select")?.focus();
      });
      status.replaceChildren(labels[entry.target.purpose] + "への変更は保存されていません。訪問が更新されたため、以前の内容は再送できません。",
        data.visit.version === visit.version ? chooseAgain : "最新の訪問を開いて、使う欄を選び直してください。");
    } else {
      status.replaceChildren(labels[entry.target.purpose] + "の保存結果が分かりません。訪問が更新されたため、以前の内容は再送できません。",
        el("span", null, "hc-inline", button("保存結果を確認する", () => {loaded = false; return load();}),
          button("元の記録に戻る", refresh)));
    }
    return true;
  }
  function compare(target, picker, editor, dataHistory, resume = null) {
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
      if (doubt) dirty(notice, "保存結果を確認");
      else dirty(changed && (range ? addition : source));
    };
    function alreadySaved(start, end) {
      return (dataHistory || []).some(r => !r.removed && r.status === "saved" && r.purpose === target.purpose &&
        (target.purpose === "carryover" || r.target_id === target.target_id) && r.field === target.field &&
        r.start === start && r.end === end);
    }
    function showSaved() {
      range = null;
      update();
      notice.textContent = "この範囲はすでに保存済みです。別の範囲か保存先を選んでください。";
      notice.focus();
    }
    const choose = (start, end) => {
      if (!current()) return;
      if (!target.ranges.some(([a, b]) => a <= start && start < end && end <= b) ||
          ![...fact.quote].slice(start, end).join("").trim()) {
        status.textContent = external ? "確定記録にある範囲から選んでください。" : "原文から使う部分を選んでください。";
        partial.open = true;
        source.focus();
        return;
      }
      status.textContent = "";
      if (alreadySaved(start, end)) return showSaved();
      notice.textContent = "";
      range = [start, end];
      update();
      partial.open = false;
      addition.focus();
    };
    const pick = button("選択した範囲を引用", () =>
      choose(...[source.selectionStart, source.selectionEnd].map(n => [...fact.quote.slice(0, n)].length)));
    const words = [...fact.quote];
    const choices = target.ranges.map(([a, b]) => button(a === 0 && b === words.length ?
      "選んだ箇所を全文引用する" : "引用する　" + words.slice(a, b).join(""), () => choose(a, b)));
    const partial = el("details", null, "hc-details", el("summary", "原文から一部分を引用"),
      el("label", "原文", "hc-field", source), pick);
    partial.open = !choices.length;
    const left = el("div", null, "hearing-source", el("strong", external ? "確定記録から引用できる箇所" : "引用できる箇所"),
      ...choices, partial);
    const heading = target.purpose === "carryover" && target.value ? "適用期間" : "現在の内容";
    const right = el("div", null, "hearing-selection", el("strong", heading),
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
    const controls = el("div", null, "hearing-actions", button("選択を取り消す", reset));
    const effect = external ? "この宛先の下書きにだけ追記します。送信はしません。" :
      target.purpose === "profile" ? "患者情報の選んだ欄に直接追記します。" :
      target.purpose === "carryover" ? "次回の確認事項を追加します。" : "選んだ下書きに追記します。確定はしません。";
    editor.replaceChildren(el("p", describe(target), "hearing-destination"),
      el("div", null, "hearing-compare", left, right), el("p", effect, "hearing-scope"), controls);
    let pending = false, doubt = null;
    const notice = el("p", "", "state-note", {role: "status", tabIndex: -1});
    const checklist = () => details.closest(".visit-run")?.querySelector(".record-checklist");
    const locked = busy => {
      pending = busy;
      controls.inert = left.inert = addition.disabled = Boolean(pending || doubt);
      editor.setAttribute("aria-busy", String(busy));
    };
    function finish(record) {
      if (!current()) return;
      if (doubt) clear(doubt);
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
      dirty(notice, "保存結果を確認");
      invalidate();
      notice.replaceChildren("保存結果が分かりません。入力は残しています。", button("保存結果を確認する", verify));
      notice.focus();
    }
    function retry(op) {
      doubt = op;
      locked(false);
      notice.replaceChildren("保存結果をまだ確認できません。同じ内容だけを再送できます。",
        button("もう一度結果を確認する", verify), button("同じ内容を再送する", () => send(op)));
    }
    async function verify() {
      if (!current() || pending || !doubt) return;
      const op = doubt;
      locked(true);
      notice.textContent = "保存結果を確認しています。";
      try {
        const data = await verifyReceipt(op);
        if (!current()) return;
        const entry = hearingRequests.get(key);
        if (entry?.op !== op || receiptOnly(entry, data)) return;
        if (matches(target, op, data.record)) finish(data.record);
        else if (data.status === "unknown" && !data.record) retry(op);
        else unknown(op);
      } catch (error) {
        if (current(error)) unknown(op);
      } finally {locked(false);}
    }
    async function send(op) {
      if (!current() || pending || (doubt && doubt !== op) || !canDraftClinical()) return;
      if (op.expected_visit_version !== visit.version || (doubt && hearingRequests.get(key)?.op !== op)) return;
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
        if (!current() || !canDraftClinical() || op.expected_visit_version !== visit.version) return;
        invalidate();
        notice.textContent = "保存しています。";
        const prior = hearingRequests.get(key);
        if (prior && prior.op !== op) {notice.textContent = "先に保存結果を確認してください。"; return;}
        const {purpose, field, target_id, target_version, recipient_organization_id, recipient_contact_id, recipient_relation} = target;
        hearingRequests.set(key, {op, permitted, target: {purpose, field, target_id, target_version,
          recipient_organization_id, recipient_contact_id, recipient_relation}});
        const data = await hcPost("pharmacy/hearing-reuse.save", op, {quiet: true, verify: data => matches(target, op, data.record)});
        clear(op);
        if (current()) finish(data.record);
      } catch (error) {
        if (error.code !== "outcome_unknown" && (!doubt || error.code === "version_conflict")) clear(op);
        if (!current(error)) return;
        if (error.code === "outcome_unknown") unknown(op);
        else if (error.code === "version_conflict") {
          doubt = null;
          notice.replaceChildren("元の記録か反映先が変わりました。入力は残しています。",
            button("画面を更新する", () => leaveEditors(details, refresh, {reloading: true, current})));
        } else if (doubt) unknown(op);
        else notice.textContent = "未保存です。" + hearingReuseProblem(error);
      } finally {locked(false);}
    }
    function decide(decision) {
      if (!current() || pending || doubt) return;
      if (!range) {notice.textContent = "原文から使う部分を選んでください。"; (choices[0] || source).focus(); return;}
      if (alreadySaved(...range)) return showSaved();
      const operation = newRequestKey();
      if (!operation) {notice.textContent = "操作番号を作成できないため、保存していません。"; return;}
      return send({...params, expected_visit_version: visit.version, expected_version: fact.version, operation_id: operation,
        target: target.token, start: range[0], end: range[1], addition: decision === "saved" ? addition.value.trim() : "", decision});
    }
    const save = button(target.purpose === "profile" ? "患者情報に追記" : target.purpose === "carryover" ?
      "次回確認を追加" : "下書きに追記", () => decide("saved"));
    save.classList.add("button-primary");
    controls.prepend(save, button("この欄では見送る", () => decide("rejected")));
    editor.append(notice);
    if (resume) {
      range = [resume.start, resume.end];
      addition.value = resume.addition;
      retry(resume);
      invalidate();
    }
    update();
    (resume ? notice : choices[0] || source).focus();
  }
  function display(data, resume) {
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
      const field = row.label || targets.find(t => t.purpose === row.purpose && t.field === row.field)?.label ||
        (row.field === "key_message" ? "一番伝えたいこと" : "欄名を確認できません");
      body.append(el("p", [labels[row.purpose], field, "番号 " + row.target_id, "第" + row.target_version + "版",
        row.removed ? "引用を外しました" : row.status === "saved" ? "保存済み" : "見送り"].join(" ・ "), "hc-quiet"));
    }
    if (targets.length) body.append(el("label", "使う欄", "hc-field", picker), editor);
    if (resume) {
      const i = targets.findIndex(t => t.token === resume.target && t.token);
      if (i < 0) {
        clear(resume);
        dirty(null);
        body.prepend(el("p", "元の記録か反映先が変わったため、以前の内容は再送できません。保存履歴を確認してください。", "hc-caution"));
      } else {
        picker.value = String(i);
        compare(targets[i], picker, editor, data.history, resume);
      }
    }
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
    const recovery = hearingRequests.get(key);
    status.textContent = recovery ? "保存結果を確認しています。" : "使える欄を確認しています。";
    try {
      if (recovery) {
        invalidate();
        if (!recovery.historyOnly) dirty(status, "保存結果を確認");
        const {op, target} = recovery;
        const response = await verifyReceipt(op);
        if (!current() || hearingRequests.get(key) !== recovery || receiptOnly(recovery, response)) return;
        if (matches(target, op, response.record)) {
          clear(op);
          dirty(null);
          status.replaceChildren((response.record.status === "saved" ? "保存済み" : "見送りを記録しました") +
            " ・ " + describe(response.record), button("ほかの欄を確認する", load), button("元の記録に戻る", refresh));
          return;
        }
        if (response.status !== "unknown" || response.record) throw new Error();
      }
      const data = await api("hc/pharmacy/hearing-reuse", params);
      if (!current()) return;
      if (data.patient_id !== patient || data.visit?.visit_id !== visit.visit_id || data.visit.version !== visit.version ||
          data.visit.visit_date !== visit.visit_date || data.fact_id !== fact.fact_id || data.version !== fact.version)
        throw new Error();
      display(data, recovery?.op);
      loaded = true;
      status.textContent = "";
    } catch (error) {
      if (current(error)) status.replaceChildren(recovery ? "保存結果が分かりません。" : "使える欄を確認できませんでした。",
        button(recovery ? "保存結果を確認する" : "もう一度確認する", load));
    } finally {loading = false;}
  }
  details.ontoggle = load;
  return details;
}

// Keep proposed removals out of the editor draft. Only an explicit save sends both the text and its use IDs.
function hearingRemovals(form, record, field, available) {
  const selected = new Map(), marker = el("input", null, "", {type: "hidden", value: ""});
  const owner = hearingRequestOwner(record.patient_id), version = record.version;
  const valid = () => form.isConnected && owner() && rxProfession() && version === record.version;
  const ids = () => [...selected.values()].flatMap(item => [...item.spans.keys()]);
  const toggle = (row, source, input) => {
    let item = selected.get(row.field);
    if (!item) {
      const preview = el("div", null, "state-note", {role: "status"});
      input.after(preview);
      input.hidden = true;
      item = {input, preview, original: row.value, rewritten: source.rewritten === true, spans: new Map()};
      selected.set(row.field, item);
    }
    if (item.spans.has(source.use_id)) item.spans.delete(source.use_id);
    else item.spans.set(source.use_id, source);
    if (!item.spans.size) {
      input.hidden = false;
      item.preview.remove();
      selected.delete(row.field);
    } else {
      const chars = [...item.original];
      const cuts = item.rewritten ? [] : [...item.spans.values()].sort((a, b) => b.offset - a.offset);
      for (const {offset, length} of cuts) {
        chars.splice(offset, length);
        if (chars[offset] === "\n") chars.splice(offset, 1);
        else if (chars[offset - 1] === "\n") chars.splice(offset - 1, 1);
      }
      item.text = chars.join("");
      const heading = item.rewritten ? "本文を残し、元の引用との関連を外します（未保存）" : "引用を外した後の内容（未保存）";
      item.preview.replaceChildren(el("strong", heading), el("p", item.text || "未入力", "hc-memo-old"),
        el("p", "この欄への加筆は保存後にできます。"));
    }
    marker.value = ids().join(",");
    marker.dispatchEvent(new Event("input", {bubbles: true}));
  };
  function choice(row, source, current) {
    const doc = record.document_id, recipient = record.recipient;
    if (source.visit_id !== record.visit_id || row.status === "removed" || row.confirmed_version || row.patient_id !== record.patient_id ||
        (doc ? row.document_id !== doc || row.target_id !== doc || !["doctor", "care_manager"].includes(row.purpose) ||
          row.recipient_organization_id !== recipient?.organization_id || row.recipient_relation !== recipient?.relation ||
          (row.recipient_contact_id ?? null) !== (recipient?.contact_id ?? null) :
          row.purpose !== "record" || row.target_id !== record.record_id)) return null;
    const {offset, length, use_id: id} = source;
    const input = field(row.field);
    // Only the server can distinguish a rewritten quote from a matching passage at an uncertain position.
    const rewritten = source.rewritten === true;
    const matched = rewritten ? doc && offset == null && length == null :
      Number.isInteger(offset) && offset >= 0 && Number.isInteger(length) && length > 0 &&
      length === source.end - source.start && typeof row.value === "string" && offset + length <= [...row.value].length;
    if (!input || row.version !== version || !matched || typeof row.value !== "string" || !Number.isSafeInteger(id) || id < 1)
      return el("p", "引用の範囲を確認できません。元の記録とこの欄を見比べてください。", "state-note");
    const quote = rewritten ? "書き換えた本文を確認してください。元の発言との関連だけを外せます。" :
      [...row.value].slice(offset, offset + length).join("");
    const chosen = () => selected.get(row.field)?.spans.has(id);
    const feedback = el("p", "", "hc-quiet", {role: "status"});
    const button = el("button", "", "button", {type: "button", onclick: () => {
      if (!current() || !valid() || !available() || !button.isConnected) return;
      if (selected.has(row.field) && selected.get(row.field).rewritten !== rewritten) {
        feedback.textContent = "引用の削除と、本文を残して関連だけを外す操作は、分けて保存してください。";
        return;
      }
      if (!chosen() && input.value !== row.value) {
        feedback.textContent = "この欄の内容が変わりました。先に入力を保存してから、引用を確認してください。";
        return;
      }
      toggle(row, source, input);
      label();
      feedback.textContent = chosen() ? "未保存です。下の入力欄で変更後の内容を確認してください。" : "選択を取り消しました。";
    }});
    const label = () => {
      button.textContent = chosen() ? "選択を取り消す" : rewritten ? "本文を残して関連を外す" : "この引用を外す";
      button.setAttribute("aria-label", button.textContent + "（発言 " + source.fact_id + "・" + (source.start + 1) + "文字目から）");
    };
    label();
    return el("div", null, "", el("p", quote, "hc-memo-old"), button, feedback);
  }
  form.append(marker);
  return {choice, text: (key, input) => selected.get(key)?.text ?? input.value,
    fields: () => new Set(selected.keys()),
    request() {
      if (!selected.size) return {};
      const uses = ids();
      const current = () => valid() && marker.value === uses.join(",") &&
        [...selected.values()].every(item => item.input.isConnected && item.input.value === item.original);
      return current() ? {uses, current, fields: new Set(selected.keys())} : null;
    }};
}

// These are prior adoptions, never material to include in the paper. Read them only when explicitly opened.
function hearingImpacts(patient, target, current, removals = null) {
  const documentId = target.document;
  const heading = documentId ? "この報告書に使った聞き取りと処方を確認" : "聞き取りを使った欄と宛先を確認";
  const names = {record: "訪問記録", profile: "患者情報", plan: "指導計画", carryover: "次回確認",
    doctor: "医師への報告", care_manager: "ケアマネへの報告"};
  const kinds = {memo: "訪問メモ", record: "訪問記録", observation: "現物の記録", contact: "連絡"};
  return pharmacyReadPanel(patient, heading, async (reload, valid, summary, original) => {
    const data = await original("hc/pharmacy/hearing-reuse", {impact: "1", ...target});
    if (!valid() || data.patient_id !== patient || !Array.isArray(data.items) ||
        (documentId ? data.document_id !== documentId || data.version !== target.version ||
          (data.confirmed_version || null) !== (target.confirmed_version || null) :
          data.visit?.visit_id !== target.visit || data.visit.version !== target.version)) throw new Error();
    const box = el("div");
    const open = (title, action) => el("button", title, "button", {type: "button", onclick: () => {
      if (valid() && box.isConnected) return action();
    }});
    if (!data.items.length) box.append(el("p", "反映した欄の記録はありません。", "hc-quiet"));
    for (const row of data.items) {
      if (row.patient_id !== patient || documentId && (row.document_id !== documentId ||
          (row.confirmed_version || null) !== (target.confirmed_version || null))) throw new Error();
      const reasons = [...row.reasons.filter(reason => !removals || row.sources.length < 2 ||
        !row.sources.some(source => source.reason === reason)), ...row.premises.map(text => "生活の前提が変わりました。 " + text)];
      const prior = row.confirmed_version && row.confirmed_version < row.latest;
      const number = row.report_id ? "旧様式 ・ " + (row.status === "confirmed" ? "確定" : "下書き") + " 第" + row.version + "版" :
        row.confirmed_version ? "確定 第" + row.confirmed_version + "版" + (prior ? "（旧版）" : "") : row.document_id ?
        "下書き 第" + row.version + "版" : row.status === "confirmed" ? "確定済み" : "";
      const panel = el("section", null, "document-check", el("strong", [names[row.purpose], row.recipient, row.label,
        "番号 " + row.target_id, number].filter(Boolean).join(" ・ ")));
      if (row.automatic) panel.append(el("p", row.sources.some(source => source.uncertain) ?
        "訪問記録からの自動転記を要確認" : "訪問記録からの自動転記", "hc-quiet"));
      for (const reason of reasons) panel.append(el("p", reason, "state-note"));
      if (row.automatic && row.document_id && !row.confirmed_version && row.reasons.length)
        panel.append(el("p", "手書きの内容を確認し、報告書の下書きを作り直してください。"));
      else if (!removals && row.document_id && !row.confirmed_version && row.sources.length && row.reasons.length)
        panel.append(el("p", "報告書の下書きで、外す引用を選んでください。"));
      if (row.provided_on) panel.append(el("p", row.provided_on + " 提供済み。当時の宛先と版を確認してください。"));
      else if (row.recorded_provided_on) panel.append(el("p", row.recorded_provided_on + " の提供の記録がありますが、日付の確認が必要です。当時の宛先と版を確認してください。", "hc-caution"));
      else if (prior || row.report_id && row.status === "confirmed") panel.append(el("p", "提供の記録なし。"));
      else if (row.confirmed_version) panel.append(el("p", "提供の記録なし。変更が必要な場合は訂正してください。"));
      if (row.copied_version) panel.append(el("p", "薬歴への転記印あり ・ 訪問記録 第" + row.copied_version + "版"));
      for (const source of row.sources) {
        panel.append(el("p", [kinds[source.source_kind] + " " + source.source_id + " ・ 第" + source.source_version + "版",
          "発言 " + source.fact_id + " ・ 第" + source.fact_version + "版",
          (source.start + 1) + "〜" + source.end + "文字目", source.target_version && "反映先 第" + source.target_version + "版"
        ].filter(Boolean).join("　"), "hc-quiet"));
        const choice = !row.automatic && removals?.choice(row, source, valid);
        if (removals && source.reason && row.sources.length > 1) panel.append(el("p", source.reason, "hc-caution"));
        if (choice) panel.append(choice);
      }
      if (row.edited) panel.append(el("p", "反映後に編集されています。手書きの内容も確認してください。"));
      if (row.value) {
        if (removals && row.sources.length) panel.append(el("strong", "保存済みの内容"));
        panel.append(el("p", row.value, "hc-memo-old"));
      }
      for (const rx of row.prescriptions) panel.append(rxChangeImpact(patient, rx.prescription_id, rx.current_version));
      const from = row.sources[0];
      if (from) {
        const visit = () => setScreen("patients", {patient, tab: "visits", section: {visit: from.visit_id, date: from.visit_date}});
        if (documentId) panel.append(open("元の訪問を確認", visit));
        else if (row.report_id) panel.append(open("旧様式の報告を確認", () =>
          openRegisterSearchHit({source: "reports", patient_id: patient, report_id: row.report_id}, "reports", {caption: row.recipient})));
        else if (row.document_id) {
          const documentVersion = Number.isSafeInteger(row.version) && row.version > 0 ? row.version : null;
          // The row may be an older edition: its number stays in the reason, and the latest edition is what the paper is compared with.
          const confirmedVersion = Number.isSafeInteger(row.latest) && row.latest > 0 ? row.latest : null;
          panel.append(open(row.confirmed_version ? "報告書の版と訂正履歴を確認" : "下書きを確認", () =>
            openRegisterSearchHit({source: "reports", patient_id: patient, document_id: row.document_id}, "reports", {
              caption: row.recipient, openDocument: true, workTarget: {
                patient, visit: from.visit_id, documentKind: "pharmacy.visit_report",
                organization: row.recipient_organization_id, contact: row.recipient_contact_id, relation: row.recipient_relation,
                documentVersion, confirmedVersion, listedProvidedOn: prior ? null : row.provided_on || null,
                provisionEvents: prior ? null : row.provision_events,
                documentReviewReason: [prior && number, reasons[0]].filter(Boolean).join("　"),
              }})));
        }
        else if (row.purpose === "record" || row.purpose === "plan") {
          const section = row.purpose === "record" ? "records" : "plans";
          panel.append(open("反映先を確認", () => openRegisterSearchHit({source: section, patient_id: patient,
            [row.purpose + "_id"]: row.target_id}, section)));
        } else panel.append(open("反映先を確認", row.purpose === "profile" ?
          () => setScreen("patients", {patient, tab: "edit"}) : visit));
      }
      box.append(panel);
    }
    return box;
  }, {current, className: "hc-details hearing-impacts"});
}
