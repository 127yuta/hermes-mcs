"use strict";
// The schedule can be open before a patient is selected. Load the directory only on demand.
// exclude hides rows the caller already holds; refresh applies it again.
function scheduledPatientPicker(label, {activeOnly = true, exclude = () => false, changed = () => {}} = {}) {
  const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "氏名・フリガナ・患者ID"});
  const pick = pickList([["", "患者を選択"]]), message = el("span", null, "hc-quiet", {role: "status"});
  const retry = el("button", "もう一度読み込む", "text-button", {hidden: true}), note = el("span", null, "", message, " ", retry);
  const fields = [el("label", "患者を探す", "hc-field", search), el("label", label, "hc-field", pick)];
  let people = null, loading = false;
  pick.disabled = true;
  bindReadButton(retry, async () => {
    await load();
    if (people && [retry, document.body, null].includes(document.activeElement)) search.focus();
  });
  function filter() {
    if (!people) return;  // Unread is not "no match".
    const key = directoryKey(search.value);
    const available = people.filter(p => p.in_launch_scope !== false && scopeAllowsPatient(p.patient_id) && !exclude(p) &&
      (!activeOnly || p.status === "active") && directoryKey([p.name, p.kana, p.patient_id].join(" ")).includes(key));
    const none = key ? "該当する患者がいません" : "選べる患者がいません";
    const placeholder = !available.length ? none : activeOnly ? "選択なし" : `患者を選択（${available.length}人）`;
    pick.replaceChildren(el("option", placeholder, "", {value: ""}),
      ...available.map(row => el("option", patientRef(row)[1] + (row.status === "ended" ? "・終了" : ""), "", {value: String(row.patient_id)})));
    pick.disabled = !available.length;
    message.textContent = available.length ? "" : none + "。";
  }
  async function load() {
    if (loading || people || !pick.isConnected) return;
    loading = true; message.textContent = "患者を読み込んでいます…";
    const actor = hc.actor, scope = hc.scope, view = hc.view;
    try {
      const rows = await readPatientRows();
      if (!pick.isConnected || closingSession) return;
      if (!sameReader(actor) || scope !== hc.scope || view !== hc.view) throw new Error("表示の条件が変わりました。");
      people = rows; retry.hidden = true; filter();
    } catch {if (pick.isConnected) {message.textContent = "患者を読み込めませんでした。"; retry.hidden = false;}}
    finally {loading = false;}
  }
  search.oninput = () => {const selected = pick.value; filter(); if (selected) changed(0);};
  // Enter moves on to the matches instead of submitting the form around the picker.
  search.onkeydown = event => {if (event.key === "Enter" && !event.isComposing) {event.preventDefault(); pick.focus();}};
  pick.onchange = () => changed(Number(pick.value));
  return {search, pick, fields, note, load, refresh: filter,
    selected: () => people?.find(row => row.patient_id === Number(pick.value)),
    reset() {search.value = ""; filter();}};
}

const MEETING_TRAVEL = [["travel_before", "会場へ移動（分）", "number"], ["travel_after", "会場から移動（分）", "number"]];
function meetingTravelText(row) {
  return row.travel_before || row.travel_after ? "会議前 " + (row.travel_before || 0) + "分・会議後 " + (row.travel_after || 0) + "分" : "";
}
function meetingTravelTotal(row) {
  const minutes = (row.travel_before || 0) + (row.travel_after || 0);
  return minutes ? `移動 ${minutes}分` : "";
}
function meetingTravelValues(values) {
  for (const [name] of MEETING_TRAVEL) values[name] = Number(values[name] || 0);
  return values;
}
function initMeetingTravel(box) {
  for (const [name] of MEETING_TRAVEL) Object.assign(box.querySelector('[name="' + name + '"]'),
    {min: "0", max: "1439", step: "1", placeholder: "0", inputMode: "numeric"});
}
// A meeting reserves time independently of a visit proposal. It never creates a visit or contacts the patient.
function scheduleConference(date, staffId, reload, {inRoute = false} = {}) {
  const patient = scheduledPatientPicker("対象の患者", {activeOnly: false});
  const kind = pickList(Object.entries(hc.meta.meeting_kinds));
  const start = el("input", null, "", {type: "time"}), end = el("input", null, "", {type: "time"});
  const place = el("input", null, "", {type: "text", maxLength: 100, autocomplete: "off"});
  const prefix = "day-conference-" + date + "-" + (staffId || 0);
  const attendance = field(["staff_ids", "出席する職員", "attendees"], staffId ? [staffId] : [], prefix);
  const attendees = [...attendance.querySelectorAll("input")];
  for (const input of attendees) input.setAttribute("data-draft-choice", "");
  const travel = el("div", null, "map-tools", MEETING_TRAVEL.map(spec => field(spec, null, prefix)));
  initMeetingTravel(travel);
  const [before, after] = MEETING_TRAVEL.map(([name]) => travel.querySelector(`[name="${name}"]`));
  const actions = recordActions("会議の予定を登録", reload);
  const box = el("details", null, "map-times day-conference", el("summary", "カンファレンス・担当者会議を追加"),
    el("div", null, "map-tools conference-patient", el("label", "会議の種類", "hc-field", kind), ...patient.fields),
    patient.note, el("div", null, "map-tools", el("label", "開始", "hc-field", start), el("label", "終了", "hc-field", end),
      el("label", "開催場所", "hc-field", place)), travel, attendance,
    el("p", dayLabel(date) + "の出席者の時間を確保します。移動は入力した分だけ加えます。会議は訪問予定とは別に保存します。", "hc-quiet"),
    actions.box);
  box.ontoggle = () => {if (box.open) return patient.load();};
  const add = el("button", "会議の予定を確認", "button", {type: "button"});
  actions.controls.append(add);
  const problems = formProblems(box);
  box.firstElementChild.after(problems.summary);
  box.addEventListener("input", ({target}) => {
    if (target === start) {
      const begin = slotMinute(start.value);
      if (slotMinute(end.value) > begin) problems.unmark(end);
      if (Number(before.value) <= begin) problems.unmark(before);
    }
    if (target === end && Number(after.value) <= 1440 - slotMinute(end.value)) problems.unmark(after);
    if (attendees.includes(target) && target.checked) problems.unmark(attendees[0]);
  });
  const draft = guardForm(box, "会議の予定");
  bindEditorDraft(box, ["conferenceCreate", date, staffId, inRoute]);
  box.fillSlot = (ids, begin, finish) => {
    if (!ids.every(id => attendees.some(field => Number(field.value) === id))) return null;
    problems.clear();
    for (const input of attendees) input.checked = ids.includes(Number(input.value));
    start.value = begin; end.value = finish;
    draft.compare();
    return kind;
  };
  add.onclick = () => {
    const row = patient.selected(), staff = attendees.filter(input => input.checked).map(input => Number(input.value));
    const errors = [], begin = slotMinute(start.value), finish = slotMinute(end.value);
    if (!row) errors.push({input: patient.pick, focusWhenDisabled: patient.search, text: "対象の患者を選んでください。"});
    if (!Number.isInteger(begin)) errors.push({input: start, text: "会議の開始時刻を入力してください。"});
    if (!Number.isInteger(finish)) errors.push({input: end, text: "会議の終了時刻を入力してください。"});
    else if (finish <= begin) errors.push({input: end, text: "終了時刻は開始時刻より後にしてください。"});
    if (Number(before.value) > begin) errors.push({input: before, text: "会場への移動が前日にかかります。"});
    if (Number(after.value) > 1440 - finish) errors.push({input: after, text: "会場からの移動が翌日にかかります。"});
    if (!staff.length) {
      if (!attendees.length) attendance.tabIndex = -1;
      errors.push({input: attendees[0] || attendance, text: attendees.length ?
        "出席する職員を1人以上選んでください。" : "出席できる職員がいません。職員の登録を確認してください。"});
    }
    if (problems.show(errors) || !before.reportValidity() || !after.reportValidity()) return;
    const templateFields = meetingTemplateFields(kind.value);
    const values = {...(templateFields || {}), ...meetingTravelValues(formValues(travel, MEETING_TRAVEL)), kind: kind.value,
      meeting_date: date, start_time: start.value, end_time: end.value,
      place: place.value.trim(), staff_ids: staff};
    return actions.submit({op: "meeting.create", body: {patient: row.patient_id, values},
      review: {title: "会議の予定を登録しますか", fields: [patientRef(row), ["会議", hc.meta.meeting_kinds[values.kind]],
        ["日時", longDay(date) + " " + start.value + "〜" + end.value], ["場所", values.place || "未入力"],
        ["移動時間", meetingTravelText(values) || "追加なし"], ["出席する職員", staff.map(staffLabel).join("、")]],
        description: "出席する職員の訪問可能な時間から、この枠を除きます。" +
          (templateFields ? `記録欄に${MEETING_TEMPLATES[values.kind].label}テンプレートを自動展開して登録します。` : "") +
          (inRoute ? "登録後は予定の表示を更新します。まだ反映していないルート案と用件は保存されません。" : ""), accept: "会議を登録"},
      saved: "会議の予定を登録しました。", clearDraft: draft.captureSubmitted(),
      verify: data => Number.isSafeInteger(data.record?.meeting_id)});
  };
  return box;
}

