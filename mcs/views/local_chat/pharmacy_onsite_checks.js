"use strict";
// One snapshot per visit. A clinical decision is tied to the source edition, not its displayed title.
const ONSITE_METHODS = {physical: "現物", self: "本人", present: "同席者", remote: "電話・薬局で可", undecided: "方法未定"};
const ONSITE_SOURCES = {carryover: "申し送り", outcome: "再評価", observation: "現物の記録", state: "支援状況", methods: "確認方法", phone: "通話の回答"};
const onsiteMethods = methods => methods.map(key => ONSITE_METHODS[key]).join("・");

function onsiteSubject(row, title = row.title) {
  const scope = row.scope || {};
  return [title, row.reviews?.[0]?.drug_name, scope.prescription_id && "処方" + scope.prescription_id + "の行" + scope.position,
    scope.use_id && "使用回" + scope.use_id, scope.review_on && "再評価 " + scope.review_on,
    scope.starts_on && [scope.starts_on, scope.ends_on].filter(Boolean).join(" ～ ")].filter(Boolean).join("　");
}

const ONSITE_ACTIONS = {plan: "確認方法を保存", checked: "この範囲を確認", missed: "聞けなかった",
  other: "別の方法で確認", reopen: "未確認に戻す", complete: "全体の確認を記録"};

// #1979 描画と終了前のお知らせが同じ分類を使うように、用件の種別の判定をここに置く。
function onsiteGroup(row) {
  const remote = row.methods.includes("remote") && !row.methods.some(key => key === "physical" || key === "present");
  return onsiteCanComplete(row) ? "申し送り全体の確認待ち" :
    row.action === "checked" ? (row.previous_day ? "前の訪問で確認済み" : "今回確認済み") :
    row.answered ? "電話で回答済み" :
    row.methods.length === 1 && row.methods[0] === "self" ? "本人に確認（場所未定）" :
    remote ? "電話・薬局で可" : row.methods.includes("undecided") ? "方法未定" : "現地で確認";
}

function onsiteCanComplete(row) {
  return row.source === "carryover" && row.multiple && row.order === "earlier" && row.action === "checked" &&
    row.can_complete === true && Number.isSafeInteger(row.check_id) && row.check_id > 0;
}

function onsiteAnswer(row) {
  if (!row) return "この用件は更新されました。元の記録を確かめてください。";
  const phone = row.phone, info = [];
  if (phone?.valid) {
    const source = {direct: "直接の回答", hearsay: "伝聞", partial: "一部の回答", none: "回答の記録なし"}[phone.answer_kind];
    info.push([phone.recipient_name, phone.contacted_at.replace("T", " "), source, phone.memo,
      row.answered ? "この範囲は電話で回答済み" : "この範囲は未確認"].filter(Boolean).join("　"));
  } else if (phone) info.push("前の通話の回答は失効しました。改めて確認してください。");
  const candidates = row.reply?.candidates;
  if (candidates?.count) info.push("未採用の回答候補 " + candidates.count + "件。確認は残ります。");
  if (candidates && candidates.state !== "ok") info.push("MCSの回答候補は一部または全部を照合できません。");
  if (row.reply?.answered_at) info.push([row.reply.answered_at, row.reply.answer_source, row.reply.answer,
    "照会への回答。今回の確認は別に記録します。"].join("　"));
  for (const old of Object.values(row.older_answers || {})) info.push([old.answered_at, old.answer_source,
    old.answer, "照会の版が変わったため、元の対象を再確認してください。"].join("　"));
  if (row.action && row.action !== "plan") info.push([row.previous_day && row.previous_day + "の訪問",
    "記録済み　" + ONSITE_ACTIONS[row.action], row.recorded_by, postTime(row.recorded_at), row.note].filter(Boolean).join("　"));
  if (row.carried_note && row.carried_note !== row.note) info.push("今回の持越し　" + row.carried_note);
  return info.join("\n");
}

