"use strict";
// Home-care core screens (staff, patient register, visit day board, MCS links). Shares $, el, api, fail, state and the UI kit with app.js.
// Occupation modules add their own sections; the core only reads their declared qualifications, roles and visit kinds from api/hc/meta.
const hc = {enabled: false, notice: null, page: null, printSheet: null, routes: false, csrf: "", actor: null, resident: false, user: null, meta: {qualifications: {}, roles: {}, visit_kinds: {}}, staff: [], patients: [], people: [], patient: null, patientIdentity: null, day: null, mode: "patients", patientView: "unified", patientSection: null, infoProject: null, request: 0, view: 0, linkRequest: 0, scope: "all", scopeResolved: null, officeWide: false,
  // Occupation modules register their own register section and visit-sheet card here (see pharmacy.js).
  modules: {}, calendarMonth: null, navCounts: {today: null, visits: null}, navRequest: 0, navLoaded: false,
  openPatientVisits(patientId, visitId = null, handoff = null) {
    if (handoff) hc.topicHandoff = handoff;
    return setScreen("patients", {patient: patientId, tab: "visits", ...(visitId ? {section: {visit: visitId}} : {})});
  }};
// The server's names (meta.code_labels) replace these once the page has read them.
const VISIT_STATUS = {planned: "予定", done: "実施", cancelled: "中止"};
// Shared wording for collaboration tasks and the corresponding visit work states.
const TASK_STATUSES = {open: "未着手", in_progress: "進行中", done: "完了", cancelled: "取消"};
const TASK_PRIORITIES = {low: "低", normal: "通常", high: "高", urgent: "緊急"};
// Enter in a select chooses from that control; it must not accidentally submit the long form around it.
document.addEventListener("keydown", event => {
  if (event.key === "Enter" && event.target instanceof HTMLSelectElement && event.target.form) event.preventDefault();
});
const CONTACTS = {patient: "本人", keyperson: "キーパーソン", facility: "施設", other: "その他"};
const KEYPERSON_ROLES = {urgent: "急ぎの連絡先", medication: "薬の受け取り・管理", payment: "支払い", cohabiting: "同居", contract: "契約や同意の相手"};
const KEYPERSON_FORM = [["name", "氏名（必須）"], ["relation", "続柄"], ["phone", "電話", "tel"],
  ["roles", "役割（複数選べます）", "keyperson-roles"], ["note", "連絡しやすい時間など"]];
const PATIENT_STATUS = {active: "利用中", suspended: "休止", ended: "終了"};
// 未登録は null のまま保存し、どちらかに決め込まない。
const PATIENT_SEX = {"": "未登録", male: "男性", female: "女性"};
// The patient form is grouped by meaning; the flat spec is what is read back and sent.
const PATIENT_GROUPS = [
  ["本人", [["name", "氏名（必須）"], ["kana", "フリガナ"], ["birth_date", "生年月日", "date"],
    ["sex", "性別", "select", PATIENT_SEX], ["status", "利用状態", "select", PATIENT_STATUS],
    ["care_started_on", "開始日", "date"], ["care_ended_on", "終了日", "date"]]],
  ["連絡先", [["phone", "本人電話", "tel"], ["preferred_contact", "優先連絡先", "select", CONTACTS],
    ["contact_phone", "優先連絡先の電話（施設・その他）", "tel"], ["contact_note", "連絡しやすい時間など"]]],
  ["訪問先", [["postal_code", "郵便番号"], ["address", "住所"], ["residence", "施設・部屋"],
    ["access_note", "訪問先へのアクセス", "textarea"], ["caution_note", "注意事項", "textarea"]]]];
const PATIENT_FORM = PATIENT_GROUPS.flatMap(([, fields]) => fields);
const HC_ERRORS = {screen_changed: screenChanged, version_conflict: "この記録はすでに更新されています。入力した内容は残しています。最新の記録を確認してください。",
  offboarding_changed: "退職前の残存状況が変わったため、保存していません。もう一度「保存」を押して最新の件数を確認してください。",
  already_linked: "この患者か MCS の患者は、すでに別の相手と対応付けられています。", identity_already_linked: "この外部の利用者IDは、すでに別の職員に登録されています。", not_linked: "対応付けが見つかりません。表示を更新してください。",
  already_assigned: "この職員はすでにこの役割の担当です。", admin_required: "この操作は管理者だけができます。",
  not_qualified: "この役割に必要な資格を持つ在籍中の職員を選んでください。", visit_cancelled: "取消しになった訪問には書けません。", role_not_allowed: "この役割は今は使えません。", still_assigned: "担当を持っています。先に担当を交代するか外してください。", team_changed: "ほかの人が先に担当を変えました。表示を更新してケアチームを確認してください。",
  auth_required: "この操作は常駐ログインが必要です",
  visit_not_qualified: "この種類の訪問を「実施」にできるのは、必要な資格を持つ職員だけです。記録する人と訪問した職員を確かめてください。",
  visit_not_planned: "この訪問は予定ではなくなっています。最新の予定を確認してください。",
  visit_warnings_changed: "注意事項が変わったため、保存していません。入力内容はそのままです。もう一度確認してください。",
  audio_not_allowed: "この訪問はいま録音できません。同意の記録と訪問の予定を確かめてください。手入力はこのまま使えます。",
  audio_out_of_order: "録音の途中で通信が途切れました。届いていない区間があります。",
  audio_too_long: "この訪問の録音は合わせて60分までです。",
  audio_busy: "ほかの訪問を録音しています。止めてから始めてください。",
  billing_on_hold: "保険請求と自己負担金の回収を保留しています。患者の保険情報と対象日を確認してください。",
  visit_settled: "請求や入金の記録があります。日付や種類の変更・中止の前に「用件・集金」で記録を確認してください。",
  event_crosses_midnight: "日付をまたぐ予定は1件では登録できません。その日の23:59までの予定と、翌日の00:00からの予定の2件に分けて登録してください。",
  mention_target: "メンション先を特定できません。@ に続けて氏名を入力し、職員IDを確認して候補を選び直してください。",
  actor_required: "操作者を選んでください。", actor_mismatch: "ログイン中の職員が画面の操作者と違います。画面を読み込み直してください。", invalid_fields: "入力を確認してください。", not_found: "記録が見つかりません。",
  bad_format: "このファイルは JPEG・PNG・PDF として読めません。形式を確かめてください。",
  file_too_large: "ファイルが大きすぎます。10MBまでにしてください。",
  pdf_document_only: "PDFは埋め込みの情報を落とせないため、区分「書類」だけで登録できます。",
  too_many_files: "1人に登録できるファイルは20件までです。いらないものを取り下げてください。",
  file_missing: "ファイルの実体が見つかりません。写しから戻す必要があるかもしれません。事業所の画面で件数を確かめてください。",
  upload_floor_invalid: "事業所の設定で「添付保存後に残す空き容量」を確認してください。",
  disk_full: "保存する場所の空きが足りません。いらないファイルを減らしてからやり直してください。",
  unknown_setting: "その設定はありません。",
  module_disabled: "その設定の機能はいま使われていません。",
  resident_required: "この画面では、この設定を変更できません。職員認証付きのまちそいを開いて変更するか、管理者に依頼してください。",
  reason_required: "理由を入力してください。",
  project_not_allowed: "この患者を見る権限がありません。必要なら管理者に担当の追加を依頼してください。",
  bad_request: "この操作は受け付けられませんでした。画面を更新してから、もう一度やり直してください。", bad_scope: "この範囲は選べません。",
  already_resident: "この患者はその日にほかの入居が続いています。先に退去を記録してください。",
  coverage_overlap: "別の期間と重なります。表示を更新して最新の記録の日付を確認してください。",
  coverage_migration_pending: "以前の記録の移行が済んでいないため、登録できません。",
  already_absent: "すでに登録されている不在期間と重なっています。開始日と最終日を確認してください。",
  already_decided: "この候補はすでに採用か不採用が決まっています。表示を更新してください。",
  adaptation_in_effect: "同じ範囲に適用中の表し方があります。先に停止してください。",
  no_open_absence: "終了日を移せる入院の期間が見つかりません。患者の入院の記録を確かめてください。",
  round_not_planned: "この巡回はすでに実施か取り消しになっています。表示を更新してください。",
  round_has_done_visits: "実施済みの訪問がある巡回は取り消せません。",
  round_under_way: "進行の記録がある訪問を含む巡回は、担当・時刻の変更と取り消しができません。先に訪問の進行状況を確認してください。",
  round_already_planned: "同じ施設・ユニット・日付・開始時刻の巡回がすでに登録されています。画面を更新して確かめてください。",
  round_has_no_visits: "この巡回の訪問はすべて中止になっているため、実施済みにできません。取り消すか、入居者を追加してください。",
  unit_in_use: "このユニットにはまだ入居者がいます。先にユニットを移すか退去を記録してください。",
  facility_in_use: "この施設にはまだ入居者がいます。先に退去を記録してください。",
  batch_stale: "確認のあとで予定が変わりました。表示を更新してから、もう一度確かめてください。",
  batch_already_reverted: "このまとめ操作は、すでに元に戻されています。",
  batch_revert_not_allowed: "このまとめ操作は元に戻せません。",
  batch_nothing_to_revert: "元に戻せる訪問予定が残っていません。表示を更新して確かめてください。",
  route_unavailable: "訪問ルートの設定を確認してください。", route_failed: "端末内で計算を完了できませんでした。訪問先を絞るか、移動時間を手入力してください。",
  route_busy: "ほかのルートを計算中です。少し待ってから、もう一度押してください。",
  route_timeout: "道路の計算が時間内に終わりませんでした。もう一度押すと、続きから計算します。",
  route_plan_expired: "案の出発時刻を過ぎました。入力した条件はそのままで、もう一度計算してください。",
  urgent_already_booked: "この患者には、この日の訪問予定がすでにあります。その予定の担当か時刻を変えてください。",
  payload_too_large: "対象の件数が多すぎます。職員か患者の範囲を絞ってください。",
  too_many_stops: "1日の訪問が多すぎてルートを作れません。職員ごとに分けてください。",
  keyperson_required: "優先連絡先がキーパーソンの患者では、連絡の順が1番の人に電話番号が要ります。先にキーパーソンを登録するか、優先連絡先を変えてください。",
  allergy_rows_exist: "この種類に登録があります。「確認してなし」は保存していません。表示を更新して最新の内容を確認してください。",
  too_many_keypersons: "キーパーソンは1人の患者につき10人までです。",
  output_unknown: "この帳票・形式・項目の組は出力できません。", output_unencodable: "選んだ文字コードでは表せない字があります。UTF-8を選ぶか、字を確かめてください。"};
// These POSTs look something up, or end the session: nothing the navigation counts is changed by them.
const ROUTE_LOOKUPS = new Set(["route.map", "route.location", "route.background", "route.plan", "route.candidates", "route.suggest"]);
// A lookup stores nothing, so a failed one is worded as a failed read, never as a failed or uncertain save.
const LOOKUPS = new Set([...ROUTE_LOOKUPS, "visit-proposal.preview", "pharmacy/adopted-drug.preview",
  "pharmacy/usage-preset.preview", "pharmacy/residual.preview"]);
const LOOKUP_FAILED = "読み込めませんでした。もう一度お試しください。";
const OUTPUT_FAILED = "出力できませんでした。", OUTPUT_UNKNOWN = "サーバーの応答を確かめられず、出力を確認できませんでした。";
// What a call says when the server gave no text of its own: [refused, result unknown].
const failureTexts = op => LOOKUPS.has(op) ? [LOOKUP_FAILED, LOOKUP_FAILED] : op === "output" ? [OUTPUT_FAILED, OUTPUT_UNKNOWN] :
  ["保存できませんでした。", "保存結果を確認できませんでした。画面を更新して、記録を確かめてください。"];
const COUNTS_KEPT = new Set(["session.signout", "inference.start", "inference.cancel", ...LOOKUPS,
  // Printing a care plan records its issue only. The plan and the visits do not change.
  "pharmacy/care-plan-document.issue",
  // A recording sends a piece every second; none of its writes changes a count.
  "audio.start", "audio.piece", "audio.stop"]);
// A write whose outcome csrfPost cannot know is outcome_unknown: it may have been stored.
async function hcPost(op, body, {quiet = false, verify = null, signal = null} = {}) {
  const upload = op === "file.upload", view = hc.view, actor = hc.actor;
  // Only route lookups can be abandoned. Keep receiving receipts for saves and confirmed plans.
  const options = signal && ROUTE_LOOKUPS.has(op) ? {signal} : {binary: upload};
  const {ok, unknown, data, status} = await csrfPost(`api/hc/${op}`, upload ? body : {...body, actor: hc.actor}, hc.csrf, options);
  if (unknown || ok && ((upload && (!data.ok || !data.record?.file_id)) || (verify && !verify(data)))) {
    throw Object.assign(new Error(failureTexts(op)[1]),
      {code: "outcome_unknown", fields: []});
  }
  if (!ok) {
    if (upload && status === 413) data.error = "file_too_large";
    if (!upload && status === 413) throw Object.assign(new Error("入力の合計が上限を超えています。長いメモを短くして、もう一度保存してください。"),
      {code: "payload_too_large", fields: []});
    const code = data.error === "invalid_fields" && data.fields?.includes?.("mention_target") ? "mention_target" : data.error;
    const error = new Error(HC_ERRORS[code] || failureTexts(op)[0]);
    error.fields = Array.isArray(data.fields) ? data.fields : [];
    error.status = status;
    error.batchIndex = data.batch_index; error.code = data.error; error.requestKeyUnused = data.request_key_unused === true;
    throw error;
  }
  // A saved write replaces the note of the one before it; ``quiet`` callers show the warnings beside their own result.
  if (!quiet && view === hc.view && actor === hc.actor && !closingSession) {
    showNotice(warningText(data.record, data.warnings || []));
  }
  // Panning a map or trying another route must not supersede pending counts either.
  if (!COUNTS_KEPT.has(op)) navBadgesStale();
  return data;
}
// A saved write that overlaps a staff member's other plans is kept, and says so at the top of the screen: the form that
// saved closes or redraws, so the note lives on the page (and is re-attached when the screen is rebuilt) until closed.
const conflictingEvent = row => `${row.event_date ? dayLabel(row.event_date) + "の" : ""}「${row.title}」（${row.label}）`;
const WARNING_TEXT = {
  visit_overlap: row => `${row.visit_date ? dayLabel(row.visit_date) + " " : ""}${row.start_time || "時刻未定"}の訪問（${row.title}・${row.label}）と重なります`,
  staff_unavailable: row => `担当職員に${conflictingEvent(row)}が入っています`,
  patient_has_visit: row => `${row.patient_name}には、この日にほかの訪問も登録されています`};
function visitWarning(row) {
  if (Object.hasOwn(WARNING_TEXT, row.code)) return WARNING_TEXT[row.code](row);
  if (row.code === "over_daily_target") return `1日の目安${row.target}件に対し、予定が${row.count}件あります`;
  return row.label;
}
function warningText(record, warnings) {
  const day = record?.visit_date || record?.event_date || record?.round_date;
  const parts = warnings.map(visitWarning).filter(Boolean);
  return parts.length ? `${day ? dayLabel(day) + "の予定を" : ""}保存しました。${parts.join("。")}。時間を確かめてください。` : null;
}
function noticeBar() {
  const box = el("div", null, "hc-notice state-note"), close = el("button", "閉じる", "text-button"); close.type = "button";
  const notice = hc.notice, action = notice.action;
  box.dataset.tone = notice.tone;
  box.setAttribute("role", "status"); close.onclick = () => {hc.notice = null; box.remove();};
  box.append(el("span", notice.text));
  if (action?.current()) {
    const open = el("button", action.label, "text-button", {type: "button"});
    open.onclick = () => {
      if (box.isConnected && hc.notice === notice && action.current()) return action.run();
    };
    box.classList.add("has-action");
    box.append(open);
  }
  box.append(close);
  return box;
}
function showNotice(text, tone = "warn", action = null) {
  hc.notice = text ? {text, tone, action} : null;
  hc.page?.querySelector(".hc-notice")?.remove();
  if (text) hc.page?.prepend(noticeBar());
}

// ---------- Labels and dates ----------
const qualificationLabel = code => hc.meta.qualifications[code] || hc.meta.qualification_labels?.[code] || code;
// Without the office's own minutes, 60 is only a guide. The server applies the same order.
const visitDefault = () => hc.meta?.visit_default || {minutes: 60, source: "provisional"};
// The kinds of a module that is off now keep their names apart from those that can be chosen.
const visitKindName = kind => hc.meta?.visit_kinds?.[kind] || hc.meta?.visit_kind_labels?.[kind];
// A kind this version does not declare has no name; its code is never shown.
const kindLabel = kind => visitKindName(kind) || (kind && "訪問");
// These appointments share a destination or start from a previously agreed care plan.
function plannedVisitKinds() {
  const manual = new Set(hc.meta.manual_destinations || []);
  return Object.fromEntries(Object.entries(hc.meta.visit_kinds || {}).filter(([kind]) => !manual.has(kind)));
}
const roleLabel = role => hc.meta.roles[role]?.label || role;
const visitChip = visit => chip(VISIT_STATUS[visit.status] || visit.status, visit.status in VISIT_STATUS ? visit.status : "");
// The contact belongs to this appointment, never to the whole round or to the patient. No record is not "not told".
const VISIT_CONTACT = {none: ["連絡の記録なし", "muted"], in_progress: ["連絡中（未確定）", "warn"], changed: ["連絡後に変更あり", "warn"],
  confirmed: ["連絡済み", "info"], not_required: ["連絡不要", "muted"]};
function visitContactState(visit) {
  if (visit.status !== "planned") return null;
  const marked = visit.start_time && (visit.time_confirmed === 1 || visit.time_confirmed === true);
  const state = visit.kind?.includes(".task.") ? "" : visit.contact?.state;
  // An errand, and a kind that needs no contact, still shows the staff's own mark, in the same words as any other visit.
  const known = Object.hasOwn(VISIT_CONTACT, state || "");
  if (!known && !marked) return null;
  // A round's member from another day comes without its contacts: only the mark is known, not that nothing was recorded.
  if (marked && !visit.contact) return ["時刻連絡済み", "info"];
  const shown = !known || state === "not_required" && marked ? "confirmed" : state;
  return shown === "confirmed" && !visit.contact?.recorded ? ["連絡済み（記録なし）", "info"] : VISIT_CONTACT[shown];
}
const confirmedTimeLabel = visit => visitContactState(visit)?.[0] || "";
function appendConfirmedTime(container, visit) {
  const state = visitContactState(visit);
  if (state) container.append(chip(...state));
}
const WEEKDAYS = "日月火水木金土";
const WEEKDAY_LABELS = ["月", "火", "水", "木", "金", "土", "日"];
const dayOf = date => new Date(`${date}T00:00:00Z`);
// The office works in Japan time; dates are calendar days, so they are computed in UTC to avoid the browser's zone.
const siteDateTime = () => new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 16);
const siteToday = () => siteDateTime().slice(0, 10);
// A month of the patient calendar as the address carries it.
const CALENDAR_MONTH = /^(?:19|20)\d{2}-(?:0[1-9]|1[0-2])$/;
const shiftDay = (date, days) => {const day = dayOf(date); day.setUTCDate(day.getUTCDate() + days); return day.toISOString().slice(0, 10);};
function monthDates(date, step = 0) {
  const day = dayOf(date);
  day.setUTCMonth(day.getUTCMonth() + step, 1);
  const start = day.toISOString().slice(0, 10);
  day.setUTCMonth(day.getUTCMonth() + 1, 0);
  return {start, end: day.toISOString().slice(0, 10)};
}
// Short dates name the year only when it is not this year (in Japan time), so older records are not ambiguous.
const dayLabel = date => {
  const day = dayOf(date), year = day.getUTCFullYear() === Number(siteToday().slice(0, 4)) ? "" : `${day.getUTCFullYear()}/`;
  return `${year}${day.getUTCMonth() + 1}/${day.getUTCDate()}(${WEEKDAYS[day.getUTCDay()]})`;
};
const longDay = date => {const day = dayOf(date); return `${day.getUTCFullYear()}年${day.getUTCMonth() + 1}月${day.getUTCDate()}日(${WEEKDAYS[day.getUTCDay()]})`;};
const visitWhen = visit => `${dayLabel(visit.visit_date)}${visit.start_time ? " " + visit.start_time : ""}`;
function age(birth) {
  const now = dayOf(siteToday()), born = dayOf(birth);
  if (Number.isNaN(born.getTime())) return null;
  const years = now.getUTCFullYear() - born.getUTCFullYear();
  return now.getUTCMonth() * 100 + now.getUTCDate() < born.getUTCMonth() * 100 + born.getUTCDate() ? years - 1 : years;
}
// Only a value that is one plain number becomes a tel: link; free text (内線, two numbers, notes) stays text as entered.
function telLink(phone) {
  const digits = phone.replace(/\D/g, "");
  const plain = /^\+?[\d\-()]+$/.test(phone.trim()) || /^\+[\d\-() ]+$/.test(phone.trim());
  if (!plain || digits.length < 3 || digits.length > 15) return el("span", phone);
  const link = el("a", phone, "tel"); link.href = `tel:${phone.trim().startsWith("+") ? "+" : ""}${digits}`;
  return link;
}
// A label followed by its number, for the contact list on the visit sheet; a missing number reads 未登録.
function withPhone(text, phone) {
  const node = el("span", null, "hc-contact");
  node.append(el("span", text), phone ? telLink(phone) : el("span", "電話未登録", "hc-quiet"));
  return node;
}
function ledgerIdentity(name, id) {
  const label = name || "氏名未取得";
  return id == null ? label : `${label}（患者ID ${id}）`;
}
// In one list, two patients of one name carry their patient IDs; everyone else is named alone.
function sameNameLabels(rows, nameOf = row => row.name) {
  const first = new Map(), shared = new Set();
  for (const row of rows) {
    const name = nameOf(row);
    if (!first.has(name)) first.set(name, row.patient_id);
    else if (first.get(name) !== row.patient_id) shared.add(name);
  }
  return row => shared.has(nameOf(row)) ? ledgerIdentity(nameOf(row), row.patient_id) : nameOf(row) || "氏名未取得";
}
// A patient whose care ended may still hold planned visits; they are shown, never silently dropped.
function endedPatientVisits(status, count) {
  return status === "ended" && count ? el("p", "利用終了の患者に予定が残っています。予定を中止するか確かめてください。", "state-note") : null;
}
function patientRef(patient) {return ["患者", ledgerIdentity(patient.name, patient.patient_id)];}
const personText = (name, relation) => name ? `${name}${relation ? `（${relation}）` : ""}` : "";