// Replace only the choices. Keep the select itself, its saved value and the form's draft baseline.
function meetingOrganizations(org) {
  const held = org.value, label = org.parentNode, field = el("div", null, "hc-field");
  const status = el("span", null, "hc-quiet", {role: "status", tabIndex: -1});
  const retry = el("button", "もう一度読み込む", "text-button", {type: "button", hidden: true});
  label.before(field);
  field.append(label, status, retry);
  org.disabled = true;
  const {view, patient} = hc, range = careRangeGuard();
  function checkTarget() {
    if (!org.isConnected) return false;
    if (view === hc.view && patient === hc.patient && range()) return true;
    const restore = holdFocus(retry);
    status.textContent = "表示範囲が変わりました。登録内容を開き直してください。";
    retry.hidden = true;
    if (!document.hidden && !org.closest("[hidden], [inert]")) restore(status);
    return false;
  }
  async function read() {
    const actor = hc.actor;
    status.textContent = "事業所を読み込んでいます。";
    const result = await api("hc/organizations").catch(() => null);
    if (!checkTarget()) return;
    const entries = new Map();
    const valid = Array.isArray(result?.items) && result.items.every(item => {
      const id = item?.organization_id;
      if (!Number.isSafeInteger(id) || id <= 0 || typeof item.name !== "string" || !item.name.trim()) return false;
      if (entries.has(id)) return entries.get(id).name === item.name;
      entries.set(id, item);
      return true;
    });
    if (!valid || actor !== hc.actor) {
      status.textContent = actor !== hc.actor ? "操作者が変わりました。事業所の一覧を更新してください。" :
        "事業所を読み込めませんでした。この欄は変更されません。";
      retry.hidden = false;
      return;
    }
    const items = [...entries.values()], options = [org.firstChild];
    if (held && !entries.has(Number(held))) options.push(org.options[1]);
    for (const item of items) options.push(el("option", organizationLabel(item, items), "", {value: String(item.organization_id)}));
    const restore = holdFocus(retry);
    org.replaceChildren(...options);
    org.value = held;
    org.disabled = !held && !items.length;
    retry.hidden = true;
    status.textContent = org.disabled ? "選べる事業所はありません。" : "";
    status.hidden = !org.disabled;
    if (!document.hidden && !org.closest("[hidden], [inert]")) restore(org.disabled ? status : org);
  }
  bindReadButton(retry, read, checkTarget);
  read();
}

// The items a module declares for its own kinds of meetings (meta.meeting_forms). An input is named <kind>.<key>,
// as the server names a refused item, so two kinds never share a name.
function meetingModuleForms(record) {
  // An item that could not be read must not be offered as empty: saving would erase what is stored.
  const kinds = Object.entries(hc.meta.meeting_forms || {}).filter(([kind]) => !record?.module_part_unavailable || kind !== record.kind);
  const forms = kinds.map(([kind, items]) => ({kind, items, fields: items.map(item => [`${kind}.${item.key}`,
    item.label + (item.required ? "（必須）" : ""), item.type,
    item.type === "select" ? {"": "未選択", ...item.options} : item.type === "checkbox" ? false : undefined])}));
  const stored = {};
  for (const [key, value] of Object.entries(record?.module_part || {})) stored[`${record.kind}.${key}`] = value;
  return {forms, stored,
    // Leave the items out when nothing is stored or entered. An empty record would only fix the kind of the meeting.
    // A required item is demanded when the kind is chosen, not when another item of a meeting saved without them is edited.
    collect(current, values) {
      for (const {kind, items} of forms) {
        const part = {};
        for (const item of items) {
          part[item.key] = values[`${kind}.${item.key}`];
          delete values[`${kind}.${item.key}`];
        }
        if (kind === values.kind && (current?.module_part ||
          items.some(item => part[item.key] || item.required && current?.kind !== kind))) values.module_values = part;
      }
      return values;
    }};
}
function meetingModuleFacts(meeting) {
  const text = (item, value) => item.type === "checkbox" ? (value ? "はい" : "") : item.type === "select" ? item.options[value] || value :
    item.type === "date" ? value && dayLabel(value) : value;
  return meeting.module_part ? (hc.meta.meeting_forms?.[meeting.kind] || []).map(item => [item.label, text(item, meeting.module_part[item.key])]) : [];
}

