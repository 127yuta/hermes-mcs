"use strict";
// Day and week schedules, staff events, visit rounds and daily output.
// The shared home-care shell owns session, permissions, scope and printing.

// ---------- 訪問予定 ----------
async function showDay(date) {
  const current = hcScreen(); hc.day = date; closeDetail(); markPatient(null);
  if (hc.mode === "visits") writeScreenHash();
  shell.heading("訪問予定", longDay(date), date === siteToday() ? [chip("今日", "info")] : []);
  hcMain(dayNav(date), el("p", "読込中…", "empty"));
  const [scheduleData, week, rounds] = await Promise.all([api("hc/schedule", {date}).catch(() => null), api("hc/days", scopeParams({from: date})).catch(() => null), api("hc/rounds", {date}).catch(() => null)]);
  const data = scheduleData?.visits ? {items: scheduleData.visits, events: scheduleData.events} : null;
  if (!current()) return;
  hcMain(dayNav(date), weekStrip(date, week), dayBoard(date, data, rounds));
}
function dayNav(date) {
  const bar = el("div", null, "day-nav"), step = (label, target, cls) => {const button = el("button", label, `button ${cls}`); button.type = "button"; button.onclick = () => showDay(target); return button;};
  const input = el("input"); input.type = "date"; input.value = date; input.setAttribute("aria-label", "表示する日");
  input.onchange = () => {if (input.value && input.value !== date) showDay(input.value);};
  bar.append(step("◀ 前日", shiftDay(date, -1), "day-prev"), step("今日", siteToday(), "day-today"), step("翌日 ▶", shiftDay(date, 1), "day-next"), input);
  return bar;
}
function weekStrip(date, week) {
  if (!week) return el("p", "7日分の件数を読み込めませんでした。", "state-note");
  const strip = el("div", null, "week-strip"), today = siteToday();
  strip.setAttribute("aria-label", "7日分の訪問");
  for (const day of week.days) {
    const button = el("button", null, "week-day" + (day.date === today ? " today" : "")); button.type = "button";
    button.setAttribute("aria-current", day.date === date ? "date" : "false");
    // Each count carries its word (予定) and, for the compact phone strip, its first letter (予); zero stays muted.
    const count = (word, n, tone) => {
      const node = el("span", null, n ? tone : "week-zero");
      node.append(el("span", word, "week-long"), el("span", word[0], "week-abbr"), el("b", String(n)));
      return node;
    };
    const counts = el("span", null, "week-counts"), when = dayOf(day.date), compact = el("span", null, "week-compact");
    counts.append(count("予定", day.planned, "week-planned"), count("実施", day.done, "week-done"));
    if (day.cancelled) counts.append(count("中止", day.cancelled, "week-cancelled"));
    compact.append(el("span", `${when.getUTCMonth() + 1}/${when.getUTCDate()}`, "week-md"), el("span", WEEKDAYS[when.getUTCDay()], "week-wd"));
    button.setAttribute("aria-label", `${longDay(day.date)}${day.date === today ? "（今日）" : ""} 予定${day.planned}件 実施${day.done}件${day.cancelled ? ` 中止${day.cancelled}件` : ""}`);
    button.append(el("span", dayLabel(day.date), "week-date"), compact, counts);
    button.onclick = () => {if (day.date !== date) showDay(day.date);};
    strip.append(button);
  }
  return strip;
}
function visitCard(visit) {
  const box = el("button", null, `visit-card visit-${visit.status}`); box.type = "button";
  const body = el("span", null, "visit-body"), top = el("span", null, "visit-top");
  top.append(el("b", visit.patient_name, "visit-name"), el("span", kindLabel(visit.kind), "visit-kind"), visitChip(visit));
  body.append(top, el("span", `担当 ${visit.staff_name || "未定"}`, "visit-line"));
  const place = visit.current_residency?.label || [visit.address, visit.residence].filter(Boolean).join("　");
  if (place) body.append(el("span", place, "visit-line visit-place"));
  if (visit.primary_condition) body.append(el("span", `主な病名 ${visit.primary_condition}`, "visit-line"));
  const allergy = allergyNotice(visit.allergies, "visit-caution");
  if (allergy) body.append(allergy);
  if (visit.absence_kind) body.append(el("span", {hospital: "入院中", overnight: "外泊中", short_stay: "短期入所中", pause: "休止中"}[visit.absence_kind] || "不在期間", "visit-caution"));
  if (visit.caution_note) body.append(el("span", `⚠ ${visit.caution_note.split("\n")[0]}`, "visit-caution"));
  if (visit.note) body.append(el("span", visit.note.split("\n")[0], "visit-note"));
  box.append(el("span", visit.start_time || "時刻未定", visit.start_time ? "visit-time" : "visit-time visit-time-none"), body);
  box.onclick = () => openPatient(visit.patient_id);
  return box;
}