async function refreshAfterWrite(reload, saved = true) {
  // A change that was saved stays saved; a failed re-read says so instead of looking like a failed change.
  try {await reload();} catch (error) {fail(saved ? {message: "保存しました。画面を更新できませんでした。もう一度更新して確認してください。"} : error);}
}

// A write started from one patient's screen goes on only while the screen still shows that patient, in the scope and as
// the operator it began with. A change of the assignment keeps unsaved input (preserveEditors), but stops these writes.
function patientWriteGuard(patientId) {
  const inScope = careScopeGuard();
  return () => inScope() && hc.patient === patientId && scopeAllowsPatient(patientId);
}
const WRITE_GUARD_MOVED = "表示する患者や範囲が変わったため、操作を止めました。変更はありません。";

// The free text of a review: a reason or a memo. Choices, dates and confirmation marks are answered anew each time.
const reviewNotes = controls => (controls || []).flatMap(node => [node, ...(node.querySelectorAll?.("textarea") || [])])
  .filter(node => node.matches?.("textarea") && !node.readOnly);
// The same operator deciding the same thing about the same subject, as the review shows it.
const reviewKey = (actor, op, {title, fields}) => JSON.stringify([actor, op, title,
  (fields || []).map(([name, value]) => [name, value?.textContent ?? value])]);

// One write per decision. A lost response or stale version leaves only the read-back action available.
// ``submit(decision, {guard})``: a guard (patientWriteGuard) is checked before the review, after it and before the
// answer is drawn; a write that has committed by then is only left undrawn.
function recordActions(label, reload, refreshScope = null) {
  const readCurrent = !refreshScope ? reload : async () => {
    if (!await refreshScope()) return reload();
  };
  const controls = el("fieldset", null, "record-actions", {"aria-label": label});
  const message = el("div", null, "record-result", {role: "status", tabIndex: -1});
  const box = el("div", null, "record-operations", controls, message);
  const readBack = (label = "画面を更新する", request = null) => {
    const current = careScopeGuard(), owner = request?.readBackRoot;
    const read = () => refreshAfterWrite(request?.onReadBack || readCurrent, false);
    const active = () => box.isConnected && current() && owner.contains(box);
    message.append(el("button", label, "text-button", {type: "button", onclick: () =>
      owner ? leaveEditors(owner, read, {current: active, reloading: true}) : read()}));
    message.focus();
  };
  let busy = false, refused = null;
  const submit = async (decision, {guard = null, pending = null, onDetached = null} = {}) => {
    if (busy || controls.disabled || !box.isConnected) return;
    const allowed = () => !guard || guard();
    if (!allowed()) {message.textContent = WRITE_GUARD_MOVED; return;}
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const actor = hc.actor, pressed = document.activeElement;
    // Reading before the review, and a closed review, can leave the focus on the page.
    const resume = () => {
      if (document.activeElement === document.body && pressed?.isConnected) pressed.focus({preventScroll: true});
    };
    busy = true;
    try {
      let request = decision;
      if (typeof decision === "function") {
        controls.inert = true;
        message.textContent = "最新の記録を確認しています…";
        try {
          request = await decision();
        } catch {
          if (box.isConnected) message.textContent = "最新の記録を確認できませんでした。変更はありません。もう一度お試しください。";
          return;
        }
        controls.inert = false;
        if (!box.isConnected || actor !== hc.actor) return;
        if (!allowed()) {message.textContent = WRITE_GUARD_MOVED; return;}
        message.textContent = request.notice || "";
        if (request.notice) {
          if (request.stale) {controls.disabled = true; readBack();}
          else resume();
          return;
        }
      }
      const {op, body, review, saved, warning, failure, onResult} = request;
      const asked = {...review, owner: box}, notes = reviewNotes(asked.controls), key = reviewKey(actor, op, asked);
      // The text of a refused save comes back when the same decision is opened again.
      if (refused?.key === key) {
        notes.forEach((note, index) => {
          const earlier = refused.notes[index];
          if (earlier && earlier !== note) note.value = earlier.value;
        });
        if (asked.reason && refused.reason) asked.reason = {...asked.reason, value: refused.reason};
      }
      // A tap that can be taken back, such as a call without an answer, is saved without a second question.
      const choice = review === null || await reviewAction(asked);
      if (!choice && box.isConnected && actor === hc.actor) {request.cancelFocus?.focus(); resume();}
      if (!choice || !box.isConnected || actor !== hc.actor) return;
      if (!allowed()) {message.textContent = WRITE_GUARD_MOVED; return;}
      const blocked = request.blocked?.();
      if (blocked) {message.textContent = blocked; message.focus(); return;}
      controls.disabled = true;
      message.textContent = request.progress || "保存しています…";
      box.closest("form")?.setAttribute("aria-busy", "true");
      // An operation beside the editing form needs its own leave guard, even for an unchanged draft.
      if (pending) {
        message.setAttribute("aria-busy", "true");
        trackEditor(message, true, pending);
      }
      let data;
      const release = request.hold?.();
      try {
        data = await hcPost(op, typeof body === "function" ? body(choice) : body, {quiet: true, verify: request.verify});
      } catch (error) {
        // A lost response does not mean an assignment was left unchanged.
        if (refreshScope && error.code === "outcome_unknown" && !closingSession) {
          await refreshAfterWrite(refreshScope, false);
        }
        if (pending && error.code === "outcome_unknown" && !await editorCanContinue(message)) {
          if (actor === hc.actor && allowed()) onDetached?.();
          return;
        }
        if (!box.isConnected || actor !== hc.actor) return;
        if (request.onDenied && (request.readBackRoot?.contains(box) || allowed()) && request.onDenied(error)) {
          // The owner has retired this editor. An access denial is not a draft discard request.
          const form = box.closest("form");
          if (form) trackEditor(form, false);
          return;
        }
        if (request.onReviewChanged && ["version_conflict", "check_required"].includes(error.code)) {
          const notice = await request.onReviewChanged();
          if (!box.isConnected || actor !== hc.actor) return;
          controls.disabled = false;
          message.textContent = notice;
          message.focus();
          return;
        }
        const stale = ["version_conflict", "team_changed", "already_linked", "not_linked", "already_assigned",
          "round_not_planned", "already_reversed", "not_reversible", "not_found", "allergy_rows_exist", "batch_stale",
          "batch_already_reverted", "batch_nothing_to_revert", "already_ended", "already_decided", "overlapping_period",
          "already_confirmed", "not_confirmed", "already_provided", "document_not_editable", "not_correcting"].includes(error.code) ||
          error.code === "invalid_fields" && error.fields.includes("expected_digest") || Boolean(request.isStale?.(error));
        message.textContent = stale ? request.staleNotice || "確認中に内容が変わりました。変更は保存していません。画面を更新して最新の記録を確認してください。" :
          failure ? failure(error) : error.message;
        if (stale || error.code === "outcome_unknown") readBack(stale ? request.staleAction : request.unknownAction, request);
        else {
          refused = {key, notes, reason: asked.reason && typeof choice === "string" ? choice : ""};
          controls.disabled = false;
          // Disabling the pressed button dropped its focus. A reader who has moved on is left alone.
          if (document.activeElement === document.body) message.focus();
        }
        return;
      } finally {release?.();}
      refused = null;
      // A draft held outside the screen is settled by the save itself, wherever the operator is now.
      request.clearPageDraft?.();
      const attached = (!pending || await editorCanContinue(message)) && box.isConnected;
      if (!attached || actor !== hc.actor || !allowed()) {
        if (!attached && actor === hc.actor && allowed()) onDetached?.(data);
        // The assignment can commit after navigation. Invalidate the reading scope even then.
        if (refreshScope) await refreshAfterWrite(refreshScope);
        if (box.isConnected && actor === hc.actor) {
          message.textContent = "記録しました。表示する患者や範囲が変わったため、画面には反映していません。";
        }
        return;
      }
      if (onResult) {
        controls.disabled = false;
        message.textContent = "";
        await onResult(data);
        return;
      }
      request.clearDraft?.();
      const note = warning?.(data);
      if (note) {
        message.textContent = `保存しました。${note}`;
        readBack();
        return;
      }
      showNotice(saved, "done");
      // A different unsaved edit can keep these controls mounted after a successful save.
      message.textContent = saved || "保存しました。";
      await refreshAfterWrite(readCurrent);
    } finally {
      if (pending) {
        trackEditor(message, false);
        message.removeAttribute("aria-busy");
      }
      box.closest("form")?.removeAttribute("aria-busy");
      controls.inert = false;
      busy = false;
      if (box.isConnected && actor !== hc.actor) {
        message.textContent = controls.disabled ? "操作者が変わりました。画面を更新して、記録の内容を確認してください。" :
          "操作者が変わったため、変更を中止しました。";
        if (controls.disabled) readBack();
      }
    }
  };
  return {box, controls, message, submit};
}

// A reviewed text goes to the clipboard. When the browser refuses, the text is shown read-only to select by hand.
// The output was recorded before the text arrived, so both messages say so. Shared by the prescription copy and the
// visit record's chart copy (#1418).
async function copyOrSelect(text, {area, message, label, done, fallback, onClose = null, current = () => true}) {
  try {
    await navigator.clipboard.writeText(text);
    if (!current()) return false;
    message.textContent = done;
    return true;
  } catch {
    if (!current() || !area.isConnected || !area.getClientRects().length) return false;
    const field = el("textarea", null, "copy-selectable", {readOnly: true, rows: 6, value: text});
    const close = el("button", "写す内容を閉じる", "text-button", {type: "button"});
    close.onclick = () => {area.replaceChildren(); onClose?.();};
    area.replaceChildren(reviewField(label, field), close);
    message.textContent = fallback;
    field.focus(); field.select();
    return false;
  }
}

// ---------- Shared layout: expandable record tables and "＋ …" forms ----------
const emptyRow = (text, span) => {const row = el("tr", null, "hc-empty"), cell = el("td", text); cell.colSpan = span; row.append(cell); return row;};
// One record per row; opening it shows its edit form on the row below, built when first opened.
function expandRow(cells, makeForm, span, onToggle) {
  const row = el("tr", null, "hc-open"), formRow = el("tr", null, "hc-form-row"), holder = el("td");
  holder.colSpan = span; formRow.append(holder); formRow.hidden = true;
  cells.forEach((value, index) => {
    const cell = el("td", null, index === 0 ? "hc-key" : null);
    const content = index === 0 ? el("button", null, "hc-toggle") : cell;
    if (value instanceof Node) content.append(value); else content.textContent = value == null || value === "" ? "—" : String(value);
    if (index === 0) {content.type = "button"; content.setAttribute("aria-expanded", "false"); cell.append(content);}
    if (value === "" || value == null) cell.classList.add("hc-none");
    row.append(cell);
  });
  const toggle = row.querySelector(".hc-toggle");
  row.onclick = event => {
    if (event.target.closest("a")) return;
    const open = formRow.hidden;
    if (open && !holder.firstChild) holder.append(makeForm());
    formRow.hidden = !open; row.classList.toggle("open", open); toggle.setAttribute("aria-expanded", String(open));
    if (onToggle) onToggle(open);
    // A recording or a sound in the row stops when the row closes, not at the next tick of its watch.
    if (!open && typeof audioRecheck === "function") audioRecheck();
  };
  const pair = document.createDocumentFragment(); pair.append(row, formRow);
  pair.open = () => {if (formRow.hidden) row.onclick({target: row});};
  return pair;
}
const clipped = text => text ? el("span", text.split("\n")[0], "hc-clip") : "";
// A "＋ …" button and its new-record form. The form is built on first open; collapsing only hides it, so a draft
// survives; a successful save (close) or 「取り消す」 discards it.
function adder(label, makeForm, open = false) {
  const area = el("div", null, "hc-adder"), button = el("button", label, "button"); button.type = "button";
  const show = visible => {
    if (visible && !area.firstChild) {
      const discard = el("button", "取り消す", "text-button", {type: "button"});
      discard.onclick = () => leaveEditors(area, () => {close(); button.focus();}, {closing: true});
      area.append(makeForm(), discard);
    }
    area.hidden = !visible; button.setAttribute("aria-expanded", String(visible));
  };
  const close = () => {area.replaceChildren(); show(false);};
  area.reveal = () => show(true);
  area.close = close;
  button.onclick = () => {
    show(area.hidden);
    // Only a deliberate open moves focus. Mounting a saved draft must not interrupt typing elsewhere.
    if (!area.hidden) area.firstChild?.focusEntry?.();
  };
  show(open);
  return {button, area, close};
}
// A person can discard a pending form and start another during either the write or the read-back.
function sectionAdder(label, makeForm, reload) {
  let generation = 0;
  const add = adder(label, () => {
    const opened = ++generation;
    return makeForm(async record => {
      const refreshed = await reload(record);
      if (opened !== generation || refreshed === false) return;
      // Saving took the focus off the form that goes now. A reader who has moved on is left alone.
      const held = document.activeElement === document.body || add.area.contains(document.activeElement);
      add.close();
      if (held) add.button.focus({preventScroll: true});
    });
  });
  return add;
}
// A register link is valid only for the same patient, row type and record. A
// repeated label, a row position, or another table's identical ID is not a match.
function registerRecordKey(row, field) {
  const id = row[field];
  return Number.isSafeInteger(id) && id > 0 && Number.isSafeInteger(row.patient_id) && row.patient_id > 0
    ? [row.patient_id, field, id].join(":") : null;
}
function registerRecord(node, row, field) {
  const key = registerRecordKey(row, field);
  // expandRow returns a fragment containing the summary row and its editor.
  const entry = node.firstElementChild?.matches("tr") ? node.firstElementChild : node;
  if (key && entry) entry.dataset.registerRecord = key;
  return node;
}
function registerCard(title, nodes, ready, actions = []) {
  const section = card(title, nodes, {wide: true, actions});
  section.registerReady = ready;
  return section;
}
// A register section: a wide card whose list redraws itself after a write; "＋ …" opens a new-record form above the list.
// fill(body, reload, initial, addForm) can reuse data from the initial read; reload re-reads it after an existing record is saved and leaves the add form
// (and any draft in it) alone. add.form(added) builds the new-record form; `added` re-reads and then discards that form.
function registerSection(title, fill, add = null) {
  const body = el("div", null, "hc-section-body");
  let addForm = null;
  const reload = () => {if (!preserveEditors(body, reload, title)) return fill(body, reload, false, addForm);};
  if (add) {
    addForm = sectionAdder(add.label, add.form, reload);
    // A section can mark its create entries (e.g. to keep new registration off narrow screens).
    if (add.cls) {addForm.button.className += " " + add.cls; addForm.area.className += " " + add.cls;}
  }
  const ready = fill(body, reload, true, addForm);
  return registerCard(title, addForm ? [addForm.area, body] : [body], ready, addForm ? [addForm.button] : []);
}
function historyPages(list, first, render, fetchPage, label, current, reload = null, field = null) {
  const box = el("div", null, "hc-more");
  const feedback = el("div"), more = el("button", label, "load-more");
  const start = list.children.length;
  list.append(...first.items.map(item => render(item)));
  if (!first.more) return box;
  let pinned = null;
  if (field) {
    // Keep a single older hit above the regular history. It counts towards the
    // server offset only when the reader reaches its page, with no second editor.
    list.dataset.historyField = field;
    list.showOlderRecord = async ({id, key}, active) => {
      const page = await fetchPage(0, id);
      if (!active() || !current() || !list.isConnected || page.more !== false ||
          page.items?.length !== 1 || registerRecordKey(page.items[0], field) !== key) return false;
      list.insertBefore(render(page.items[0]), list.children[start] || null);
      pinned = key;
      return true;
    };
  }
  let shown = first.items.length;
  box.append(feedback, more);
  listContinuation({more, feedback, valid: current}, () => fetchPage(shown), page => {
    if (reload && page.history_revision !== first.history_revision) {
      const retry = async () => {
        if (!current() || !box.isConnected) return;
        try {await reload();}
        catch (error) {feedback.replaceChildren(readProblem("履歴を更新できませんでした。", error, retry));}
      };
      more.remove();
      feedback.replaceChildren(readProblem("表示中に履歴が変わりました。先頭から表示を更新してください。", null, retry));
      return feedback.querySelector("button");
    }
    // A visit expands into two table rows. Count records for the API, but
    // locate the first new row in the list after its fragment has been inserted.
    const offset = list.children.length;
    const items = pinned ? page.items.filter(row => registerRecordKey(row, field) !== pinned) : page.items;
    list.append(...items.map(item => render(item)));
    shown += page.items.length;
    if (!page.more) more.remove();
    const entry = list.children[offset];
    if (entry) return entry.querySelector("summary, button:not(:disabled)") || entry;
    return page.more ? more : listEnd(feedback, "表示できる履歴はここまでです。");
  }, "以前の記録を読み込めませんでした。");
  return box;
}