// 厚生労働省「退院時共同指導・退院前カンファレンス」および居宅サービス計画書第4表「サービス担当者会議の要点」
// に準拠した標準記録テンプレート（職種中立・既存文字数上限内・手入力済み欄は上書きしない）。
const MEETING_TEMPLATES = {
  "core.discharge_conference": {
    label: "退院前カンファレンス用",
    basis: "退院時共同指導・在宅移行の標準項目（病状/ADL・医療管理・役割分担・文書交付）",
    fields: {
      conveyed_note: "【在宅側の受入体制・提案】\n・管理支援：\n・本人・家族の希望・不安：\n・緊急時の連絡・連携体制：",
      decided_note: "【病状・ADL・生活環境】\n・退院時の状態・ADL：\n【医療管理・役割分担】\n・医療処置・管理方針：\n・多職種の役割分担：",
      discharge_rx_note: "退院時処方：　日分／入院前からの変更点：",
      medication_handover: "【管理方法】一包化・カレンダー・介助者：\n【留意点・副作用観察】\n【残薬・持参薬の扱い】",
      next_steps: "・初回訪問（日時・確認事項）：\n・本人・家族への文書交付（方法・時期）：\n・多職種への共有事項：",
    },
  },
  "core.care_team_meeting": {
    label: "担当者会議（第4表）用",
    basis: "居宅サービス計画書 第4表「サービス担当者会議の要点」（検討項目・検討内容・結論・残された課題）",
    fields: {
      conveyed_note: "【専門的見地からの意見・現状報告】\n・心身状況・生活上の留意点：\n・サービス提供上の配慮事項：",
      decided_note: "【検討した項目】\n【検討内容（各職種の意見）】\n【結論・合意事項（開始日・頻度等）】",
      next_steps: "【残された課題・見送り事項】\n【次回開催時期・モニタリング予定】\n【欠席者への照会・共有予定】",
      note: "開催回数：第　回\n・その他連絡事項：",
    },
  },
};

const MEETING_PARTICIPANT_ROLES = [
  "本人",
  "家族",
  "主治医",
  "病棟看護師",
  "相談員（MSW）",
  "ケアマネジャー",
  "訪問看護師",
  "訪問介護・ヘルパー",
  "リハビリ職",
  "歯科医師・衛生士",
  "管理栄養士",
  "その他",
];

function parseMeetingParticipants(text) {
  if (!text || typeof text !== "string") return [];
  const items = [];
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.trim().replace(/^[・•\-]\s*/, "");
    if (!line) continue;
    const sep = line.search(/[：:]/);
    if (sep >= 0) {
      const role = line.slice(0, sep).trim();
      const name = line.slice(sep + 1).trim();
      if (role || name) items.push({role, name});
    } else {
      items.push({role: "", name: line});
    }
  }
  return items;
}

function formatMeetingParticipants(entries) {
  const lines = [];
  for (const item of entries || []) {
    const role = String(item?.role || "").trim();
    const name = String(item?.name || "").trim();
    if (!role && !name) continue;
    lines.push(role ? `${role}：${name}` : name); // a line without the separator is read as a name
  }
  return lines.join("\n");
}

function meetingParticipantsEditor(initialText = "", {onChange = null} = {}) {
  const wrap = el("div", null, "meeting-participants-editor");
  const rowsBox = el("div", null, "meeting-participant-rows");
  const rowHandles = [];

  function emit() {
    if (typeof onChange === "function") onChange(getText(), getEntries());
  }

  function addRow(initial = {role: "", name: ""}, {focus = false} = {}) {
    const baseRoles = MEETING_PARTICIPANT_ROLES.filter(r => r !== "その他");
    const seenRoles = new Set(baseRoles);
    const extraRoles = Object.values(hc.meta?.qualifications || {}).filter(
      label => typeof label === "string" && label.trim() && label !== "事務" && label !== "その他" && !seenRoles.has(label)
    );
    const roleOptions = [...baseRoles, ...extraRoles, "その他"];
    const presetRole = initial.role || "";
    const isPreset = !presetRole || roleOptions.includes(presetRole);
    const roleSelect = pickList([
      ["", "職種を選択"],
      ...roleOptions.map(r => [r, r]),
    ]);
    roleSelect.value = isPreset ? presetRole : "その他";
    const customRole = el("input", null, "meeting-participant-role-custom", {
      type: "text",
      maxLength: 40,
      autocomplete: "off",
      placeholder: "職種・立場を入力",
      value: isPreset ? "" : presetRole,
      hidden: roleSelect.value !== "その他",
    });
    const nameInput = el("input", null, "", {
      type: "text",
      maxLength: 80,
      autocomplete: "off",
      placeholder: "氏名（例：合成 太郎／長男）",
      value: initial.name || "",
    });
    const removeBtn = el("button", "削除", "text-button meeting-participant-remove", {type: "button"});
    const roleWrap = el("label", "職種", "hc-field", roleSelect, customRole);
    const nameWrap = el("label", "氏名", "hc-field", nameInput);
    const rowEl = el("div", null, "meeting-participant-row", roleWrap, nameWrap, removeBtn);

    const handle = {
      rowEl,
      read() {
        const role = roleSelect.value === "その他" ? (customRole.value.trim() || "その他") : roleSelect.value;
        return {role, name: nameInput.value.trim()};
      },
    };
    roleSelect.onchange = () => {
      const other = roleSelect.value === "その他";
      customRole.hidden = !other;
      if (other) customRole.focus?.();
      emit();
    };
    customRole.oninput = emit;
    nameInput.oninput = emit;
    removeBtn.onclick = () => {
      const idx = rowHandles.indexOf(handle);
      if (idx >= 0) rowHandles.splice(idx, 1);
      rowEl.remove();
      if (!rowHandles.length) addRow({role: "", name: ""});
      emit();
    };
    rowHandles.push(handle);
    rowsBox.append(rowEl);
    if (focus) roleSelect.focus?.();
    return handle;
  }

  function getEntries() {
    return rowHandles.map(h => h.read()).filter(item => item.role || item.name);
  }
  function getText() {
    return formatMeetingParticipants(getEntries());
  }

  const parsed = parseMeetingParticipants(initialText);
  if (parsed.length) parsed.forEach(item => addRow(item));
  else addRow({role: "", name: ""});

  const addBtn = el("button", "＋ 参加者を追加", "button", {
    type: "button",
    onclick: () => {addRow({role: "", name: ""}, {focus: true}); emit();},
  });
  wrap.append(rowsBox, el("div", null, "schedule-buttons", addBtn));
  return {node: wrap, entries: getEntries, text: getText, addRow};
}

