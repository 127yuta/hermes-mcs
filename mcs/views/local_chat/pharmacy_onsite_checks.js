"use strict";
// One snapshot per visit. A clinical decision is tied to the source edition, not its displayed title.
const ONSITE_METHODS = {physical: "現物", self: "本人", present: "同席者", remote: "電話・薬局で可", undecided: "方法未定"};
const ONSITE_SOURCES = {carryover: "申し送り", outcome: "再評価", observation: "現物の記録", state: "支援状況", methods: "確認方法"};
const onsiteMethods = methods => methods.map(key => ONSITE_METHODS[key]).join("・");

function onsiteSubject(row) {
  const scope = row.scope || {};
  return [row.title, row.reviews?.[0]?.drug_name, scope.prescription_id && "処方" + scope.prescription_id + "の行" + scope.position,
    scope.use_id && "使用回" + scope.use_id, scope.review_on && "再評価 " + scope.review_on,
    scope.starts_on && [scope.starts_on, scope.ends_on].filter(Boolean).join(" ～ ")].filter(Boolean).join("　");
}

function onsiteEditor(row, {params, valid, reload, latest}) {
  const actions = recordActions("確認方法を保存", reload);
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
  actions.controls.append(choices, el("label", "現地で確かめる理由・同席の条件（現物・同席者は必須）", "hc-field", reason),
    el("button", "確認方法を保存", "button", {type: "submit"}));
  const reset = guardForm(form, "訪問で確かめること");
  const permitted = () => valid() && form.isConnected && canConfirmClinical();
  bindEditorDraft(form, ["onsite", params.patient, params.visit, params.version, params.actor, params.scope,
    row.key, row.version, row.revision], permitted);
  form.onsubmit = event => {
    event.preventDefault();
    if (!permitted()) return;
    const methods = boxes.filter(b => b.checked).map(b => b.value);
    const explain = reason.value.trim();
    if (!methods.length || methods.includes("undecided") && methods.length !== 1) {
      actions.message.textContent = "必要な確認方法を選んでください。決まっていないときは「方法未定」だけを選びます。";
      actions.message.focus();
      return;
    }
    if (!explain && methods.some(m => ["physical", "present"].includes(m))) {
      actions.message.textContent = "現地で確かめる理由や同席者を入力してください。";
      reason.focus();
      return;
    }
    const values = {action: "plan", methods, reason: explain};
    return actions.submit(async () => {
      const fresh = await latest(row);
      if (fresh) return {notice: fresh, stale: true};
      const key = newRequestKey();
      if (!key) return {notice: "保存に必要な識別子を作れません。画面を更新してください。"};
      return {op: "pharmacy/onsite.save", body: {patient: params.patient, visit: params.visit, scope: params.scope,
        expected_visit_version: params.version, expected_version: row.version, key: row.key, revision: row.revision,
        values, request_key: Date.now() + "-" + key},
      review: {title: "確認方法を保存", fields: [rxPatient(params.patient), ["確認すること", onsiteSubject(row)],
        ["方法", onsiteMethods(methods)], ["理由・条件", explain]], accept: "保存"},
      verify: ({record}) => record?.visit_id === params.visit && record.patient_id === params.patient &&
        record.version === row.version + 1 && record.action === values.action,
      onResult: () => {reset(); actions.controls.disabled = true; return reload(row.key);}};
    }, {guard: permitted});
  };
  return form;
}

function onsiteDetail(row, context) {
  const {params, valid, fallback, writable} = context;
  const more = el("details", null, "hc-details", el("summary", onsiteSubject(row)),
    el("p", [ONSITE_SOURCES[row.source], row.day || "日付不明", row.actor_name].filter(Boolean).join("　"), "hc-quiet"));
  if (row.text && row.text !== row.title) more.append(el("p", row.text, "post-body"));
  for (const ref of row.reviews || []) more.append(el("p", ref.evidence, "post-body"));
  if (row.source === "state" && typeof pharmacyStateReview === "function") {
    const state = pharmacyStateReview(params.patient, valid);
    if (state) more.append(state);
  }
  if (row.origin) more.append(carryoverSource(params.patient, {from_visit_id: row.origin, from_visit_date: row.origin_day || row.day}, valid));
  if (row.source === "carryover" && fallback && !context.handoff) {
    const original = el("button", "元の申し送りと履歴", "text-button", {type: "button"});
    original.onclick = () => {
      if (!valid()) return;
      const target = fallback.querySelector('[data-onsite-carryover="' + row.id + '"]');
      if (!target) {original.textContent = "元の申し送りを読み込めません。画面を更新してください。"; return;}
      target.hidden = false;
      target.tabIndex = -1;
      target.focus();
    };
    more.append(original);
  }
  let editor;
  more.ontoggle = () => {
    if (more.open && valid() && writable && !editor && canConfirmClinical()) {
      editor = onsiteEditor(row, context);
      more.append(editor);
    }
  };
  const line = el("div", null, "rx-content", more,
    el("p", [onsiteMethods(row.methods), row.reason, row.recheck || row.stale ? "再確認が必要" : "",
      row.order === "unknown" ? row.order_reason : ""].filter(Boolean).join("　"), "hc-quiet"));
  return line;
}