function onsiteReferences(row, {params, patient, valid, reload}) {
  const nodes = [];
  if (row.source === "observation") nodes.push(pharmacyHomeObservations(params.patient, valid,
    {visit: params.visit, observation: Number(row.id)}));
  const reply = row.reply;
  if (reply?.channel === "ict" && reply.status === "sent") {
    const base = {patient_id: params.patient, inquiry_id: reply.inquiry_id, version: reply.inquiry_version, status: reply.status};
    nodes.push(reply.answered_at ? inquiryReplyEvidence(base) :
      matchingPanel(params.patient, "MCSの回答候補（未採用）", async read => {
        const data = await read({inquiry: base.inquiry_id, version: base.version});
        if (!valid() || data.inquiry_id !== base.inquiry_id || data.version !== base.version) throw new Error(WRITE_GUARD_MOVED);
        const candidates = data.items.filter(item => item.kind === "answer");
        const status = data.state !== "ok" || !data.origin ? "投稿をすべて照合できません。" :
          candidates.length ? "候補を表示しても確認済みになりません。" : "回答の候補が見つかりません。";
        return el("div", null, "rx-content", el("p", status), ...candidates.map(inquiryPost));
      }));
  }
  const carryoverId = row.source === "carryover" ? Number(row.id) : row.carryover_id;
  if (carryoverId && contactsEnabled() && row.methods.includes("remote") && row.action !== "checked") {
    const area = el("div");
    const open = el("button", "電話で確認する用件を選ぶ", "text-button", {type: "button"});
    open.onclick = async () => {
      if (!valid() || open.disabled) return;
      open.disabled = true;
      try {
        const data = await readContacts(params.patient);
        if (!valid() || !open.isConnected) return;
        area.replaceChildren(contactTopics(patient, data, {current: valid, saved: () => reload(row.key), carryoverId}));
        open.remove();
      } catch (error) {
        if (valid()) area.replaceChildren(readProblem("電話の用件を読み込めませんでした。", error, open.onclick));
      } finally {open.disabled = false;}
    };
    nodes.push(open, area);
  }
  return nodes;
}