function meetingParticipantsCard(text, {onEdit = null} = {}) {
  const entries = parseMeetingParticipants(text);
  const title = el("h3", entries.length ? `参加者一覧（${entries.length}名）` : "参加者一覧");
  const head = el("div", null, "card-head", title);
  if (typeof onEdit === "function") {
    head.append(el("button", entries.length ? "参加者を編集" : "参加者を登録", "text-button", {
      type: "button",
      onclick: onEdit,
    }));
  }
  let body;
  if (entries.length) {
    body = el("ul", null, "meeting-participants-list", ...entries.map(item =>
      el("li", null, "meeting-participant-item",
        item.role ? chip(item.role, item.role === "本人" || item.role === "家族" ? "done" : "info") : null,
        el("span", item.name || "氏名未入力", "meeting-participant-name"))));
  } else {
    body = el("p", "参加者はまだ登録されていません。", "hc-quiet");
  }
  const box = el("section", null, "card meeting-participants-card", head, body);
  return box;
}

function meetingTemplateFields(kind) {
  const tpl = MEETING_TEMPLATES[kind];
  return tpl ? {...tpl.fields} : null;
}

// Automatically expand the meeting template when schedule date/time and kind are set,
// without rendering any template-picker UI on the screen.
function bindMeetingTemplateAutoFill(form, kindSelect, ensureGroupVisible, {autoApplyOnOpen = false} = {}) {
  // Track exact strings placed automatically so switching meeting kinds swaps unedited templates cleanly
  // without ever touching human-typed or previously saved content.
  const autoFilled = new Map();
  const scheduleInputs = ["meeting_date", "start_time", "end_time"]
    .map(name => form.querySelector(`[name="${name}"]`))
    .filter(Boolean);

  function hasSchedule() {
    return scheduleInputs.some(input => String(input.value || "").trim() !== "");
  }

  function notifyInput(ctrl) {
    if (typeof ctrl.dispatchEvent === "function") {
      try {ctrl.dispatchEvent(new Event("input", {bubbles: true}));} catch {/* mock */}
    }
  }

  function isUneditedAuto(name, ctrl) {
    return autoFilled.has(name) && String(ctrl.value || "") === autoFilled.get(name);
  }

  function clearStaleAuto(keepFields, silent = false) {
    for (const [name] of [...autoFilled]) {
      if (keepFields && Object.hasOwn(keepFields, name)) continue;
      const ctrl = form.querySelector(`[name="${name}"]`);
      if (ctrl && !ctrl.disabled && isUneditedAuto(name, ctrl)) {
        ctrl.value = "";
        if (!silent) notifyInput(ctrl);
      }
      autoFilled.delete(name);
    }
  }

  function applyForKind({silent = false, force = false} = {}) {
    const chosen = kindSelect?.value || "";
    const tpl = MEETING_TEMPLATES[chosen];
    if (!tpl) {
      clearStaleAuto(null, silent);
      return;
    }
    if (!force && !hasSchedule()) return;
    if (typeof ensureGroupVisible === "function") ensureGroupVisible(chosen);
    clearStaleAuto(tpl.fields, silent);
    for (const [name, text] of Object.entries(tpl.fields)) {
      const ctrl = form.querySelector(`[name="${name}"]`);
      if (!ctrl || ctrl.disabled) continue;
      const cur = String(ctrl.value || "");
      const canReplace = !cur.trim() || isUneditedAuto(name, ctrl);
      if (!canReplace) {
        autoFilled.delete(name);
        continue;
      }
      const limit = Number(ctrl.maxLength);
      const nextVal = Number.isInteger(limit) && limit > 0 ? text.slice(0, limit) : text;
      ctrl.value = nextVal;
      autoFilled.set(name, nextVal);
      if (!silent) notifyInput(ctrl);
    }
  }

  for (const input of scheduleInputs) {
    input.addEventListener("change", () => applyForKind());
    input.addEventListener("input", () => applyForKind());
  }

  if (autoApplyOnOpen && hasSchedule() && MEETING_TEMPLATES[kindSelect?.value]) {
    applyForKind({silent: true, force: true});
  }
  return {
    onKindChange() {
      applyForKind({force: autoFilled.size > 0});
    },
  };
}

// The server refuses a longer note (LIMITS in homecare_meetings.py).
const MEETING_NOTE_LIMIT = 500;
// Where a point of the local-AI summary goes in the record: [input name, its label on the button].
const MEETING_SUMMARY_NOTES = {
  conveyed: ["conveyed_note", "伝えたこと"], decided: ["decided_note", "決まったこと"], next_steps: ["next_steps", "次にすること"],
  overview: ["note", "メモ"], issues: ["note", "メモ"],
};