// ---------- Screens ----------
// Each screen takes a turn when it starts; a screen whose answer comes back after another one started draws nothing,
// and a save made on a screen refreshes or moves on only while that screen is still the one shown.
const hcViewReads = sectionRuntime(hc, "view");
function hcScreen() {
  closePrintSheet();
  // Navigation closes the drawer. A later paint of this screen must not
  // interrupt a search that the reader has opened in the meantime.
  shell.openList(false);
  return hcTurn();
}
function hcTurn() {
  const {current, signal} = hcViewReads.begin();
  hc.patientIdentity = null;
  // Only reads tied to this view opt into cancellation. Writes keep their receipts.
  return Object.assign(current, {signal});
}
function hcMain(...nodes) {const page = el("div", null, "hc-page"); hc.page = page; page.append(...(hc.notice ? [noticeBar()] : []), ...nodes); shell.main(page);}
function focusOperator() {
  const actor = $("hc-actor");
  if (hc.resident || $("hc-account").hidden || actor.disabled) return;
  shell.setReading?.(false);
  if (document.body.classList.contains("chat-reading")) {
    document.body.classList.remove("chat-reading");
    syncChatMobileVisibility();
  }
  $("hc-account").open = true;
  actor.focus();
  return actor;
}
// Choosing the first operator keeps the page and its reads; a change between operators does not.
const sameReader = actor => actor == null || actor === hc.actor;
function chooseOperator() {
  const actor = focusOperator();
  try {actor?.showPicker?.();} catch {} // Some browsers only allow opening the focused select directly.
}
function operatorPrompt() {
  return restrictToActor(el("button", null, "button choose-operator", {type: "button", onclick: chooseOperator},
    icon("user"), el("span", "操作者を選ぶ")), () => !hc.resident && !hc.actor);
}
function markPatient(patientId) {
  for (const button of $("patients").querySelectorAll(".patient")) {
    const picked = patientId != null ? button.dataset.patient === String(patientId)
      : hc.infoProject != null && button.dataset.infoProject === String(hc.infoProject);
    if (button.getAttribute("aria-current") === (picked ? "page" : "false")) continue;
    button.classList.toggle("selected", picked); button.setAttribute("aria-current", picked ? "page" : "false");
  }
}
// One renderer for the directory and its compact sidebar. The register deliberately
// exposes only the existence of a link. Only the unified response supplies a visible room ID.
const DIRECTORY_STATES = {both: "連携済み", ledger: "まちそいのみ", mcs: "MCSのみ", outside: "MCS閲覧範囲外", held: "MCS連携保留"};
function directoryState(person) {
  if (person.patient_id == null) return "mcs";
  if (person.mcs_state === "out_of_scope") return "outside";
  if (person.mcs_state === "on_hold") return "held";
  return person.project_id == null ? "ledger" : "both";
}
// The dates the modules gave a patient. Narrow lists keep one of them: the marked forecast, or else the nearest.
// In the order of these dates the nearest one placed the row, so it stays beside a later marked one.
// While a module is unreadable, a date that is not here may still exist.
function patientOutlook(rows, unreadable) {
  const forecasts = rows.filter(row => !row.recorded).sort((a, b) => !a.mark - !b.mark || a.date.localeCompare(b.date));
  const leads = forecasts.slice(0, 1);
  if ($("patient-sort").value === "outlook") leads.push(...forecasts.filter(row => row.date < leads[0].date)
    .sort((a, b) => a.date.localeCompare(b.date)).slice(0, 1));
  return el("span", null, "patient-outlook", ...Object.entries(hc.meta?.outlook_kinds || {}).map(([kind, label]) => {
    const row = rows.find(item => item.kind === kind);
    const cell = el("span", null, "outlook-date" + (leads.includes(row) ? " outlook-lead" : ""), el("span", label), " ");
    if (!row) cell.append(el("span", unreadable ? "確認できません" : "日付なし"));
    else {
      cell.append(el("strong", dayLabel(row.date)));
      if (row.more) cell.append(" ", el("span", `ほか${row.more}件`));
      if (row.adjusted) cell.append(" ", el("span", row.adjusted));
      if (row.mark) cell.append(" ", chip(row.mark, "warn"));
    }
    return cell;
  }));
}
function patientChoice(person, unified, onChoose, outlookUnreadable = false) {
  const id = person.patient_id, picked = id != null ? id === hc.patient : person.project_id === hc.infoProject;
  const button = el("button", null, "patient hc-patient" + (picked ? " selected" : ""));
  button.type = "button";
  button.dataset.patient = id == null ? "" : String(id);
  if (id == null) button.dataset.infoProject = String(person.project_id);
  button.dataset.link = directoryState(person);
  button.setAttribute("aria-current", picked ? "page" : "false");
  const label = el("span", null, "patient-label", el("span", person.name, "patient-title"));
  if (person.kana) label.append(el("small", person.kana));
  if (unified && person.mcs_names?.length && visibleChannel(person)) {
    label.append(el("small", "MCS　" + person.mcs_names.join(" / ")));
  }
  const numbers = el("span", null, "patient-numbers");
  if (id != null) numbers.append(el("span", `患者ID ${id}`));
  if (unified && visibleChannel(person) && button.dataset.link !== "outside") numbers.append(el("span", mcsIds(person)));
  const notes = el("span", null, "chips hc-side-chips");
  const kind = button.dataset.link;
  notes.append(chip(DIRECTORY_STATES[kind], kind === "both" ? "info" : "muted"));
  if (person.link_kind === "facility_group") notes.append(chip("施設グループ", "info"));
  if (person.next_visit) {
    const ended = person.status === "ended";
    notes.append(chip(`${ended ? "終了後の予定" : "次回"} ${dayLabel(person.next_visit.visit_date)}`, ended ? "warn" : "planned"));
  }
  if (person.status && person.status !== "active" && PATIENT_STATUS[person.status]) notes.append(chip(PATIENT_STATUS[person.status], "muted"));
  notes.append(...(person.tags || []).map(name => chip(name)));
  if (person.activity) {
    const {latest_at, message_count, waiting} = person.activity;
    if (waiting !== undefined && waiting !== 0) notes.append(chip(waiting == null ? "確認件数不明" : `確認 ${waiting}件`, "warn"));
    if (latest_at != null) notes.append(chip(`最終投稿 ${shortDate(latest_at)}`, "muted"));
    else if (message_count) notes.append(chip("投稿日時不明", "muted"));
  }
  const destination = hc.mode.includes(".") ? hcScreens.definition(hc.mode)?.label : "患者情報";
  const action = el("span", null, "patient-go", el("span", destination), icon("chevron"));
  button.append(label, numbers, notes, action);
  if (person.outlook?.length) button.append(patientOutlook(person.outlook, outlookUnreadable));
  button.onclick = () => {
    onChoose?.();
    const opening = id == null ? openRoomInfo(person)
      : ledgerPatientScreen() ? showHcPatient(id) : openPatient(id);
    $("patient-name").focus({preventScroll: true});
    return opening;
  };
  return button;
}
function directoryActions(compact = false) {
  const add = el("button", "＋ 患者を登録", compact ? "sidebar-more" : "button button-primary");
  const bulk = el("button", "MCSの対応付け", compact ? "sidebar-more" : "button");
  const board = el("button", "直近7日の変化", "button", {type: "button",
    onclick: () => setScreen("patients", {section: "board"})});
  if (!compact) for (const [button, symbol, short] of [[add, "plus", "登録"], [bulk, "link", "対応付け"], [board, "visits", "7日間"]]) {
    const label = button === add ? "患者を登録" : button.textContent;
    button.setAttribute("aria-label", label);
    button.replaceChildren(icon(symbol), el("span", label, "long-action"), el("span", short, "short-action"));
  }
  add.type = bulk.type = "button";
  add.onclick = () => openNewHcPatient();
  bulk.onclick = () => setScreen("patients", {section: "links"});
  return compact ? [add, bulk] : [board, bulk, add];
}
const LEDGER_SEARCH_LIMIT = 100;
const DIRECTORY_CHUNK = 48;
// Keep the first paint small. Between frames, use spare time for more than one
// chunk so returning to a patient near the end doesn't cost one frame per chunk.
function continuePatientRows(next) {
  function resume(deadline) {
    const until = batchNow() + 6;
    // The browser measures variable-height rows after this callback. Bound
    // that work too, even when building the elements themselves is fast.
    let batches = 0;
    do {
      if (!next()) return;
    } while (++batches < 4 && batchNow() < until && (!deadline || deadline.timeRemaining() > 2));
    continuePatientRows(next);
  }
  if (typeof requestIdleCallback === "function") requestIdleCallback(resume, {timeout: 150});
  else setTimeout(resume, 16);
}
function patientDirectoryIndex(rows, unified) {
  // Only names and IDs already visible in this directory, never a hidden link.
  return rows.map(person => {
    const kind = directoryState(person);
    const ids = person.patient_id == null ? [] : [String(person.patient_id)];
    const names = person.name_is_id ? [] : [directoryKey(person.name + " " + (person.kana || ""))];
    if (unified && (kind === "both" || kind === "mcs") && visibleChannel(person)) {
      ids.push(...channelIds(person).map(String));
      for (const alias of person.mcs_names || []) names.push(directoryKey(alias));
    }
    return {person, ids, names};
  });
}
function directoryReader(source = state.generation) {
  const current = careScopeGuard();
  return () => current() && source === state.generation && !pendingSnapshotGeneration;
}
// Keep the existing search on a trip into a patient record. A return to the full
// directory still refreshes the data. No name or search term goes into the URL.
function patientListTransition(screen, options) {
  if (screen !== "patients" || hc.mode !== "patients" || !hc.enabled || options.invalidTarget || closingSession) return {};
  const directory = $("patients").querySelector(".directory-feedback")?.directory;
  if (!directory?.unified || !directory.current() || !directory.canReturn()) return {};
  const position = {filter: directory.filter(), indexed: directory.indexed};
  if (options.openRoom || options.openInfo || options.fromPatient || options.section === "board") {
    // A new operator's explicit choice can retain the filter, never the previous operator's rows.
    if (!directory.sameReader()) return {position};
    return {keep: !$("patients").getAttribute("aria-busy") && directory.matches($("patient-search").value.trim())};
  }
  if (options.patient != null || options.project != null || options.section || options.newPatient || options.item) return {};
  return {position: {...position, patient: hc.patient, project: hc.patient == null ? hc.infoProject : state.project}};
}
function returnToDirectoryRow(target) {
  if (!target || !document.body.dataset.directory || !canFocusCareReturn()) return;
  shell.fitReadingArea?.();
  target.focus({preventScroll: true});
  target.scrollIntoView({block: patientRowBlock(target, "center"), inline: "nearest"});
}
function previousDirectoryEntry(rows, position) {
  const matches = rows.filter(person => person.patient_id === position.patient &&
    (position.project == null || person.project_id === position.project && visibleChannel(person) &&
      ["both", "mcs"].includes(directoryState(person))));
  return matches.length === 1 ? matches[0] : null;
}
function directoryReturnNote(position, clearFilter) {
  const label = position.patient == null ? "先ほどのMCSの部屋" : "先ほどの患者";
  const message = clearFilter ? `「${DIRECTORY_STATES[position.filter]}」には${label}が含まれません。` :
    label + "をこの一覧で確認できません。検索条件と表示範囲を確認してください。";
  const note = el("div", null, "directory-return", {id: "directory-return"}, el("p", message, "state-note", {role: "status"}));
  if (clearFilter) note.append(el("button", "連携状態を「すべて」にして移動", "button", {type: "button", onclick: clearFilter}));
  return note;
}
function renderHcPatients(loaded, unified, query, {typed = query, selected = "all", position = null, outlookUnreadable = false} = {}) {
  const filters = $("directory-filter"), count = $("directory-count");
  const pick = el("select"); pick.setAttribute("aria-label", "連携状態で絞り込み");
  const scope = hc.scopeResolved, user = hc.user, groups = new Map(), controls = [];
  const source = state.generation, loadedFor = directoryReader(source);
  // The operator may have been chosen after the directory loaded. Bind the trip to the actual click.
  let chosenBy = loadedFor;
  const choose = () => {chosenBy = directoryReader(source);};
  const index = query ? null : patientDirectoryIndex(loaded, unified);
  let rows = loaded, text = query, confirmed = Boolean(query), partialId = partialPatientId(query);
  function groupRows() {
    groups.clear();
    groups.set("all", rows);
    for (const person of rows) {
      const key = directoryState(person);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(person);
    }
  }
  groupRows();
  const entry = person => patientChoice(person, unified, choose, outlookUnreadable);
  const empty = el("div", null, "empty directory-feedback");
  const current = () => directory.request === hc.request && scope === hc.scopeResolved && user === hc.user &&
    !closingSession && empty.isConnected;
  const directory = {request: hc.request, preview, confirm, current, unified, indexed: !!index, filter: () => pick.value || "all",
    sameReader: loadedFor, canReturn: () => chosenBy(),
    matches: value => value === text && partialId === partialPatientId(value)};
  empty.directory = directory;
  const reset = clearPatientSearch(() => preview(""));
  const mounted = [];
  let shown = [], generation = 0;
  function updateCount(which) {
    const prefix = which === "all" ? "" : DIRECTORY_STATES[which] + "　";
    const label = confirmed ? "検索結果　" : text ? "一覧内　" : "";
    const people = groups.get(which) || [], visible = people.length, sort = $("patient-sort").value;
    // Those without the date of this order stand at the end. Say how many, so a date is not taken for everyone's.
    // A failed read is not a missing date: without every module's answer there is no such number.
    const undated = !unified ? 0 : sort === "outlook" ? outlookUnreadable ? 0 : people.filter(person => !person.outlook?.some(row => !row.recorded)).length
      : sort === "next_visit" ? people.filter(person => !person.next_visit).length : 0;
    count.classList.toggle("has-undated", undated > 0);
    count.textContent = `${label}${prefix}${visible}人${undated ? `（日付なし ${undated}人）` : ""}`;
    $("patient-count").textContent = String(visible);
  }
  // A submit still checks the live directory. Keep the current index and focus only
  // when the entire answer (including links and visits) matches the preview in order.
  function confirm(value, result, unreadable) {
    // A constrained scope can lose members outside the submitted result.
    if (!index || !current() || unreadable !== outlookUnreadable || hc.scope !== "all" || !directory.sameReader() ||
        !directory.matches(value) || result.length !== rows.length || JSON.stringify(result) !== JSON.stringify(rows)) return false;
    confirmed = true;
    updateCount(directory.filter());
    return true;
  }
  const canResume = () => document.body.dataset.directory && directory.sameReader() &&
    directory.matches($("patient-search").value.trim());
  const show = (which, locate = false) => {
    if (!current()) return;
    dismissDirectoryReturn();
    for (const filter of filters.querySelectorAll("button")) filter.setAttribute("aria-pressed", String(filter.dataset.link === which));
    pick.value = which;
    filters.dataset.filtered = String(which !== "all");
    const matches = groups.get(which) || [];
    const visible = matches.length, turn = ++generation;
    const resume = (turn === 1 || locate) && (position?.patient != null || position?.project != null) &&
      canResume() && canFocusCareReturn();
    const previous = resume && previousDirectoryEntry(rows, position);
    const excluded = previous && which !== "all" && directoryState(previous) !== which;
    let keep = 0;
    while (keep < mounted.length && shown[keep] === matches[keep]) ++keep;
    while (mounted.length > keep) mounted.pop().remove();
    shown = matches;
    $("patients").scrollTop = 0;
    // Make the first screen interactive now. Prepare the rest between interactions, with
    // no more server requests. A filter, search, sign-out or screen change supersedes this pass.
    function next() {
      if (turn !== generation || !current()) return;
      const people = matches.slice(mounted.length, mounted.length + DIRECTORY_CHUNK);
      const items = people.map(entry);
      empty.before(...items);
      mounted.push(...items);
      if (turn === 1 && !document.body.dataset.directory && document.body.classList.contains("list-open") &&
          items.some(item => item.getAttribute("aria-current") === "page") && !$("patients").scrollTop) {
        revealSidebarPatient();
      }
      if (previous && !excluded) {
        const row = people.indexOf(previous);
        if (row >= 0 && canResume()) returnToDirectoryRow(items[row]);
      }
      return mounted.length < visible;
    }
    if (mounted.length < visible && next()) continuePatientRows(next);
    updateCount(which);
    if (resume && (excluded || !previous && visible)) {
      const locatePrevious = () => {
        if (!current() || turn !== generation || !canResume()) return;
        $("patient-name").focus({preventScroll: true});
        scroller().scrollTop = 0;
        show("all", true);
      };
      $("patients").prepend(directoryReturnNote(position, excluded ? locatePrevious : null));
    }
    empty.hidden = visible > 0;
    if (!visible) {
      if (which !== "all" && rows.length) {
        const include = el("button", `連携状態を問わず表示（${rows.length}人）`, "button", {type: "button"});
        include.onclick = () => {
          if (!current() || turn !== generation) return;
          show("all");
          mounted[0]?.focus();
        };
        empty.replaceChildren(el("p", `「${DIRECTORY_STATES[which]}」に該当する患者はいません。`), include);
      } else empty.replaceChildren(...patientNoResults(text, unified ? "unified" : "hc", partialId));
      if (text) empty.append(reset);
    } else if (empty.firstChild) empty.replaceChildren();
    if (!locate) revealDirectorySearch(turn > 1);
  };
  // The callback belongs to these rows. Replacing the list also discards the index.
  function preview(value) {
    if (directory.matches(value) || !current()) return;
    // A submitted search may only contain a subset. On the next edit get the scoped directory once.
    if (!index) return loadHcPatients({searchMode: "input"});
    confirmed = false;
    text = value;
    partialId = partialPatientId(value);
    const terms = text.split(/\s+/).filter(Boolean).map(directoryKey);
    rows = terms.length ? index.filter(({names, ids}) =>
      terms.every(term => names.some(name => name.includes(term)) || (partialId ? ids.some(id => id.includes(term)) : ids.includes(term)))
    ).map(item => item.person) : loaded;
    groupRows();
    for (const {key, badge, option, label} of controls) {
      const n = groups.get(key)?.length || 0;
      badge.textContent = String(n);
      option.textContent = `${label} ${n}人`;
    }
    show(directory.filter());
  }
  filters.replaceChildren();
  for (const [key, label] of [["all", "すべて"], ...Object.entries(DIRECTORY_STATES)]) {
    const n = groups.get(key)?.length || 0;
    const keep = selected !== "all" && (key === "all" || key === selected);
    if (!keep && (!n || (key !== "all" && n === rows.length))) continue;
    const badge = el("span", String(n)), filter = el("button", label, "directory-choice", badge);
    filter.type = "button"; filter.dataset.link = key;
    filter.onclick = () => show(key);
    filters.append(filter);
    const short = key === "outside" ? "範囲外" : label, option = new Option(`${short} ${n}人`, key);
    controls.push({key, badge, option, label: short});
    pick.append(option);
  }
  if (filters.children.length < 2) filters.replaceChildren();
  else {pick.onchange = () => show(pick.value); filters.append(pick);}
  $("patients").replaceChildren(empty, ...directoryActions(true));
  pick.value = selected;
  if (typed !== query) preview(typed);
  else show(selected);
}
// Each caller chooses its own search terms. A form on an open patient
// must never inherit a filter entered in the sidebar.
async function readPatientRows({unified = false, q = "", partialId = false, onImport = null, onMcsUnavailable = null,
  onOutlookUnavailable = null, filters = null} = {}) {
  const params = unified ? {q} : {q, directory: "1"};
  if (unified && filters) {
    if (filters.sort !== "name") params.sort = filters.sort;
    if (filters.filter) params.filter = filters.filter;
    if (filters.station) params.station = filters.station;
  }
  if (partialId) params.partial_id = 1;
  const data = await api(unified ? "people" : "hc/patients", scopeParams(params));
  if (!Array.isArray(data?.items)) throw new Error("患者一覧の応答を読み取れませんでした。");
  if (!unified) {
    onMcsUnavailable?.(data.mcs_unavailable === true);
    return scopedRows(data.items, "patient");
  }
  onImport?.(data.patient_import);
  onOutlookUnavailable?.(data.outlook_unavailable || []);
  // A shared MCS room may include patients outside the selected unit.
  return data.items.filter(row => row.patient_id != null ? scopeAllowsPatient(row.patient_id) : scopeAllowsProject(row.project_id));
}
async function loadHcPatients({searchMode, position = null} = {}) {
  shell.loadDirectory = null;
  const unified = hc.enabled && hc.mode === "patients";
  const returning = position && directoryReader();
  const search = $("patient-search"), initial = search.value.trim(), initialPartial = partialPatientId(initial);
  // Returning to an indexed directory refreshes that same scoped list once.
  // Apply the current text locally instead of needing a second GET on the next edit.
  const q = searchMode === "input" || position?.indexed ? "" : initial;
  const partialId = partialPatientId(q);
  const queryChanged = () => search.value.trim() !== q || partialPatientId(q) !== partialId;
  const active = searchMode && $("patients").querySelector(".directory-feedback")?.directory;
  const directory = active?.unified === unified && active.current() ? active : null;
  // Keep matching rows on screen during an explicit submit. Other reads discard them immediately.
  const confirming = searchMode === "submit" && q && directory?.matches(q);
  const request = ++hc.request;
  clearSearchError(search);
  if (confirming) directory.request = request;
  else {
    $("patients").replaceChildren(el("p", "患者一覧を読み込んでいます。", "empty is-loading", {role: "status"}));
    $("patient-count").textContent = "";
    $("directory-filter").replaceChildren();
    $("directory-count").classList.remove("has-undated");
  }
  $("patients").setAttribute("aria-busy", "true");
  $("directory-count").textContent = confirming ? "検索中…" : "読み込み中…";
  $("more-patients").hidden = true;
  try {
    // Switching from MCS or the combined list changes maxlength without
    // changing the text already in the field. Never submit a shortened name.
    if (!unified && [...q].length > LEDGER_SEARCH_LIMIT) {
      hc.patients = [];
      $("directory-count").textContent = "";
      const hint = el("p", `患者情報の検索語は${LEDGER_SEARCH_LIMIT}字以内にしてください。`,
        "", {id: "patient-query-error", role: "alert"});
      search.setAttribute("aria-invalid", "true");
      search.setAttribute("aria-describedby", hint.id);
      $("patients").replaceChildren(el("div", null, "empty", hint, clearPatientSearch(loadHcPatients)), ...directoryActions(true));
      return false;
    }
    let imported, mcsUnavailable = false, undated = [];
    const reading = readPatientRows({unified, q, partialId, filters: unified ? patientFilters() : null,
      onImport: status => {imported = status;}, onMcsUnavailable: flag => {mcsUnavailable = flag;},
      onOutlookUnavailable: labels => {undated = labels;}});
    if (unified) hc.peopleRead = reading;
    const rows = await reading;
    if (request !== hc.request) return;
    const typed = search.value.trim();
    if (q && queryChanged()) return confirming ? false : loadHcPatients({searchMode: "input"});
    if (!confirming || imported?.state === "unavailable" || imported?.deferred || !directory.confirm(q, rows, undated.length > 0)) {
      if (unified) hc.people = rows;
      else hc.patients = rows;
      const resume = returning?.() ? position : null;
      const unchanged = typed === initial && partialPatientId(typed) === initialPartial;
      renderHcPatients(rows, unified, q, {typed, selected: directory?.filter() || resume?.filter,
        position: unchanged ? resume : null, outlookUnreadable: undated.length > 0});
    }
    $("patients").querySelector(".directory-import")?.remove();
    $("patients").querySelector(".directory-mcs-state")?.remove();
    $("patients").querySelector(".directory-outlook-state")?.remove();
    if (undated.length) {
      $("patients").prepend(el("p", `${undated.join("・")}の見込み日を確認できないため、一部を表示していません。`, "state-note directory-outlook-state", {role: "status"}));
    }
    if (mcsUnavailable) {
      $("patients").prepend(el("p", "MCSの部屋を確認できないため、連携の状態は台帳の記録だけをもとに表示しています。", "state-note directory-mcs-state", {role: "status"}));
    }
    if (imported?.state === "unavailable") {
      $("patients").prepend(el("p", "MCSからの患者登録を確認できません。自動で再試行します。", "state-note directory-import", {role: "status"}));
    } else if (imported?.deferred && hc.scope === "all" && !q) {
      $("patients").prepend(el("p", `MCSからの自動登録を${imported.deferred}件保留しています。カルテID、氏名、対応付けを確認してください。`, "state-note directory-import", {role: "status"}));
    }
    return true;
  } catch (error) {
    if (request !== hc.request) return;
    if (confirming && directory.current() && (queryChanged() || !directory.matches(q))) return false;
    if (unified) hc.people = [];
    else hc.patients = [];
    $("directory-filter").replaceChildren();
    $("patient-count").textContent = ""; $("directory-count").textContent = "";
    $("patients").replaceChildren(readProblem("患者一覧を読み込めませんでした。", error, loadHcPatients), ...directoryActions(true));
    return false;
  } finally {
    if (request === hc.request) {
      hc.peopleRead = null;
      $("patients").removeAttribute("aria-busy");
    }
  }
}
// Other modules use a care-board-only picker. The patient screen always uses the shared directory.
const ledgerPatients = () => hc.enabled && hc.mode === "patients"
  ? hc.people.filter(person => person.patient_id != null) : hc.patients;