// Capture both filters for the request and its label. A late result must never be printed for a new selection.
function dayOutputForm(date) {
  const form = el("form", null, "output-form"), target = el("p", null, "output-target");
  let staff, busy = false;
  const fieldset = el("select"), encoding = el("select");
  for (const [value, label] of [["standard", "基本"], ["address", "住所あり"], ["contact", "連絡先あり"]]) fieldset.append(new Option(label, value));
  for (const [value, label] of [["utf-8-sig", "UTF-8"], ["cp932", "Shift_JIS系"]]) encoding.append(new Option(label, value));
  const print = el("button", "印刷する", "button"), csv = el("button", "CSVを出力", "button");
  const message = el("p", null, "state-note"); message.setAttribute("role", "status");
  const none = "担当未定の訪問だけを出力することはできません。「全員」か職員を選んでください。";
  const run = async format => {
    if (busy) return;
    if (staff.key === "none") {message.textContent = none; return;}
    const selected = staff, scope = hc.scope, actor = hc.actor, label = scopeLabel();
    const current = () => form.isConnected && staff === selected && scope === hc.scope && actor === hc.actor;
    const body = {report: "daily-visits", format, fieldset: fieldset.value,
      scope: {date, staff_id: selected.key === "all" ? null : selected.key, ...patientFilter()}};
    busy = print.disabled = csv.disabled = fieldset.disabled = encoding.disabled = true;
    message.textContent = format === "print" ? "印刷用の一覧を準備しています…" : "CSVを準備しています…";
    try {
      if (format === "print") {
        const result = await hcPost("output", body, {quiet: true});
        if (current()) {
          message.textContent = "";
          printSheet(result, selected.name, label, print);
        }
      } else {
        const result = await hcOutput({...body, encoding: encoding.value});
        if (current()) {
          const found = /filename="([^"]+)"/.exec(result.disposition);
          downloadBlob(result.blob, found?.[1] || `daily-visits-${date}.csv`);
          message.textContent = "CSVのダウンロードを開始しました。";
        }
      }
      if (!current() && form.isConnected) message.textContent = "対象が変わったため、先ほどの一覧は開きません。出力の記録は残ります。";
    } catch (error) {if (current()) message.textContent = error.message;}
    finally {
      busy = print.disabled = csv.disabled = fieldset.disabled = encoding.disabled = false;
    }
  };
  print.type = csv.type = "button";
  print.onclick = () => run("print"); csv.onclick = () => run("csv");
  form.append(el("label", "出力する項目", null, fieldset), el("label", "CSVの文字コード", null, encoding), print, csv);
  const box = el("div", null, "output-box");
  const pick = (key, name) => {
    staff = {key, name};
    target.replaceChildren(el("span", `対象: ${name}（担当職員）`), el("span", `患者の範囲　${scopeLabel()}`));
    message.textContent = key === "none" ? none : "";
  };
  pick("all", "全員");
  box.append(el("h3", "訪問一覧の印刷・CSV"), target, form, message,
    el("p", "基本の項目に住所・電話番号は含みません。出力者、対象、形式、項目、件数が台帳に記録されます。", "hc-quiet"),
    el("p", "個人情報を含みます。紙やファイルの置き忘れに注意し、使用後は回収・廃棄してください。", "hc-quiet"));
  return {box, pick};
}