// Meetings belong to a single patient. Adding a meeting never ends a hospital stay or schedules a visit.
function meetingForm(patientId, record, saved, {autoTemplateOnOpen = false, hideParticipants = false} = {}) {
  const held = record?.caremanager_organization_id;
  const organizations = {"": "未選択"};
  if (held) organizations[held] = `事業所ID ${held}（登録済み）`;
  let latestVersion = Number.isInteger(record?.version) ? record.version : null;
  let latestParticipants = typeof record?.participants_note === "string" ? record.participants_note : "";
  const scheduleFields = [
    ["kind", "会議の種類（必須）", "select", {"": "選択してください", ...hc.meta.meeting_kinds}],
    ["meeting_date", "開催日（必須）", "date"], ["place", "開催場所"],
    ["start_time", "開始", "time"], ["end_time", "終了", "time"],
    ...MEETING_TRAVEL,
    ["staff_ids", "出席する職員（会議の時間は訪問の空き時間から除外）", "attendees"],
  ];
  if (!hideParticipants) scheduleFields.push(["participants_note", "参加者（職種・氏名）", "textarea"]);
  const groups = [
    ["会議の日程", scheduleFields],
    ["照会とケアプラン", [
      ["meeting_reason", "開催の理由", "select", {"": "未選択", ...hc.meta.meeting_reasons}],
      ["caremanager_organization_id", "主催の居宅介護支援事業所", "organization", organizations],
      ["attendance", "出欠", "select", {"": "未定", ...hc.meta.meeting_attendance}],
      ["conveyed_note", "伝えたことの要点", "textarea"], ["decided_note", "決まったことの要点", "textarea"],
      ["careplan_received_on", "ケアプラン受取日", "date"],
    ]],
    ["退院と初回訪問", [
      ["discharge_planned_on", "退院予定日", "date"], ["first_visit_pref_date", "初回訪問の希望日", "date"],
      ["discharge_rx_note", "退院時の処方"], ["medication_handover", "薬の管理の申し送り", "textarea"],
    ]],
    ["申し送り", [["next_steps", "次にすること", "textarea"], ["note", "メモ", "textarea"]]],
  ];
  const added = meetingModuleForms(record);
  groups.splice(3, 0, ...added.forms.map(({kind, fields}) => [hc.meta.meeting_kinds[kind], fields]));
  const form = recordForm("meeting", groups.flatMap(([, fields]) => fields), record && {...record, ...added.stored}, saved,
    {groups, fixed: {patient: patientId},
      request: (current, values) => {
        const synced = current && latestVersion != null ? {...current, version: Math.max(current.version, latestVersion)} : current;
        const nextValues = hideParticipants ? {...values, participants_note: latestParticipants} : values;
        return recordWrite("meeting", synced, added.collect(synced, meetingTravelValues(nextValues)));
      }});
  // Adds one line at the end of a note, as if it had been typed: the form becomes unsaved and a template placed there counts as edited.
  const noteLine = text => `・${String(text).replace(/\s*\r?\n\s*/g, " ").trim()}`;
  const addedNotes = new Set();
  form.hasNote = (name, text) => addedNotes.has(name + noteLine(text)) ||
    String(form.querySelector(`[name="${name}"]`)?.value || "").split(/\r?\n/).includes(noteLine(text));
  form.addNote = (name, text) => {
    const input = form.querySelector(`[name="${name}"]`);
    if (!input || input.disabled || input.closest("[inert]") || form.getAttribute("aria-busy") === "true") return "今は追記できません。";
    if (form.hasNote(name, text)) return "";
    const next = [input.value.replace(/\s+$/, ""), noteLine(text)].filter(Boolean).join("\n");
    if (Array.from(next).length > MEETING_NOTE_LIMIT) return `欄の上限（${MEETING_NOTE_LIMIT}文字）を超えるため、追記できません。`;
    input.value = next;
    addedNotes.add(name + noteLine(text));
    input.dispatchEvent(new Event("input", {bubbles: true}));
    sync();
    input.scrollTop = input.scrollHeight;
    return "";
  };
  form.syncParticipants = updated => {
    if (!updated) return;
    if (Number.isInteger(updated.version)) latestVersion = updated.version;
    if (typeof updated.participants_note === "string") latestParticipants = updated.participants_note;
  };
  initMeetingTravel(form);
  form.classList.add("meeting-form");
  const fieldFor = name => form.querySelector(`[name="${name}"]`);
  const partCtrl = fieldFor("participants_note");
  if (partCtrl && !hideParticipants) {
    partCtrl.hidden = true;
    const editor = meetingParticipantsEditor(partCtrl.value, {
      onChange: text => {
        partCtrl.value = text;
        if (typeof partCtrl.dispatchEvent === "function") {
          try {partCtrl.dispatchEvent(new Event("input", {bubbles: true}));} catch {/* mock */}
        }
      },
    });
    partCtrl.after(editor.node);
  }
  meetingOrganizations(fieldFor("caremanager_organization_id"));
  const kind = fieldFor("kind");
  if (record?.kind) kind.dataset.held = record.kind;  // read by recordIssueText
  const more = el("button", "ほかの会議の項目も入力", "text-button", {type: "button"});
  let expanded = false;
  const kindBox = kind.closest(".hc-field"), unsaved = el("span", null, "hc-quiet", {role: "status"});
  if (added.forms.length) kindBox.append(unsaved);
  for (const {items, fields} of added.forms) {
    items.forEach((item, index) => {if (item.limit) fieldFor(fields[index][0]).maxLength = item.limit;});
  }
  if (record?.module_part) {
    kind.disabled = true;
    kindBox.append(el("span", "種類別の項目があるため、変更できません。", "hc-quiet"));
  } else if (record?.module_part_unavailable) kindBox.append(el("span", "種類別の項目を読み込めませんでした。この項目は変更されません。", "hc-quiet"));
  const sync = () => {
    // Another kind's items are not saved with this meeting, so say so instead of dropping them unnoticed.
    const left = [];
    for (const {kind: code, items, fields} of added.forms) {
      fieldFor(fields[0][0]).closest(".hc-group").hidden = kind.value !== code;
      const entered = items.some((item, index) => item.type === "checkbox" ? fieldFor(fields[index][0]).checked : fieldFor(fields[index][0]).value);
      if (kind.value !== code && entered) left.push(hc.meta.meeting_kinds[code]);
    }
    unsaved.hidden = !left.length;
    unsaved.textContent = left.length ? `${left.join("・")}の項目の入力は保存されません。` : "";
    // Keep every already-entered answer visible, even if the user changes the kind halfway through.
    let hidden = false;
    for (const [index, code] of [[1, "core.care_team_meeting"], [2, "core.discharge_conference"]]) {
      const fields = groups[index][1];
      const entered = fields.some(([key]) => fieldFor(key).value);
      const set = fieldFor(fields[0][0]).closest(".hc-group");
      set.hidden = kind.value !== code && !entered && !expanded;
      hidden ||= set.hidden;
    }
    more.hidden = !hidden || !kind.value;
  };
  more.onclick = () => {
    const next = form.querySelector(".hc-group[hidden] select, .hc-group[hidden] input");
    expanded = true; sync(); next?.focus();
  };
  fieldFor("next_steps").closest(".hc-group").append(more);
  const templateAuto = bindMeetingTemplateAutoFill(form, kind, templateKey => {
    const groupIndex = templateKey === "core.care_team_meeting" ? 1 : templateKey === "core.discharge_conference" ? 2 : -1;
    if (groupIndex >= 0) {
      const firstKey = groups[groupIndex][1][0][0];
      const set = fieldFor(firstKey)?.closest(".hc-group");
      if (set) set.hidden = false;
    }
  }, {autoApplyOnOpen: autoTemplateOnOpen});
  kind.setAttribute("data-draft-change", "");
  kind.onchange = () => {sync(); templateAuto.onKindChange();};
  sync();
  form.querySelector('[name="discharge_planned_on"]').closest(".hc-group").append(
    el("p", "入院期間や訪問予定への反映は、会議を保存した後で選べます。", "hc-quiet"));
  return form;
}

function meetingFacts(meeting) {
  const date = value => value && dayLabel(value);
  return [
    ["場所", meeting.place], ["移動時間", meetingTravelText(meeting)], ["出席する職員", meeting.staff_ids.map(staffLabel).join("、")],
    ["参加者", meeting.participants_note],
    ["開催の理由", hc.meta.meeting_reasons?.[meeting.meeting_reason]],
    ["主催", meeting.organization_name || (meeting.caremanager_organization_id ? `事業所ID ${meeting.caremanager_organization_id}` : "")],
    ["伝えたこと", meeting.conveyed_note], ["決まったこと", meeting.decided_note], ...meetingModuleFacts(meeting),
    ["ケアプラン受取日", date(meeting.careplan_received_on)],
    ["退院予定日", date(meeting.discharge_planned_on)], ["初回訪問の希望日", date(meeting.first_visit_pref_date)],
    ["退院時の処方", meeting.discharge_rx_note], ["薬の管理の申し送り", meeting.medication_handover],
    ["次にすること", meeting.next_steps], ["メモ", meeting.note],
  ];
}