// The open chart and the latest sidebar search can name different people.
function ledgerPatient(id) {
  if (!scopeAllowsPatient(id)) return null;
  if (hc.patient === id && hc.patientIdentity?.patient_id === id) return hc.patientIdentity;
  return ledgerPatients().find(row => row.patient_id === id);
}
// A room and a patient record share a sidebar but have different detail controls.
const ledgerPatientScreen = () => hc.mode.includes(".") || (hc.mode === "patients" && hc.patientView !== "mcs");
function openNewHcPatient() {
  if (ledgerPatientScreen()) return showHcPatient(null);
  return setScreen("patients", {newPatient: true});
}
// Module screens can open their own chart tab. The patient directory still opens the sheet.
function defaultPatientTab() {
  return modulePatientTabs().find(([key]) => key === hc.mode)?.[0] || "sheet";
}
function patientScopeDenied(error) {
  return ["bad_scope", "project_not_allowed"].includes(error?.code);
}
function invalidatePatient() {
  closePrintSheet();
  hcViewReads.cancel();
  hc.patientIdentity = hc.patientSection = hc.infoProject = hc.notice = hc.chartOrigin = hc.previsitPlace = null;
  stopPatientReads();
  hc.patient = null; closeDetail(); markPatient(null);
  shell.heading("患者を確認できません");
  const open = el("button", "患者の一覧を開く", "button hc-phone-only");
  open.type = "button"; open.onclick = () => shell.openList(true, open);
  hcMain(readProblem("表示範囲を確認し、一覧から患者を選び直してください。"), open);
}
function showHcPatient(patientId, tab = defaultPatientTab(), section = "", onShown = null, answer = null, workTarget = null) {
  if (hasEditors(hc.page)) return leaveEditors(hc.page, () => showHcPatient(patientId, tab, section, onShown, null, workTarget));
  const current = hcScreen();
  // Keep the selection within this patient's tabs, outside the URL and other charts.
  if (workTarget?.patient === patientId && workTarget.current()) current.workTarget = workTarget;
  if (patientId !== hc.patient) hc.chartOrigin = null;
  keepPrevisitPlace(patientId);
  if (tab === "visits" && !section) {
    const origin = patientChartOrigin(patientId);
    const target = current.workTarget;
    if (target?.visit) {
      section = {visit: target.visit, date: target.back?.date || target.date, created: target.back?.created ?? target.created};
    } else if (!target && origin?.workVisit) {
      section = {visit: origin.visitId, date: origin.date, created: origin.created};
    }
  }
  if (patientId == null || patientId !== hc.patient || tab === "profile" && hc.notice?.tone === "done") hc.notice = null;
  if (patientId != null && (!Number.isSafeInteger(patientId) || patientId <= 0 || !scopeAllowsPatient(patientId))) {
    return invalidatePatient();
  }
  // Other tabs may use room links for actions on a post, even without opening the drawer.
  if (tab !== "edit") shell.loadDirectory?.();
  if (patientId == null) stopPatientReads();
  else startPatientReads({defer: patientId !== hc.patient});
  hc.patient = patientId; hc.patientSection = null; hc.infoProject = null; closeDetail(); markPatient(patientId);
  if (tab !== "visits" || hc.calendarMonth?.patient !== patientId) hc.calendarMonth = null;
  scroller().scrollTop = 0;
  if (ledgerPatientScreen()) writeScreenHash();
  if (patientId == null) return newPatient(current);
  if (tab === "profile" && (hc.readOnly || !hc.enabled)) tab = "sheet";
  // Keep navigation usable on the same chart. Drop the old content and all
  // actions tied to a particular response, even when the tab strip survives.
  const listed = ledgerPatients().find(row => row.patient_id === patientId);
  const strip = $("heading-actions").firstElementChild;
  const keep = strip?.selectPatientTab?.(patientId, tab);
  if (keep) strip.patientTurn = current;
  const name = keep ? $("patient-name").textContent : listed?.name || "患者";
  shell.heading(name, keep ? $("patient-meta").textContent : "患者情報", [], keep ? [strip] : [], `患者ID ${patientId}`);
  hcMain(el("p", "読込中…", "empty is-loading", {role: "status"}));
  const follow = section && (tab === "edit" || tab === "sheet") && watchActionFocus(document.activeElement, {reading: true});
  const requested = state.generation;
  return drawPatient(patientId, tab, current, section, listed, Boolean(answer), answer).catch(error => {
    if (!current()) return;
    if (patientScopeDenied(error)) return invalidatePatient();
    if (!hc.patientIdentity) {
      const retained = patientTabs(patientId, tab);
      retained.patientTurn = current;
      shell.heading(listed?.name || "患者", "患者情報", [], [retained], `患者ID ${patientId}`);
    }
    // Retrying just this tab would reject the same snapshot again. A server refusal or a late reply can still be retried.
    if (tab === "timeline" && requested && requested === state.generation &&
        error?.code === "cursor_scope_or_generation_changed" && error.status == null) {
      hcMain(readProblem("MCSの投稿を読み込めませんでした。画面上部の丸い矢印（「更新」または「更新あり」）を押し、同じ患者の「MCS投稿」を開き直してください。"));
      return;
    }
    const subject = tab === "timeline" ? "MCSの投稿" : "患者情報";
    hcMain(readProblem(`${subject}を読み込めませんでした。`, null,
      () => current() && openPatientTab(patientId, tab, section, current.workTarget)));
  }).then(() => {
    if (follow && !follow() || !current() || hc.patient !== patientId) return;
    if (tab === "edit" && section) focusRegisterSection(hc.page?.querySelector(`[data-register-section="${section}"]`));
    onShown?.(tab);
  });
}
function modulePatientTabs() {
  const enabled = name => hc.meta.modules?.some(module => module.name === name);
  return Object.entries(hc.modules)
    .filter(([name]) => enabled(name))
    .map(([, view]) => view.patientTab)
    .filter(tab => tab?.key && tab?.label && tab?.render)
    .map(tab => [tab.key, tab.label, tab.render])
    .filter(([key]) => !["timeline", "sheet", "visits", "edit"].includes(key));
}
function openPatientTab(patientId, tab, section = "", workTarget = null) {
  return showHcPatient(patientId, tab, section, focusPatientTab, null, workTarget);
}
function focusPatientTab(tab) {
  const active = $("heading-actions").querySelector(".tab[aria-selected=true]");
  if (document.activeElement !== document.body && document.activeElement !== active) return;
  const retry = hc.page?.querySelector(":scope > .read-problem > button");
  const target = retry || (tab === "profile" ? hc.page?.querySelector(".tab[aria-selected=true]") : active);
  if (!target) return;
  // On a short screen the tabs can scroll away when the latest post opens.
  const last = tab === "timeline" && $("timeline").lastElementChild;
  if (last && target.getBoundingClientRect?.().bottom <= 0) return focusPostStart(last);
  target.focus({preventScroll: true});
  if (retry || !$("page-sub").classList.contains("pinned")) {
    target.scrollIntoView({block: "nearest", inline: "nearest"});
  }
}
function patientTabs(patientId, tab, projectId = null) {
  const modules = modulePatientTabs().map(([key, label]) => [key, label]);
  const items = [
    ...modules.filter(([key]) => key === hc.mode),
    ["sheet", "患者情報"],
    ...(projectId || tab === "timeline" ? [["timeline", "MCS投稿"]] : []),
    ["visits", "訪問・業務"], ["edit", "登録内容"],
    ...modules.filter(([key]) => key !== hc.mode),
  ];
  const existing = $("heading-actions").firstElementChild;
  if (existing?.selectPatientTab?.(patientId, tab, items)) return existing;
  const strip = tabs(items, tab, key => {
    if (key === tab) return;
    const turn = strip.patientTurn;
    const work = turn?.() && turn.workTarget;
    return openPatientTab(patientId, key, "", work ? {...work, section: ""} : null);
  }, {label: "患者情報の切り替え"});
  const {mode, scopeResolved, user, actor} = hc, generation = state.generation;
  strip.selectPatientTab = (id, next, choices) => {
    if (id !== patientId || mode !== hc.mode || scopeResolved !== hc.scopeResolved || user !== hc.user ||
        actor !== hc.actor || generation !== state.generation || closingSession || !items.some(([key]) => key === next)) return false;
    // A newly verified room or a change in available modules can change the
    // tab set. Never preserve a link that the current response no longer offers.
    if (choices && (items.length !== choices.length ||
        items.some(([key, label], i) => key !== choices[i][0] || label !== choices[i][1]))) return false;
    if (tab !== next) {
      tab = next;
      items.forEach(([key], i) => {
        const button = strip.children[i];
        button.setAttribute("aria-selected", String(key === tab));
        button.tabIndex = key === tab ? 0 : -1;
      });
    }
    return true;
  };
  strip.classList.add("patient-tabs");
  strip.addEventListener("focusin", event => revealTab(strip, event.target, 8));
  return strip;
}
function patientHeading(patient, tab, projectId = null) {
  // Prescription history reads the same cautions and version as this patient's heading.
  const {patient_id, name, version, caution_note, allergies_digest} = patient;
  hc.patientIdentity = {patient_id, name, version, caution_note, allergies_digest};
  const years = patient.birth_date ? age(patient.birth_date) : null;
  const meta = [patient.kana, patient.birth_date && `${patient.birth_date}生${years == null ? "" : `（${years}歳）`}`].filter(Boolean).join(" · ");
  if (tab === "profile") {
    const back = el("button", null, "button", {type: "button", onclick: () => openPatientTab(patient.patient_id, "sheet")},
      icon("close"), el("span", "患者情報へ戻る"));
    shell.heading(patient.name, meta, [], [el("h2", "患者情報を編集", "profile-heading"), back], `患者ID ${patient.patient_id}`);
    shell.fitReadingArea?.();
    return;
  }
  const chips = patient.status !== "active" && PATIENT_STATUS[patient.status] ? [chip(PATIENT_STATUS[patient.status], "muted")] : [];
  chips.push(...facilityReturnAction(patient.patient_id));
  const origin = patientChartOrigin(patient_id);
  if (origin) {
    const current = () => patientChartOrigin(patient_id) === origin;
    const visit = origin.screen === "visits";
    chips.push(restrictToActor(el("button", visit ? "訪問予定に戻る" : origin.noticeId ? "お知らせに戻る" : "今日に戻る",
      visit ? "button schedule-return" : "button notice-return", {
      type: "button", onclick: () => current() && setScreen(origin.screen),
    }), current));
  }
  const actions = [];
  if (tab !== "sheet" && typeof patientComposeAction === "function" && hc.enabled && !hc.readOnly) {
    for (const task of [false, true]) actions.push(restrictToActor(patientComposeAction(task, patient), notifEnabled));
  }
  if (actions.length || tab === "timeline") {
    const menu = boardTools("患者の操作", ...actions);
    menu.classList.add("patient-commands");
    const toggle = menu.querySelector("summary");
    toggle.title = "患者の操作";
    toggle.replaceChildren(icon("more"), el("span", "患者の操作", "sr-only"));
    chips.push(menu);
  }
  shell.heading(patient.name, meta, chips, [patientTabs(patient.patient_id, tab, projectId)], `患者ID ${patient.patient_id}`);
  if (tab === "sheet" && hc.enabled && !hc.readOnly) {
    const edit = $("patient-edit");
    edit.hidden = false;
    edit.title = "患者情報を編集";
    edit.onclick = () => openPatientTab(patient.patient_id, "profile");
  }
  shell.fitReadingArea?.();
}
// Every detail read, including a later page of replies or attachments, rechecks the ledger link.
async function readLinkedPost(room, patientId, linked, read, kind, {project, message, cursor, section, page}, signal) {
  const part = kind === "panel" ? section : kind;
  if (!linked(room) || !channelIds(room).includes(project)) throw new Error("患者の部屋を確認できません。");
  const result = await read("hc/sheet-post", {project, message, part, cursor, page}, signal);
  if (result.patient_id !== patientId || !linked(result.mcs) || result.data?.project_id !== project) {
    throw Object.assign(new Error("患者と投稿元を照合できませんでした。"), {code: "patient_link_changed"});
  }
  return result.data;
}
function showPatientTimeline(patientId, room, current, first) {
  hcMain();
  const linked = channel => current() && hc.patient === patientId && sameChannel(channel, room) &&
    channelIds(room).every(scopeAllowsProject);
  const action = (target, label) => el("button", label, "button", {type: "button",
    onclick: () => linked(room) && openPatientRoom(patientId, room, target).catch(fail)});
  $("patient-chips").querySelector(".board-tools-content").prepend(action("context", "患者背景"), action("search", "投稿を検索"));
  if (room.kind === "facility_group") $("patient-chips").prepend(chip("施設で共有する部屋", "warn"));
  async function readLinked(kind, params, signal) {
    try {
      return await patientApi(kind, scopeParams({patient: patientId, ...params}), signal);
    } catch (error) {
      if (current() && !signal?.aborted && patientScopeDenied(error)) invalidatePatient();
      throw error;
    }
  }
  async function readPage(cursor) {
    if (!cursor) return first;
    const data = await readLinked("hc/sheet-timeline", {project: room.project_id, cursor});
    if (!current()) return null;
    if (data.patient?.patient_id !== patientId) return invalidatePatient();
    if (linked(data.mcs)) return data.timeline;
    showNotice("MCSとの紐付けを確認できないため、患者情報に戻りました。");
    await openPatientTab(patientId, "sheet");
    return null;
  }
  const readPost = (...args) => readLinkedPost(room, patientId, linked, readLinked, ...args);
  return loadTimeline({room, patient: patientId, current, readPage, readPost});
}
// Draws one patient within the screen turn `current`; a failed read throws so the caller decides how to say so.
// `answer` is the whole sheet when the caller has read it already.
async function drawPatient(patientId, tab, current, section = "", listed = null, fullSheet = false, answer = null) {
  const params = {patient: patientId};
  // A dated visit opens its own day. Only the unfiltered history can reuse the bundled page.
  if (tab === "edit") {
    params.register = "1";
    const work = current.workTarget;
    if (work?.patient === patientId && work.section && work.current() &&
        hc.meta.modules?.some(({name}) => hc.modules[name]?.registerWork?.includes(work.section))) {
      params.register_focus = "work";
    }
    if (hc.meta.modules?.some(({name}) => hc.modules[name]?.registerProfile)) params.profile = "1";
  } else if (tab === "profile" || tab === "visits" && !patientVisitTarget(section)) params[tab] = "1";
  if (hc.actor != null && (tab === "sheet" || params.register || params.visits)) params.actor = hc.actor;
  const primary = answer || (tab === "timeline" ? patientApi("hc/sheet-timeline", scopeParams(params))
    : tab === "sheet" ? patientApi("hc/sheet", scopeParams(fullSheet ? params : {...params, part: "overview"}))
    : patientApi("hc/patient", params));
  // Only the selected patient's known room. A long MCS history must never block the basic sheet.
  const pending = tab === "sheet" && listed?.project_id && scopeAllowsProject(listed.project_id)
    ? {project: listed.project_id, result: readSheetBrief(patientId, listed.project_id)} : null;
  const [data, schema] = await Promise.all([
    primary,
    tab === "profile" ? loadProfileFields() : null,
  ]);
  if (current()) return drawPatientData(data, {patientId, tab, current, section, schema, pending, fullSheet});
}
async function drawPatientData(data, {patientId, tab, current, section = "", schema = null, pending = null, fullSheet = false}) {
  if (data.patient?.patient_id !== patientId) return invalidatePatient();
  if (data.clinical_restricted) {
    if (tab === "sheet") return drawPatient(patientId, "edit", current);
    if (data.mcs?.out_of_scope || !data.patient.name) return invalidatePatient();
    hc.patientIdentity = null;
    shell.heading(data.patient.name, "MCS の対応付け", [], [], `患者ID ${patientId}`);
    hcMain(relationshipSection("MCS の患者", data, current, mcsLink, {linked: true}));
    return;
  }
  const ids = channelIds(data.mcs);
  const room = ids.length && ids.every(scopeAllowsProject) ? data.mcs : null;
  if (tab === "profile" && !profileMatches(data.patient, schema)) throw new Error("患者情報を照合できませんでした。");
  if (tab === "timeline" && !room) return drawPatient(patientId, "sheet", current);
  patientHeading(data.patient, tab, room?.project_id);
  const strip = $("heading-actions").firstElementChild;
  if (strip?.selectPatientTab) strip.patientTurn = current;
  if (tab === "timeline") return showPatientTimeline(patientId, room, current, data.timeline);
  if (tab === "sheet") return drawSheet(data, current, pending, fullSheet);
  const moduleTab = modulePatientTabs().find(([key]) => key === tab)?.[2];
  const content = tab === "profile" ? patientEditor(data.patient, schema, current, section)
       : tab === "visits" ? patientVisitSection(data.patient, current, "訪問・業務", registerReader(data.register), section, true).card
       : moduleTab ? await moduleTab(patientId, current, data) : registerView(patientId, data, current);
  if (!current()) return;
  hcMain(content);
  hc.page.reloadForActor = () => showHcPatient(patientId, tab, section);
}
async function newPatient(current) {
  shell.heading("新しい患者", "患者情報");
  hcMain(el("p", "読込中…", "empty is-loading", {role: "status"}));
  const schema = await loadProfileFields().catch(() => null);
  if (!current()) return;
  if (!schema) {
    hcMain(readProblem("登録項目を読み込めませんでした。", null, () => showHcPatient(null)));
    return;
  }
  hcMain(patientEditor(null, schema, current));
  hc.page.reloadForActor = () => showHcPatient(null);
}

// CSV comes back as bytes to download; the print list comes back as rows the page lays out itself (no server-built page).
async function hcOutput(body) {
  const {ok, unknown, reply} = await csrfPostRaw("api/hc/output", {...body, actor: hc.actor}, hc.csrf);
  if (unknown) throw new Error(OUTPUT_UNKNOWN);
  if (!ok) {
    if (reply.status === 413) throw Object.assign(new Error("出力の上限を超えています。"), {code: "payload_too_large"});
    const data = await reply.json().catch(() => ({}));
    const error = new Error(HC_ERRORS[data.error] || OUTPUT_FAILED); error.fields = data.fields || []; error.code = data.error;
    throw error;
  }
  return {blob: await reply.blob(), disposition: reply.headers.get("Content-Disposition") || ""};
}
function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob), link = el("a");
  link.href = url; link.download = filename; document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
// Lists and monthly reports start printing immediately. An issued document opens for review first.
function showPrintSheet(label, trigger, ...parts) {
  if (showPrintPreview(label, trigger, ...parts)) window.print();
}
function showPrintPreview(label, trigger, ...parts) {
  if (hc.printSheet) return;
  if (!concealPrintAddress()) {
    showNotice("アドレスを隠せなかったため印刷を中止しました。発行記録は取り消されません。");
    return;
  }
  const sheet = el("section", null, "print-sheet"), tools = el("div", null, "hc-inline print-tools");
  sheet.setAttribute("aria-label", label);
  sheet.dataset.keepSnapshot = "1";
  const again = el("button", "印刷する", "button button-primary"), close = el("button", "閉じる", "button");
  again.type = close.type = "button"; again.onclick = () => window.print();
  // A recorded output can outlive the permission to print it. Never reuse a successful check.
  sheet.requirePrintCheck = (check, failure = "この版の出力条件を確認できないため、印刷を中止しました。元の記録と共有範囲を確認してください。出力の記録は残ります。") => {
    sheet.dataset.printAllowed = "no";
    again.onclick = async () => {
      if (again.disabled || hc.printSheet !== sheet) return;
      again.disabled = true;
      let verified = false;
      try {verified = await check();} catch { /* A failed read cannot authorize printing. */ }
      if (hc.printSheet !== sheet || !sheet.isConnected) return;
      if (verified !== true) {
        sheet.shut();
        showNotice(failure);
        return;
      }
      sheet.dataset.printAllowed = "yes";
      try {window.print();} finally {
        sheet.dataset.printAllowed = "no";
        again.disabled = false;
      }
    };
  };
  const restore = () => close.focus();
  const escape = event => {
    if (sheet.dataset.printAllowed && (event.ctrlKey || event.metaKey) && event.key?.toLowerCase() === "p") {
      event.preventDefault();
      if (!event.repeat) again.click();
      return;
    }
    if (event.key !== "Escape" || event.isComposing || event.defaultPrevented) return;
    event.preventDefault(); close.click();
  };
  // A screen change shuts the sheet without the "close" event: whoever opened it must not redraw over the new screen.
  sheet.shut = ({navigating = false} = {}) => {
    document.removeEventListener("keydown", escape);
    window.removeEventListener?.("afterprint", restore);
    restorePrintAddress();
    setModal(sheet, false);
    sheet.remove(); hc.printSheet = null; document.body.classList.remove("printing");
    if (navigating) return;
    if (trigger?.isConnected) trigger.focus();
    sheet.dispatchEvent?.(new Event("close"));
  };
  close.onclick = () => sheet.shut();
  document.addEventListener("keydown", escape);
  window.addEventListener?.("afterprint", restore);
  tools.append(again, close);
  sheet.append(tools, ...parts);
  hc.printSheet = sheet; document.body.append(sheet); document.body.classList.add("printing");
  setModal(sheet, true); close.focus();
  return sheet;
}
// No paper outlives the screen beneath it: a later patient or scope must not inherit the earlier patient's sheet.
function closePrintSheet() {hc.printSheet?.shut({navigating: true});}
function printSheet(result, staffName, patientScope, trigger, empty = "この条件に該当する訪問はありません。") {
  const {table, body} = rowTable(result.columns, {label: result.title, className: "output-table"});
  for (const values of result.rows) {
    const row = el("tr"); row.setAttribute("role", "row");
    for (const [index, value] of values.entries()) {
      const cell = el("td", value || "—");
      cell.setAttribute("role", "cell"); cell.dataset.label = result.columns[index];
      row.append(cell);
    }
    body.append(row);
  }
  if (!result.rows.length) body.append(emptyRow(empty, result.columns.length));
  showPrintSheet("印刷用の一覧", trigger, el("h1", result.title),
    el("p", longDay(result.date), "print-head"),
    el("p", null, "print-selection", el("span", `患者の範囲　${patientScope}`), el("span", `担当　${staffName}`), el("b", `${result.count}件`)), table,
    el("p", "個人情報を含みます。印刷した紙は置き忘れず、使い終えたら回収・廃棄してください。", "hc-quiet"));
}
function patientFilter() {
  return hc.enabled && hc.scope !== "all" ? {patient_scope: hc.scope} : {};
}
function scopeLabel() {
  if (!hc.enabled || hc.scope === "all") return "全体";
  return [...$("hc-scope").options].find(option => option.value === hc.scope)?.textContent || "範囲を選択";
}
// ---------- Screen registry and hash navigation ----------
const hcScreens = {
  items: {},
  navGroups: new Map([
    ["care", ["訪問・在宅連携", "visits"]],
    ["office", ["事業所・配信・運用", "office"]],
  ]),
  register(key, definition) {
    if (this.items[key]) throw new Error(`duplicate screen: ${key}`);
    this.items[key] = {nav: true, available: () => true, listKind: "none", ...definition, key};
  },
  definition(key) {
    const definition = this.items[key];
    if (!definition) return null;
    try {return definition.available() ? definition : null;} catch {return null;}
  },
  visible() {
    return Object.values(this.items).filter(definition => definition.nav && this.definition(definition.key))
      .sort((a, b) => a.order - b.order || a.key.localeCompare(b.key));
  }
};
hcScreens.register("today", {label: "今日", order: 20, show: options => showToday(options), available: () => true, listKind: "none"});