// ---------- Facility rounds: the day card and its writes ----------
const absentLabel = kind => `${ABSENCE_KINDS[kind] || "不在"}中`;
// Same-name residents carry their birth date, so two people with one name are told apart.
function residentNamer(rows) {
  const count = new Map();
  for (const row of rows) count.set(row.name, (count.get(row.name) || 0) + 1);
  return row => count.get(row.name) > 1 ? `${row.name}（${row.birth_date ? row.birth_date.replaceAll("-", "/") : "生年月日未登録"}）` : row.name;
}
// A refusal names the residents it is about as "patient:<id>" fields; the screen shows who.
function roundFailure(error, names) {
  if (error.code === "invalid_fields" && error.fields.includes("staff_id")) return "担当を決めてから実施済みにしてください。「巡回を編集」で担当を選べます。";
  const who = (error.fields || []).filter(name => name.startsWith("patient:")).map(name => names.get(Number(name.slice(8))) || "台帳にない患者");
  return who.length ? `${error.message}（${who.join("、")}）` : error.message;
}
// What a round write left for a person to check: absent residents left out or included, other visits that day, staff events.
function roundNotes(data) {
  const record = data.record || {}, warnings = data.warnings || [], notes = [];
  const list = rows => rows.map(row => `${row.name}・${ABSENCE_KINDS[row.absence_kind] || "不在"}`).join("、");
  // A resident is left out for an absence or because the patient's service is suspended or ended.
  const away = (record.skipped || []).filter(row => row.absence_kind), inactive = (record.skipped || []).filter(row => !row.absence_kind);
  if (away.length) notes.push(`入院・外泊・休止中の${away.length}名は含めていません（${list(away)}）。`);
  if (inactive.length) notes.push(`利用が休止・終了の${inactive.length}名は含めていません（${inactive.map(row => `${row.name}・${PATIENT_STATUS[row.patient_status] || row.patient_status}`).join("、")}）。`);
  if (record.absent?.length) notes.push(`入院・外泊・休止中の入居者を含めています（${list(record.absent)}）。訪問できるか確かめてください。`);
  const busy = [...new Set(warnings.filter(row => row.code === "patient_has_visit").map(row => row.patient_name))];
  if (busy.length) notes.push(`${busy.join("、")}には、この日にほかの訪問も登録されています。`);
  const events = warnings.filter(row => row.code === "staff_unavailable");
  if (events.length) notes.push(`担当には${events.map(row => `「${row.title}」（${row.label}）`).join("・")}があるため、時間を確かめてください。`);
  return notes.join("");
}
function roundCard(round) {
  const box = el("article", null, `visit-card visit-${round.status} round-card`);
  const head = el("div", null, "visit-body"), title = el("span", null, "visit-top");
  title.append(el("b", [round.facility_name, round.unit_name].filter(Boolean).join(" / "), "visit-name"), el("span", "巡回", "visit-kind"));
  if (round.status !== "planned") title.append(visitChip(round));
  head.append(title, el("span", `担当 ${round.staff_name || "未定"}${round.start_time ? `・${round.start_time}` : "・時刻未定"}`, "visit-line"));
  if (round.note) head.append(el("span", round.note.split("\n")[0], "visit-note"));
  const rows = el("ol", null, "round-visits"), names = new Map(round.visits.map(visit => [visit.patient_id, visit.patient_name]));
  for (const visit of round.visits) {
    const item = el("li"), link = el("button", null, "text-button round-patient"); link.type = "button";
    link.append(el("b", visit.patient_name), el("span", [visit.room_label, kindLabel(visit.kind), VISIT_STATUS[visit.status] || visit.status].filter(Boolean).join("・"), "hc-quiet"));
    if (visit.absence_kind) link.append(el("span", absentLabel(visit.absence_kind), "visit-caution"));
    link.onclick = () => openPatient(visit.patient_id);
    item.append(link); rows.append(item);
  }
  box.append(head, rows);
  if (round.status !== "planned") return box;
  const message = el("p", null, "state-note"), reload = () => showDay(round.round_date);
  // Every round write carries the version this card shows; a write that leaves something to check keeps the card until 読み直す.
  const send = async (op, extra = {}) => {
    message.replaceChildren();
    let data;
    const again = el("button", "画面を読み直す", "text-button"); again.type = "button"; again.onclick = () => refreshAfterWrite(reload);
    try {data = await hcPost(op, {id: round.round_id, expected_version: round.version, ...extra}, {quiet: true});}
    catch (error) {message.append(el("span", roundFailure(error, names)), ...(error.code === "version_conflict" ? [again] : [])); return;}
    const notes = roundNotes(data);
    if (!notes) return refreshAfterWrite(reload);
    message.append(el("span", `保存しました。${notes}`), again);
  };
  const complete = el("button", "巡回を実施済みにする", "button"); complete.type = "button";
  complete.onclick = () => {if (globalThis.confirm("取り消されていない入居者の訪問をまとめて実施済みにします。")) send("round.complete");};
  const cancel = el("button", "巡回を取り消す", "text-button"); cancel.type = "button";
  cancel.onclick = () => {if (globalThis.confirm("この巡回と、まだ予定の入居者の訪問をまとめて中止にします。")) send("round.cancel");};
  const edit = el("details", null, "round-edit"), form = el("form", null, "hc-inline");
  const time = el("input"); time.type = "time"; time.value = round.start_time || ""; time.setAttribute("aria-label", "開始時刻");
  const staff = field(["staff_id", "担当", "staff"], round.staff_id, `round-edit-${round.round_id}`);
  const note = el("input"); note.value = round.note || ""; note.maxLength = 500; note.placeholder = "巡回メモ"; note.setAttribute("aria-label", "巡回メモ");
  const save = el("button", "巡回を保存", "button"); save.type = "submit";
  form.append(staff, time, note, save);
  form.onsubmit = event => {
    event.preventDefault();
    const picked = staff.querySelector("select").value;
    send("round.update", {values: {staff_id: picked ? Number(picked) : null, start_time: time.value || null, note: note.value}});
  };
  edit.append(el("summary", "巡回を編集（担当・時刻・メモ）"), form, el("p", "予定のままの入居者の訪問も、同じ担当と時刻に変わります。", "hc-quiet"));
  box.append(complete, cancel, edit, roundAdder(round, send), message);
  return box;
}
// A late resident joins a planned round as one more visit; the list is that day's residents not yet in it.
function roundAdder(round, send) {
  const area = el("details", null, "round-add"), form = el("form", null, "hc-inline"), who = el("select"), status = el("p", null, "hc-quiet");
  who.setAttribute("aria-label", "追加する入居者");
  const add = el("button", "巡回に追加", "button"); add.type = "submit"; add.disabled = true;
  form.append(who, add);
  area.append(el("summary", "入居者を巡回に追加"), status, form);
  area.addEventListener("toggle", async () => {
    if (!area.open || add.dataset.loaded) return;
    status.textContent = "入居者を読込中…";
    let data;
    try {data = await api("hc/round-candidates", {facility: round.facility_id, unit: round.unit_id ?? "", date: round.round_date});}
    catch {status.textContent = "この日の入居者を読み込めませんでした。"; return;}
    const inRound = new Set(round.visits.filter(visit => visit.status !== "cancelled").map(visit => visit.patient_id));
    const left = data.items.filter(row => !inRound.has(row.patient_id)), name = residentNamer(data.items);
    who.replaceChildren(...left.map(row => {const option = el("option", `${name(row)}${row.absence_kind ? `（${absentLabel(row.absence_kind)}）` : ""}`); option.value = String(row.patient_id); return option;}));
    status.textContent = left.length ? "" : "この巡回に入っていない入居者はいません。";
    add.dataset.loaded = "1"; add.disabled = !left.length;
  });
  form.onsubmit = event => {event.preventDefault(); if (who.value) send("round.add", {values: {patient_id: Number(who.value)}});};
  return area;
}