function firstVisitReview(fields, day, visits) {
  const spec = [["kind", "訪問の種類（必須）", "select", {"": "選択してください", ...plannedVisitKinds()}],
    ["staff_id", "担当職員", "staff"], ["start_time", "開始時刻", "time"]];
  const inputs = el("div", null, "meeting-visit", spec.map(item => field(item, null, "meeting-visit")));
  inputs.querySelector('[name="kind"]').required = true;
  const existing = visits.map(v => `${VISIT_STATUS[v.status] || "訪問"}　${v.start_time || "時刻未定"}　${kindLabel(v.kind)}　${staffLabel(v.staff_id)}`);
  return {
    title: "初回訪問を予定しますか", fields: [...fields, ["訪問日", longDay(day)], ["同日の訪問", existing.join("\n") || "予定・実施の記録なし"]],
    description: existing.length ? "同日の訪問があります。別の訪問を追加するときだけ登録してください。" : "担当や時刻が未定でも、予定として登録できます。",
    accept: existing.length ? "別の訪問を追加" : "予定を登録", controls: [inputs], collect: () => formValues(inputs, spec),
  };
}

// The local-AI summary inside the live conference workspace. Each point can be added to the record form beside it.
function meetingRunSummaryCard(patient, meeting, voiceNode, active, recordForm) {
  const body = el("div");
  const box = card("ローカルAI要約", [body]);
  box.classList.add("meeting-run-summary");
  const alive = () => active() && box.isConnected;
  let recording = null, turn = 0;
  const readDetail = () => api("hc/audio-recording", {audio: recording.audio_id});
  const view = localSummaryView({
    api: (...args) => api(...args),
    post: (...args) => hcPost(...args),
    patientId: patient.patient_id, alive, read: readDetail, reload: load,
    jump: ref => jumpTranscript(ref, recording), itemAction: addAction,
  });

  function addAction(item) {
    const form = recordForm(), [name, label] = MEETING_SUMMARY_NOTES[item.field] || [];
    if (!name || !item.text || !form) return null;
    const message = el("span", "", "hc-quiet", {role: "status"});
    const button = el("button", "", "text-button audio-manager-evidence-btn meeting-summary-add", {type: "button"});
    const sync = () => {
      button.disabled = form.hasNote(name, item.text);
      button.textContent = button.disabled ? "追記済み" : `${label}に追記`;
    };
    button.onclick = () => {message.textContent = form.addNote(name, item.text); sync();};
    sync();
    return [button, message];
  }

  function jumpTranscript(ref, rec) {
    const seg = ref?.segment ?? ref?.segment_n ?? ref?.turn;
    const audioId = Number(ref?.audio_id) > 0 ? Number(ref.audio_id) : rec?.audio_id;
    const version = Number(ref?.version) > 0 ? Number(ref.version) : (rec?.version ?? rec?.transcript_version ?? 1);
    const handle = voiceNode?.querySelector(".meeting-transcript")?.visitTranscript;
    if (!handle || !Number.isInteger(seg) || !audioId) return;
    handle.open({
      audio_id: audioId,
      version,
      segment: seg,
      start: ref.start,
      end: ref.end,
    }, active);
  }

  async function load() {
    view.stop();
    const mine = ++turn, current = () => mine === turn && alive();
    if (!current()) return;
    let detail = null;
    try {
      // The list is the patient's, newest first: an older conference can be on a later page.
      recording = null;
      for (let offset = 0, more = true; more && !recording; offset += 100) {
        const list = await api("hc/audio-recordings", {context: "meeting", patient: patient.patient_id, limit: 100, offset});
        if (!current()) return;
        recording = (list?.items || []).find(item => item.meeting_id === meeting.meeting_id) || null;
        more = Boolean(list?.more);
      }
      if (recording) detail = await readDetail();
    } catch (error) {
      if (current()) body.replaceChildren(readProblem("要約を読み込めませんでした。", error, load));
      return;
    }
    if (!current()) return;
    const summary = detail?.summary || null;
    if (detail?.recording) recording = detail.recording;
    if (summary) {
      body.replaceChildren(view.node);
      view.draw(summary);
    } else body.replaceChildren(el("p", "録音の文字起こしが終わると要約を作成できます。", "hc-quiet", {role: "status"}));
    // Nothing tells this card that a transcript has finished, so the reader can ask again.
    if (!summary || summary.blocked_reason === "transcript_not_ready") {
      const again = el("button", "要約の状態を更新", "text-button", {type: "button"});
      bindReadButton(again, load);
      body.append(again);
    }
  }

  box.refresh = load;
  box.dispose = view.stop;
  return box;
}