async function openLinkedPatient(projectId, fromPatient = null) {
  if (fromPatient) {
    if (fromPatient.sourceProject === projectId) return openMcs(projectId, fromPatient);
    return openPatientRoom(fromPatient.patient, fromPatient.room);
  }
  if (!pendingSnapshotGeneration && hc.mode === "patients" && hc.patientView === "mcs" && scopeAllowsProject(projectId)) {
    const row = state.patients.find(patient => channelIds(patient).includes(projectId));
    if (row) return selectPatient(row);
  }
  return openMcs(projectId);
}

async function openLinkedMessage(projectId, messageId, fromPatient = null, hit = null) {
  const sameReader = postReadGuard();
  if (hasEditors(hc.page)) return leaveEditors(hc.page, () => sameReader() && openLinkedMessage(projectId, messageId, fromPatient, hit));
  const opening = openLinkedPatient(projectId, fromPatient);
  const request = state.patientRequest;
  await opening;
  if (request === state.patientRequest && sameReader()) return openPost(projectId, messageId, hit, null, false, fromPatient?.expandOriginal === true);
}

// One select of ``[value, label]`` pairs, the first entry chosen.
const pickList = pairs => {const select = el("select"); for (const [value, text] of pairs) {const option = el("option", text); option.value = String(value); select.append(option);} return select;};

hcScreens.register("patients", {label: "患者", order: 40, show: options => showPatientsScreen(options), available: () => true,
  listKind: () => hc.enabled ? "unified" : "mcs"});
hcScreens.register("facilities", {label: "施設", order: 60, navGroup: "care", show: ({facility} = {}) => showFacilities(facility), available: () => hc.enabled, listKind: "hc"});
hcScreens.register("visits", {label: "訪問", order: 50,
  show: options => showDay(options.date || hc.day || siteToday(), {period: options.period, searchTarget: options.searchTarget,
    visitTarget: options.checkTarget || options.todayTarget || options.chatVisitTarget, checkReturn: options.checkReturn, chartTarget: options.chartTarget}),
  available: () => hc.enabled, listKind: "hc"});
hcScreens.register("office", {label: "事業所", order: 80, navGroup: "office", show: showOffice, available: () => hc.enabled});

const LEGACY_MODE_MAP = {
  mcs: {screen: "patients", view: "mcs"}, pharmacy: {screen: "patients", view: "register"},
  day: {screen: "visits"}, staff: {screen: "office", section: "staff"}
};
function defaultScreenKey() {return hcScreens.definition("chats") ? "chats" : "patients";}
function screenListKind(definition) {
  return typeof definition.listKind === "function" ? definition.listKind() : definition.listKind;
}
function screenRequest(key, options = {}) {
  const legacy = LEGACY_MODE_MAP[key];
  if (legacy) options = {...legacy, ...options, screen: legacy.screen};
  const requested = options.screen || key;
  const definition = hcScreens.definition(requested);
  const screen = definition ? requested : defaultScreenKey();
  return {screen, options: {...options, screen}, definition: hcScreens.definition(screen)};
}
function currentScreenHash() {
  const params = new URLSearchParams();
  params.set("screen", hc.mode);
  if (hc.scope !== "all") params.set("scope", hc.scope);
  if (hc.mode === "patients") {
    if (hc.patientView !== "mcs" && hc.patient != null) {
      params.set("patient", String(hc.patient));
      // Only a month chosen on the calendar names its tab, so a reload shows the same months.
      if (hc.calendarMonth?.patient === hc.patient) {params.set("tab", "visits"); params.set("month", hc.calendarMonth.month);}
    }
    if (hc.patientSection) params.set("section", hc.patientSection);
    if (hc.patientSection === "info" && hc.infoProject != null) params.set("project", String(hc.infoProject));
    if (hc.patientView === "mcs" && state.project != null) {
      // A room reached through a patient shortcut or its information screen keeps that origin in
      // the link, so a reload verifies the room's association again instead of opening it on its own.
      if (hc.patient != null) params.set("patient", String(hc.patient));
      else if (hc.infoProject != null) {params.set("section", "info"); params.set("project", String(hc.infoProject));}
      else params.set("project", String(state.project));
    }
    const filter = $("patient-filter")?.value || "";
    const station = $("patient-station")?.value.trim() || "";
    if (filter) params.set("filter", filter);
    if (station) params.set("station", station);
  } else if (hc.mode === "visits") {
    params.set("date", hc.day || siteToday());
    writeVisitPeriod(params);
  } else if (hc.mode === "office") {
    params.set("section", hc.officeSection || "staff");
  } else if (hc.mode === "chats") {
    if (state.chatCols?.length) params.set("cols", state.chatCols.join(","));
  } else if (hc.mode === "collab" && typeof collabState !== "undefined") {
    params.set("section", collabState.tab || "notifications");
    if (collabState.focusId != null) params.set("id", String(collabState.focusId));
  } else if (hc.mode.includes(".") && hc.patient != null) {
    params.set("id", String(hc.patient));
  }
  return params;
}
function writeScreenHash(extra = {}) {
  const params = currentScreenHash();
  for (const [key, value] of Object.entries(extra)) {
    if (value == null) params.delete(key); else params.set(key, String(value));
  }
  writeHashParams(params);
}
function hashScreenRequest(params = hashParams()) {
  if (params.has("item")) {
    const item = /^#item=[0-9a-f]{32}$/.test(location.hash) ? params.get("item") : null;
    return screenRequest("patients", {view: "mcs", directory: true, item, invalidTarget: !item});
  }
  const raw = params.get("screen") || params.get("mode");
  const legacy = raw && LEGACY_MODE_MAP[raw] ? LEGACY_MODE_MAP[raw] : null;
  const options = legacy ? {...legacy} : {};
  if (legacy) options.screen = legacy.screen;
  else if (raw) options.screen = raw;
  const view = params.get("view");
  if (["mcs", "register", "unified"].includes(view)) options.view = view;
  for (const key of ["patient", "id", "project"]) {
    if (!params.has(key)) continue;
    const value = linkedId(params, key);
    if (value == null) options.invalidTarget = true;
    else options[key] = value;
  }
  if (!options.screen) options.screen = params.has("project") ? "patients" : defaultScreenKey();
  const patients = options.screen === "patients", moduleScreen = options.screen.includes(".");
  if (patients) {
    options.directory = !params.has("project") && !params.has("patient");
    if (params.has("project") && !options.view) options.view = "mcs";
    if (params.has("patient") && !options.view) options.view = "unified";
  }
  const conflict = ["screen", "mode", "view", "scope"].some(key => params.getAll(key).length > 1) ||
    (params.has("screen") && params.has("mode")) ||
    (params.has("project") && options.screen !== "chats" && (!patients || options.view !== "mcs")) ||
    (params.has("patient") && (!hc.enabled || !moduleScreen && (!patients || options.view === "mcs"))) ||
    (params.has("id") && (!moduleScreen && options.screen !== "collab" || params.has("patient") && options.patient !== options.id));
  if (conflict) return screenRequest("patients", {view: "mcs", invalidTarget: true});
  const filter = params.get("filter");
  if (["waiting", "mine", "unlinked", "summary_missing", "summary_stale"].includes(filter)) options.filter = filter;
  const station = params.get("station");
  if (station) options.station = station.slice(0, 120);
  const date = params.get("date");
  if (/^\d{4}-\d{2}-\d{2}$/.test(date || "")) options.date = date;
  if (options.screen === "visits") options.period = readVisitPeriod(params);
  const month = params.get("month");
  if (patients && options.view === "unified" && options.patient != null && params.get("tab") === "visits" && CALENDAR_MONTH.test(month || "")) {
    Object.assign(options, {tab: "visits", month});
  }
  const section = params.get("section");
  if (section) options.section = section;
  if (options.screen === "chats") {
    // The deck travels in the link: every listed patient column, plus a single-project one.
    const raw = params.get("cols") || "";
    const ids = raw.split(",").filter(part => /^\d+$/.test(part)).map(Number).filter(n => Number.isSafeInteger(n) && n > 0);
    if (Number.isSafeInteger(options.project) && !ids.includes(options.project)) ids.push(options.project);
    options.cols = [...new Set(ids)];
  }
  return screenRequest(options.screen, options);
}
// A badge states what the number counts and never shows one that was not read: today = open follow-ups in the caller's scope.
function navBadge(key) {
  const count = key === "collab" ? typeof notifEnabled === "function" && notifEnabled()
    && notifState.actor === hc.actor && notifState.unreadTotal : hc.navCounts[key];
  if (!count) return null;
  const label = key === "collab" ? `未読 ${count}件` : key === "today" ? `確認項目 ${count}件` : `本日 ${count}件`;
  const badge = el("span", ` ${label}`, "nav-badge");
  badge.dataset.count = key === "collab" && count > 99 ? "99+" : String(count);
  badge.title = key === "visits" ? `本日の訪問予定と実施の合計 ${count}件（中止を除く）` : label;
  badge.setAttribute("aria-label", badge.title);
  return badge;
}
const primaryIcons = {today: "today", patients: "patients", visits: "visits", facilities: "facilities", office: "office", summary: "summary", collab: "task", chats: "chat"};
function navButton(definition) {
  const button = el("button");
  button.type = "button"; button.screenKey = definition.key;
  if (definition.key === "collab") button.classList.add("nav-collab");
  button.append(icon(primaryIcons[definition.key] || "notes"), el("span", definition.label.replace("・", "・\u200b"), "nav-label"));
  const badge = navBadge(definition.key);
  if (badge) button.append(badge);
  button.onclick = () => openMenuScreen(definition.key, definition.key === "patients" && hc.enabled ? {directory: true} : {});
  return button;
}
// Group only the screens that passed the registry's visibility checks. A single choice stays one tap away.
function extraScreenMenu(extras) {
  const labels = hcScreens.navGroups;
  const groups = new Map();
  for (const screen of extras) {
    const key = labels.has(screen.navGroup) ? screen.navGroup : screen;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(screen);
  }
  const other = el("details", null, "nav-other"), summary = el("summary", "その他");
  summary.prepend(icon("more"));
  const list = el("div", null, "nav-other-list");
  let currentGroup = null;
  for (const [key, screens] of groups) {
    const current = screens.some(screen => screen.key === hc.mode);
    if (current) summary.setAttribute("aria-current", "page");
    if (screens.length === 1) {
      list.append(navButton(screens[0]));
      continue;
    }
    const [label, symbol] = labels.get(key);
    const toggle = el("summary", null, "", icon(symbol), el("span", label), icon("chevron"));
    const group = el("details", null, "nav-group", {name: "hc-nav-group", open: current}, toggle,
      el("div", null, "nav-group-items", screens.map(navButton)));
    if (current) currentGroup = group;
    bindDisclosureEscape(group);
    list.append(group);
  }
  other.append(summary, list);
  other.addEventListener("toggle", event => {
    if (!other.open) return;
    if (event.target === other) {
      // Browsing another group without navigating must not hide the current page on re-open.
      for (const group of list.querySelectorAll(".nav-group")) group.open = group === currentGroup;
      list.scrollTop = 0;
    }
    // On a short screen the previous group's collapse can leave the new title above the menu.
    if (list.scrollHeight <= list.clientHeight) return;
    const group = list.querySelector(".nav-group[open]");
    if (group) list.scrollTop = group.offsetTop - list.firstElementChild.offsetTop;
  }, true);
  return other;
}
function renderScreenNav() {
  const box = $("hc-modes");
  box.replaceChildren();
  const primaryKeys = ["chats", "today", "patients", "collab", "visits"];
  const visible = hcScreens.visible();
  // Short navigation (e.g. the viewer without a ledger) fits in the bar without an extra menu.
  const primary = visible.length <= 5 ? visible : primaryKeys.map(key => visible.find(definition => definition.key === key)).filter(Boolean);
  const extras = visible.filter(definition => !primary.includes(definition));
  for (const definition of primary) box.append(navButton(definition));
  if (extras.length) box.append(extraScreenMenu(extras));
  markMode(hc.mode);
  if (!hc.navLoaded) refreshNavBadges();
}

function accountDisplayName() {
  if (hc.user?.name) return hc.user.name;
  if (hc.actor) {
    const person = hc.staff.find(staff => staff.staff_id === hc.actor);
    if (person) return operatorLabel(person);
  }
  return "操作者";
}

const compactAppBar = globalThis.matchMedia?.("(max-width: 899px)");
function installBarHelp() {
  const help = actionHelp("画面上部のアイコン", "");
  const note = help.querySelector(".help-bubble");
  const trigger = help.querySelector(".help-trigger");
  trigger.tabIndex = 0;
  const items = [
    ["open-search-all", "search", "全体検索", "患者名やキーワードで探せます。"],
    ["hc-create", "plus", "作成", "事業所内の連絡やタスクを作ります。"],
    ["notif-bell", "bell", "通知", "数字は未読の件数です。"],
    ["hc-account", "chevron", "操作者と設定", "右上の名前を押すと、患者の範囲を選べます。"],
  ].map(([id, symbol, title, text]) => {
    const row = el("span", null, "bar-help-item", icon(symbol), el("span", null, "", el("strong", title), text));
    note.append(row);
    return [$(id), row];
  });
  // Operator selection can change the available tools without rebuilding the bar.
  const sync = () => {
    for (const [control, row] of items) row.hidden = control.hidden;
    note.scrollTop = 0;
  };
  sync();
  if (note.popover) note.addEventListener("beforetoggle", sync);
  else help.addEventListener("toggle", sync);
  // WebKit can skip a scrollable popover opened by touch. Leave the next Tab
  // and Shift+Tab to the browser, including when the whole note already fits.
  note.tabIndex = -1;
  trigger.addEventListener("keydown", event => {
    if (event.key !== "Tab" || event.shiftKey || event.altKey || event.ctrlKey || event.metaKey ||
        event.defaultPrevented || note.scrollHeight <= note.clientHeight) return;
    event.preventDefault();
    note.focus({preventScroll: true});
  });
  $("hc-bar-help").append(help);
}

// Keep the same select, its pending request and the focused choice on rotation.
function placeScopePicker() {
  const account = $("hc-account"), bar = $("hc-scope-bar"), summary = account.querySelector("summary");
  const compact = compactAppBar?.matches && !account.hidden && !bar.hidden;
  const guide = $("hc-bar-help");
  guide.hidden = !compactAppBar?.matches || account.hidden;
  if (guide.hidden) {
    guide.querySelector(".help-bubble")?.hidePopover?.();
    closeDetailsMenu(guide.firstElementChild);
  }
  $("hc-account-scope").hidden = !compact;
  if (compact) summary.setAttribute("aria-describedby", "hc-account-scope");
  else summary.removeAttribute("aria-describedby");
  if (account.contains(bar) === Boolean(compact)) return;
  const focused = bar.contains(document.activeElement);
  if (compact) account.querySelector(".hc-actor").after(bar);
  else $("hc-profile").before(bar);
  if (focused) {
    account.open = compact;
    $("hc-scope").focus({preventScroll: true});
  }
}
compactAppBar?.addEventListener?.("change", () => {
  if (!compactAppBar.matches) closeCreateMenu();
  placeScopePicker();
});

function updateAccountMenu() {
  checkCareSearchScope();
  checkPatientStateScope();
  const account = $("hc-account");
  if (!account) return;
  const viewer = $("viewer-tools") && !$("viewer-tools").hidden;
  account.hidden = !hc.enabled || viewer;
  placeScopePicker();
  const create = $("hc-create");
  create.hidden = !create.dataset.bound || account.hidden || hc.readOnly ||
    !(hc.actor || !hc.resident && hc.staff.some(person => person.active));
  if (create.hidden) create.open = false;
  const name = accountDisplayName();
  $("hc-account-name").textContent = name;
  account.querySelector("summary")?.setAttribute("aria-label", name === "操作者" ? "操作者と設定" : `${name}: 操作者と設定`);
  $("account-local-ai").hidden = !localAIAllowed();
  const actor = $("hc-actor");
  const row = actor?.closest("label");
  if (row) row.hidden = Boolean(hc.resident);
  const identity = $("hc-current-staff");
  identity.hidden = account.hidden || !(hc.resident && hc.user?.name);
  identity.replaceChildren();
  if (!identity.hidden) {
    const id = hc.user.staff_id;
    identity.append(el("span", Number.isSafeInteger(id) ? `利用中の職員　職員ID ${id}` : "利用中の職員"), el("strong", name));
  }
  const shared = typeof isSharedPC === "function" && isSharedPC();
  $("account-login").hidden = shared || !(hc.resident && hc.user && hc.device);
  const logout = $("account-logout");
  logout.hidden = !(hc.resident && hc.user);
  const logoutLabel = shared ? "職員切替" : "ログアウト";
  if (logout.dataset.label !== logoutLabel) {
    logout.dataset.label = logoutLabel;
    logout.replaceChildren(icon("logout"), el("span", logoutLabel));
  }
}

function openMenuScreen(key, options) {
  const shown = setScreen(key, {...options, focusHeading: true});
  Promise.resolve(shown).catch(fail);
  return shown;
}
function installAccountMenu() {
  const account = $("hc-account");
  if (!account || account.dataset.wired) return updateAccountMenu();
  account.dataset.wired = "1";
  installBarHelp();
  const close = () => {account.open = false;};
  $("account-settings").onclick = () => {close(); return openMenuScreen("office", {section: "settings"});};
  $("account-local-ai").onclick = () => {close(); return openMenuScreen("office", {section: "local-ai"});};
  $("account-system").onclick = () => {close(); return openMenuScreen("office", {section: "system"});};
  $("account-logout").onclick = event => {close(); return signOut(event);};
  updateAccountMenu();
}
// The counts are read once and again after a write, not on every redraw of the bar.
let pendingBadges = null;
const badgeReads = sectionRuntime(hc, "navRequest");
function boardReadScope() {
  const scope = careScopeGuard(), nav = hc.navRequest, generation = state.generation, date = siteToday();
  return () => scope() && nav === hc.navRequest && generation === state.generation && date === siteToday();
}
// A badge and its first page, or two consecutive views, can share a request.
// A departing reader releases its screen without cancelling a live reader.
function sharedBoardRead(read) {
  const controller = globalThis.AbortController ? new AbortController() : null;
  let waiting = 0, finished = false;
  const answer = (async () => {
    try {return await read(controller?.signal);}
    finally {finished = true;}
  })();
  return async signal => {
    waiting++;
    let leave;
    try {
      if (!signal?.addEventListener) return await answer;
      const left = new Promise(resolve => {
        leave = () => resolve(null);
        if (signal.aborted) leave();
        else signal.addEventListener("abort", leave, {once: true});
      });
      return await Promise.race([answer, left]);
    } finally {
      if (leave) signal.removeEventListener?.("abort", leave);
      waiting--;
      if (!waiting && !finished) controller?.abort();
    }
  };
}
function readVisitCounts(from, view, signal) {
  return api("hc/days", scopeParams({from, view}), {signal});
}
function navBadgesStale() {
  // A write can finish before the initial counts. Supersede those reads too.
  if (hc.navLoaded || pendingBadges) refreshNavBadges(true);
}
// data.counts: open follow-ups per kind in the scope, whatever the page's kinds filter, cursor or items hold.
function followupTotal(data) {
  if (data?.computed === false || !data?.counts || typeof data.counts !== "object" || Array.isArray(data.counts)) return null;
  const totals = Object.values(data.counts);
  return totals.every(n => Number.isSafeInteger(n) && n >= 0) ? totals.reduce((sum, n) => sum + n, 0) : null;
}
function showFollowupCount(data) {
  hc.navCounts.today = followupTotal(data);
  renderNavBadges("today");
}
function refreshNavBadges(options = false) {
  const force = options === true || Boolean(options?.force);
  const followups = options?.followups !== false;
  if (!force && pendingBadges?.current()) return pendingBadges.done;
  const {user, scope, scopeResolved, actor} = hc;
  const {current, signal} = badgeReads.begin(() => !closingSession && user === hc.user &&
    scope === hc.scope && scopeResolved === hc.scopeResolved && (scope === "all" || actor === hc.actor));
  // The landing screen may join the matching request only while it is in flight.
  const from = hc.enabled ? siteToday() : null;
  const scopeTurn = scopeRequest;
  const todayPage = !force && hc.mode === "today";
  const todayKind = hc.todayKind || "";
  const inScope = careScopeGuard();
  const pending = {current, from, todayPage, todayKind, canShare: boardReadScope()};
  pendingBadges = pending;
  async function update(key, read, total) {
    let data, count = null;
    try {
      pending[key] = sharedBoardRead(read);
      data = await pending[key](signal);
      if (data) count = total(data);
    } catch {}  // No honest number on a failed read.
    pending[key] = null;
    if (!current()) return;
    if (key === "today" && scope !== "all" && scopeTurn === scopeRequest) showOutsideUrgent(data);
    hc.navCounts[key] = count;
    renderNavBadges(key);
  }
  const tasks = [];
  if (followups) tasks.push(update("today", signal => api("followups",
    scopeParams(todayPage ? {badge: "page", kinds: todayKind} : {badge: "counts"}), {signal}), followupTotal));
  tasks.push(update("visits", async signal => {
    if (!from) return null;
    // Let a week opened in the same turn claim this request before sending a single-day badge read.
    await Promise.resolve();
    // A badge refresh can arrive in this turn too. The week still needs its own answer.
    if (!current() && !(pending.visitView === "staff" && inScope())) return null;
    pending.visitView ||= "badge";
    return readVisitCounts(from, pending.visitView, signal);
  }, data => {
    const today = data.days?.[0];
    return Number.isInteger(today?.planned) && Number.isInteger(today.done) ? today.planned + today.done : null;
  }));
  pending.done = Promise.all(tasks).finally(() => {
    if (pendingBadges === pending) pendingBadges = null;
    if (current()) hc.navLoaded = true;
  });
  return pending.done;
}
function renderNavBadges(key = null) {
  for (const button of ($("hc-modes")?.querySelectorAll("button") || [])) {
    if (key && button.screenKey !== key) continue;
    button.querySelectorAll(".nav-badge").forEach(node => node.remove());
    const badge = navBadge(button.screenKey);
    if (badge) button.append(badge);
  }
}