function staffEventForm(date, record, saved) {
  const kinds = hc.meta.event_kinds || {};
  const spec = [["staff_id", "職員", "staff"], ["kind", "種類", "select", kinds], ["event_date", "日付", "date"],
                ["all_day", "終日", "checkbox"], ["start_time", "開始", "time"], ["end_time", "終了", "time"],
                ["title", "題", "text"], ["note", "メモ", "textarea"]];
  const form = recordForm("staff-event", spec, record, saved, {idField: "event_id"});
  if (!record) form.querySelector('[name="event_date"]').value = date;
  // A kind whose module is switched off stays on its row, shown and kept, so the rest of the row can still be saved.
  if (record && !(record.kind in kinds)) {
    const select = form.querySelector('[name="kind"]'), held = el("option", `${record.kind}（今は使えない種類）`);
    held.value = record.kind; held.disabled = true; select.append(held); select.value = record.kind;
  }
  // 終日 has no times: the time inputs are cleared and locked while it is checked.
  const allDay = form.querySelector('[name="all_day"]'), times = ["start_time", "end_time"].map(name => form.querySelector(`[name="${name}"]`));
  const sync = () => {for (const input of times) {input.disabled = allDay.checked; if (allDay.checked) input.value = "";}};
  allDay.onchange = sync; sync();
  form.append(el("p", "患者に結ばない予定です。題とメモには患者の名前や個人情報を書かないでください。", "hc-quiet"));
  return form;
}
function eventCard(event, date) {
  const box = el("article", null, "visit-card event-card");
  const body = el("div", null, "visit-body"), top = el("span", null, "visit-top");
  top.append(el("b", event.title, "visit-name"), el("span", (hc.meta.event_kinds || {})[event.kind] || event.kind, "visit-kind"));
  body.append(top, el("span", `${event.staff_name}${event.all_day ? "・終日" : `・${event.start_time}〜${event.end_time}`}`, "visit-line"));
  if (event.note) body.append(el("span", event.note.split("\n")[0], "visit-note"));
  const edit = el("button", "予定を編集", "text-button"), remove = el("button", "予定を削除", "text-button");
  edit.type = remove.type = "button";
  const holder = el("div"); holder.hidden = true;
  edit.onclick = () => {holder.hidden = !holder.hidden;};
  // Removing a wrongly entered event names the version it saw; a changed row is refused, not removed.
  remove.onclick = async () => {
    if (!window.confirm(`「${event.title}」を削除します。`)) return;
    remove.disabled = true;
    try {await hcPost("staff-event.delete", {id: event.event_id, expected_version: event.version});}
    catch (error) {fail(error); remove.disabled = false; return;}
    await refreshAfterWrite(() => showDay(date));
  };
  holder.append(staffEventForm(date, event, async () => showDay(date)));
  box.append(el("span", event.all_day ? "終日" : event.start_time, "visit-time"), body, edit, remove, holder);
  return box;
}
function roundInScope(round) {
  if (!hc.enabled || hc.scope === "all") return true;
  // Never present a batch action as applying only to the visible part of a round.
  if (!hc.scopeResolved || !round.visits?.every(visit => scopeAllowsPatient(visit.patient_id))) return false;
  if (hc.scope.startsWith("facility:")) return Number(round.facility_id) === Number(hc.scope.slice(9));
  if (hc.scope.startsWith("unit:")) return Number(round.unit_id) === Number(hc.scope.slice(5));
  return round.visits.length > 0;
}
// A preview describes the proposed appointment only. Lookups never update the visit.
const moveFields = [["visit_date", "変更後の日付（必須）", "date"], ["start_time", "開始時刻", "time"], ["staff_id", "担当", "staff"]];
const moveValues = box => {
  const values = formValues(box, moveFields);
  values.start_time ||= null;
  return values;
};
const sameMove = (a, b) => moveFields.every(([key]) => a[key] === b[key]);
const assignedName = id => !id ? "未定" : hc.staff.find(person => person.staff_id === id)?.name || `職員 ${id}`;
const moveWhen = data => `${longDay(data.visit_date)} ${data.start_time || "時刻未定"}`;