// Conference live workspace sharing the same skeleton as visitRunButton:
// header (patient + meeting identity + safety) -> integrated recording/transcript dock -> side-by-side context/summary + form.
function meetingRunButton(patient, meeting, refresh) {
  if (!Object.hasOwn(hc.meta.meeting_kinds || {}, meeting.kind)) return null;
  if (typeof canWriteNonclinical === "function" && !canWriteNonclinical()) return null;
  const openBtn = el("button", "カンファレンスを始める（録音・入力）", "button button-primary meeting-run-start", {type: "button"});
  openBtn.onclick = async () => {
    const previous = document.body.querySelector(".meeting-run");
    if (previous) {
      await previous.closeRun?.();
      if (previous.isConnected || !openBtn.isConnected) return;
    }
    const host = openBtn.closest(".meeting-entry") || openBtn.parentElement;
    const valid = careScopeGuard(), view = hc.view, pid = hc.patient;
    const root = el("section", null, "visit-run meeting-run", {"aria-label": "カンファレンスの実施（録音と記録）"});
    const current = () => root.isConnected && hc.view === view && valid() && pid === hc.patient;
    const kind = hc.meta.meeting_kinds?.[meeting.kind] || "会議";
    const date = longDay(meeting.meeting_date);
    const time = [meeting.start_time, meeting.end_time].filter(Boolean).join("〜");
    const subtitle = [date, time, kind, meeting.place, hc.meta.meeting_attendance?.[meeting.attendance]].filter(Boolean).join(" ・ ");
    const person = ledgerPatient?.(patient.patient_id) || patient;

    let summaryCard = null;
    const close = () => leaveEditors(root, () => {
      root.hidden = true;
      summaryCard?.dispose?.();
      if (typeof audioRecheck === "function") audioRecheck();
      root.remove();
      voice.giveBack();
      openBtn.hidden = false;
      openBtn.focus();
    }, {current: () => root.isConnected}).catch(fail);
    root.closeRun = close;

    const head = el("header", null, "visit-run-head meeting-run-head",
      el("strong", [patient.name || person.name, person.birth_date, `患者ID ${patient.patient_id}`].filter(Boolean).join(" ・ ")),
      el("div", subtitle),
      el("button", "閉じる", "text-button", {type: "button", onclick: close}));
    const allergy = typeof allergyNotice === "function"
      ? allergyNotice(person.allergies, "visit-caution", "visit-line")
      : null;
    const caution = person.caution_note;
    if (allergy || caution) {
      head.append(el("div", null, "visit-run-safety", {role: "note", "aria-label": "アレルギーと注意事項"},
        allergy, caution && el("p", "注意事項　" + caution, "visit-caution")));
    }

    const body = el("div", null, "visit-run-body meeting-run-body");
    const foot = el("div", null, "visit-run-foot meeting-run-foot");
    const voice = typeof meetingVoiceBorrow === "function"
      ? meetingVoiceBorrow(host, meeting, patient)
      : {node: typeof meetingVoice === "function" ? meetingVoice(meeting, patient) : el("div"), giveBack() {}};

    const liveMeeting = {...meeting};
    const infoPairs = meetingFacts(liveMeeting).filter(([, value]) => Boolean(value));
    const infoCard = el("details", null, "hc-details meeting-run-info",
      el("summary", "会議の基本情報・登録済みメモを確認"),
      infoPairs.length ? kv(infoPairs) : el("p", "まだ記録された項目はありません。右の入力欄に記録できます。", "hc-quiet"));
    summaryCard = meetingRunSummaryCard(patient, liveMeeting, voice.node, current, () => form);
    const participantsSlot = el("div", null, "meeting-participants-slot");
    const sidePane = el("div", null, "meeting-run-side", participantsSlot, summaryCard, infoCard);

    const editorHeading = el("h3", "会議の記録を入力（録音しながら記入できます）", "meeting-run-editor-title");
    const form = meetingForm(patient.patient_id, liveMeeting, () => {
      root.hidden = true;
      summaryCard?.dispose?.();
      if (typeof audioRecheck === "function") audioRecheck();
      root.remove();
      voice.giveBack();
      openBtn.hidden = false;
      refresh("meeting");
    }, {autoTemplateOnOpen: true, hideParticipants: true});

    const setupSlot = el("div", null, "meeting-participants-setup-slot");
    let setupOpen = parseMeetingParticipants(liveMeeting.participants_note).length === 0;

    function renderParticipantsCard() {
      participantsSlot.replaceChildren(meetingParticipantsCard(liveMeeting.participants_note, {
        onEdit: () => {
          // Drawing the open form again would lose what is being entered.
          if (setupOpen) {setupSlot.querySelector("select")?.focus(); return;}
          setupOpen = true;
          renderParticipantsArea();
        },
      }));
    }

    function renderParticipantsArea() {
      renderParticipantsCard();
      if (!setupOpen) {
        setupSlot.replaceChildren();
        return;
      }
      // What is entered here is unsaved input of this screen, and the record's own save sends it too.
      let held = liveMeeting.participants_note || "";
      const editor = meetingParticipantsEditor(held, {onChange: text => {
        form.syncParticipants({participants_note: text});
        trackEditor(setupCard, text !== held, "参加者");
      }});
      const saveMsg = el("p", "", "hc-quiet", {role: "status"});
      const saveBtn = el("button", "参加者を保存", "button button-primary", {type: "button"});
      const cancelBtn = el("button", parseMeetingParticipants(liveMeeting.participants_note).length ? "閉じる" : "後で入力する", "text-button", {
        type: "button",
        onclick: () => leaveEditors(setupCard, () => {
          form.syncParticipants({participants_note: held});
          setupOpen = false;
          renderParticipantsArea();
        }, {current}),
      });
      saveBtn.onclick = async () => {
        if (saveBtn.disabled || !current()) return;
        const text = editor.text();
        if (text.length > 2000) {
          saveMsg.textContent = "参加者の入力が長すぎます（2000文字以内にしてください）。";
          return;
        }
        saveBtn.disabled = cancelBtn.disabled = true;
        saveMsg.textContent = "参加者を保存しています…";
        try {
          const data = await hcPost("meeting.update", {
            id: liveMeeting.meeting_id,
            expected_version: liveMeeting.version,
            values: {participants_note: text},
          }, {quiet: true});
          if (!current()) return;
          const updated = data?.record;
          if (updated) {
            if (Number.isInteger(updated.version)) {
              liveMeeting.version = updated.version;
              meeting.version = updated.version;
            }
            liveMeeting.participants_note = updated.participants_note ?? text;
            meeting.participants_note = liveMeeting.participants_note;
            form.syncParticipants?.(updated);
          } else {
            liveMeeting.participants_note = text;
            meeting.participants_note = text;
            form.syncParticipants?.({participants_note: text});
          }
          const typed = editor.text();
          if (typed !== text) {
            // 保存を待つ間に続けた入力は、未保存のまま残す。
            held = liveMeeting.participants_note || "";
            form.syncParticipants({participants_note: typed});
            trackEditor(setupCard, typed !== held, "参加者");
            renderParticipantsCard();
            saveMsg.textContent = "保存しました。その後に入力した内容は、まだ保存していません。";
            saveBtn.disabled = cancelBtn.disabled = false;
            return;
          }
          trackEditor(setupCard, false);
          setupOpen = false;
          renderParticipantsArea();
          status.textContent = "参加者を保存しました。別枠の参加者一覧に表示しています。";
        } catch (error) {
          if (!current()) return;
          saveMsg.textContent = error?.message || "参加者を保存できませんでした。もう一度お試しください。";
          saveBtn.disabled = cancelBtn.disabled = false;
        }
      };
      const setupCard = el("section", null, "card meeting-participants-setup",
        el("h3", "参加者を登録（カンファレンス開始時）"),
        el("p", "職種と氏名を入力し、必要に応じて「＋ 参加者を追加」で増やせます。保存するとこのフォームは閉じ、別枠の参加者一覧に表示します。", "hc-quiet"),
        editor.node,
        el("div", null, "schedule-buttons", saveBtn, cancelBtn),
        saveMsg);
      setupSlot.replaceChildren(setupCard);
    }

    renderParticipantsArea();
    const mainPane = el("div", null, "meeting-run-main", setupSlot, editorHeading, form);
    const split = el("div", null, "meeting-run-split", sidePane, mainPane);
    split.dataset.meetingPane = "form";

    // Narrow screens toggle between context/summary and the live form, matching visit-run-views.
    const views = el("div", null, "visit-run-views meeting-run-views", {role: "group", "aria-label": "カンファレンス中の表示"});
    const paneButtons = [["form", "会議の入力"], ["context", "事前情報・要約"]].map(([key, label]) => {
      const btn = el("button", label, "tab", {
        type: "button",
        "aria-pressed": String(key === "form"),
        onclick: () => {
          split.dataset.meetingPane = key;
          for (const [k, b] of paneButtons) b.setAttribute("aria-pressed", String(k === key));
          body.scrollTop = 0;
        },
      });
      views.append(btn);
      return [key, btn];
    });

    const status = el("div", "録音しながら右の欄へそのまま入力・保存できます。", "record-result", {role: "status"});
    foot.append(status, views, el("button", "閉じる", "button", {type: "button", onclick: close}));

    body.append(voice.node, split);
    root.append(head, body, foot);
    openBtn.hidden = true;
    host.prepend(root);
    summaryCard.refresh().catch(() => {});
    root.scrollIntoView?.({block: "nearest"});
  };
  return openBtn;
}