let scopeRequest = 0, facilityOptionsRevision = 0;
function scopeNote(text = "", quiet = false) {
  const note = $("scope-outside");
  note.textContent = text;
  if (quiet) note.dataset.quiet = "1"; else delete note.dataset.quiet;
  note.hidden = !text;
}
function invalidateNavBadges() {
  badgeReads.cancel();
  pendingBadges = null;
  hc.navLoaded = false;
  hc.navCounts = {today: null, visits: null};
}
function scopeChoices(facilities) {
  const options = [new Option("全体", "all")];
  if (!hc.enabled) return options;
  if (hc.user?.staff_id != null) options.push(new Option("自分の担当", "mine"));
  options.push(new Option("個人宅", "home"));
  return options.concat(facilityScopeChoices(facilities));
}
function facilityScopeChoices(facilities) {
  const options = [];
  const count = new Map();
  for (const row of facilities) count.set(row.name, (count.get(row.name) || 0) + 1);
  for (const facility of facilities) {
    const label = facility.name + (count.get(facility.name) > 1 ? `（ID ${facility.facility_id}）` : "");
    options.push(new Option(`施設: ${label}`, `facility:${facility.facility_id}`));
    for (const unit of facility.units || []) if (unit.active) options.push(
      new Option(`ユニット: ${label} ${unit.name}`, `unit:${unit.unit_id}`));
  }
  return options;
}
function syncScopeName(scope) {
  const select = $("hc-scope"), bar = $("hc-scope-bar"), choice = bar.querySelector(".scope-choice");
  const label = [...select.options].find(option => option.value === scope)?.textContent || (scope === "all" ? "全体" : "範囲を選択");
  $("scope-name").textContent = label.replace(/^(施設|ユニット): /, "");
  $("hc-account-scope").textContent = scope ? `範囲 ${$("scope-name").textContent}` : label;
  const title = `患者の範囲: ${label}`;
  const current = scope && scope !== "all" ? label : "";
  $("board-scope").textContent = current;
  for (const name of $("timeline").querySelectorAll(".chat-reading-scope")) name.textContent = current;
  select.title = title;
  if (choice) choice.title = title;
  const use = bar.querySelector(".scope-icon use");
  const kind = scope === "mine" ? "user" : /^(facility|unit):/.test(scope) ? "facilities" : "patients";
  use?.setAttribute("href", `#i-${kind}`);
  bar.dataset.filtered = scope && scope !== "all" ? "true" : "false";
}
async function loadScopeBar(facilities = null) {
  const select = $("hc-scope"), params = hashParams();
  const requested = params.getAll("scope").length > 1 ? "" : params.get("scope") ?? "all";
  $("hc-scope-bar").hidden = !hc.enabled && requested === "all";
  if (!hc.enabled && requested === "all") return true;
  const unavailable = hc.enabled && !facilities;
  ++facilityOptionsRevision;
  const options = scopeChoices(facilities?.items || []);
  select.replaceChildren(...options);
  syncScopeName(options.some(option => option.value === requested) ? requested : "");
  if (!options.some(option => option.value === requested) || !await applyScope(requested, {initial: true})) {
    // A missing option (including an unavailable ledger or staff session) must not
    // turn a narrowed deep link into an all-patient view.
    const missing = new Option("範囲を選択", ""); missing.disabled = true;
    select.prepend(missing); select.value = "";
    syncScopeName("");
    shell.setMode("scope"); document.body.dataset.listKind = "none";
    select.onchange = () => {
      if (!select.value) return;
      params.set("scope", select.value);
      writeHashParams(params);
      location.reload();
    };
    scopeNote();
    $("hc-tools").hidden = false;
    renderScreenNav();
    installAccountMenu();
    shell.heading("範囲を選んでください");
    hcMain(el("p", "リンクの範囲を確認できませんでした。「更新」を押すか、表示する患者の範囲を選び直してください。", "state-note"));
    return false;
  }
  if (unavailable) scopeNote("施設の一覧は取得できませんでした。「更新」を押してください。");
  select.onchange = async () => {
    if ($("hc-account").contains(select)) closeAccountMenu(true);
    if (!await applyScope(select.value, {fromPicker: true})) return;
    await setScreen(hc.mode, hc.mode === "patients" ? {view: hc.patientView, section: hc.patientSection} : {});
  };
  return true;
}
// A later scope request can overtake an earlier leave review. Each review owns only its own lifetime.
const scopeLeaveReviews = new Set();
function scopeLeavePending(control) {
  for (const {page, current} of scopeLeaveReviews) {
    if (page === hc.page && page.contains(control) && current()) return true;
  }
  return false;
}
// Resolve before changing the displayed scope. A late lookup or a failed read
// cannot relabel a previous list. The outside count is advisory and never blocks navigation.
async function applyScope(scope, {initial = false, fromPicker = false} = {}) {
  // The picker can return to the displayed scope while a previous lookup is still pending.
  const changing = !initial && (fromPicker || scope !== hc.scope);
  const request = ++scopeRequest, assignments = assignmentRead, select = $("hc-scope");
  let resolved = null;
  if (scope !== "all") {
    scopeNote("切り替え中です。表示は変更前の範囲です。");
    try {
      resolved = await readScope(scope);
    } catch {
      if (request === scopeRequest) {
        select.value = hc.scope;
        scopeNote("範囲を切り替えられませんでした。選び直してください。");
      }
      return false;
    }
  }
  if (request !== scopeRequest) return false;
  if (hasEditors(hc.page)) {
    select.value = hc.scope;
    const review = {page: hc.page, current: hcViewReads.follow(careScopeGuard())};
    if (changing) scopeLeaveReviews.add(review);
    try {
      const proceed = await leaveEditors(review.page, () => true);
      if (request !== scopeRequest) return false;
      if (!proceed) {scopeNote(); return false;}
    } finally {scopeLeaveReviews.delete(review);}
  }
  if (scope === "mine" && assignments !== assignmentRead) return applyScope(scope, {initial, fromPicker});
  installScope(scope, resolved);
  return true;
}
async function readScope(scope) {
  const resolved = await api("hc/scope", {scope, actor: hc.actor});
  if (!Array.isArray(resolved.patients) || !Array.isArray(resolved.projects) || resolved.scope !== scope) throw new Error();
  return resolved;
}
let assignmentRead = 0;
function sameAssignments(resolved) {
  if (!resolved || !hc.scopeResolved) return false;
  return ["patients", "projects"].every(key => {
    const previous = new Set(hc.scopeResolved[key]);
    return previous.size === resolved[key].length && resolved[key].every(id => previous.has(id));
  });
}
async function refreshAssignments() {
  const turn = ++assignmentRead;
  if (hc.scope !== "mine") return false;
  const {user, actor, scopeResolved} = hc;
  const resolved = await readScope("mine").catch(() => null);
  if (turn !== assignmentRead || user !== hc.user || actor !== hc.actor ||
      hc.scope !== "mine" || scopeResolved !== hc.scopeResolved || closingSession) return true;
  if (sameAssignments(resolved)) return false;
  installScope("mine", resolved);
  if (!resolved) scopeNote("担当範囲を確認できませんでした。「更新」を押してください。");
  const redraw = () => setScreen(hc.mode, hc.mode === "patients" && hc.patient != null ? {patient: hc.patient} : {});
  if (preserveEditors(hc.page, redraw, "担当範囲")) {
    closePrintSheet();
    hcViewReads.cancel();
    stopPatientReads();
    if (hc.mode === "patients") await loadHcPatients();
  } else await redraw();
  return true;
}
function installScope(scope, resolved) {
  const select = $("hc-scope");
  if (scope !== hc.scope || hc.patient != null && scope !== "all" && !resolved?.patients.includes(hc.patient)) showNotice(null);
  // Shared rooms can stay visible even when their patient membership changes.
  if (scope === "mine" && hc.scope === scope && !sameAssignments(resolved)) {
    hc.assignmentRevision = (hc.assignmentRevision || 0) + 1;
  }
  hc.scope = scope; hc.scopeResolved = resolved;
  checkCareSearchScope();
  checkPatientStateScope();
  // The chat deck drops every patient's reading state, closed columns and saved posts.
  if (typeof chatCheckEpoch === "function") chatCheckEpoch();
  select.value = scope;
  syncScopeName(scope);
  if (hc.patient != null && !scopeAllowsPatient(hc.patient)) hc.patient = null;
  if (state.lastProject != null && !scopeAllowsProject(state.lastProject)) state.lastProject = null;
  hc.patients = []; hc.people = [];
  invalidateNavBadges();
  scopeNote(resolved ? "範囲外の緊急を数えています…" : "");
}
function showOutsideUrgent(data) {
  if (data?.computed === false) return scopeNote("範囲外の緊急はまだ集計されていません");
  const {urgent, incomplete} = data?.outside || {};
  if (![urgent, incomplete].every(n => Number.isSafeInteger(n) && n >= 0)) {
    return scopeNote("範囲外の緊急は数えられませんでした");
  }
  // The two source rooms of one channel may both be incomplete.
  const note = incomplete ? `（MCSの投稿に未取得がある部屋 ${incomplete}件）` : "";
  if (!urgent && incomplete) return scopeNote("範囲外の緊急は未確定" + note);
  scopeNote(`範囲外の緊急 ${urgent}件` + note, !urgent);
}
// Whether the acting staff member may use this office's notices, messages and tasks now.
function notifEnabled() {
  return Boolean(hc.enabled && hc.actor && !hc.readOnly && (typeof closingSession === "undefined" || !closingSession));
}
// A shortcut belongs to the operator and scope that produced it, even while the destination reloads.
function canDraftClinical() {
  return !hc.readOnly && ["clinical_draft", "clinical_confirm"].includes(hc.meta?.write_level);
}
function careScopeGuard() {
  const {actor} = hc, range = careRangeGuard();
  return () => hc.actor === actor && range();
}
// A chart stays on screen when its operator is chosen or changed, so its controls check only the viewing range.
// recordActions still stops a write when the operator changes during its confirmation.
function careRangeGuard() {
  const {scope, scopeResolved, user, enabled, readOnly, assignmentRevision} = hc;
  return () => !closingSession && hc.user === user && hc.scope === scope &&
    hc.scopeResolved === scopeResolved && hc.enabled === enabled && hc.readOnly === readOnly &&
    hc.assignmentRevision === assignmentRevision;
}
function canFocusCareTarget({allowPanel = false} = {}) {
  const active = document.activeElement;
  return !document.hidden && (active === document.body || active === $("patient-name") ||
    (allowPanel && active === $("timeline-panel")));
}
function scopeAllowsProject(project) {
  return !hc.enabled || hc.scope === "all" || Boolean(hc.scopeResolved?.projects.includes(Number(project)));
}
function scopeAllowsPatient(patient) {
  return !hc.enabled || hc.scope === "all" || Boolean(hc.scopeResolved?.patients.includes(Number(patient)));
}
const PATIENT_OUT_OF_SCOPE = "いまの範囲に入らない患者です。";
// A list for a visit day can name someone whom today's scope cannot open. Say so in that row instead of leaving the screen;
// true when it did. A row that already explains why a chat cannot open keeps that one line.
function explainPatientScope(row, patient, below = null) {
  if (scopeAllowsPatient(patient)) return false;
  const note = [...row.children].find(node => node.matches(".chat-open-note")) ||
    el("small", null, "chat-open-note", {role: "status"});
  if (below) below.after(note);
  else if (!note.parentNode) row.append(note);
  note.textContent = PATIENT_OUT_OF_SCOPE + "「患者の範囲」を「全体」にすると開けます。";
  note.scrollIntoView({block: "nearest", inline: "nearest"});
  return true;
}
function scopedRows(rows, key) {
  if (!hc.enabled || hc.scope === "all") return rows;
  return rows.filter(row => key === "project" ? scopeAllowsProject(row.project_id) : scopeAllowsPatient(row.patient_id));
}
// A selection belongs to a specific pair. Switching the room requires a fresh decision.
function linkChoice(row, onChange) {
  const tr = el("tr"), person = el("td", null, "hc-key"), room = el("td"), decision = el("td");
  tr.setAttribute("role", "row");
  for (const cell of [person, room, decision]) cell.setAttribute("role", "cell");
  const id = row.patient_id, who = `${row.name}（患者ID ${id}）`;
  const identity = [`患者ID ${id}`, row.kana, row.birth_date && `${row.birth_date}生`].filter(Boolean).join(" · ");
  person.append(el("b", row.name), el("small", identity));
  const select = el("select"), choice = el("div", null, "hc-link-choice");
  choice.setAttribute("role", "group"); choice.setAttribute("aria-label", `${who} の対応付け`);
  const note = el("p", null, "hc-link-result");
  const multiple = row.candidates.length > 1;
  const item = {patient: id, room: multiple ? null : row.candidates[0], action: "later", note,
    expected_history: row.expected_history, expected_patient_version: row.expected_patient_version};
  const roomLabel = candidate => `${mcsIds(candidate)}　${roomName(candidate)}`;
  const choose = action => {
    if (action === "link" && !item.room) return;
    item.action = action;
    for (const button of choice.children) {
      button.setAttribute("aria-pressed", String(button.value === action));
      button.disabled = button.value === "link" && !item.room;
    }
    tr.dataset.link = action;
  };
  const decide = action => {choose(action); onChange();};
  if (multiple) {
    select.setAttribute("aria-label", `${who} と対応付けるMCSの候補`);
    select.append(new Option(`候補${row.candidates.length}件から選択`, ""));
    for (const candidate of row.candidates) select.append(new Option(roomLabel(candidate), String(candidate.project_id)));
    select.onchange = () => {
      if (select.disabled) return;
      item.room = row.candidates.find(candidate => candidate.project_id === Number(select.value)) || null;
      decide("later");
    };
    room.append(select);
  } else room.append(el("span", roomLabel(item.room)));
  for (const [action, label] of [["link", "結ぶ"], ["reject", "結ばない"], ["later", "後で"]]) {
    const button = el("button", label, "chip chip-filter");
    button.type = "button"; button.value = action;
    button.onclick = () => {if (!button.disabled) decide(action);};
    choice.append(button);
  }
  choose("later");
  decision.append(choice, note);
  tr.append(person, room, decision);
  item.tr = tr;
  item.lock = locked => {
    select.disabled = locked;
    for (const button of choice.children) button.disabled = locked || (button.value === "link" && !item.room);
  };
  item.review = () => [`患者ID ${id}`, [row.name, row.kana, row.birth_date && `${row.birth_date}生`, roomLabel(item.room)].filter(Boolean).join("\n")];
  return item;
}

function linkReviewForm(patients, current, loadTime) {
  const {table, body} = rowTable(["まちそいの患者", "MCSの候補", "対応付け"], {label: "MCSの対応付けの候補", className: "hc-table hc-link-table"});
  const items = patients.map(row => linkChoice(row, redraw));
  body.append(...items.map(item => item.tr));
  const reason = el("input"); reason.placeholder = "例　導入時の名簿確認"; reason.maxLength = 200; reason.autocomplete = "off";
  const summary = el("p", null, "hc-quiet"), message = el("p", null, "state-note");
  // The first estimate uses the just-completed read of the candidates. Later ones use actual save and reload times.
  const save = batchTimes.linkSave ?? loadTime, reload = batchTimes.linkReload ?? loadTime;
  const estimate = () => batchEstimate(`目安　合計${batchDuration(save + reload)}`,
    `照合・保存 ${batchDuration(save)}`, `一覧の更新 ${batchDuration(reload)}`);
  const timing = estimate();
  timing.id = "hc-link-estimate";
  summary.setAttribute("role", "status"); message.setAttribute("role", "alert");
  const confirm = el("button", "選んだ内容を確認", "button button-primary"); confirm.type = "button";
  confirm.setAttribute("aria-describedby", timing.id);
  const form = el("div", null, "hc-link-confirm", el("label", null, "", el("span", "対応付けの理由（任意）"), reason), confirm);
  const firstConflict = el("button", "重複した行へ移動", "text-button hc-link-jump", {type: "button"});
  // Never offer the same batch after success (even partial), or after an uncertain reply.
  let sending = false, settled = false;
  const chosen = () => items.filter(item => item.action === "link" && item.room);
  function showConflict(item) {
    if (!item?.tr.isConnected || !current() || sending || settled) return;
    // Land on the identity, never on a control that could change a decision.
    item.tr.tabIndex = -1;
    focusReadingStart(item.tr);
  }
  function redraw() {
    if (sending || settled) return;
    const selected = chosen(), count = selected.length;
    const rejected = items.filter(item => item.action === "reject").length;
    const byRoom = new Map();
    for (const item of selected) {
      const id = item.room.project_id;
      if (!byRoom.has(id)) byRoom.set(id, []);
      byRoom.get(id).push(item);
    }
    const duplicate = [...byRoom.values()].filter(rows => rows.length > 1);
    for (const item of items) {
      item.note.replaceChildren();
      item.tr.classList.remove("link-conflict");
    }
    // Visit only the rows sharing this MCS ID, in their current display order.
    for (const rows of duplicate) rows.forEach((item, i) => {
      const next = rows[(i + 1) % rows.length];
      item.tr.classList.add("link-conflict");
      item.note.append("同じMCS IDを別の患者にも選んでいます。", el("button", `患者ID ${next.patient} の行へ`,
        "text-button hc-link-jump", {type: "button", onclick: () => showConflict(next)}));
    });
    firstConflict.hidden = !duplicate.length;
    firstConflict.onclick = () => showConflict(duplicate[0]?.[0]);
    message.textContent = duplicate.length ? "同じMCS IDに結ぶ患者は1人だけ選んでください。"
      : count > 200 ? "一度に対応付けられるのは200件までです。選ぶ人数を減らしてください。" : "";
    summary.textContent = `結ぶ ${count} 件・結ばない ${rejected} 件・後で ${items.length - count - rejected} 件`;
    confirm.disabled = !count || count > 200 || duplicate.length > 0;
    timing.hidden = confirm.disabled;
  }
  const lock = locked => {
    sending = locked;
    confirm.disabled = reason.disabled = locked;
    for (const item of items) item.lock(locked);
    if (!locked) redraw();
  };
  redraw();
  confirm.onclick = async () => {
    if (sending || settled || confirm.disabled || !current() || hc.scope !== "all") return;
    const actor = hc.actor;
    if (actor == null) {
      message.textContent = hc.resident ? "職員としてログインしてから確認してください。" : "画面上部で操作者を選んでから、もう一度確認してください。";
      if (!hc.resident) focusOperator();
      return;
    }
    const selected = chosen(), rows = selected.map(item => ({
      patient: item.patient, project: item.room.project_id, expected_room: item.room.revision,
      expected_history: item.expected_history, expected_patient_version: item.expected_patient_version,
    }));
    const staff = hc.staff.find(s => s.staff_id === actor), why = reason.value;
    message.textContent = "";
    const ok = await reviewAction({title: `${rows.length}件の対応付けを確認`,
      estimate: estimate(),
      fields: [["操作者", `${staff?.name || "職員"}\n職員ID ${actor}`], ...selected.map(item => item.review()), ["理由", why.trim()]],
      description: "患者ごとに氏名、患者IDとMCS IDの組み合わせを確かめてください。", accept: `${rows.length}件を対応付ける`});
    if (!ok || !current() || hc.scope !== "all" || sending || settled) return;
    if (hc.actor !== actor || reason.value !== why || selected.length !== chosen().length ||
        selected.some((item, i) => item.action !== "link" || item.room?.project_id !== rows[i].project)) {
      message.textContent = "確認中に内容が変わりました。もう一度確認してください。"; return;
    }
    lock(true); timing.hidden = true;
    try {
      const started = batchNow();
      const result = await batchStep(summary, `1/2　${rows.length}件を照合して保存しています…`,
        () => hcPost("link.bulk", {rows, reason: why}, {quiet: true}));
      if (!current()) return;
      settled = true;
      batchTimes.linkSave = batchNow() - started;
      const results = new Map((Array.isArray(result.results) ? result.results : []).map(row => [row?.patient, row]));
      for (const item of selected) {
        const row = results.get(item.patient);
        const known = row?.project === item.room.project_id && typeof row.ok === "boolean";
        if (!known || !row.ok) item.tr.dataset.link = "failed";
        item.note.textContent = !known ? "結果を確認できませんでした。"
          : row.ok ? "対応付けました。" : `対応付けできませんでした。${HC_ERRORS[row.error] || "更新して確認してください。"}`;
      }
      const complete = rows.every(({patient, project}) => {
        const row = results.get(patient);
        return row?.project === project && typeof row.ok === "boolean";
      });
      const linked = rows.filter(row => results.get(row.patient)?.ok).length;
      const outcome = complete ? `${linked} 件を対応付けました。` + (linked < rows.length ? `${rows.length - linked} 件は失敗しました。各行で理由を確認してください。` : "")
        : "結果を確認できませんでした。「更新」を押して候補を確かめてください。";
      const refreshing = batchNow();
      const loaded = await batchStep(summary, `${outcome}　2/2　患者一覧を更新しています…`, loadHcPatients);
      if (!current()) return;
      summary.textContent = outcome;
      if (loaded === false) message.textContent = "患者一覧は更新できませんでした。";
      else batchTimes.linkReload = batchNow() - refreshing;
    } catch (error) {
      if (!current()) return;
      // link.bulk commits each row separately. A storage error can follow earlier saves.
      settled ||= error.code === "outcome_unknown" || error.code === "storage_unavailable";
      if (!settled) lock(false);
      else summary.textContent = "";
      message.textContent = settled ? "対応付けできたか確認できませんでした。「更新」を押して候補を確かめてください。" : error.message;
    }
  };
  return [table, summary, timing, form, message, firstConflict];
}