function moveEditor(visit) {
  const box = el("div", null, "visit-move");
  for (const spec of moveFields) box.append(field(spec, visit[spec[0]], `move-${visit.visit_id}`));
  const date = box.querySelector('[name="visit_date"]'), time = box.querySelector('[name="start_time"]');
  const staff = box.querySelector("select");
  date.required = true;
  const search = el("button", "空き時間を探す", "button", {type: "button"});
  const status = el("p", null, "hc-quiet", {role: "status"}), slots = el("div", null, "visit-move-slots");
  const tools = el("div", null, "visit-slot-tools", search,
    el("p", "1件60分として空きを調べます。移動時間は含みません。時刻は空欄で未定にできます。", "hc-quiet"));
  box.append(tools, status, slots);
  let request = 0;
  date.oninput = () => {request++; slots.replaceChildren(); search.disabled = false; status.textContent = "";};
  const choose = (person, slot) => {
    const pick = el("button", `${person.name}　${slot.start}〜${slot.end}`, "button", {type: "button"});
    pick.onclick = () => {
      if (date.value !== slot.date) return;
      staff.value = String(person.staff_id);
      time.value = slot.start;
      status.textContent = `${person.name}の空き時間から、開始時刻を${slot.start}にしました。`;
      time.focus();
    };
    return pick;
  };
  search.onclick = async () => {
    if (search.disabled || !date.reportValidity()) return;
    const turn = ++request, day = date.value;
    const current = () => turn === request && box.isConnected && date.value === day;
    search.disabled = true;
    slots.replaceChildren();
    status.textContent = "空き時間を調べています…";
    try {
      const response = await api("hc/free-slots", {day, minutes: 60, kind: visit.kind});
      if (!current()) return;
      if (response.slots.day !== day || response.slots.minutes !== 60) throw new Error("snapshot_changed");
      const choices = [];
      for (const [key, windows] of Object.entries(response.slots.staff)) {
        const person = hc.staff.find(row => row.active && String(row.staff_id) === key);
        if (!person) continue;
        for (const slot of windows) if (slot.date === day) choices.push(choose(person, slot));
      }
      status.textContent = choices.length ? `${choices.length}件の候補があります。選ぶと開始時刻と担当が入ります。` : "この日に60分以上の空きは見つかりませんでした。";
      slots.replaceChildren(...choices);
    } catch {
      if (current()) status.textContent = "空き時間を取得できませんでした。日付を確認してもう一度お試しください。";
    } finally {
      if (turn === request) search.disabled = false;
    }
  };
  return {box, collect() {
    const values = moveValues(box);
    if (!sameMove(values, visit)) {
      request++; search.disabled = false; slots.replaceChildren(); status.textContent = "";
      return values;
    }
    status.textContent = "日付、開始時刻、担当のいずれかを変更してください。";
    date.focus();
    return null;
  }};
}

function visitReview(visit, values, warnings) {
  const fields = [["患者", `${visit.patient_name}（台帳ID ${visit.patient_id}）`], ["変更前", `${moveWhen(visit)}　担当 ${visit.staff_name || assignedName(visit.staff_id)}`],
    ["変更後", `${moveWhen(values)}　担当 ${assignedName(values.staff_id)}`]];
  const controls = [];
  if (visit.round_id) controls.push(el("p", "この訪問は施設の巡回から外れます。", "state-note"));
  if (warnings.length) {
    const list = el("ul", null, "move-warnings");
    for (const row of warnings) list.append(el("li", visitWarning(row) || "内容を特定できない注意事項があります。予定表を確認してください。"));
    controls.push(list);
  } else controls.push(el("p", "職員の会議・稼働条件、患者の希望に関する警告はありません。", "hc-quiet"));
  controls.push(el("p", "ほかの訪問との重なりや移動時間は、予定表で確認してください。", "hc-quiet"));
  return reviewAction({title: "訪問予定を変更しますか", fields, controls, accept: "変更を保存"});
}