function meetingEntry(patient, meeting, refresh) {
  const kind = hc.meta.meeting_kinds?.[meeting.kind] || "会議";
  const date = longDay(meeting.meeting_date);
  const time = [meeting.start_time, meeting.end_time].join("〜");
  const subtitle = meeting.start_time || meeting.end_time ? `${date}　${time}` : date;
  const title = el("h4", kind);
  const entry = el("article", null, "meeting-entry", title, el("p", subtitle, "meeting-date"));
  if (meeting.attendance) title.append(chip(hc.meta.meeting_attendance?.[meeting.attendance] || "出欠を確認"));
  const facts = kv(meetingFacts(meeting));
  if (facts.firstChild) entry.append(facts);
  if (meeting.module_part_unavailable) entry.append(el("p", "種類別の項目を読み込めませんでした。", "state-note"));
  // Saving a meeting under a kind whose module is off is always refused, so the form is not offered for one.
  const edit = Object.hasOwn(hc.meta.meeting_kinds || {}, meeting.kind) ?
    adder("会議を編集", () => meetingForm(patient.patient_id, meeting, () => refresh("meeting"))) : null;
  const runBtn = edit ? meetingRunButton(patient, meeting, refresh) : null;
  const actions = recordActions("会議の記録の操作", () => refresh("all"));
  if (runBtn) actions.controls.append(runBtn);
  if (edit) actions.controls.append(edit.button);
  else entry.append(el("p", "この会議の種類の職種の機能はいま使われていないため、編集できません。", "hc-quiet"));
  const key = {id: meeting.meeting_id, expected_version: meeting.version};
  const fields = () => [
    patientRef(patient),
    ["会議", `${kind}　${subtitle}`],
  ];
  const action = (label, decide, check = false) => {
    const button = el("button", label, "button", {type: "button"});
    button.onclick = () => actions.submit(check ? async () => {
      const latest = await api("hc/meetings", {patient: patient.patient_id});
      if (!latest.items.some(item => item.meeting_id === key.id && item.version === key.expected_version)) {
        return {notice: "会議の内容が変わりました。画面を更新して最新の記録を確認してください。", stale: true};
      }
      return decide(button, latest);
    } : decide(button));
    actions.controls.append(button);
  };
  if (meeting.discharge_planned_on) {
    const day = longDay(meeting.discharge_planned_on);
    action("退院予定日を入院の終了日に反映", (_, {hospital}) => {
      if (!hospital) return {notice: "終了日を反映できる入院記録はありません。"};
      return {
        op: "meeting.transfer-discharge", body: {...key, expected_hospital: hospital},
        review: {title: "入院の終了日を登録しますか", accept: "終了日を登録",
          fields: [...fields(), ["入院開始日", longDay(hospital.started_on)], ["登録する終了日", day]],
          description: "終了日当日も入院期間に含まれます。訪問予定は変更されません。"},
        failure: error => error.fields?.includes("ended_on") ? "退院予定日が入院開始日より前です。日付を確かめてください。" : error.message,
        onResult: () => refresh("hospital", `入院の終了日を${day}にしました。`),
      };
    }, true);
  }
  const first = meeting.first_visit_pref_date;
  if (first) {
    action("初回訪問を予定する", (_, context) => {
      const visits = context.day_visits?.[first];
      if (!Array.isArray(visits)) return {notice: "同日の訪問予定を確認できませんでした。画面を更新してください。", stale: true};
      return {
        op: "meeting.transfer-first-visit",
        body: values => ({...key, values, expected_visits: visits}),
        review: firstVisitReview(fields(), first, visits),
        onResult: data => refresh("visit", warningText(data.visit, data.warnings || []) || `${longDay(first)}に初回訪問を登録しました。`,
          data.warnings?.length ? "warn" : "done"),
      };
    }, true);
  }
  if (meeting.conveyed_note || meeting.attendance === "absent_with_reply") {
    action("照会回答書を作成", button => ({
      op: "meeting.answer-document", body: key,
      review: {title: "照会回答書を作成しますか", fields: [...fields(), ["伝えたこと", meeting.conveyed_note || "未記入"],
        ["決まったこと", meeting.decided_note || "未記入"]], accept: "作成して確認",
        description: "台帳に出力履歴が残ります。内容を確認してから印刷を選べます。外部への送信はありません。"},
      onResult: ({document}) => showPrintPreview(document.title, button, el("h1", document.title),
        el("div", null, "meeting-answer", kv(document.fields.map(([label, value]) => [label, value || "未記入"])))),
    }));
  }
  if (actions.controls.childElementCount) entry.append(actions.box);
  if (typeof meetingVoice === "function") entry.append(meetingVoice(meeting, patient));
  if (typeof meetingInquiriesBlock === "function") entry.append(meetingInquiriesBlock(patient, meeting, refresh));
  if (edit) entry.append(edit.area);
  return registerRecord(entry, meeting, "meeting_id");
}

function meetingSection(patient, current, reloadAbsences, reloadVisits, readPart = api) {
  const patientId = patient.patient_id;
  let turn = 0;
  return registerSection("会議", async (box, reload) => {
    const request = ++turn;
    const live = () => request === turn && current();
    const data = await readPart("hc/meetings", {patient: patientId}).catch(error => {
      if (live() && !preserveEditors(box, reload, "会議")) box.replaceChildren(readProblem("会議の記録を読み込めませんでした。", error, reload));
      return null;
    });
    if (!live() || !data || preserveEditors(box, reload, "会議")) return;
    const refresh = async (section, message = "会議を保存しました。", tone = "done") => {
      if (!live()) return;
      await refreshAfterWrite(async () => {
        await Promise.all([reload(), ["all", "hospital"].includes(section) && reloadAbsences(),
          ["all", "visit"].includes(section) && reloadVisits()]);
        if (!current() || !box.isConnected || section === "all") return;
        const note = el("p", message, tone === "warn" ? "state-note" : "hc-note", {role: "status", tabIndex: -1});
        box.prepend(note); note.focus();
      });
    };
    const rows = data.items.map(meeting => meetingEntry(patient, meeting, refresh));
    box.replaceChildren(...(rows.length ? rows : [el("p", "会議の記録はまだありません。", "hc-quiet")]));
  }, {label: "＋ 会議を登録する", form: added => meetingForm(patientId, null, added)});
}