// A screen whose script loads later registers itself here, so this file never calls into that script.
const patientSections = {};
const PARTICIPATION_PAGE_SIZE = 10;
function participationList(rows, title, describe) {
  const section = el("section", null, "hc-participation-section", el("h3", `${title} ${rows.length}人`));
  const list = el("div", null, "hc-card-list"), more = el("button", null, "text-button", {type: "button"});
  let offset = 0;
  function appendPage() {
    const start = offset;
    for (const row of rows.slice(start, start + PARTICIPATION_PAGE_SIZE)) {
      const name = `${row.name}（患者ID ${row.patient_id}）`;
      list.append(itemRow({...row, patient_name: name}, {
        meta: [row.kana, describe(row)].filter(Boolean).join(" · "),
        onOpen: () => openPatient(row.patient_id),
      }));
      ++offset;
    }
    more.hidden = offset >= rows.length;
    more.textContent = `さらに表示（残り${rows.length - offset}人）`;
    if (start) list.children[start].focus();
  }
  more.onclick = appendPage;
  section.append(list, more);
  appendPage();
  return section;
}
function unlinkedPatientsCard() {
  const host = el("div", null, "hc-participation", el("span", "MCSの連携状況を確認中…", "hc-quiet", {role: "status"}));
  const reasons = {incomplete: "取得未完了", no_posts: "直近の記録なし", profession_unknown: "職種不明",
    shared_room: "共用ルーム", out_of_scope: "閲覧範囲外"};
  const validRows = rows => Array.isArray(rows) && rows.every(row =>
    Number.isSafeInteger(row?.patient_id) && row.patient_id > 0 && typeof row.name === "string");
  const replace = (...nodes) => {
    const restore = holdFocus(host);
    // The scoped list can be ready before the participation counts.
    const browser = $("patient-browser"), active = document.activeElement;
    const anchor = browser?.contains(active) ? visibleListAnchor(browser, [active], node => node) : null;
    host.replaceChildren(...nodes);
    anchor?.restore(active, scroller());
    restore(host.querySelector("summary") || host.querySelector("button"));
  };
  const load = async () => {
    try {
      const data = await api("hc/participation");
      if (!host.isConnected) return;
      const counts = data?.unmeasured;
      if (!validRows(data?.unlinked) || !validRows(data?.narrow) ||
          !data.narrow.every(row => row.profession && Number.isSafeInteger(row.posts) && row.posts > 0) ||
          !Object.keys(reasons).every(key => Number.isSafeInteger(counts?.[key]) && counts[key] >= 0)) {
        throw new Error("集計に必要な情報が不足しています。");
      }
      const unlinked = scopedRows(data.unlinked, "patient"), narrow = scopedRows(data.narrow, "patient");
      const missing = Object.keys(reasons).filter(key => counts[key] > 0);
      const describe = key => reasons[key] + counts[key] + "件";
      const individuals = unlinked.length || narrow.length;
      const expandable = individuals || missing.length > 1;
      host.classList.toggle("participation-empty", !expandable && !missing.length);
      const summary = el(expandable ? "summary" : "div", null, "participation-summary",
        chip(`MCS未連携 ${unlinked.length}人`, unlinked.length ? "warn" : "muted"),
        chip(`投稿が1職種 ${narrow.length}人`, narrow.length ? "warn" : "muted"));
      // The API reports exclusions for the entire directory, without identifiers to re-filter by unit.
      const outside = hc.scope === "all" ? "集計外" : "全体の集計外";
      if (missing.length) {
        const total = missing.reduce((n, key) => n + counts[key], 0);
        const note = missing.length === 1 ? describe(missing[0]) :
          total + "件" + (counts.incomplete ? "（うち" + describe("incomplete") + "）" : "");
        summary.append(el("span", outside + " " + note, "participation-missing"));
      }
      const help = actionHelp("MCSの連携状況",
        `MCS未連携は、MCSと対応付けていない患者です。投稿の職種は直近${data.window_days || 30}日間の記録で集計します。`);
      if (!expandable) {replace(summary, help); return;}
      const label = individuals ? (missing.length > 1 ? "対象者・内訳" : "対象者") : "内訳";
      summary.append(el("span", null, "participation-label", el("span", label), icon("chevron")));
      const details = el("details", null, "", summary);
      bindDisclosureEscape(details);
      details.ontoggle = () => {
        if (!details.open || details.children.length > 1) return;
        if (missing.length > 1) details.append(el("div", null, "participation-reasons",
          el("strong", outside + "の内訳"), missing.map(key => el("span", describe(key)))));
        if (!individuals) return;
        const groups = el("div", null, "participation-groups");
        if (unlinked.length) groups.append(participationList(unlinked, "MCS未連携", patient => {
          const visit = patient.next_visit;
          return visit ? `次の訪問 ${dayLabel(visit.visit_date)}${visit.start_time ? " " + visit.start_time : ""}` : "";
        }));
        if (narrow.length) groups.append(participationList(narrow, "投稿が1職種", patient =>
          `直近${data.window_days || 30}日　${patient.profession}のみ ${patient.posts}件`));
        details.append(groups);
        if (unlinked.length + narrow.length > PARTICIPATION_PAGE_SIZE) {
          details.append(el("button", "対象者を閉じる", "text-button", {type: "button", onclick: () => {
            details.open = false;
            summary.focus();
          }}, icon("chevron")));
        }
      };
      replace(details, help);
    } catch (error) {
      if (host.isConnected) replace(readProblem("MCSの連携状況を取得できませんでした。", error, load));
    }
  };
  load();
  return host;
}
function showDirectory() {
  const host = el("section", null, "directory");
  host.setAttribute("aria-label", "患者一覧");
  $("directory-actions").replaceChildren(...directoryActions());
  shell.heading("患者一覧");
  hcMain(unlinkedPatientsCard(), host);
  shell.placePatients(host);
}
// Only the mark the reader selected may open a post. Some marks represent a
// signal or a visit and do not point to a message at all.
const BOARD_LABELS = {rx_change: "薬の変更", admission: "入院", discharge: "退院", transfer: "転院・移動", fall: "転倒",
  visit: "訪問予定"};
function boardRoomIds(person) {
  // Facility residents may have several separate personal channels, not a medical/patient pair.
  if (!person.multiple_channels) return channelIds(person);
  const ids = person.project_ids;
  return Array.isArray(ids) && ids.length > 1 && ids[0] === person.project_id &&
    new Set(ids).size === ids.length && ids.every(id => Number.isSafeInteger(id) && id > 0) ? ids : [];
}
const boardSource = person => "MCS ID " + boardRoomIds(person).join(" / ");
function boardMessages(person, marks) {
  const sources = boardRoomIds(person), messages = new Map();
  for (const mark of marks) for (const ref of mark.refs || []) {
    const id = ref?.message_id, project = ref?.project_id ?? (person.multiple_channels ? null : person.project_id);
    if (Number.isSafeInteger(id) && id > 0 && sources.includes(project)) messages.set(id, project);
  }
  return [...messages];
}
function boardMark(person, date, mark) {
  const ids = boardMessages(person, [mark]);
  const label = (ITEM_KIND_LABELS[mark.kind] && itemKindLabel(mark.kind)) || BOARD_LABELS[mark.kind] || hc.vocabulary?.followup_kinds?.[mark.kind] || followupKindFallback[mark.kind] || mark.label || "記録";
  const text = mark.count > 1 ? `${label} ${mark.count}` : label;
  const visit = mark.kind === "visit" && (mark.refs || []).some(ref => ref?.visit_id);
  const node = el(ids.length || visit ? "button" : "span", text, "board-mark");
  node.dataset.kind = mark.kind;
  if (!ids.length && !visit) return node;
  node.type = "button";
  const subject = `${person.patient_name || "患者"}（${boardSource(person)}）`;
  const action = visit ? "訪問予定を開く" : ids.length === 1 ? "投稿を開く" : "投稿を選択";
  node.setAttribute("aria-label", `${text}　${subject}　${longDay(date)}　${action}`);
  node.title = `${dayLabel(date)}　${action}`;
  node.onclick = () => {
    if (visit) return setScreen("visits", {date});
    if (ids.length === 1) return openLinkedMessage(ids[0][1], ids[0][0]);
    const list = el("div", null, "board-posts");
    for (const [id, project] of ids) {
      const source = person.multiple_channels ? `MCS ID ${project}　` : person.project_ids ? (project === person.project_id ? "医療者側　" : "患者側　") : "";
      const go = el("button", `${source}投稿ID ${id} を開く`, "button", icon("chevron"));
      go.type = "button";
      go.onclick = () => openLinkedMessage(project, id);
      list.append(go);
    }
    if (mark.ref_count > mark.refs.length) list.append(el("p", `参照${mark.ref_count}件のうち先頭${mark.refs.length}件から、投稿に移動できるものを表示しています。`, "hc-quiet"));
    $("detail-title").textContent = `${label}の投稿を選択`;
    $("detail-position").textContent = dayLabel(date);
    openItemPanel(card(subject, [list]));
  };
  return node;
}
function boardDay(person, day) {
  const cell = el("td", null, day.marks.length ? "board-day" : "board-day board-day-empty");
  cell.setAttribute("role", "cell");
  cell.append(el("span", dayLabel(day.date), "board-date"));
  const marks = el("div", null, "board-marks");
  if (day.state === "incomplete" || day.state === "unverified") {
    const missing = day.state === "unverified" ? "未確認" : "取得不足";
    marks.append(el("span", missing, "board-missing"));
  } else if (!day.marks.length) {
    marks.append(el("span", "—", "board-none"));
    cell.setAttribute("aria-label", `${dayLabel(day.date)}　表示する印はありません`);
  }
  for (const mark of day.marks) marks.append(boardMark(person, day.date, mark));
  cell.append(marks);
  const targets = boardMessages(person, day.marks);
  if (targets.length === 1) {
    cell.tabIndex = 0;
    cell.classList.add("board-cell-linked");
    const [message, project] = targets[0];
    const open = () => openLinkedMessage(project, message);
    cell.setAttribute("aria-label", `${person.patient_name || "患者"}　${boardSource(person)}　${longDay(day.date)}　投稿を開く`);
    cell.onclick = event => {if (event.target === cell || event.target === marks) open();};
    cell.onkeydown = event => {
      if (event.target === cell && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault(); return open();
      }
    };
  }
  return cell;
}
function boardStatus(person) {
  const incomplete = person.days.some(day => day.state === "incomplete");
  const missing = person.days.filter(day => day.state === "unverified").map(day => day.date);
  const marked = person.days.some(day => day.marks.length);
  return {person, marked, incomplete, missing, uncertain: incomplete || missing.length > 0};
}
// Compact boards hide days without marks. Keep the coverage gap beside the name.
function appendBoardCoverage(name, missing) {
  if (!missing.length) return;
  const start = dayLabel(missing[0]), end = dayLabel(missing[missing.length - 1]);
  const period = missing.length === 1 ? start : `${start}〜${end}`;
  name.append(el("p", `${period}は取得未確認`, "board-coverage board-compact"));
}
function boardRow({person, marked, incomplete, missing}) {
  const row = el("tr"), name = el("th");
  row.setAttribute("role", "row"); name.scope = "row"; name.setAttribute("role", "rowheader");
  const patient = el("button", null, "board-person", el("b", person.patient_name || "氏名未取得"), el("span", `MCS ID ${person.project_id}`));
  patient.type = "button";
  patient.onclick = () => openLinkedPatient(person.project_id);
  name.append(patient);
  if (person.is_archived) name.append(chip("アーカイブ", "muted"));
  if (person.status) name.append(el("div", person.status, "board-status"));
  if (incomplete) name.append(chip(fetchStateLabel(person.fetch_state), "warn"));
  appendBoardCoverage(name, missing);
  if (!incomplete && !missing.length && !marked) name.append(el("p", "この期間に表示する印はありません。", "hc-quiet board-compact"));
  row.append(name, ...person.days.map(day => boardDay(person, day)));
  return row;
}
// The column heads of a seven-day board: the person column, then one column per day.
function boardHeader(days, label, note) {
  const head = el("thead"), header = el("tr");
  head.setAttribute("role", "rowgroup"); header.setAttribute("role", "row");
  const column = (text, sub) => {
    const cell = el("th", text);
    cell.scope = "col"; cell.setAttribute("role", "columnheader");
    if (sub) cell.append(el("span", sub));
    header.append(cell);
  };
  column(label, note);
  for (const date of days) {
    const day = dayOf(date);
    column(`${day.getUTCMonth() + 1}/${day.getUTCDate()}`, `${WEEKDAYS[day.getUTCDay()]}曜`);
  }
  head.append(header);
  return head;
}
// A missing day or an unrecognized acquisition state cannot be shown as a day without marks.
function validBoardRow(person, days) {
  return visibleChannel(person) && Array.isArray(person.days) && person.days.length === days.length &&
    person.days.every((day, index) => day?.date === days[index] &&
      ["incomplete", "unverified", "open", "complete"].includes(day.state) &&
      Array.isArray(day.marks) && day.marks.every(mark => mark?.kind && (mark.refs == null || Array.isArray(mark.refs))));
}
async function showPatientBoard() {
  state.panel = "";
  shell.heading("直近7日の変化", "MCSの患者");
  const host = el("div", null, "board-panel");
  hcMain(host);
  const request = state.mainRequest;
  const current = () => request === state.mainRequest && host.isConnected;
  host.append(el("p", "直近7日の変化を読み込んでいます。", "empty"));
  let data, people;
  try {
    data = await api("board", scopeParams());
    if (data?.computed !== false) {
      if (data?.computed !== true || !Array.isArray(data.items)) throw new Error();
      people = scopedRows(data.items, "project");
      if (people.length && (!Array.isArray(data.days) || !data.days.length ||
          !data.days.every(date => Number.isFinite(dayOf(date).valueOf()) && shiftDay(date, 0) === date) ||
          !people.every(person => validBoardRow(person, data.days)))) throw new Error();
    }
  } catch (error) {
    if (current()) host.replaceChildren(readProblem("直近7日の変化を読み込めませんでした。", error, showPatientBoard));
    return;
  }
  if (!current()) return;
  if (data.computed === false) {
    host.replaceChildren(el("p", "日ごとの変化はまだ集計されていません。次の更新の後に表示されます。", "empty"));
    return;
  }
  if (!people.length) {
    host.replaceChildren(el("p", "この範囲で表示できるMCSの患者はいません。", "empty"));
    return;
  }
  const table = el("table", null, "patient-board"), body = el("tbody");
  table.setAttribute("role", "table"); table.setAttribute("aria-label", "患者ごとの直近7日の変化");
  body.setAttribute("role", "rowgroup");
  table.append(boardHeader(data.days, "患者", "確認項目・次回訪問"), body);
  // Filter totals cover the whole response, even before later rows have been drawn.
  const rows = people.map(boardStatus);
  const count = key => rows.filter(item => item[key]).length;
  const tools = el("div", null, "board-tools"), filter = pickList([["all", `全員　${rows.length}人`],
    ["marked", `印あり　${count("marked")}人`], ["uncertain", `取得の確認が必要　${count("uncertain")}人`]]);
  filter.setAttribute("aria-label", "表示する患者を絞り込み");
  const empty = el("p", "条件に合う患者はいません。", "empty");
  empty.setAttribute("role", "status"); empty.hidden = true;
  let drawn = 0;
  const hidden = item => Boolean(filter.value && filter.value !== "all" && !item[filter.value]);
  filter.onchange = () => {
    for (const item of rows) if (item.row) item.row.hidden = hidden(item);
    table.hidden = rows.every(hidden);
    empty.hidden = !table.hidden;
  };
  function next() {
    if (!current()) return;
    const batch = rows.slice(drawn, drawn + DIRECTORY_CHUNK);
    for (const item of batch) {
      item.row = boardRow(item);
      item.row.hidden = hidden(item);
    }
    body.append(...batch.map(item => item.row));
    drawn += batch.length;
    if (drawn < rows.length) continuePatientRows(next);
    else body.removeAttribute("aria-busy");
  }
  tools.append(el("strong", `${dayLabel(data.days[0])} 〜 ${dayLabel(data.days[data.days.length - 1])}`), filter);
  if (data.open_computed === false) tools.append(el("span", "確認項目 未集計", "board-missing"));
  host.replaceChildren(tools, el("p", "「取得不足」は一部または全部が未取得、「未確認」はその日の終わりまで取得できたか不明です。", "board-help"), table, empty);
  body.setAttribute("aria-busy", "true");
  next();
}