function onsiteEditor(row, {params, valid, reload, latest, retireIfLost, onSaved, items}) {
  const actions = recordActions(onsiteCanComplete(row) ? "申し送り全体の確認" : "確認方法を保存", reload);
  const form = el("form", null, "problem-edit", {autocomplete: "off"}, actions.box);
  const choices = el("fieldset", null, "hc-checks", el("legend", "必要な確認方法（複数可）"));
  const boxes = Object.entries(ONSITE_METHODS).map(([value, label]) => {
    const box = el("input", null, "", {type: "checkbox", checked: row.methods.includes(value), value,
      name: "method-" + value, disabled: row.physical && value === "physical", "data-draft-choice": "1"});
    choices.append(el("label", null, "hc-check", box, label));
    box.onchange = () => {
      if (!box.checked) return;
      for (const b of boxes) if (b !== box && (value === "undecided" || b.value === "undecided")) b.checked = false;
    };
    if (value === "undecided" && row.physical) box.disabled = true;
    return box;
  });
  const reason = el("textarea", null, "", {name: "reason", maxLength: 200, rows: 2, value: row.reason});
  const mode = el("select", null, "", {name: "action", "data-draft-change": "1"});
  const closed = row.action === "checked", canCheck = !row.methods.includes("undecided") && !row.stale &&
    !row.phone_unavailable && !["future", "planned", "stale"].includes(row.status);
  const options = onsiteCanComplete(row) ? ["complete", "reopen"] : closed ? ["reopen"] : row.order === "unknown" ? ["plan"] :
    ["plan", ...(canCheck ? ["checked"] : []), "missed", "other"];
  for (const key of options) mode.append(new Option(ONSITE_ACTIONS[key], key));
  mode.value = options[0];
  const plan = el("div", null, "rx-content", choices,
    el("label", "現地で確かめる理由・同席の条件（現物・同席者は必須）", "hc-field", reason));
  const note = el("textarea", null, "", {name: "note", maxLength: 200, rows: 2});
  const caption = el("span"), result = el("label", null, "hc-field", caption, note);
  const submit = el("button", "", "button", {type: "submit"});
  const hint = el("p", null, "hc-quiet", {role: "status"});
  actions.controls.append(el("label", "今回の記録", "hc-field", mode), hint, plan, result, submit);
  mode.onchange = () => {
    plan.hidden = mode.value !== "plan";
    result.hidden = !plan.hidden;
    caption.textContent = mode.value === "checked" ? "誰が何をどこまで確かめたか（必須）" :
      mode.value === "complete" ? "申し送り全体を確認済みにする理由（必須）" :
      mode.value === "reopen" ? "未確認に戻す理由（必須）" : "申し送りに残す用件と理由（必須）";
    hint.textContent = mode.value === "plan" ? "方法を保存しても、確認済みにはなりません。" :
      mode.value === "complete" ? "各範囲の確認記録はそのまま残ります。次の画面で内容を確認して保存してください。" :
      "下書きは未登録です。次の画面で内容を確認し、保存してください。";
    submit.textContent = ONSITE_ACTIONS[mode.value];
  };
  mode.onchange();
  const reset = guardForm(form, "訪問で確かめること");
  const permitted = () => valid() && form.isConnected && canConfirmClinical();
  bindEditorDraft(form, ["onsite", params.patient, params.visit, params.version, params.actor, params.scope,
    row.key, row.version, row.revision], permitted);
  form.onsubmit = event => {
    event.preventDefault();
    if (!permitted()) return;
    const action = mode.value, planning = action === "plan";
    if (!options.includes(action)) return;
    const methods = boxes.filter(b => b.checked).map(b => b.value);
    if (!planning && (reason.value !== row.reason || methods.join() !== row.methods.join())) {
      actions.message.textContent = "変更した確認方法を先に保存してください。";
      mode.focus(); return;
    }
    if (planning && note.value.trim() || !planning && !note.value.trim()) {
      actions.message.textContent = planning ? "入力した確認内容の扱いを選んでください。" : caption.textContent;
      (planning ? mode : note).focus(); return;
    }
    const explain = reason.value.trim();
    if (!methods.length || methods.includes("undecided") && methods.length !== 1) {
      actions.message.textContent = "必要な確認方法を選んでください。決まっていないときは「方法未定」だけを選びます。";
      actions.message.focus();
      return;
    }
    if (planning && !explain && methods.some(m => ["physical", "present"].includes(m))) {
      actions.message.textContent = "現地で確かめる理由や同席者を入力してください。";
      reason.focus();
      return;
    }
    const values = planning ? {action, methods, reason: explain} : {action, note: note.value.trim()};
    const label = ONSITE_ACTIONS[action];
    return actions.submit(async () => {
      const fresh = await latest(row);
      if (fresh) return {notice: fresh};
      const key = newRequestKey();
      if (!key) return {notice: "保存に必要な識別子を作れません。画面を更新してください。"};
      return {op: "pharmacy/onsite.save", body: {patient: params.patient, visit: params.visit, scope: params.scope,
        expected_visit_version: params.version, expected_version: row.version, key: row.key, revision: row.revision,
        values, request_key: Date.now() + "-" + key},
      review: {title: label, fields: action === "complete" ?
        [rxPatient(params.patient), ["申し送り全体", row.title],
          ...items.filter(item => item.source === "carryover" && item.id === row.id)
            .map(item => [onsiteSubject(item, "") || item.title, onsiteAnswer(item)]), ["理由", values.note]] :
        [rxPatient(params.patient), ["確認すること", onsiteSubject(row)],
        ["方法", onsiteMethods(methods)], ["理由・条件", explain], ["記録", values.note || ""]], accept: "保存"},
      failure: error => {retireIfLost(error, HC_ERRORS[error.code]); return error.message;},
      onReviewChanged: async () => await latest(row) || "内容が変わりました。画面を更新してください。",
      verify: ({record}) => record?.visit_id === params.visit && record.patient_id === params.patient &&
        record.action === values.action && (action === "complete" ?
          record.version === row.version && record.check_id === row.check_id && record.carryover_id === Number(row.id) &&
            Number.isSafeInteger(record.mark_id) && record.mark_id > 0 :
          record.version === row.version + 1),
      onResult: ({record}) => {
        reset();
        actions.controls.disabled = true;
        onSaved?.(row, record);
        return reload(row.key);
      }};
    }, {guard: permitted});
  };
  return form;
}

function onsiteMovedVisit(row, {params, valid, retireIfLost}) {
  const label = "現在の訪問を確認　" + row.current_visit_day;
  return pharmacyReadPanel(params.patient, label, async (_reload, current, _summary, original) => {
    let data;
    try {
      data = await original("hc/visits", {visit: row.origin});
    } catch (error) {
      if (valid()) retireIfLost(error);
      throw error;
    }
    const visit = data.items?.length === 1 && data.items[0];
    if (!current() || !visit || visit.visit_id !== row.origin || visit.patient_id !== params.patient ||
        visit.version !== row.current_visit_version || visit.visit_date !== row.current_visit_day ||
        !["planned", "done"].includes(visit.status)) {
      return el("p", "該当する訪問を確認できません。画面を更新してください。", "state-note", {role: "status"});
    }
    return kv([["訪問", visitWhen(visit) + " ・ 訪問 " + visit.visit_id + " ・ 第" + visit.version + "版"],
      ["状態", VISIT_STATUS[visit.status]], ["目的", visit.purpose_note || "未記入"], ["結果", visit.outcome || "未記入"]]);
  }, {current: valid});
}