async function changeVisit(visit, button, status, reload) {
  if (button.disabled) return;
  if (!hc.actor) {
    status.textContent = HC_ERRORS.actor_required;
    $("hc-actor").focus();
    return;
  }
  const {box, collect} = moveEditor(visit);
  const actor = hc.actor, current = () => button.isConnected && actor === hc.actor;
  button.disabled = true;
  let locked = false;
  try {
    while (current()) {
      status.textContent = "";
      const values = await reviewAction({title: "訪問予定を変更", fields: [
        ["患者", `${visit.patient_name}（台帳ID ${visit.patient_id}）`],
        ["現在の予定", `${moveWhen(visit)}　担当 ${visit.staff_name || assignedName(visit.staff_id)}`]],
        controls: [box], accept: "変更内容を確認", collect});
      if (!values || !current()) return;
      status.textContent = "変更後の予定を確認しています…";
      const {preview, warnings} = await api("hc/visit-move-preview", {id: visit.visit_id,
        visit_date: values.visit_date, staff_id: values.staff_id ?? "none", start_time: values.start_time ?? "none"});
      if (!current()) return;
      if (!preview || preview.visit_id !== visit.visit_id || preview.patient_id !== visit.patient_id
          || preview.version !== visit.version || !sameMove(preview, values) || !Array.isArray(warnings)) {
        throw Object.assign(new Error(HC_ERRORS.version_conflict), {code: "version_conflict"});
      }
      const accepted = await visitReview(visit, values, warnings);
      if (!current()) return;
      if (!accepted) continue;
      status.textContent = "変更を保存しています…";
      const response = await hcPost("visit.update", {id: visit.visit_id, expected_version: preview.version, values}, {quiet: true});
      locked = true;
      if (!current()) return;
      const note = warningText(response.record, response.warnings || []);
      showNotice(note || `訪問予定を変更しました。${moveWhen(values)}　担当 ${assignedName(values.staff_id)}`, note ? "warn" : "done");
      await refreshAfterWrite(reload);
      return;
    }
  } catch (error) {
    if (!current()) return;
    locked = error.code === "outcome_unknown" || error.code === "version_conflict";
    status.textContent = error.code === "version_conflict" ? "確認中に予定が変わった可能性があります。変更は保存していません。最新の予定を読み直してください。" : error.message;
    if (locked) status.append(el("button", "予定を読み直す", "text-button", {type: "button", onclick: reload}));
  } finally {
    button.disabled = locked;
    if (button.isConnected && actor !== hc.actor) {
      status.textContent = locked ? "操作者が変わりました。予定を更新して結果を確認してください。" :
        "操作者が変わったため、変更を中止しました。もう一度確認してください。";
    }
    if (button.isConnected && document.activeElement === document.body) {
      if (locked) status.querySelector("button")?.focus();
      else button.focus();
    }
  }
}
function visitMoveWrap(visit, reload) {
  const wrap = el("div", null, "visit-wrap", visitCard(visit));
  if (visit.status !== "planned" || hc.readOnly) return wrap;
  const button = el("button", "変更", "button visit-move-toggle", {type: "button"});
  button.setAttribute("aria-label", `変更（${visit.patient_name}の訪問日時・担当）`);
  button.setAttribute("aria-haspopup", "dialog");
  const status = el("div", null, "visit-result", {role: "status"});
  button.onclick = () => changeVisit(visit, button, status, reload);
  wrap.append(button, status);
  return wrap;
}
// 時間の軸（#694）: 30分刻みの表に職員ごとの列。時刻のない予定は下の行にまとめる
function timeGrid(data, roundsData, events, who) {
  const staffEntries = [...new Map([...data.items.map(v => [v.staff_id ?? "none", v.staff_name || "担当なし"]),
    ...(roundsData?.items || []).map(r => [r.staff_id ?? "none", r.staff_name || "担当なし"]),
    ...events.map(e => [e.staff_id, e.staff_name])])]
    .filter(([key]) => who === "all" || key === who);
  if (!staffEntries.length) return null;
  const grid = el("table", null, "time-grid");
  const head = el("tr");
  head.append(el("th", "時刻", "time-grid-hour"));
  for (const [, name] of staffEntries) head.append(el("th", name));
  grid.append(head);
  const place = (row, visit, label) => {
    const col = staffEntries.findIndex(([key]) => key === (visit.staff_id ?? "none"));
    if (col < 0) return;
    const cell = row.children[col + 1];
    if (!cell) return;
    if (visit.patient_id) {
      const mini = el("button", `${visit.start_time || ""} ${label}`, "time-grid-visit"); mini.type = "button";
      mini.onclick = () => openPatient(visit.patient_id);
      cell.append(mini);
    } else {
      cell.append(el("span", label, "time-grid-event"));
    }
  };
  const rows = {};
  for (let hour = 7; hour <= 19; hour++) {
    for (const half of ["00", "30"]) {
      const key = `${String(hour).padStart(2, "0")}:${half}`;
      const row = el("tr");
      row.append(el("th", half === "00" ? key : "", "time-grid-hour"));
      for (const _ of staffEntries) row.append(el("td"));
      rows[key] = row; grid.append(row);
    }
  }
  const untimed = el("tr");
  untimed.append(el("th", "未定", "time-grid-hour"));
  for (const _ of staffEntries) untimed.append(el("td"));
  const slotOf = time => {
    if (!time) return null;
    const [hour, minute] = time.split(":").map(Number);
    if (hour < 7 || hour >= 20) return null;
    return `${String(hour).padStart(2, "0")}:${minute < 30 ? "00" : "30"}`;
  };
  for (const visit of data.items) {
    const key = slotOf(visit.start_time);
    place(key ? rows[key] : untimed, visit, visit.patient_name || "訪問");
  }
  for (const round of roundsData?.items || []) {
    const key = slotOf(round.start_time);
    place(key ? rows[key] : untimed, {staff_id: round.staff_id}, `${round.start_time || ""} 巡回 ${round.facility_name || ""}`.trim());
  }
  for (const event of events) {
    if (event.all_day) {place(untimed, event, `終日 ${event.title}`); continue;}
    const key = slotOf(event.start_time);
    place(key ? rows[key] : untimed, event, event.title);
  }
  grid.append(untimed);
  return grid;
}