// An MCS-only entry may be a pending import or a shared room. It has no care-board
// record to edit. Confirm the exact channel before showing the read-only information.
function openRoomInfo(room) {
  if (!visibleChannel(room)) return;
  return setScreen("patients", {section: "info", project: room.project_id, openInfo: room});
}
async function showRoomInfo(project, expected) {
  const current = hcScreen();
  shell.heading("患者情報", "", [], [], `MCS ID ${project}`);
  hcMain(el("p", "患者情報を確認しています…", "state-note", {role: "status"}));
  try {
    const room = await rememberedPatient(project, current);
    if (!current()) return;
    if (!room || !visibleChannel(room) || expected && !sameChannel(room, expected)) {
      hcMain(el("p", "MCSの部屋や閲覧範囲が変わりました。患者一覧で選び直してください。", "state-note"));
      return;
    }
    const chips = [chip("閲覧専用", "muted"), ...fetchChips(room)];
    if (room.is_archived) chips.push(chip("アーカイブ", "muted"));
    shell.heading(patientTitle(room), "患者情報", chips, [], mcsIds(room));
    const details = kv([["ステーション", room.station_name], ["グループ", room.group_name],
      ["疾患", room.disease], ["保存済みの投稿", `${room.message_count}件`],
      ["最終投稿", room.latest_at != null ? postTime(room.latest_at) : null]]);
    const open = el("button", "MCSの投稿・背景を開く", "button button-primary", {type: "button",
      onclick: () => current() && setScreen("patients", {project: room.project_id, openRoom: true, info: room})});
    const nodes = room.is_group ? [el("p", "施設で共有する部屋です。複数の入居者の投稿が含まれます。", "state-note"), details] : [details];
    hcMain(card("MCSの情報", nodes, {wide: true, actions: [open]}));
  } catch (error) {
    if (current()) hcMain(readProblem("患者情報を読み込めませんでした。", error, () => showRoomInfo(project, expected)));
  }
}
async function showPatientsScreen(options = {}) {
  if (options.invalidTarget && hc.patientView !== "mcs") {
    hc.patient = null;
    return patientUnavailable("リンクを確認してください", "患者の指定を読み取れません。一覧から選び直してください。");
  }
  if (hc.patientView === "mcs") {
    if (options.item) shell.heading("通知の投稿を確認しています…");
    else if (options.project != null) shell.heading("患者を確認しています…", "", [], [], `MCS ID ${options.project}`);
    else shell.heading("患者を選んでください");
    clearTimeline(); $("panel-view").replaceChildren();
    $("timeline-status").textContent = "患者を選ぶと投稿を表示します。";
    $("panel-view").hidden = !state.panel; $("timeline").hidden = false; $("timeline-status").hidden = false;
    if (options.invalidTarget) return patientUnavailable("リンクを確認してください", "患者または投稿の指定を読み取れません。一覧から選び直してください。");
    if (options.item) {
      $("timeline-status").classList.add("is-loading");
      $("timeline-status").textContent = "患者と投稿を照合しています。";
      return loadNotification(options.item);
    }
    if (options.project != null) {
      $("timeline-status").classList.add("is-loading");
      $("timeline-status").textContent = "指定された患者を確認しています…";
      if (hc.enabled) {
        const request = state.patientRequest;
        return openRoomTarget(options.project, {linked: options.linked, info: options.info,
          current: () => request === state.patientRequest && !state.project && !closingSession});
      }
    }
    return;
  }
  if (hc.patientSection === "info") return showRoomInfo(options.project, options.openInfo);
  if (hc.patientSection === "board") return showPatientBoard();
  if (hc.patientSection === "links") return patientSections.links();
  if (options.newPatient) return showHcPatient(null);
  if (options.patient != null) return showHcPatient(options.patient, options.tab, options.section, options.onShown, null, options.workTarget);
  showDirectory();
}
function preparePatientScreen(options) {
  // Old bookmarks may name a list tab. Only a concrete room or notification opens the MCS reader.
  const info = hc.enabled && options.section === "info" && options.project != null;
  const reading = !hc.enabled || !info && (options.item || options.project != null ||
    options.view === "mcs" && !options.directory && state.lastProject != null);
  hc.patientView = reading ? "mcs" : "unified";
  hc.patientSection = !reading && options.patient == null && !options.invalidTarget &&
    (info || ["links", "board"].includes(options.section)) ? options.section : null;
  hc.patient = reading || options.invalidTarget ? null : options.patient ?? null;
  hc.infoProject = info && !options.invalidTarget ? options.project : null;
  hc.calendarMonth = hc.patient != null && options.month ? {patient: hc.patient, month: options.month} : null;
  if (options.openRoom || options.item) state.panel = "";
  if ("filter" in options) $("patient-filter").value = options.filter || "";
  if ("station" in options) $("patient-station").value = options.station || "";
  for (const option of $("patient-filter").options || []) {
    if (option.value === "mine") option.hidden = !hc.user;
    if (option.value === "unlinked") option.hidden = !hc.enabled;
  }
}
// The MCS list has no dates of the ledger to order by, and only a module gives forecasts.
function syncPatientSort(kind) {
  const pick = $("patient-sort"), dates = ["outlook", "next_visit", "no_visit"];
  for (const option of pick.options || []) {
    if (dates.includes(option.value)) {
      // Disabled as well: a browser's own picker may still list a hidden option.
      option.hidden = option.disabled = kind !== "unified" ||
        option.value === "outlook" && !Object.keys(hc.meta?.outlook_kinds || {}).length;
    }
  }
  if (document.body.dataset.listKind !== kind && ["activity", "name", ...(kind === "mcs" ? dates : [])].includes(pick.value)) {
    pick.value = kind === "unified" ? "name" : "activity";
  }
}
// A receipt may become pending while the discard dialog is open. Check again before clearing any draft.
function todayReloadGuard(next) {
  if (next !== "today" || hc.mode !== "today") return () => true;
  const page = hc.page, inScope = careScopeGuard();
  return () => page === hc.page && hc.mode === "today" && inScope() && !page?.querySelector(".hc-today")?.holdForRecord?.();
}
function setScreen(key, options = {}) {
  const resolved = screenRequest(key, options);
  const current = todayReloadGuard(resolved.screen);
  if (!current()) return Promise.resolve(false);
  if (hasEditors(hc.page)) return leaveEditors(hc.page, () => setScreen(key, options), {current});
  if (pendingSnapshotGeneration) invalidateNavBadges();
  usePendingSnapshot();
  key = resolved.screen; options = resolved.options;
  const {keep, position} = patientListTransition(key, options);
  const definition = resolved.definition || hcScreens.definition(key);
  // Only this trip into the same chart has a way back. An explicit date or search takes precedence.
  const origin = hc.mode === "patients" && patientChartOrigin(hc.patient);
  if (origin && origin.screen === key) {
    if (key === "today") options.noticeTarget = origin;
    if (key === "visits" && !options.date && !options.searchTarget && !options.checkTarget && !options.todayTarget) {
      options.date = origin.date;
      options.chartTarget = origin;
    }
  }
  hc.chartOrigin = key === "patients" && options.chartOrigin?.screen === hc.mode ? options.chartOrigin : null;
  keepPrevisitPlace(key === "patients" ? options.linked?.patient ?? options.patient : null);
  if (hc.mode !== key) hc.notice = null;  // a saved write's note belongs to the screen that saved it
  const previousPatient = hc.patient;
  const leavingChats = hc.mode === "chats" && key !== "chats";
  hc.mode = key;
  if (leavingChats && typeof chatDropHiddenReads === "function") chatDropHiddenReads();
  if (key === "patients") preparePatientScreen(options);
  if (key.includes(".")) hc.patient = options.invalidTarget ? null : options.patient ?? options.id ?? hc.patient;
  if (hc.patient !== previousPatient) hc.notice = null;
  if (key === "visits") hc.day = options.date || hc.day || siteToday();
  if (key === "office") hc.officeSection = officeSection(options.section);
  ++state.patientRequest; ++hc.linkRequest; hcScreen();
  livePatientSearch.cancel(); stopPatientListRead(); stopPatientReads();
  state.project = null; closeDetail();
  // A notification may show the MCS reader before its patient has been verified.
  sectionReads.context.cancel(); $("patient-context").replaceChildren();
  if (state.sideProject != null) loadSideStatus();
  scroller().scrollTop = 0;
  const view = key === "patients" ? hc.patientView : "";
  shell.setMode(key, view);
  const kind = definition ? screenListKind(definition) : "none";
  const project = options.invalidTarget || options.item ? null :
    options.project ?? (view === "mcs" && !options.directory ? state.lastProject : null);
  state.openPatient = null; state.patients = [];
  if (!keep) {
    ++hc.request;
    hc.peopleRead = null;
    $("patients").replaceChildren(el("p", "患者一覧を読み込んでいます。", "empty is-loading", {role: "status"}));
    $("patient-count").textContent = ""; $("more-patients").hidden = true;
    $("directory-filter").replaceChildren(); $("directory-count").textContent = "";
    $("patients").removeAttribute("aria-busy");
  } else markPatient(hc.patient);
  syncPatientSort(kind);
  document.body.dataset.listKind = kind;
  const search = $("patient-search");
  clearSearchError(search);
  if (options.openRoom && !hc.enabled) search.value = "";
  search.maxLength = kind === "hc" ? LEDGER_SEARCH_LIMIT : 200;
  syncPatientIdOption();
  search.placeholder = search.dataset.fullHint = kind === "mcs" ? "患者名・MCS ID" :
    kind === "unified" ? "氏名・かな・患者ID・MCS ID" : "氏名・かな・患者ID";
  search.setAttribute("aria-label", search.placeholder + "で検索");
  if (hc.enabled || hc.summary) renderScreenNav();
  if (options.item && hc.scope === "all") writeHashParams(new URLSearchParams({item: options.item}));
  // A reload must not turn an unverified patient shortcut into an independent room link.
  else if (!options.invalidTarget) writeScreenHash({project: options.linked || options.info ? null : project});
  let listed;
  shell.loadDirectory = null;
  if (kind === "mcs" && !options.item) {
    const reading = key !== "chats";
    listed = loadPatients(false, {project: reading ? project : null,
      selection: !reading || options.invalidTarget ? "none" : "first"});
  }
  else if (!keep && (kind === "hc" || kind === "unified")) {
    const load = () => loadHcPatients({position}).catch(fail);
    // A direct register link verifies its own patient. Fetch the hidden directory only on demand.
    if (kind === "unified" && view === "unified" && hc.patient != null && options.tab === "edit") {
      hc.people = [];
      shell.loadDirectory = load;
    } else listed = load();
  }
  // The MCS reader and the chat deck replace the panel directly, without mounting an hcMain page.
  if (view === "mcs" || key === "chats") hc.page = null;
  const shown = definition.show({...options, project});
  // Move out of the closing menu once navigation is allowed. A late read must not steal focus.
  if (options.focusHeading) $("patient-name").focus({preventScroll: true});
  // A unified directory is independent of the explicit room verified by openRoomTarget.
  // A linked action must run as soon as that room opens, before a later action can replace it.
  // In an MCS-only list the list read itself selects the room, so it must still finish first.
  if (kind === "unified" && options.openRoom) return Promise.resolve(shown);
  return Promise.all([listed, shown]);
}
// Compatibility for the one-release-old mode names used inside existing cards and tests.
function setMode(mode) {
  const legacy = LEGACY_MODE_MAP[mode] || {screen: mode};
  return setScreen(legacy.screen, legacy);
}
async function loadNotification(item) {
  const request = state.patientRequest, detail = state.detailRequest, sameReader = postReadGuard();
  const lookup = pendingNotification = sectionReads.main.begin(
    () => request === state.patientRequest && detail === state.detailRequest);
  let target, message = "通知の投稿を確認できません。元の通知を開き直すか、一覧から患者を選んでください。";
  try {
    target = await api("item", {item}, {signal: lookup.signal});
  } catch (error) {
    message = error.message || message;
  } finally {
    if (pendingNotification === lookup) pendingNotification = null;
  }
  if (!lookup.current() || !sameReader()) return;
  if (target?.item_id === item && Number.isSafeInteger(target.project_id) && target.project_id > 0 &&
      Number.isSafeInteger(target.message_id) && target.message_id > 0) {
    if (scopeAllowsProject(target.project_id)) return openLinkedMessage(target.project_id, target.message_id);
    message = "現在の表示範囲にはありません。範囲を確かめてから、元の通知を開き直してください。";
  }
  patientUnavailable("通知の投稿を開けませんでした", message);
  if (!hc.enabled) return loadPatients(false, {selection: "none"});
}
// A notification opened in the current tab, or Back to its previous screen, only
// changes the fragment. Our own replaceState calls never emit hashchange.
function watchScreenLinks() {
  installCareSearch();
  globalThis.addEventListener?.("hashchange", event => {
    if (event.newURL === location.href) restoreScreenFromHash({sameTab: true}).catch(fail);
  });
}
async function restoreScreenFromHash({sameTab = false} = {}) {
  if (closingSession) return;
  // 「戻る」 while a sheet is open closes the sheet and stays: the address returns to the screen still shown beneath.
  // A reread (「更新」, a restored connection) leaves an open sheet as it is.
  if (printReturn) {
    if (sameTab) {
      if (hc.printSheet) hc.printSheet.shut();
      else restorePrintAddress();
    }
    return;
  }
  const params = hashParams();
  if (sameTab && !["item", "screen", "mode", "project", "patient", "id"].some(key => params.has(key))) return;
  const {screen, options} = hashScreenRequest(params);
  if (sameTab) {
    const editing = hasEditors(hc.page);
    let problem;
    if (document.querySelector("dialog[open]")) problem = "確認画面を閉じてから、リンクを開き直してください。";
    else if (params.has("scope") && (params.getAll("scope").length !== 1 || params.get("scope") !== hc.scope)) {
      problem = "表示範囲が異なります。範囲を確かめてから、リンクを開き直してください。";
    } else if (editing && options.invalidTarget) problem = "リンクの指定を確認できません。入力中の画面を残しました。";
    if (problem || editing) writeScreenHash();
    if (problem) {fail(new Error(problem)); return;}
    shell.openList(false);
  }
  return setScreen(screen, options);
}
function linkedRoom(patient, room, target = "") {
  // Mirror the server's omission: a single room carries no project_ids key at all, so channelIds
  // can tell an omitted key apart from a corrupt one.
  const linked = {patient, target, project_id: room.project_id, kind: room.link_kind || room.kind};
  if (Object.hasOwn(room, "project_ids")) linked.project_ids = room.project_ids;
  return linked;
}
function openPatientRoom(patient, room, target = "") {
  return openMcs(room.project_id, linkedRoom(patient, room, target));
}
async function readPatientRoom(linked, shortcut = 1) {
  // This is a patient shortcut, not an independent MCS room selection. The link may have changed.
  if (!Number.isSafeInteger(linked.patient) || linked.patient <= 0 ||
      !visibleChannel(linked) || !scopeAllowsPatient(linked.patient)) return null;
  const data = await api("hc/sheet-timeline", scopeParams({patient: linked.patient, project: linked.project_id, shortcut}));
  if (data.patient?.patient_id !== linked.patient || !sameChannel(data.mcs, linked) ||
      data.mcs.kind !== linked.kind || !timelineMatches(linked, data.timeline)) return null;
  return data.timeline;
}
function openMcs(projectId, linked = null) {
  // Open the exact room on its timeline, even after a search or a different patient view.
  return setScreen("patients", {view: "mcs", project: projectId, linked, openRoom: true});
}
// Patient links always open the same information shown from the directory.
function openPatient(patientId, {back, ...options} = {}) {
  if (back) options.chartOrigin = {...back, patientId, current: careScopeGuard()};
  return setScreen("patients", {...options, patient: patientId, fromPatient: true});
}
// The place in 訪問前の確認 lasts for one trip: the opened post's room and back to the same patient.
function keepPrevisitPlace(patientId) {
  if (hc.previsitPlace?.patient !== patientId) hc.previsitPlace = null;
}
function patientChartOrigin(patientId) {
  const origin = hc.chartOrigin;
  return origin && origin.patientId === patientId && origin.current() ? origin : null;
}
function awaitingChartReturn(origin) {
  return origin.current() && canFocusCareReturn();
}
function canFocusCareReturn() {
  // setScreen starts at the top. A touch scroll or a text selection need not move focus.
  // Mobile Safari can keep focus on the main panel itself after a navigation tap.
  return canFocusCareTarget({allowPanel: true}) && scroller().scrollTop < 2 &&
    globalThis.getSelection?.()?.isCollapsed !== false;
}
// The selected screen is shown by style and exposed to assistive technology.
function markMode(mode) {
  for (const button of ($("hc-modes")?.querySelectorAll("button") || [])) {
    const picked = button.screenKey === mode;
    button.classList.toggle("selected", picked);
    button.setAttribute("aria-current", picked ? "page" : "false");
  }
}
function linkedPatientHeader(projectId) {
  return patientApi("hc/linked", scopeParams({project: projectId, header: 1}));
}
async function showLinkedPharmacyPatient(projectId) {
  if (!hc.enabled) return;
  // Only the latest selection draws its chip, even when the same patient is selected twice in a row.
  const request = ++hc.linkRequest;
  const current = () => request === hc.linkRequest && state.project === projectId;
  if (current()) $("patient-chips").querySelectorAll(".hc-linked").forEach(node => node.remove());
  try {
    const data = await linkedPatientHeader(projectId);
    if (!current()) return;
    const patients = (data.patients || (data.patient ? [data.patient] : [])).filter(person => scopeAllowsPatient(person.patient_id));
    if (data.kind === "facility_group") {
      // One chip for the whole group, however many residents share the room.
      const count = data.residents ?? patients.length;
      if (!Number.isSafeInteger(count) || count < 1) return;
      const label = hc.scope === "all" ? groupLabel(count) : `施設グループ（表示範囲内の入居者${count}名）`;
      const chip = el("span", label, "chip chip-info hc-linked");
      chip.title = "施設グループで共有するMCSの部屋です。ほかの入居者の投稿が含まれることがあります。";
      $("patient-chips").append(chip);
      return;
    }
    const named = sameNameLabels(patients);
    for (const patient of patients) {
      const link = el("button", `患者情報　${named(patient)}`, "chip chip-info hc-linked"); link.type = "button";
      link.title = "患者情報で開く"; link.onclick = () => openPatient(patient.patient_id);
      $("patient-chips").append(link);
    }
  } catch (error) {if (current()) fail(error);}
}
async function initHomecare() {
  try {
    const sent = Date.now();
    const session = await api("session");
    if (closingSession) return;
    hc.csrf = session.csrf; hc.enabled = session.homecare; hc.routes = session.routes; hc.resident = session.resident; hc.user = session.user; hc.login = session.login;
    hc.visitMap = session.visit_map === true;
    hc.routeState = session.route_state;
    hc.tenantAdmin = session.staff_admin === true;
    hc.localAI = session.local_ai === true;
    hc.editorDrafts = session.editor_drafts !== false;
    hc.stamps = session.stamps; hc.vocabulary = session.vocabulary || {}; hc.summary = session.summary;
    hc.roundBatch = session.round_batch;
    if (hc.resident && session.authenticated === false) {closeResidentScreen(); return;}
    hc.readOnly = session.read_only === true;
    hc.officeWide = session.office_wide === true;
    if (hc.resident && hc.user) {
      hc.staffAdmin = session.staff_admin;
      hc.personalViewer = session.personal_viewer;
      hc.device = session.device || null;
      watchResidentSession(sent);
      // On a shared workstation the initial idle limit can close and clear the document immediately.
      if (closingSession) return;
    }
    const tools = $("viewer-tools");
    tools.hidden = !(hc.readOnly && hc.resident && hc.user);
    // Shared devices must keep the current identity and the staff switch within reach.
    document.body.classList.toggle("retain-account", isSharedPC() || !tools.hidden || (hc.enabled && !hc.resident));
    if (!tools.hidden) {
      hc.actor = hc.user.staff_id;
      $("viewer-name").replaceChildren(icon("user"), el("span", hc.user.name), icon("chevron"));
      $("viewer-session").onclick = signOut;
      $("viewer-devices").onclick = () => showDeviceGuide(hc.user, {personal: session.personal_viewer === true});
    }
    $("read-only").hidden = Boolean(opsAvailable());
    $("local-badge").hidden = Boolean(hc.resident);
    loadSections();
    if (!hc.enabled) {
      hc.patientView = "mcs";
      if (!await loadScopeBar()) return;
      watchScreenLinks();
      $("hc-tools").hidden = !hc.summary;
      const params = hashParams();
      if (!params.has("item") && !params.has("project") && (params.has("patient") || params.has("id"))) {
        await setScreen("patients", {view: "mcs", invalidTarget: true});
      } else if (!hc.summary && !params.has("item") && !params.has("project")) {
        await setScreen("chats");
      } else await restoreScreenFromHash();
      return;
    }
    // A plain all-scope deck does not need facility choices. Every scoped link still waits.
    const plainDeck = params => [...params.keys()].every(key => ["screen", "scope"].includes(key)) &&
      params.getAll("screen").length <= 1 && (params.get("screen") ?? "chats") === "chats" &&
      params.getAll("scope").length <= 1 && (params.get("scope") ?? "all") === "all" &&
      hashScreenRequest(params).screen === "chats";
    const readPlaces = () => api("hc/facilities").catch(() => null);
    const deferPlaces = plainDeck(startupHashParams()) && plainDeck(hashParams());
    const [meta, staff, places] = await Promise.all([
      api("hc/meta"), api("hc/staff"), deferPlaces ? null : readPlaces(),
    ]);
    if (closingSession) return;
    hc.meta = meta;
    Object.assign(VISIT_STATUS, meta.code_labels?.["core.visit.status"]);
    installStaff(staff.items);
    const startupHash = startupHashParams();
    const setupStaff = !hc.staff.length && !startupHash.get("screen") && !startupHash.get("mode") &&
      !startupHash.has("project") && !startupHash.has("item");
    const earlyDeck = deferPlaces && !setupStaff && plainDeck(hashParams());
    const facilities = earlyDeck ? {items: []} : deferPlaces ? await readPlaces() : places;
    if (closingSession || !await loadScopeBar(facilities)) return;
    watchScreenLinks();
    $("hc-tools").hidden = false;
    installAccountMenu();
    let actorChoice = 0;
    $("hc-actor").onchange = () => {
      const choice = ++actorChoice;
      const next = $("hc-actor").value;
      if (String(hc.actor || "") === next) return;
      // The patient sheet includes operator-specific messages even when no form is dirty.
      const reloadForActor = hc.page?.isConnected && hc.page.reloadForActor &&
        (hc.page.querySelector(".hc-sheet") || hc.actor && hasEditors(hc.page)) ? hc.page.reloadForActor : null;
      // Input made before anyone was chosen belongs to whoever is chosen now: refresh around it, never rebuild it.
      const keepInput = !hc.actor && ["visits", "office"].includes(hc.mode) &&
        (hasEditors(hc.page) || [...hc.page?.querySelectorAll("form") || []].some(form => form.refreshActor));
      const change = () => {
        $("hc-actor").value = next;
        dismissDirectoryReturn();
        hc.chartOrigin = null;
        hc.actor = next ? Number(next) : null;
        for (const editor of document.querySelectorAll("[data-draft-bound]")) editor.refreshDraftActor?.();
        updateAccountMenu();
        // Another operator: the chat deck forgets what the previous one read and saved.
        if (typeof chatCheckEpoch === "function") chatCheckEpoch();
        if (typeof startNotificationCenter === "function") startNotificationCenter();
        for (const control of $("patient-chips").querySelectorAll(".actor-restricted")) control.refreshActor();
        if (reloadForActor) {
          // Only a confirmed switch may expire operator-specific reads.
          for (const control of hc.page?.querySelectorAll(".actor-restricted") || []) control.refreshActorRead?.();
          return reloadForActor();
        }
        if (!keepInput && hc.mode === "visits") return showDay(hc.day || siteToday());
        if (!keepInput && hc.mode === "office") showOffice();
        else if (hc.mode === "collab" && typeof showCollab === "function") showCollab({section: collabState.tab});
        else for (const control of hc.page?.querySelectorAll(".actor-restricted") || []) control.refreshActor();
      };
      // Switching the operator also rebuilds the shared messages and tasks, including open editors.
      const rebuild = !keepInput && ["office", "visits", "collab"].includes(hc.mode);
      if (reloadForActor || rebuild && hasEditors(hc.page)) {
        $("hc-actor").value = hc.actor || "";
        const allowed = careScopeGuard(), canLeave = todayReloadGuard(hc.mode);
        const {page, patient, mode, csrf} = hc, level = hc.meta?.write_level;
        const current = () => choice === actorChoice && allowed() && canLeave() && page === hc.page &&
          patient === hc.patient && mode === hc.mode && csrf === hc.csrf && level === hc.meta?.write_level &&
          (!next || hc.staff.some(row => row.active && String(row.staff_id) === next));
        if (!current()) return;
        return leaveEditors(hc.page, change, {current, rechecksEditors: Boolean(reloadForActor && hc.mode === "patients")});
      }
      change();
    };
    installQuickCreate();
    updateAccountMenu();
    if (typeof startNotificationCenter === "function") startNotificationCenter();
    state.onSelect = showLinkedPharmacyPatient;
    state.onSearch = () => {
      switch (document.body.dataset.listKind) {
        case "mcs": return loadPatients();
        case "unified":
        case "hc": return loadHcPatients({searchMode: "submit"}).catch(fail);
      }
    };
    if (setupStaff) await setScreen("office", {section: "staff"});
    else {
      const opening = restoreScreenFromHash();
      if (earlyDeck) {
        // Append only. A scope change during the read must keep its selection and status.
        const revision = facilityOptionsRevision;
        const choices = readPlaces().then(rows => {
          if (closingSession || revision !== facilityOptionsRevision) return;
          if (rows) $("hc-scope").append(...facilityScopeChoices(rows.items || []));
          else if (hc.scope === "all" && $("hc-scope").value === "all") scopeNote("施設の一覧は取得できませんでした。「更新」を押してください。");
        });
        await Promise.all([opening, choices]);
      } else await opening;
    }
    // A ledger screen reads nothing that carries the collection status. The counts name the generation, so ask once
    // now instead of leaving a failed collection unsaid until the first minute's check.
    await pendingBadges?.done;
    if (state.generation && !state.pipeline) await checkSnapshotGeneration();
  } catch (error) {
    if (closingSession) return;
    patientUnavailable("画面を開けませんでした", "「更新」を押してください。");
    fail(error);
  }
}
// Deferred screen scripts (pharmacy.js, summary.js) register after this one, and the session request
// can answer in between: start once every screen is registered.
document.addEventListener("DOMContentLoaded", () => initHomecare());