function onsiteDetail(row, context) {
  const {params, valid, fallback, writable} = context;
  const dates = {carryover: "元の訪問日", observation: "観察", outcome: "再評価日", state: "対象日"};
  const sourceDate = (dates[row.source] || "日付") + "　" + (row.day ? row.day.replace("T", " ") : "不明");
  const description = el("span", null, "hc-quiet onsite-reason");
  const describe = item => {
    const pending = item.reply?.status === "sent" && !item.reply.answered_at;
    const phone = item.phone && !item.answered ? "通話の記録あり・要確認" : "";
    description.textContent = [onsiteMethods(item.methods), item.reason, item.recheck || item.stale ? "再確認が必要" : "",
      item.order === "unknown" ? item.order_reason : "", phone, pending ? "照会の回答は未登録" : "",
      {stale: "根拠を再確認", future: "今後の予定", planned: "実施未確認"}[item.status]].filter(Boolean).join("　");
  };
  describe(row);
  const summary = el("summary", null, "", el("span", null, "", el("span", onsiteSubject(row)), description));
  const more = el("details", null, "hc-details", summary,
    el("p", [ONSITE_SOURCES[row.source], sourceDate, row.actor_name].filter(Boolean).join("　"), "hc-quiet"));
  const answer = el("p", onsiteAnswer(row), "post-body");
  more.append(answer);
  if (row.text && row.text !== row.title) more.append(el("p", row.text, "post-body"));
  for (const ref of row.reviews || []) more.append(el("p", ref.evidence, "post-body"));
  if (row.source === "state") {
    const source = pharmacyReadPanel(params.patient, "支援状況の原文を確認",
      async (_reload, current, _summary, original) => {
        const snapshot = context.stateSnapshot(source);
        source.onReferenceInvalid = snapshot.invalidate;
        let data;
        try {
          data = await original("hc/pharmacy/state-review", {scope: params.scope, actor: params.actor});
        } catch (error) {
          // Closing a reference cancels its display, not a denial of the visit that opened it.
          if (stateReferenceInvalid(error)) snapshot.invalidate(error);
          throw error;
        }
        if (!snapshot.accept(data)) throw new Error(WRITE_GUARD_MOVED);
        const brief = pharmacyStateBrief(params.patient, data, current);
        brief.onReferenceInvalid = snapshot.invalidate;
        return brief;
      }, {current: valid, className: "review-evidence onsite-state-source"});
    more.append(source);
  }
  if (row.source === "observation" && row.origin && row.current_visit_day && row.current_visit_day !== row.origin_day) {
    more.append(el("p", "記録時の訪問日　" + (row.origin_day || "不明"), "hc-quiet"), onsiteMovedVisit(row, context));
  } else if (row.origin) {
    more.append(carryoverSource(params.patient, {from_visit_id: row.origin, from_visit_date: row.origin_day || row.day}, valid));
  }
  if (row.source === "carryover" && fallback && !context.handoff) {
    const original = el("button", "元の申し送りと履歴", "text-button", {type: "button"});
    original.onclick = () => {
      if (!valid() || !original.isConnected) return;
      const target = fallback.querySelector('[data-onsite-carryover="' + row.id + '"]');
      if (!target) {original.textContent = "元の申し送りを読み込めません。画面を更新してください。"; return;}
      context.readOriginal(target, original);
    };
    more.append(original);
  }
  let editor;
  let rendered = false;
  more.ontoggle = () => {
    if (more.open && valid() && !rendered) {
      rendered = true;
      more.append(...onsiteReferences(row, context));
    }
    if (more.open && valid() && writable && !editor && canConfirmClinical()) {
      editor = onsiteEditor(row, context);
      more.append(editor);
    }
  };
  const line = el("div", null, "rx-content onsite-line", more);
  line.updateAnswer = next => {
    if (next?.revision === row.revision) return;
    answer.textContent = onsiteAnswer(next) || "回答や確認方法が変わりました。";
    if (next) describe(next);
    else description.textContent = "更新あり。元の記録を確認してください。";
  };
  return line;
}