function pharmacyOnsiteChecks(patient, visit, current, {fallback = null, handoff = false} = {}) {
  const id = patient.patient_id, actor = hc.actor, selected = hc.patient, same = careScopeGuard();
  const signed = () => actor && hc.user?.staff_id === actor && rxProfession() && scopeAllowsPatient(id);
  if (!["home_visit", "emergency_visit", "physician_joint", "emergency_joint", "multi_staff", "transition_initial",
      "leftover_check", "delivery"].some(kind => visit.kind === "pharmacy." + kind)) return null;
  if (!signed() || visit.patient_id !== id || visit.staff_id !== actor || !visit.version || visit.status === "cancelled") return null;
  const params = {patient: id, visit: visit.visit_id, version: visit.version, actor, scope: hc.scope || "all"};
  const panel = el("section", null, "onsite-checks actor-restricted previsit-lines", {"aria-label": "訪問で確かめること"});
  let turn = 0, last = "", shown = new Set();
  const valid = () => panel.isConnected && current() && same() && signed() && hc.patient === selected &&
    visit.patient_id === id && visit.visit_id === params.visit && visit.version === params.version && visit.staff_id === actor;
  const dedupe = () => {
    for (const line of fallback?.querySelectorAll("[data-onsite-carryover]") || []) {
      line.hidden = shown.has(line.dataset.onsiteCarryover) && !line.querySelector("form, input, textarea, select");
    }
  };
  const clear = panel.refreshActor = panel.refreshActorRead = () => {
    turn++; last = ""; shown.clear(); dedupe(); panel.replaceChildren();
  };
  const read = async () => {
    const data = await api("hc/pharmacy/onsite-checks", params);
    if (!valid() || data?.visit?.patient_id !== id || data.visit.staff_id !== actor || data.visit.visit_id !== params.visit ||
        data.visit.version !== params.version || !Array.isArray(data.items)) throw new Error(WRITE_GUARD_MOVED);
    return data;
  };
  const latest = async row => {
    const data = await read();
    const next = data.items.find(item => item.key === row.key);
    return next?.revision === row.revision && !data.missing.includes("methods") ? "" :
      "確認の対象や記録が変わりました。入力は保存していません。画面を更新してください。";
  };
  const load = async focus => {
    if (!valid()) {clear(); return;}
    const request = ++turn;
    try {
      const data = await read();
      if (request !== turn || !valid()) return;
      const revision = JSON.stringify([data.missing, data.items.map(row => row.revision)]);
      if (last === revision && !focus) return;
      if (preserveEditors(panel, () => load(true), "確認すること")) return;
      const title = el("h4", "訪問で確かめること", "", {tabIndex: -1});
      panel.replaceChildren(title);
      if (data.missing.length) panel.append(el("p", data.missing.map(key => ONSITE_SOURCES[key]).join("・") +
        "を取得できませんでした。", "state-note", {role: "status"}));
      if (!data.items.length) panel.append(el("p", data.missing.length ? "取得できた範囲に用件はありません。" :
        "この訪問に該当する用件はありません。", "hc-quiet"));
      const groups = new Map([["現地で確認", []], ["本人に確認（場所未定）", []], ["方法未定", []], ["電話・薬局で可", []]]);
      let target;
      for (const row of data.items) {
        const remote = row.methods.includes("remote") && !row.methods.some(key => key === "physical" || key === "present");
        const group = row.methods.length === 1 && row.methods[0] === "self" ? "本人に確認（場所未定）" :
          remote ? "電話・薬局で可" : row.methods.includes("undecided") ? "方法未定" : "現地で確認";
        const line = onsiteDetail(row, {params, valid, latest, fallback, reload: load, handoff,
          writable: !data.missing.includes("methods")});
        if (focus === row.key) target = line.querySelector("summary");
        groups.get(group).push(line);
      }
      for (const [label, lines] of groups) if (lines.length) {
        const count = label + "　" + lines.length + "件";
        if (label === "電話・薬局で可") panel.append(el("details", null, "hc-details", {open: !!target && lines.some(l => l.contains(target))},
          el("summary", count), ...lines));
        else panel.append(el("strong", count), ...lines);
      }
      last = revision;
      shown = new Set(data.items.filter(r => r.source === "carryover").map(r => r.id));
      dedupe();
      if (focus) (target || title).focus();
    } catch (error) {
      if (request !== turn) return;
      if (!valid()) {clear(); return;}
      if (patientScopeDenied(error) || [401, 403].includes(error?.status) ||
          ["auth_required", "actor_required", "version_conflict", "not_found"].includes(error?.code)) {
        clear();
        panel.append(el("p", "担当や訪問の内容を確認できません。画面を更新してください。", "state-note", {role: "status"}));
        return;
      }
      if (preserveEditors(panel, () => load(true), "確認すること", true)) return;
      clear();
      panel.append(readProblem("訪問で確かめることを読み込めませんでした。", error, () => load(true)));
    }
  };
  panel.resumeChecks = () => load();
  panel.append(el("p", "訪問の用件を読み込んでいます…", "hc-quiet", {role: "status"}));
  Promise.resolve().then(() => {
    if (fallback && typeof MutationObserver === "function" && panel.isConnected) {
      const observer = new MutationObserver(dedupe);
      observer.observe(fallback, {childList: true});
    }
    return load();
  });
  return panel;
}
