"use strict";
// 訪問・業務 and 台帳 share the same history, editor, preview and directory refresh.
function patientVisitTarget(target) {
  return Number.isSafeInteger(target?.visit) && /^\d{4}-\d{2}-\d{2}$/.test(target?.date || "") ? target : null;
}

// A module that recognizes the work in hand offers the exact record version as the new visit's cause. Two claims
// cancel each other: the editor never guesses which occupation's same-numbered record was meant.
function visitCauseContextDefault(patient, current) {
  const source = current?.workTarget;
  if (!source || source.patient !== patient || !source.current?.()) return {};
  const found = [];
  for (const declaration of hc.enabledModuleDeclarations()) {
    const owner = declaration.name, module = hc.modules[owner];
    for (const [kind, provider] of Object.entries(module?.causeTargets || {})) {
      let chosen;
      try {
        chosen = provider.fromWorkTarget?.(patient, source);
      } catch (error) {
        continue;
      }
      const target = hc.meta.visit_cause_targets?.[`${owner}/${kind}`];
      if (Number.isSafeInteger(chosen?.id) && chosen.id > 0 && Number.isSafeInteger(chosen.version) && chosen.version > 0 &&
          target?.causes?.includes(chosen.cause)) {
        found.push({cause: chosen.cause, cause_ref: `record:${owner}/${kind}/${chosen.id}/${chosen.version}`});
      }
    }
  }
  const unique = [...new Map(found.map(value => [value.cause_ref, value])).values()];
  return unique.length === 1 ? unique[0] : {};
}
// target ({visit, date}) opens one visit on that day; audioResume ({audio_id, version, segment}) then its statement. A work-item search shows its
// current details first, leaving the visit editor closed until the reader opens it.
function patientVisitSection(patient, current, title, readPart = api, target = null, standalone = false) {
  const aim = patientVisitTarget(target);
  const flows = new Map();
  if (standalone) {
    for (const {visitWork: work} of visitWorkModules()) {
      const flow = work.patientFlow?.(patient.patient_id, current, "schedule");
      if (flow) flows.set(work, flow);
    }
  }
  function refreshFlow(work) {
    const flow = flows.get(work);
    if (!flow) return;
    const updated = work.patientFlow(patient.patient_id, current, "schedule");
    flow.after(updated);
    flow.remove();
    flows.set(work, updated);
  }
  let generation = 0, read, date = aim?.date || "", pending = aim, missing = false, adding = null, planDay = "", calendar = null;
  // A new appointment is a navigation target only after it is found on its saved day.
  const followCreated = record => {
    const source = current.workTarget, work = visitWork(record?.kind);
    if (!flows.get(work)?.isConnected || !current() || !source?.current() || source.visit ||
        record?.patient_id !== patient.patient_id || record.created_at == null || !work.supportsFlow?.(record)) return;
    const next = patientVisitTarget({visit: record.visit_id, date: record.visit_date, created: record.created_at});
    if (!next) return;
    date = next.date;
    missing = false;
    pending = {...next, onFound: row => {
      if (!source.current() || visitWork(row.kind) !== work || !work.supportsFlow(row)) return;
      current.workTarget = {...source, ...next, time: row.start_time, sourceOnly: Boolean(source.prescription)};
      refreshFlow(work);
    }};
  };
  const filter = (body, selected, onlyMissing = missing) => leaveEditors(body, () => {
    // Another day chosen by hand drops the target: coming back to its day later opens nothing by itself.
    if (pending && selected !== pending.date) pending = null;
    date = selected;
    missing = onlyMissing;
    body.replaceChildren(el("p", "訪問の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    return read();
  });
  const reload = async (record, previousKind) => {
    if (record?.patient_id === patient.patient_id && current() && scopeAllowsPatient(patient.patient_id)) {
      const next = patientVisitTarget({visit: record.visit_id, date: record.visit_date, created: record.created_at});
      if (next) {
        // The previous owner can still have this appointment selected when the new kind belongs elsewhere.
        for (const work of new Set([visitWork(previousKind), visitWork(record.kind)])) {
          if (!work?.updatedVisit?.(record, current)) continue;
          refreshFlow(work);
          if (date && date !== next.date) {
            date = next.date;
            pending = next;
          }
        }
      }
    }
    await read();
    calendar?.refresh();
    if (current()) await loadHcPatients();
  };
  const section = registerSection(title, (box, refresh, first, added) => {
    read = refresh;
    adding = added;
    const turn = ++generation;
    const visit = pending;
    // The visit stays the target until a drawing of its day lands (a failed read keeps it for the retry).
    const active = () => current() && turn === generation;
    active.chart = current;
    return patientVisits(box, patient, reload, active, first, date, filter, readPart, visit, missing)
      .then(drawn => {if (drawn && pending === visit) pending = null;});
  }, {label: "＋ 訪問を予定する", form: added => patientVisitForm(patient, null, async record => {
    followCreated(record);
    await added();
    calendar?.refresh();
    if (current()) await loadHcPatients();
  }, planDay || date, {defaults: visitCauseContextDefault(patient.patient_id, current)})});
  if (standalone && typeof patientOnlineMeetingsCard === "function") {
    // 面談は訪問とは別の台帳。訪問の日付選択・編集の流れには組み込まず、独立した1枚として添える。
    section.append(patientOnlineMeetingsCard(patient, current));
  }
  if (standalone) {
    const planOn = day => leaveEditors(adding.area, () => {
      adding.close();
      planDay = day;
      adding.button.onclick();
      planDay = "";
      // The form opens below the calendar, so the focus goes to it.
      adding.area.querySelector('[name="visit_date"]')?.focus();
    }).catch(fail);
    const showOn = async day => {
      const body = section.querySelector(".hc-section-body");
      await filter(body, day, false);
      if (!current()) return;
      body.tabIndex = -1;
      body.focus({preventScroll: true});
      body.scrollIntoView({block: "start"});
    };
    calendar = patientCalendar(patient.patient_id, current, {aim: aim?.date,
      open: !aim && Boolean(globalThis.matchMedia?.("(min-width: 900px)")?.matches),
      dayActions: (day, marks) => [el("div", null, "hc-inline",
        el("button", "この日に訪問を予定する", "button", {type: "button", onclick: () => planOn(day)}),
        marks.some(mark => mark.kind.startsWith("core.visit.")) ?
          el("button", "この日の訪問を見る", "text-button", {type: "button", onclick: () => showOn(day).catch(fail)}) : null)]});
    section.firstElementChild.after(calendar);
  }
  if (flows.size) section.firstElementChild.after(...flows.values());
  if (!standalone) current.refreshVisitFlows = () => {
    for (const editor of section.querySelectorAll(".visit-edit")) editor.refreshFlow?.();
  };
  return {card: section, reload};
}

function visitDescription(visit) {
  const duration = visit.planned_minutes ? `所要${visit.planned_minutes}分` : "所要時間未指定";
  return [VISIT_STATUS[visit.status], moveWhen(visit), kindLabel(visit.kind), staffLabel(visit.staff_id), companionText(visit), duration].filter(Boolean).join("　");
}

async function reviewPatientVisit(patient, values, record, form, reviewed = {}, tasks = null) {
  if (!hc.actor) throw new Error(HC_ERRORS.actor_required);
  const actor = hc.actor;
  values.start_time ||= null;
  // Only a done visit keeps actual times; any other status sends none (the server clears them).
  const actual = visitActualValues(values.status === "done" ? values : {});
  Object.assign(values, actual);
  const invalid = [];
  if (!values.visit_date) invalid.push("visit_date");
  if (!values.kind) invalid.push("kind");
  if (values.planned_minutes) {
    values.planned_minutes = Number(values.planned_minutes);
    if (!Number.isInteger(values.planned_minutes) || values.planned_minutes < 1 || values.planned_minutes > 600) invalid.push("planned_minutes");
  } else if (record?.planned_minutes) values.planned_minutes = null;
  else delete values.planned_minutes;
  if (values.status === "done" && !values.staff_id) invalid.push("staff_id");
  invalid.push(...visitActualProblems(actual));
  if (invalid.length) throw Object.assign(new Error(HC_ERRORS.invalid_fields), {code: "invalid_fields", fields: invalid});
  const moved = record && !sameMove(record, values);
  // Only a note changes without a review; a correction of the actual times is reviewed like any other change.
  const unchanged = record && ["purpose_note", "cause", "cause_ref", "request_on", "request_note", "outcome"]
    .every(key => (record[key] || "") === (values[key] || "")) &&
    JSON.stringify(record.purposes || []) === JSON.stringify(values.purposes || []) &&
    companionIds(record).join() === companionIds(values).join();
  if (unchanged && !moved && record.kind === values.kind && record.status === values.status &&
      Boolean(record.time_confirmed) === Boolean(values.time_confirmed) &&
      (record.planned_minutes ?? null) === (values.planned_minutes ?? null) && sameVisitActual(record, actual)) return true;
  const fields = [patientRef(patient)];
  if (record) {
    fields.push(["変更前", visitDescription(record)]);
    if (record.status === "done" && values.status === "done" && !sameVisitActual(record, actual)) {
      fields.push(["変更前の実際の時刻", visitActualText(record) || "未入力"]);
    }
  }
  fields.push([record ? "変更後" : "登録内容", visitDescription(values)], ...visitTimeReview(record, values));
  fields.push(["目的", visitPurposeText(values)]);
  if (values.cause) fields.push(["きっかけ", [hc.meta.visit_causes[values.cause], visitCauseLabel(values.cause_ref)].filter(Boolean).join("　")]);
  if (hc.meta.urgent_kinds?.includes(values.kind)) fields.push(["要請", visitRequestText(values)]);
  if (values.outcome) fields.push(["結果", values.outcome]);
  const work = visitWork(values.kind);
  if (tasks && work && hc.modules[tasks.request.module]?.visitWork === work) {
    fields.push(["訪問時の用件", tasks.text]);
    reviewed.visit_tasks = tasks.request;
  }
  if (values.status === "done") fields.push(["実際の時刻", visitActualText(values) || "未入力"]);
  if (values.note) fields.push(["申し送り", values.note]);
  const detached = moved && record.round_id;
  const controls = [];
  const existing = record && visitWork(record.kind) === work ? record.visit_tasks : null;
  const notice = await work?.review?.(patient.patient_id, values, reviewed.visit_tasks?.values || existing);
  if (!form.isConnected || hc.actor !== actor) return false;
  if (notice) controls.push(notice);
  if (values.status === "planned" || (record?.round_id && record.status === "cancelled" && values.status === "done")) {
    const plan = await visitPreview(record, patient.patient_id, values);
    if (!form.isConnected || hc.actor !== actor) return false;
    Object.assign(reviewed, visitReviewTokens(plan, values.status === "planned"));
    if (record?.round_id && typeof plan.leaves_round === "boolean") reviewed.expected_leaves_round = plan.leaves_round;
    controls.push(...visitChecks(plan, detached));
  } else if (detached) controls.push(el("p", "この訪問は施設の巡回から外れます。", "state-note"));
  // Leaving 実施 clears the actual times on the server; the change history keeps them.
  const cleared = record?.status === "done" && values.status !== "done" && visitActualText(record);
  if (cleared) controls.push(el("p", `実施を外すと、入れてある実際の時刻（${cleared}）も消えます。変更の履歴には残ります。`, "state-note"));
  if (record?.outcome && values.status !== "done") controls.push(el("p", "実施を外すと結果も消えます。変更の履歴には残ります。", "state-note"));
  if ((record?.request_on || record?.request_note) && !hc.meta.urgent_kinds?.includes(values.kind)) {
    controls.push(el("p", "緊急を外すと要請日と内容も消えます。変更の履歴には残ります。", "state-note"));
  }
  if (record?.series_id) controls.push(el("p", "繰り返しのうち、この1件だけを変更します。", "hc-quiet"));
  const action = {done: "実施として記録", cancelled: "中止として記録", planned: record ? "変更を保存" : "予定を登録"};
  return reviewAction({title: record ? "訪問の変更を確認" : "訪問の登録を確認", fields, controls, accept: action[values.status]});
}

function visitCauseRecordParts(ref) {
  const match = /^record:([a-z][a-z0-9]{1,30})\/([a-z][a-z0-9_]{0,31})\/(\d+)\/(\d+)$/.exec(ref || "");
  return match && {owner: match[1], kind: match[2], id: match[3], version: match[4], key: match[1] + "/" + match[2]};
}

function visitCauseTargetMeta(key) {
  return hc.meta.known_visit_cause_targets?.[key] || hc.meta.visit_cause_targets?.[key];
}

// The core itself offers the visits it owns, in the same module-hook shape as every occupation's ledger.
async function coreVisitCauseChoices(patient, offset = 0, editing = null) {
  const data = await api("hc/visits", scopeParams({patient, offset}));
  if (!Array.isArray(data?.items)) throw new Error();
  return {items: data.items.filter(row => row.visit_id !== editing?.visit_id && row.status !== "cancelled" &&
      Number.isSafeInteger(row.version) && row.version > 0)
    .map(row => ({id: row.visit_id, version: row.version,
      label: `${dayLabel(row.visit_date)} ${row.start_time || "時刻未定"}　${kindLabel(row.kind)}　訪問 ${row.visit_id}（版 ${row.version}）`})),
    more: data.more, nextOffset: offset + data.items.length};
}

hc.registerModule("core", {causeTargets: {visit: {choices: coreVisitCauseChoices}}});

function visitCauseLabel(ref) {
  const post = /^mcs:(\d+):(\d+)$/.exec(ref || "");
  if (post) return "部屋 " + post[1] + " の投稿 " + post[2];
  const record = visitCauseRecordParts(ref);
  if (record) {
    const target = visitCauseTargetMeta(record.key);
    return `${target?.label || record.kind} ${record.id}（版 ${record.version}）`;
  }
  const legacy = /^(visit|prescription):(\d+)$/.exec(ref || "");
  return legacy ? (legacy[1] === "visit" ? "訪問 " : "処方 ") + legacy[2] : ref;
}

// Only a chosen record enters the form. Its owner, kind, number and version are composed here, never typed by hand.
function visitCausePicker(patient, cause, ref, record = null) {
  const area = el("div", null, "hc-field actor-restricted");
  const selected = el("p", "", "hc-quiet", {role: "status"});
  const choose = el("button", "記録を選ぶ", "button", {type: "button"});
  const remove = el("button", "記録を外す", "text-button", {type: "button"});
  const list = el("div", null, "sheet-posts-list");
  area.append(selected, choose, remove, list);
  ref.closest(".hc-field").after(area);
  // The stored reference itself is never typed. Put server-side refusals beside the choice control and
  // let the input-error summary move there, rather than to the hidden text input.
  ref.errorBox = area;
  ref.errorFocusTarget = choose;
  let turn = 0;
  const targetEntries = () => Object.entries(hc.meta.visit_cause_targets || {})
    .filter(([key, target]) => target.causes?.includes(cause.value) &&
      (key.startsWith("core/") || hc.moduleState(key.split("/", 1)[0]) === "enabled"));
  const allowed = value => {
    if (!value) return true;
    if (!cause.value) return false;
    if (value.startsWith("mcs:")) return cause.value === "core.cause.mcs_post";
    const chosen = visitCauseRecordParts(value);
    if (chosen) return Boolean(hc.meta.visit_cause_targets?.[chosen.key]?.causes?.includes(cause.value));
    if (/^visit:\d+$/.test(value)) return Boolean(hc.meta.visit_cause_targets?.["core/visit"]?.causes?.includes(cause.value));
    if (/^prescription:\d+$/.test(value)) return cause.value === "core.cause.rx_change";
    return false;
  };
  const sync = () => {
    ++turn;
    list.replaceChildren();
    const posts = cause.value === "core.cause.mcs_post", targets = targetEntries(), choosable = posts || targets.length;
    // A stored reference stays visible even when its owner has since been disabled; only a new choice needs that owner.
    area.hidden = !choosable && !ref.value;
    ref.closest(".hc-field").hidden = true;
    selected.textContent = visitCauseLabel(ref.value) ||
      (posts ? "投稿は未選択" : targets.length ? "関連する記録は未選択" : "");
    choose.textContent = posts ? "投稿を選ぶ" : "記録を選ぶ";
    remove.textContent = posts ? "投稿を外す" : "記録を外す";
    choose.hidden = !choosable;
    remove.hidden = !ref.value;
  };
  function select(value) {
    ref.value = value;
    ref.dispatchEvent(new Event("input", {bubbles: true}));
    sync();
    choose.focus();
  }
  async function loadPosts(room = null, cursor = null) {
    const id = ++turn, guard = careScopeGuard();
    const current = () => id === turn && area.isConnected && !area.hidden && guard() && scopeAllowsPatient(patient);
    list.replaceChildren(el("p", "投稿を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await patientApi("hc/sheet-timeline", scopeParams({patient, ...(room ? {project: room.project_id, cursor} : {})}));
      if (!current()) return;
      if (data.patient?.patient_id !== patient) throw new Error();
      if (!data.mcs?.project_id || data.mcs.kind !== "patient_room") {
        list.replaceChildren(el("p", "この患者の個人の部屋を確認できません。", "hc-quiet"));
        return;
      }
      if (room && !sameChannel(room, data.mcs) || !data.timeline || !timelineMatches(data.mcs, data.timeline)) throw new Error();
      const rows = chronological(data.timeline.items).reverse().filter(r => r.body_state !== "deleted");
      list.replaceChildren(...rows.map(row => latestPost(row, () => {
        if (current()) select("mcs:" + row.project_id + ":" + row.message_id);
      })));
      if (!rows.length) list.append(el("p", "選べる投稿が見つかりません。", "hc-quiet"));
      if (data.timeline.next_cursor) list.append(el("button", "前の投稿を表示", "button",
        {type: "button", onclick: () => current() && loadPosts(data.mcs, data.timeline.next_cursor)}));
      list.append(el("button", "選択を閉じる", "text-button", {type: "button", onclick: () => {sync(); choose.focus();}}));
      list.querySelector("button").focus();
    } catch (error) {
      if (current()) list.replaceChildren(readProblem("投稿を読み込めませんでした。", error, () => loadPosts(room, cursor)));
    }
  }
  async function recordChoices(owner, kind, offset) {
    if (owner !== "core" && hc.moduleState(owner) !== "enabled") throw new Error();
    const provider = hc.modules[owner]?.causeTargets?.[kind];
    if (!provider?.choices) throw new Error();
    const data = await provider.choices(patient, offset, record);
    if (!Array.isArray(data?.items)) throw new Error();
    return data;
  }
  async function loadRecords(owner, kind, offset = 0) {
    const id = ++turn, guard = careScopeGuard(), key = owner + "/" + kind;
    const target = visitCauseTargetMeta(key);
    const current = () => id === turn && area.isConnected && !area.hidden && guard() && scopeAllowsPatient(patient);
    list.replaceChildren(el("p", `${target?.label || "記録"}を読み込んでいます…`, "hc-quiet", {role: "status"}));
    try {
      const data = await recordChoices(owner, kind, offset);
      if (!current()) return;
      const rows = data.items.filter(row => Number.isSafeInteger(row.id) && row.id > 0 &&
        Number.isSafeInteger(row.version) && row.version > 0 && row.label);
      const parts = [];
      if (targetEntries().length > 1) parts.push(el("button", "別の種類を選ぶ", "text-button",
        {type: "button", onclick: () => current() && chooseTarget()}));
      parts.push(...rows.map(row => el("button", row.label, "sheet-post cause-record-choice", {type: "button",
        onclick: () => current() && select(`record:${owner}/${kind}/${row.id}/${row.version}`)})));
      if (!rows.length) parts.push(el("p", "選べる記録が見つかりません。", "hc-quiet"));
      if (data.more) parts.push(el("button", "前の記録を表示", "button",
        {type: "button", onclick: () => current() && loadRecords(owner, kind, data.nextOffset ?? offset + rows.length)}));
      parts.push(el("button", "選択を閉じる", "text-button", {type: "button", onclick: () => {sync(); choose.focus();}}));
      list.replaceChildren(...parts);
      list.querySelector("button")?.focus();
    } catch (error) {
      if (current()) list.replaceChildren(readProblem(`${target?.label || "記録"}を読み込めませんでした。`, error,
        () => loadRecords(owner, kind, offset)));
    }
  }
  function chooseTarget() {
    const targets = targetEntries();
    if (!targets.length) return;
    if (targets.length === 1) {
      const [key] = targets[0], [owner, kind] = key.split("/");
      loadRecords(owner, kind);
      return;
    }
    list.replaceChildren(...targets.map(([key, target]) => {
      const [owner, kind] = key.split("/");
      return el("button", `${target.label}から選ぶ`, "button", {type: "button", onclick: () => loadRecords(owner, kind)});
    }), el("button", "選択を閉じる", "text-button", {type: "button", onclick: () => {sync(); choose.focus();}}));
    list.querySelector("button").focus();
  }
  choose.onclick = () => cause.value === "core.cause.mcs_post" ? loadPosts() : chooseTarget();
  remove.onclick = () => select("");
  area.refreshActor = sync;
  for (const input of [cause, ref]) input.addEventListener("input", event => {if (event.draftRestored) sync();});
  cause.addEventListener("change", () => {
    if (!allowed(ref.value)) {
      ref.value = "";
      ref.dispatchEvent(new Event("input", {bubbles: true}));
    }
    sync();
  });
  sync();
}

function visitPurposePicker(form, record) {
  const selected = [...(record?.purposes || [])];
  // The main purpose is selected by click order, which a set of checked boxes cannot reproduce.
  const order = el("input", null, "", {type: "hidden", name: "purposes"});
  const summary = el("p", "", "hc-quiet", {role: "status"});
  const group = el("fieldset", null, "hc-field hc-checks visit-purposes",
    el("legend", "目的（3つまで、先頭が主な目的）"), order, summary);
  const options = {...hc.meta.visit_purposes};
  for (const code of selected) options[code] ||= hc.meta.purpose_labels?.[code] || code;
  const boxes = [];
  function sync() {
    order.value = JSON.stringify(selected);
    summary.textContent = selected.map((code, i) => (i ? (i + 1) + "番目 " : "主な目的 ") + options[code]).join("、")
      || "目的は未記入";
    for (const box of boxes) box.disabled = !box.checked && selected.length >= 3;
  }
  for (const [code, label] of Object.entries(options)) {
    const box = el("input", null, "", {type: "checkbox", value: code, name: "visit_purpose"});
    box.setAttribute("data-no-draft", "");
    box.checked = selected.includes(code);
    box.addEventListener("change", () => {
      if (box.checked) selected.push(code);
      else selected.splice(selected.indexOf(code), 1);
      sync();
    });
    boxes.push(box);
    group.append(el("label", null, "", box, el("span", label)));
  }
  sync();
  form.querySelector('[name="kind"]').closest(".hc-field").after(group);
  return selected;
}

function visitRequestText(visit) {
  return [visit.request_on || "要請日は未記入", visit.request_note || "要請の内容は未記入"].join("　");
}

function carryoverActions(item, visit, update, current = () => true, openChecks = null) {
  const group = el("div", null, "schedule-buttons");
  const source = item.from_visit_id === visit.visit_id;
  const allowed = careScopeGuard(), patient = hc.patient, level = hc.meta?.write_level, version = visit.version;
  const valid = () => group.isConnected && current() && allowed() && patient === hc.patient &&
    !hc.readOnly && level === hc.meta?.write_level && version === visit.version;
  let busy = false;
  for (const [action, label] of source ? [["withdrawn", "取り下げる"]] : [["checked", "確かめた"], ["carried", "持ち越す"]]) {
    if (action === "checked" && item.separate_checks) {
      if (openChecks) {
        const open = el("button", "範囲ごとに確認する", "button", {type: "button",
          onclick: () => {if (valid() && open.isConnected) openChecks();}});
        group.append(restrictToActor(open, current));
      } else group.append(el("p", "担当者が範囲ごとに確認する必要があります。", "hc-quiet"));
      continue;
    }
    if (action === "carried" && item.marks?.some(mark =>
      !mark.recheck && mark.visit_id === visit.visit_id && mark.action === action)) continue;
    const button = el("button", label, "button", {type: "button"});
    button.onclick = async () => {
      if (busy || !valid()) return;
      busy = true;
      for (const child of group.children) child.disabled = true;
      try {
        const data = await markCarryover(item, visit, action);
        if (!valid()) return;
        item.version++;
        item.recheck = false;
        if (action === "carried") {
          item.carried++;
          (item.marks ||= []).push(data.mark);
          button.remove();
        } else item.state = action;
        update(label + "を記録しました。");
      } catch (error) {
        if (!valid()) return;
        if (["outcome_unknown", "version_conflict"].includes(error.code)) {
          group.replaceChildren(el("p", "記録の状態を確認できません。画面を更新して申し送りを確かめてください。", "hc-quiet", {role: "alert"}));
        } else fail(error);
      }
      finally {
        busy = false;
        for (const child of group.children) child.disabled = false;
      }
    };
    group.append(button);
  }
  return group;
}

function previousCarryovers(form, patient, record, changed) {
  const day = form.querySelector('[name="visit_date"]'), note = form.querySelector('[name="purpose_note"]');
  const status = form.querySelector('[name="status"]');
  const panel = el("div", null, "visit-carryovers");
  const message = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  form.querySelector(".visit-purposes").before(panel);
  const allowed = careScopeGuard(), selected = hc.patient, version = record?.version;
  const current = () => panel.isConnected && allowed() && selected === hc.patient && version === record?.version;
  const sameVisit = () => record && day.value === record.visit_date && status.value === record.status &&
    !VISIT_ACTUAL_SPEC.some(([key]) => form.querySelector(`[name="${key}"]`)?.validity?.badInput) &&
    JSON.stringify(visitActualRead(form)) === JSON.stringify(visitActualValues(record));
  let items = [], checks = null, turn = 0;
  const onsiteModule = () => hc.visitModules(record?.kind).find(mod =>
    mod.onsiteAssigned?.(patient.patient_id, record) && mod.onsiteChecks);
  const assigned = () => record?.status === "done" && canConfirmClinical() && Boolean(onsiteModule());
  const openChecks = () => {
    const mod = assigned() && current() && sameVisit() ? onsiteModule() : null;
    if (!mod) return;
    if (!checks) {
      checks = mod.onsiteChecks(patient, record, () => current() && sameVisit(), {
        onSaved: (row, result) => {
          if (row.source === "carryover" && result.action !== "plan") refresh();
        },
      });
      if (!checks) return;
      // Keep the clinical forms outside the visit editor. One panel serves all of its handovers.
      checks.tabIndex = -1;
      form.before(checks);
    } else checks.resumeChecks();
    checks.focus();
  };
  function draw(feedback = "", next = null) {
    if (!current()) return;
    const same = sameVisit();
    if (checks) checks.hidden = !same;
    const target = same ? record : {visit_date: day.value};
    const open = items.filter(item => item.state === "open");
    const candidates = open.filter(item => carryoverOrder(item, target) === "earlier");
    const unknown = open.filter(item => carryoverOrder(item, target) === "unknown");
    panel.replaceChildren(message);
    panel.hidden = !candidates.length && !unknown.length && !feedback;
    message.textContent = feedback;
    if (feedback) message.focus();
    if (candidates.length) panel.prepend(el("strong", `前回からの申し送り（${candidates.length}件）`));
    for (const item of candidates) {
      const copy = el("button", "目的の一言に追加", "button", {type: "button"});
      copy.onclick = () => {
        if (!current() || !copy.isConnected) return;
        const text = [note.value, item.body].filter(Boolean).join("、");
        if (text.length > 100) {
          message.textContent = "100字を超えるため追加できません。要点を目的の一言に入力してください。";
        } else {
          note.value = text;
          note.dispatchEvent(new Event("input", {bubbles: true}));
          message.textContent = "目的の一言に追加しました。";
        }
        note.focus();
      };
      panel.append(el("p", `${item.from_visit_date}　${item.body}（持ち越し${item.carried}回）`,
        "", carryoverReview(item)), copy);
      if (item.recheck) panel.append(carryoverSource(patient.patient_id, item, current));
      if (item === next) copy.focus();
      if (!hc.readOnly && same) {
        panel.append(carryoverActions(item, record, text => {
          changed?.(item);
          draw(text, candidates[candidates.indexOf(item) + 1]);
        }, () => current() && sameVisit(), item.separate_checks && assigned() ? openChecks : null));
      }
    }
    if (unknown.length) {
      panel.append(el("strong", carryoverOrderHeading(unknown, target)));
      for (const item of unknown) {
        panel.append(el("p", item.body, "", carryoverReview(item)), carryoverSource(patient.patient_id, item, current),
          same ? carryoverReason(item) : el("p", "訪問の実績を保存してから順序を確かめてください。", "hc-quiet"));
      }
    }
  }
  panel.append(message);
  message.textContent = "前回からの申し送りを読み込んでいます…";
  async function refresh() {
    const request = ++turn;
    try {
      const data = await readCarryovers(patient.patient_id, record, {includeClosed: request > 1});
      if (request !== turn || !current()) return;
      if (request === 1) {
        for (const input of [day, status, ...VISIT_ACTUAL_SPEC.map(([key]) => form.querySelector(`[name="${key}"]`))])
          input?.addEventListener("change", () => draw());
      } else {
        for (const item of data) changed?.(item);
      }
      items = data;
      draw();
    } catch {
      if (request !== turn || !current()) return;
      items = [];
      panel.replaceChildren(message);
      panel.hidden = false;
      message.textContent = "前回からの申し送りを確認できませんでした。画面を更新してください。";
    }
  }
  refresh();
}

function nextCarryoverForm(visit, saved) {
  const input = el("input", null, "", {type: "text", required: true, maxLength: 200, autocomplete: "off"});
  const submit = el("button", "申し送りを追加", "button", {type: "submit"});
  const form = el("form", null, "visit-carryovers", el("label", "次回への申し送り", "hc-field", input), submit);
  const reset = guardForm(form, "次回への申し送り");
  bindEditorDraft(form, ["visitCarryoverCreate", visit.patient_id, visit.visit_id, visit.version]);
  const op = "visit_carryover.add";
  let pending, expired = false;
  const retired = () => {
    if (expired) return true;
    if (!pending || pending.current() && form.isConnected) return false;
    expired = true;
    pending = null;
    input.value = "";
    reset();
    submit.disabled = input.disabled = input.readOnly = true;
    submit.textContent = "画面を更新して申し送りを確認してください";
    return true;
  };
  form.classList.add("actor-restricted");
  form.refreshActor = form.refreshActorRead = retired;
  form.onsubmit = async event => {
    event.preventDefault();
    if (submit.disabled || retired() || !input.value.trim()) return;
    const retrying = Boolean(pending);
    if (retrying && (Date.now() < pending.at || Date.now() - pending.at > RESEND_WINDOW_MS)) {
      submit.disabled = true;
      submit.textContent = "画面を更新して申し送りを確認してください";
      return;
    }
    if (!pending) {
      const body = {visit: visit.visit_id, body: input.value, expected_visit_version: visit.version};
      const key = hc.meta.request_key_ops?.includes(op) && newRequestKey();
      if (key) body.request_key = key;
      pending = {body, at: Date.now(), current: careScopeGuard()};
    }
    submit.disabled = input.disabled = true;
    try {
      const data = await hcPost(op, pending.body, {verify: data => data.carryover?.from_visit_id === visit.visit_id});
      if (retired()) return;
      pending = null;
      input.value = "";
      reset();
      saved({...data.carryover, state: "open", carried: 0, version: 1, recheck: false});
    } catch (error) {
      if (retired()) return;
      if (error.requestKeyUnused || (!retrying && error.code !== "outcome_unknown")) pending = null;
      fail(error);
    } finally {
      if (!expired) {
        input.disabled = false;
        submit.disabled = Boolean(pending && !pending.body.request_key);
        input.readOnly = Boolean(pending);
        submit.textContent = submit.disabled ? "画面を更新して申し送りを確認してください" :
          pending ? "同じ申し送りを再送" : "申し送りを追加";
        (pending && !submit.disabled ? submit : input).focus();
      }
    }
  };
  return form;
}

function patientVisitForm(patient, record, saved, date = "", options = {}) {
  const kinds = {...(options.kinds || (record?.round_id || record?.series_id ? plannedVisitKinds() : hc.meta.visit_kinds))};
  if (record && !Object.hasOwn(kinds, record.kind)) kinds[record.kind] = `${kindLabel(record.kind)}（現在の種類）`;
  const states = Object.fromEntries(Object.entries(VISIT_STATUS).filter(([state]) =>
    !record || state === record.status || canChange("core.visit", record.status, state)));
  const kind = !record && Object.keys(kinds).length === 1 ? Object.keys(kinds)[0] : "";
  const spec = [["visit_date", "訪問日（必須）", "date"], ["start_time", "開始時刻", "time"],
    visitTimeSpec, ["planned_minutes", "予定の所要時間（分）", "number"],
    ["kind", "種類（必須）", "select", {...(kind || record ? {} : {"": "選択してください"}), ...kinds}],
    ["purpose_note", "目的の一言（100字）", "text"],
    ["cause", "きっかけ", "select", {"": "未記入", ...hc.meta.visit_causes}],
    ["cause_ref", "関連する記録", "text"],
    ["request_on", "要請を受けた日", "date"], ["request_note", "要請の内容（200字）", "textarea"],
    ["staff_id", "訪問する職員", "staff"], ["status", "状態", "select", states], ...VISIT_ACTUAL_SPEC,
    ["outcome", "結果（1行・100字）", "text"],
    ["note", "記録・申し送り", "textarea"]];
  let reviewed, purposes;
  const taskReaders = new Map();
  const companions = visitCompanionEditor(record);
  const form = recordForm("visit", spec, record, saved, {
    fixed: {patient_id: patient.patient_id}, defaults: {kind, status: "planned", visit_date: date, ...options.defaults},
    createLabel: "登録内容を確認", additions: [companions],
    arrange: container => {
      companions.place(container);
      purposes = visitPurposePicker(container, record);
      if (!record) {
        const kind = container.querySelector('[name="kind"]');
        for (const {visitWork: work} of visitWorkModules()) {
          if (work.create) taskReaders.set(work, work.create(container, (value = kind.value) => visitWork(value) === work));
        }
      }
    },
    review: (values, current, form) => {
      values.purposes = [...purposes];
      if (!hc.meta.urgent_kinds?.includes(values.kind)) {
        delete values.request_on;
        delete values.request_note;
      }
      if (values.status !== "done") delete values.outcome;
      reviewed = {};
      return reviewPatientVisit(patient, values, current, form, reviewed, current ? null : taskReaders.get(visitWork(values.kind))?.());
    },
    request: (current, values) => {
      const write = recordWrite("visit", current, values);
      Object.assign(write.body, reviewed);
      return write;
    },
  });
  form.classList.add("patient-visit-form");
  bindVisitTime(form);
  if (hc.meta.visit_purposes && record?.status !== "cancelled") previousCarryovers(form, patient, record, options.carryoverChanged);
  Object.assign(form.querySelector('[name="planned_minutes"]'), {min: "1", max: "600", step: "1",
    placeholder: visitDefault().facility ? "未入力なら設定の時間で計算" : `未入力なら${visitDefault().minutes}分で計算`});
  const name = record ? `${visitWhen(record)}の訪問の編集` : options.title || "訪問の登録";
  form.setAttribute("aria-label", name);
  form.prepend(el("div", null, "visit-form-title", el("h4", name), el("span", patientRef(patient)[1], "hc-quiet")));
  form.querySelector('[name="note"]').maxLength = 500;
  // The actual times sit under the status and show only while it is 実施.
  const field = key => form.querySelector(`[name="${key}"]`);
  const status = field("status"), type = field("kind");
  const times = VISIT_ACTUAL_SPEC.map(([key]) => field(key));
  const actual = visitActualGroup(times.map(input => input.closest(".hc-field")));
  status.closest(".hc-field").after(actual);
  // Check the proposed kind before applying even a status-only draft. Only sync() can unlock the times.
  form.draftAccept = values => {
    for (const read of taskReaders.values()) if (read?.draftAccept && !read.draftAccept(values)) return false;
    const next = values.get(status) ?? status.value;
    if (record && next !== record.status && !canChange("core.visit", record.status, next)) return false;
    if (next !== "done") return !times.some(input => values.has(input));
    const proposed = values.get(type) ?? type.value;
    // Only a change away from a qualification-restricted kind can lift the current lock.
    if (status.draftDynamicOption?.disabled && (proposed === type.value || canChangeDoneVisit(type.value))) return false;
    return canChangeDoneVisit(proposed);
  };
  field("actual_end_next_day").setAttribute("data-draft-choice", "");
  for (const input of times) {
    input.draftEnabledBy = {select: status, container: actual, allows: values => values.get(status) === "done"};
  }
  visitCausePicker(patient.patient_id, field("cause"), field("cause_ref"), record);
  field("purpose_note").maxLength = field("outcome").maxLength = 100;
  field("request_note").maxLength = 200;
  const sync = () => {
    actual.hidden = actual.disabled = status.value !== "done";
    field("outcome").closest(".hc-field").hidden = actual.hidden;
    for (const key of ["request_on", "request_note"]) {
      field(key).closest(".hc-field").hidden = !hc.meta.urgent_kinds?.includes(type.value);
    }
  };
  type.addEventListener("change", sync);
  for (const input of [type, status]) input.setAttribute("data-draft-change", "");
  status.addEventListener("change", sync); sync();
  return form;
}

// Keep the applied date separate from the date being typed. Changing it must never save a draft.
function visitHistoryFilter(date, apply) {
  const tools = el("div", null, "visit-history-filter");
  const day = el("input", null, "", {type: "date", value: date, "aria-label": "訪問日を指定"});
  const filter = el("form", null, "visit-history-date", {"aria-label": "訪問日の絞り込み"});
  day.required = true;
  filter.onsubmit = event => {event.preventDefault(); if (day.value) apply(day.value);};
  filter.append(day, el("button", "この日を表示", "button", {type: "submit"}));
  const today = el("button", "今日", "button", {type: "button", onclick: () => apply(siteToday())});
  const all = el("button", "すべて", "button", {type: "button", onclick: () => apply("")});
  today.setAttribute("aria-pressed", String(date === siteToday()));
  all.setAttribute("aria-pressed", String(!date));
  tools.append(all, today, filter);
  return tools;
}

// One line on top names the next planned visit, whatever day the history is narrowed to. A reply without the
// field (an older server) shows nothing rather than "none".
function nextVisitLine(data, status) {
  if (!Object.hasOwn(data, "next_visit")) return el("p", "次の訪問を確認できませんでした。「訪問一覧を更新する」を押してください。", "hc-quiet visit-next");
  const next = data.next_visit;
  const when = next ? `${dayLabel(next.visit_date)} ${next.start_time || "時刻未定"}` : "予定なし";
  const line = el("p", null, "visit-next", el("strong", "次の訪問"), `　${when}`);
  const ended = endedPatientVisits(status, next ? 1 : 0);
  return ended ? el("div", null, "visit-next-group", line, ended) : line;
}

function visitHistoryMarks(marks) {
  const status = {none: "なし", draft: "下書き", confirmed: "確定"};
  if (!status[marks?.record] || !status[marks?.report] || !["none", "recorded"].includes(marks?.provided)) {
    return "印を確認できませんでした";
  }
  return el("div", null, "", el("div", "記録 " + status[marks.record]), el("div", "報告 " + status[marks.report]),
    el("div", marks.provided === "recorded" ? "提供 記録あり" : "提供 記録が見つからない"));
}

function carryoverSummary(visit) {
  return (visit.carryovers || []).map(item => {
    const state = item.state === "checked" ? "確認済み" : item.state === "withdrawn" ? "取り下げ" :
      item.recheck ? "実績を再確認" : item.carried ? `持ち越し${item.carried}回` : "";
    return item.body + (state ? `（${state}）` : "");
  }).join("／") || "未記入";
}

async function patientVisits(box, patient, reload, current, first, date, filter, readPart = api, target = null, missing = false) {
  const patientId = patient.patient_id;
  if (first) box.replaceChildren(el("p", "訪問の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
  const params = {patient: patientId, on: date};
  const providers = hc.meta.visit_purposes ? visitWorkModules().filter(mod => mod.visitWork.historyMarks) : [];
  const showMarks = providers.length > 0;
  const needsMarks = v => v.status === "done" && !v.kind?.includes(".task.") &&
    Object.hasOwn(hc.meta.done_requires || {}, v.kind) && visitWork(v.kind)?.historyMarks;
  const filters = providers.filter(mod => mod.visitWork.missingMarks);
  const filterKey = mod => filters.length === 1 ? true : mod.name;
  const page = async (read, query) => {
    if (missing) {
      const selected = filters.find(mod => filterKey(mod) === missing);
      if (!selected) return null;
      return read(selected.visitWork.missingMarks, query);
    }
    const data = await read("hc/visits", {...query, actor: hc.actor});
    if (!showMarks || !data?.items?.length) return data;
    // A failed read leaves only that provider's rows unverified.
    const marks = new Map(), markKey = (mod, id) => JSON.stringify([mod.name, id]);
    await Promise.all(providers.map(async mod => {
      const work = mod.visitWork;
      const ids = data.items.filter(row => needsMarks(row) && visitWork(row.kind) === work).map(row => row.visit_id);
      if (!ids.length) return;
      const reply = await read(work.historyMarks, {patient: patientId, visits: ids.join(",")}).catch(() => null);
      // Record numbers are owner-local. Two occupations may legitimately use the same number for different records.
      for (const id of ids) marks.set(markKey(mod, id), reply?.items?.[id]);
    }));
    return {...data, items: data.items.map(row => {
      const owner = hc.visitModules(row.kind).find(mod => mod.visitWork === visitWork(row.kind));
      const key = owner ? markKey(owner, row.visit_id) : null;
      return key && marks.has(key) ? {...row, marks: marks.get(key)} : row;
    })};
  };
  const data = await page(readPart, params).catch(() => null);
  if (!current()) return;
  if (preserveEditors(box, reload, "訪問")) return;
  if (!Array.isArray(data?.items)) {
    const label = date ? `${longDay(date)}の訪問の記録` : "訪問の記録";
    if (missing) {
      box.replaceChildren(readProblem("印を確認できませんでした。", null, reload),
        el("button", "絞り込みを解除", "button", {type: "button", onclick: () => filter(box, date, false).catch(fail)}));
      return;
    }
    box.replaceChildren(readProblem(label + "を読み込めませんでした。", null, reload)); return;
  }
  const columns = ["訪問日", "種類・状態・職員", "目的", "結果", "次回", ...showMarks ? ["印"] : []];
  const {table, body} = rowTable(columns);
  table.classList.add("visit-records");
  let landing = null, nextLine = nextVisitLine(data, patient.status);
  const summaries = new Map();
  const carryoverChanged = item => summaries.get(item.from_visit_id)?.(item);
  const visitRow = visit => {
    const memo = el("small", visit.memo?.latest ? "メモあり" : "", "memo-mark");
    const key = el("span", null, "memo-key"), details = el("div");
    // What the row shows. A visit recorded as done from its editor changes only this: the edit form keeps the version it was read with.
    let shown = visit;
    const outcome = () => shown.status === "done" ? shown.outcome || "結果は未記入" : "";
    const fill = () => {
      const actual = visitActualText(shown), companions = companionText(shown), marks = visitWork(shown.kind)?.marks?.(shown);
      key.replaceChildren(el("span", visitWhen(shown)), memo);
      if (actual) key.append(el("small", actual, "visit-actual-time"));
      appendConfirmedTime(key, shown);
      if (shown.round_id) key.append(chip("施設巡回"));
      if (shown.series_id) key.append(chip("繰り返し"));
      if (marks) key.append(marks);
      details.replaceChildren(el("div", kindLabel(shown.kind)), visitChip(shown), el("div", staffLabel(shown.staff_id)));
      if (companions) details.append(el("div", companions));
    };
    fill();
    const changed = dirty => {
      memo.textContent = dirty ? "メモ未保存" : visit.memo?.latest ? "メモあり" : "";
      memo.classList.toggle("memo-dirty", dirty);
    };
    const purpose = el("div", visitPurposeText(visit));
    if (hc.meta.urgent_kinds?.includes(visit.kind)) {
      purpose.append(el("small", visitRequestText(visit), "hc-quiet"));
    }
    const next = el("span", carryoverSummary(visit));
    const actions = new Map();
    summaries.set(visit.visit_id, item => {
      const source = visit.carryovers?.find(entry => entry.carryover_id === item.carryover_id);
      if (!source) return;
      source.state = item.state;
      source.carried = item.carried;
      source.version = item.version;
      source.recheck = item.recheck;
      if (item.state !== "open") actions.get(item.carryover_id)?.remove();
      next.textContent = carryoverSummary(visit);
    });
    // The next visit and the marks are the server's to say. Only these are read again, so the open editor stays.
    const readAfterDone = async row => {
      const day = await page(api, {patient: patientId, on: visit.visit_date}).catch(() => null);
      if (!current()) return;
      const line = nextVisitLine(day || {}, patient.status);
      nextLine.after(line);
      nextLine.remove();
      nextLine = line;
      if (showMarks && needsMarks(shown)) {
        row.children[5].replaceChildren(visitHistoryMarks(day?.items?.find(item => item.visit_id === visit.visit_id && item.kind === visit.kind)?.marks));
        row.children[5].classList.remove("hc-none");
      }
    };
    const cells = [key, details, purpose, outcome(), next];
    if (showMarks) cells.push(needsMarks(visit) ? visitHistoryMarks(visit.marks) : "");
    const pair = expandRow(cells,
      () => {
        const saved = record => reload(record, visit.kind);
        const editor = el("div", null, "visit-edit", memoEditor(visit, null, changed),
          visitHistory(visit.visit_id, current.chart || current), patientVisitForm(patient, visit, saved, "", {carryoverChanged}));
        if (!hc.readOnly && hc.meta.visit_purposes) {
          const list = el("div", null, "visit-carryovers");
          const feedback = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
          const append = item => {
            const line = el("div", null, "", el("p", item.body), carryoverActions(item, visit, text => {
              line.remove();
              next.textContent = carryoverSummary(visit);
              feedback.textContent = text;
              feedback.focus();
            }));
            actions.set(item.carryover_id, line);
            list.append(line);
          };
          for (const item of visit.carryovers || []) if (item.state === "open") append(item);
          if (visit.status !== "cancelled") editor.append(nextCarryoverForm(visit, item => {
            (visit.carryovers ||= []).push(item);
            next.textContent = carryoverSummary(visit);
            append(item);
          }));
          editor.append(list, feedback);
        }
        editor.prepend(visitVoice(visit, patient));
        const tasks = visitWork(visit.kind)?.control?.({...visit, patient_name: patient.name}, reload);
        if (tasks) {
          editor.prepend(tasks);
          if (target?.work && visit.visit_id === target.visit) tasks.open = true;
        }
        if (notifEnabled()) {
          editor.prepend(el("div", null, "schedule-buttons",
            visitQuickTaskButton({...visit, patient_id: patient.patient_id, patient_name: patient.name})));
        }
        const contact = visitContactAdder({visit: {...visit, patient_name: patient.name}}, {current, saved: () => reload()});
        if (contact) editor.prepend(contact.button, contact.area);
        const run = visitRunButton(visit, () => reload(), patient, record => {
          shown = {...visit, ...record};
          fill();
          row.children[3].textContent = outcome();
          row.children[3].classList.remove("hc-none");
          return readAfterDone(row);
        });
        if (run) editor.prepend(run);
        const visitFlow = visitWork(visit.kind)?.visitFlow;
        if (visitFlow) {
          let flow;
          editor.refreshFlow = () => {
            flow?.remove();
            flow = visitFlow(visit, current);
            if (flow) editor.prepend(flow);
          };
          editor.refreshFlow();
        }
        return editor;
      }, columns.length, open => {
        if (open) row.nextElementSibling?.querySelector(".onsite-checks")?.resumeChecks();
      });
    const row = pair.firstChild;
    if (target && !landing && visit.visit_id === target.visit && visit.patient_id === patientId && visit.visit_date === date &&
        (target.created == null || target.created === visit.created_at)) {
      landing = {visit, open: pair.open, toggle: row?.querySelector(".hc-toggle"),
        transcript: () => row?.nextElementSibling?.querySelector(".visit-transcript")?.visitTranscript};
    }
    return pair;
  };
  if (!data.items.length) body.append(emptyRow(missing ? "印が欠けている訪問はありません。" :
    date ? "指定した日の訪問の記録はありません。" : "訪問の記録はまだありません。", columns.length));
  const update = el("button", "訪問一覧を更新する", "text-button", {type: "button"});
  update.onclick = () => {if (!update.disabled) {update.disabled = true; refreshAfterWrite(reload, false).finally(() => {update.disabled = false;});}};
  const heading = el("p", date ? longDay(date) : "すべての訪問（新しい順）", "hc-quiet", {tabIndex: -1, role: "status"});
  const tools = el("div", null, "visit-list-tools", heading, update);
  for (const mod of filters) {
    const key = filterKey(mod), selected = key === missing;
    const label = filters.length === 1 ? "" : (hc.enabledModuleDeclarations().find(m => m.name === mod.name)?.label || mod.label || mod.name) + "の";
    const text = label + "印が欠けている訪問だけ";
    const toggle = el("button", text, "button visit-missing-toggle", {type: "button",
      "aria-pressed": String(selected), onclick: () => filter(box, date, selected ? false : key).catch(fail)});
    if (selected) heading.textContent += "　" + text;
    tools.append(toggle);
  }
  box.replaceChildren(nextLine, visitHistoryFilter(date, day => filter(box, day).catch(fail)), tools, table,
    historyPages(body, data, visitRow, offset => page(api, {...params, offset}), "以前の訪問を表示", current, reload));
  if (target) {
    const openVisit = () => {
      landing.open();
      landing.toggle.focus({preventScroll: true});
      landing.toggle.scrollIntoView({block: "center"});
    };
    if (target.searchWork) {
      const selected = target.searchWork, owner = visitWork(landing?.visit.kind);
      const show = owner && hc.modules[selected.module]?.visitWork === owner ? owner.searchItem : null;
      const active = () => current() && selected.current();
      if (!active()) return true;
      const rows = data.items.filter(row => row.visit_id === target.visit);
      if (show && landing?.toggle && rows.length === 1 && rows[0].patient_id === patientId && rows[0].visit_date === date) {
        const detail = show(rows[0], selected.id, active, openVisit);
        tools.after(detail);
        selected.show(box, detail, detail);
      } else {
        selected.show(box, null, null, "この日に該当する訪問を確認できませんでした。");
      }
      return true;
    }
    if (landing?.toggle) {
      target.onFound?.(landing.visit);
      openVisit();
      // 録音の確認の続きから来たときは、会話の文字を読み終えてから同じ発言へ移る。
      if (target.audioResume) landing.transcript()?.open(target.audioResume, current).catch(fail);
      return true;
    }
    // Not in the day's records (moved or cancelled since): no other row stands in for it.
    const missing = el("p", "選んだ訪問がこの日の記録に見つかりませんでした。予定が変わっていないか確かめてください。", "state-note visit-target-missing", {role: "status", tabIndex: -1});
    tools.after(missing);
    missing.focus({preventScroll: true});
    return true;
  }
  if (!first) heading.focus({preventScroll: true});
  return true;
}