function onsiteAssigned(id, visit) {
  return hc.actor && hc.user?.staff_id === hc.actor && rxProfession() && scopeAllowsPatient(id) &&
    ["home_visit", "emergency_visit", "physician_joint", "emergency_joint", "multi_staff", "transition_initial",
      "leftover_check", "delivery"].some(kind => visit.kind === "pharmacy." + kind) &&
    visit.patient_id === id && visit.staff_id === hc.actor && visit.version && visit.status !== "cancelled";
}

function pharmacyOnsiteChecks(patient, visit, current, {fallback = null, handoff = false, profile = null, onSaved = null} = {}) {
  const id = patient.patient_id, actor = hc.actor, selected = hc.patient, same = careScopeGuard();
  if (!onsiteAssigned(id, visit)) return null;
  const params = {patient: id, visit: visit.visit_id, version: visit.version, actor, scope: hc.scope || "all"};
  if (profile) params.handoff = "1";
  const panel = el("section", null, "onsite-checks actor-restricted previsit-lines", {"aria-label": "訪問で確かめること"});
  const reads = pharmacyPanelReads(panel, current.signal);
  let last = "", retired = false;
  const shown = new Set(), removed = new Set();
  let openIds = null;
  const displayed = new Map();
  const valid = () => !retired && panel.isConnected && current() && same() && onsiteAssigned(id, visit) && hc.patient === selected &&
    visit.patient_id === id && visit.visit_id === params.visit && visit.version === params.version && visit.staff_id === actor;
  let reading;
  const readOriginal = (target, original) => {
    reading?.back.remove();
    const back = el("button", "確認中の用件に戻る", "text-button onsite-return", {type: "button"});
    reading = {target, original, back};
    back.onclick = () => {
      if (!valid() || !original.isConnected || reading?.back !== back) return;
      reading = null;
      back.remove();
      dedupe();
      original.focus();
    };
    target.hidden = false;
    target.prepend(back);
    back.focus();
  };
  const dedupe = () => {
    if (!fallback || retired) return;
    if (reading && (!reading.original.isConnected || !reading.back.isConnected)) {
      reading.back.remove();
      reading = null;
    }
    const lines = [...fallback.querySelectorAll("[data-onsite-carryover]")];
    for (const line of lines) {
      const key = line.dataset.onsiteCarryover;
      // The first checkbox list may already be obsolete, even when it renders after the checks.
      if (handoff && openIds && !openIds.has(key)) removed.add(key);
      line.hidden = removed.has(key) || line !== reading?.target && shown.has(key) && (handoff || !line.querySelector("form, input, textarea, select"));
    }
    if (handoff) {
      fallback.hidden = lines.length > 0 && lines.every(line => line.hidden);
      const title = fallback.previousElementSibling;
      if (title?.matches("h4")) title.hidden = fallback.hidden;
    }
  };
  let fallbackObserver, watch;
  const stopWatching = () => {
    watch?.disconnect();
    fallbackObserver?.disconnect();
    fallbackObserver = null;
  };
  const reconcile = data => {
    panel.onsiteItems = data?.items ?? null;
    panel.notifyPending?.();
    shown.clear();
    if (data && !data.missing.includes("carryover")) {
      // A failed refresh may reveal an unconfirmed original, never one retired by a complete read.
      const rows = data.items.filter(row => row.source === "carryover");
      const next = new Set(rows.map(row => String(row.id)));
      if (openIds) {
        for (const key of openIds) if (!next.has(key)) removed.add(key);
        if (openIds.size !== next.size || [...openIds].some(key => !next.has(key))) fallback?.refreshCarryovers?.();
      }
      openIds = next;
      for (const key of next) removed.delete(key);
      if (canConfirmClinical() && !data.missing.some(k => ["methods", "outcome"].includes(k))) {
        for (const row of rows) if (displayed.has(row.key)) shown.add(String(row.id));
      }
    }
    dedupe();
  };
  let stateView = {};
  const clear = () => {
    stateView = {};
    reads.cancel(); last = ""; displayed.clear(); reconcile(); panel.replaceChildren();
  };
  // Only an incomplete read within the same access scope may reveal the original rows again.
  const retireIfLost = (error, reason) => {
    const active = valid();
    if (active && error?.code === "cursor_scope_or_generation_changed") invalidateState();
    if (!active || pharmacyReferenceDenied(error) || ["version_conflict", "not_found"].includes(error?.code)) {
      retired = true;
      stopWatching();
      clear();
      if (fallback) {
        const title = fallback.previousElementSibling;
        if (handoff && title?.matches("h4")) title.hidden = true;
        fallback.hidden = true;
        fallback.replaceChildren();
        fallback.remove();
      }
      if (active) panel.append(el("p", reason || "担当や訪問の内容を確認できません。画面を更新してください。",
        "state-note", {role: "status"}));
      if (pharmacyReferenceDenied(error)) {
        if (panel.onReferenceInvalid) panel.onReferenceInvalid(error);
        else if (active) panel.closest(".visit-run")?.expireVisit?.();
      }
      return true;
    }
    return false;
  };
  const invalidateState = () => {
    stateView = {};
    // These sources describe one patient snapshot. Stop even pending reads, leaving the editors intact.
    for (const source of panel.querySelectorAll(".onsite-state-source")) {
      if (!source.onReferenceInvalid) continue;
      source.refreshActorRead();
      source.querySelector("summary").textContent = "支援状況が変わりました。原文を開き直す";
    }
  };
  const stateSnapshot = source => {
    const view = stateView;
    const owns = () => view === stateView && source.onReferenceInvalid === invalidate && panel.contains(source);
    const invalidate = error => {
      if (!owns()) return;
      if (pharmacyReferenceDenied(error)) retireIfLost(error);
      else if (valid()) invalidateState();
    };
    const accept = data => {
      if (!owns() || !valid()) return false;
      if (data?.patient_id !== id || !data.view_key || view.key && view.key !== data.view_key) {
        invalidateState();
        return false;
      }
      view.key = data.view_key;
      return true;
    };
    return {accept, invalidate};
  };
  panel.refreshActor = panel.refreshActorRead = () => {if (!retireIfLost()) clear();};
  const read = async request => {
    const data = await request.get("hc/pharmacy/onsite-checks", params);
    if (!valid() || data?.visit?.patient_id !== id || data.visit.staff_id !== actor || data.visit.visit_id !== params.visit ||
        data.visit.version !== params.version) throw Object.assign(new Error(WRITE_GUARD_MOVED), {code: "version_conflict"});
    if (!Array.isArray(data.items)) throw new Error(WRITE_GUARD_MOVED);
    if (profile && (data.handoff?.patient_id !== id || !data.handoff.revision || !data.handoff.name ||
        patient.name && data.handoff.name !== patient.name))
      throw Object.assign(new Error(WRITE_GUARD_MOVED), {code: "version_conflict"});
    return data;
  };
  const holdProfile = () => {
    // The timeline editor remains usable while old read-only excerpts are retired.
    if (!profile) return;
    last = "";
    for (const info of panel.querySelectorAll(":scope > .previsit-parts")) info.remove();
  };
  const revisionOf = data => JSON.stringify([data.handoff?.revision, data.missing, data.items.map(row => row.revision)]);
  const latest = async row => {
    const request = reads.begin();
    let data;
    try {data = await read(request);}
    catch (error) {
      if (request.current() && !retireIfLost(error)) reconcile();
      return "最新の記録を取得できません。入力は保存していません。";
    }
    if (!request.current() || !valid()) return "最新の記録を確認中です。もう一度お試しください。";
    if (revisionOf(data) !== last) invalidateState();
    reconcile(data);
    const next = data.items.find(item => item.key === row.key);
    if (next?.revision === row.revision && !data.missing.includes("methods")) return "";
    const diff = onsiteAnswer(next) || "確認の対象や記録が変わりました。";
    displayed.get(row.key)?.updateAnswer(next);
    if (next && !row.can_complete && !next.can_complete && next.version === row.version && !data.missing.includes("methods") && !next.phone_unavailable &&
        !next.stale && next.status === row.status && next.text === row.text && next.title === row.title &&
        next.methods.join() === row.methods.join() && next.reason === row.reason) {
      row.revision = next.revision;
      return diff + "　入力は保存していません。変更内容を確かめて、もう一度選んでください。";
    }
    return diff + "　入力は保存していません。画面を更新してください。";
  };
  const load = async focus => {
    if (retired || retireIfLost()) return;
    if (fallback && !fallbackObserver && typeof MutationObserver === "function") {
      fallbackObserver = new MutationObserver(dedupe);
      fallbackObserver.observe(fallback, {childList: true, subtree: true});
      watch = watchPanelRemoval(panel, stopWatching, current.signal);
    }
    const request = reads.begin();
    try {
      const data = await read(request);
      if (!request.current() || !valid()) return;
      const revision = revisionOf(data);
      if (last === revision && !focus) return reconcile(data);
      if (preserveEditors(panel, () => load(true), "確認すること")) {
        if (last !== revision) invalidateState();
        reconcile(data);
        holdProfile();
        const updates = new Map(data.items.map(row => [row.key, row]));
        for (const [key, line] of displayed) line.updateAnswer(updates.get(key));
        return;
      }
      stateView = {};
      displayed.clear();
      const intro = profile?.(data.handoff, data.visit, valid, async () => {
        await load();
        return valid() && last === revision && !panel.querySelector(".draft-refresh");
      });
      const title = el("h4", "訪問で確かめること", "", {tabIndex: -1});
      panel.replaceChildren(title);
      if (intro) panel.prepend(intro.before);
      if (data.missing.length) panel.append(el("p", data.missing.map(key => ONSITE_SOURCES[key]).join("・") +
        "を取得できませんでした。", "state-note", {role: "status"}));
      if (!data.items.length) panel.append(el("p", data.missing.length ? "取得できた範囲に用件はありません。" :
        "この訪問に該当する用件はありません。", "hc-quiet"));
      const groups = new Map([["現地で確認", []], ["本人に確認（場所未定）", []], ["方法未定", []], ["申し送り全体の確認待ち", []],
        ["電話・薬局で可", []], ["電話で回答済み", []], ["今回確認済み", []], ["前の訪問で確認済み", []]]);
      let target;
      for (const row of data.items) {
        const group = onsiteGroup(row);
        const line = onsiteDetail(row, {params, patient, valid, latest, fallback, reload: load, handoff, retireIfLost, readOriginal, onSaved,
          items: data.items, stateSnapshot, writable: !data.missing.includes("methods")});
        displayed.set(row.key, line);
        if (focus === row.key) target = line.querySelector("summary");
        groups.get(group).push(line);
      }
      for (const [label, lines] of groups) if (lines.length) {
        const count = label + "　" + lines.length + "件";
        if (["電話・薬局で可", "電話で回答済み", "今回確認済み", "前の訪問で確認済み"].includes(label)) panel.append(el("details", null, "hc-details", {open: !!target && lines.some(l => l.contains(target))},
          el("summary", count), ...lines));
        else if (panel.lastChild === title) {
          title.classList.add("onsite-heading");
          title.append(el("span", count));
          panel.append(...lines);
        } else panel.append(el("strong", count), ...lines);
      }
      if (intro) panel.append(intro.after, intro.timeline);
      last = revision;
      reconcile(data);
      if (focus) (target || title).focus();
    } catch (error) {
      if (!request.current()) return;
      if (retireIfLost(error)) return;
      reconcile();
      if (preserveEditors(panel, () => load(true), "確認すること", true)) return holdProfile();
      clear();
      panel.append(readProblem("訪問で確かめることを読み込めませんでした。", error, () => load(true)));
    }
  };
  panel.resumeChecks = () => load();
  // #1979 その場でしか確かめられない未解決の用件だけを返す。未取得・読込途中は空でなく判別不能として null を返す。
  panel.onsitePending = () => {
    if (!panel.onsiteItems) return null;
    return panel.onsiteItems.filter(row => onsiteGroup(row) === "現地で確認");
  };
  // #1979 終了前のお知らせから、選んだ未解決の現地用件へ移動する。
  panel.focusPending = key => {
    const row = panel.onsitePending()?.find(item => item.key === key);
    const line = row && displayed.get(row.key);
    const target = line?.querySelector("summary") || line;
    if (!target) return false;
    target.scrollIntoView?.({block: "nearest", inline: "nearest"});
    target.focus?.();
    return true;
  };
  panel.append(el("p", "訪問の用件を読み込んでいます…", "hc-quiet", {role: "status"}));
  Promise.resolve().then(() => load());
  return panel;
}

function resumeOnsiteChecks() {
  if (document.hidden) return;
  for (const panel of document.querySelectorAll(".onsite-checks")) panel.resumeChecks?.();
}
document.addEventListener?.("visibilitychange", resumeOnsiteChecks);
globalThis.addEventListener?.("online", resumeOnsiteChecks);
globalThis.addEventListener?.("pageshow", event => {if (event.persisted) resumeOnsiteChecks();});