function dayBoard(date, data, roundsData) {
  if (data) data = {...data, items: scopedRows(data.items, "patient")};
  if (roundsData) roundsData = {...roundsData, items: (roundsData.items || []).filter(roundInScope)};
  const board = el("div", null, "day-board"), list = el("section", null, "day-visits"), route = routeCard(date), output = dayOutputForm(date);
  route.card.append(output.box);
  list.setAttribute("aria-label", "この日の訪問と職員の予定");
  const addEvent = el("details", null, "card event-add"), summary = el("summary", "＋ 会議・研修・休みなどを登録");
  addEvent.append(summary, staffEventForm(date, null, async () => showDay(date)));
  board.append(list, route.card);
  if (!data) {list.append(el("p", "この日の訪問を読み込めませんでした。", "state-note")); return board;}
  // Without the rounds, a round's visits are listed on their own rather than hidden inside a round that cannot be shown.
  const events = data.events || [], roundsFailed = !roundsData, roundNote = roundsFailed ? [el("p", "巡回を読み込めませんでした。巡回の訪問は1件ずつ表示しています。", "state-note")] : [];
  // Filtering by staff only narrows what is shown; the counts follow the filter.
  let who = "all";
  const staff = new Map([...data.items.map(visit => [visit.staff_id ?? "none", visit.staff_name || "未定"]),
    ...(roundsData?.items || []).map(round => [round.staff_id ?? "none", round.staff_name || "未定"]),
    ...events.map(event => [event.staff_id, event.staff_name])]);
  const draw = () => {
    const shown = data.items.filter(visit => who === "all" || (visit.staff_id ?? "none") === who);
    const bar = el("div", null, "day-filters"), counts = el("span", null, "chips"), people = el("span", null, "chips day-staff");
    // 予定 and 実施 always show their count; 中止 only when there is one.
    for (const status of Object.keys(VISIT_STATUS)) {
      const count = shown.filter(visit => visit.status === status).length;
      if (count || status !== "cancelled") counts.append(chip(`${VISIT_STATUS[status]} ${count}`, status));
    }
    if (staff.size > 1) for (const [key, name] of [["all", "全員"], ...staff]) {
      const pick = el("button", name, "chip chip-filter"); pick.type = "button"; pick.setAttribute("aria-pressed", String(key === who));
      pick.onclick = () => {who = key; route.pick(key); output.pick(key, name); draw();};
      people.append(pick);
    }
    if (data.items.length || events.length) bar.append(counts, people);
    const rounds = roundsData?.items?.filter(round => who === "all" || ((round.staff_id ?? "none") === who &&
      round.visits?.every(visit => (visit.staff_id ?? "none") === who))) || [];
    const shownEvents = events.filter(event => who === "all" || event.staff_id === who);
    const roundIds = new Set(rounds.map(round => round.round_id));
    const separate = shown.filter(visit => !visit.round_id || !roundIds.has(visit.round_id));
    const partial = !roundsFailed && separate.some(visit => visit.round_id);
    // One order with the server's events: all-day first (""), then by time, untimed last.
    const entries = [
      ...rounds.map(round => ({time: round.start_time, card: roundCard(round)})),
      ...separate.map(visit => ({time: visit.start_time, card: visit.round_id && partial ? visitCard(visit) : visitMoveWrap(visit, () => showDay(date))})),
      ...shownEvents.map(event => ({time: event.all_day ? "" : event.start_time, card: eventCard(event, date)}))];
    entries.sort((a, b) => (a.time ?? "99:99").localeCompare(b.time ?? "99:99"));
    const cards = entries.map(entry => entry.card);
    const axisDetails = el("details", null, "card");
    axisDetails.append(el("summary", "時間の軸"));
    const grid = timeGrid({items: separate}, roundsData ? {items: rounds} : null, shownEvents, "all");
    if (grid) axisDetails.append(grid);
    else axisDetails.append(el("p", "この日の予定はありません。", "hc-quiet"));
    const split = partial ? [el("p", "一部の患者だけが該当する巡回は、訪問ごとに表示します。一括操作には全員が見える範囲を選んでください。", "state-note")] : [];
    list.replaceChildren(bar, ...roundNote, ...split, axisDetails, addEvent, ...(cards.length ? cards : [el("p", data.items.length || roundsData?.items?.length || events.length ? "この職員の訪問はこの日に登録されていません。" : "この日の訪問は登録されていません。", "empty")]));
  };
  draw();
  return board;
}
function routeCard(date) {
  if (!hc.routes) return {card: card("訪問ルート", [el("p", "地図サービスが未設定です。設定すると住所や位置を送信して、訪問の順番を調べられます。", "hc-quiet")]), pick() {}};
  const form = el("form", null, "hc-inline route-form"), staffPick = field(["staff", "職員", "staff"], null, "route"), result = el("div", null, "route-result"), hint = el("p", null, "hc-quiet");
  let request = 0;
  hint.hidden = true;
  const make = el("button", "住所と位置を送ってルートを作る", "button button-primary");
  result.setAttribute("role", "status");
  form.append(el("p", `患者の範囲　${scopeLabel()} ・ 予定のみ`, "route-scope"), staffPick,
    el("p", "出発地・訪問先の住所を国土地理院へ、位置・所要時間・予約の時間帯を経路計算サービスへ送ります。氏名は送りません。", "hc-quiet"), make);
  form.onsubmit = async event => {
    event.preventDefault();
    if (make.disabled) return;
    make.disabled = true;
    result.replaceChildren(el("p", "ルートを作成しています…", "hc-quiet"));
    const current = ++request;
    try {
      const staff = select.value;
      const plan = await hcPost("route.plan", {date, staff: staff ? Number(staff) : null, ...patientFilter()}, {quiet: true});
      if (current !== request) return;
      result.replaceChildren();
      if (plan.stops.length) {
        const stops = el("ol", null, "route-list");
        plan.stops.forEach((stop, index) => {
          const item = el("li"), who = el("span", null, "route-stop");
          who.append(el("b", stop.visits > 1 ? `${stop.patient_name}（${stop.visits}件）` : stop.patient_name));
          if (stop.start_time) who.append(el("small", `予定 ${stop.start_time}`));
          item.append(el("span", String(index + 1), "route-num"), el("time", stop.arrival, "route-time"), who);
          stops.append(item);
        });
        result.append(el("p", "左の時刻は訪問開始の見込みです。", "hc-quiet"), stops);
      }
      if (!plan.stops.length) result.append(el("p", "ルートに入れられる予定の訪問がありません。"));
      if (plan.unscheduled.length) result.append(el("p", `予定の時刻の前後15分に着けない訪問が${plan.unscheduled.length}件あり、ルートに入れていません。時刻か担当を見直してください。`, "state-note"));
      if (plan.unlocated.length) result.append(el("p", `住所から場所を1か所に決められなかった訪問が${plan.unlocated.length}件あり、ルートに入れていません。台帳の住所を番地まで確かめてください。`, "state-note"));
    } catch (error) {if (current === request) result.replaceChildren(el("p", error.message, "state-note"));}
    finally {if (current === request) make.disabled = false;}
  };
  const select = staffPick.querySelector("select");
  select.options[0].textContent = "全員";  // no staff filter on a route means every visit of the day, not 未定
  // A route belongs to the staff it was built for: any change of staff clears the shown result.
  const clear = () => {++request; make.disabled = false; hint.hidden = true; result.replaceChildren();};
  select.addEventListener("change", clear);
  return {card: card("訪問ルート", [form, hint, result]), pick(key) {
    // The day's staff filter carries over: 全員 → every visit, a staff member → that person; 未定 has no route of its own.
    const value = key === "all" ? "" : String(key);
    if (![...select.options].some(option => option.value === value)) {
      clear();
      make.disabled = true; hint.hidden = false;
      hint.textContent = "選んだ担当ではルートを作れません。ルートを作る職員を選び直してください。";
      return;
    }
    if (select.value === value && hint.hidden) return;
    clear(); select.value = value;
  }};
}
