"use strict";
// The visit sheet shows only the outstanding counts. Read the actual transitions on demand.
const DISCHARGE_STATES = {unchecked: "未照合", different: "相違あり", inquiring: "照会中", confirmed: "確認済み", excluded: "対象外"};
const DISCHARGE_SCHEDULE = [
  ["hospital", "退院する医療機関（必須）"], ["planned_on", "退院予定日", "date"], ["discharged_on", "実際の退院日", "date"],
  ["cancelled_on", "退院予定の取消日", "date"], ["readmitted_on", "再入院日", "date"], ["document", "退院資料の名前・出所"], ["document_version", "資料の版（整数）", "number"],
  ["received_on", "資料の受領日", "date"], ["patient_wish", "本人の希望"], ["family_wish", "家族の希望"],
  ["support", "支援者・管理方法"], ["next_provider", "次の処方元"],
];
const DISCHARGE_LINE = [
  ["drug", "薬の名前（必須）"], ["before", "入院前の薬・変更理由"], ["instruction", "退院時の指示・供給日数"],
  ["evidence", "指示の根拠・版"], ["observed", "自宅の現物"], ["observed_source", "現物を確認した人・日時"],
  ["used", "実際の使い方"], ["use_source", "使用を確かめた相手・日時"], ["remaining", "残数（なしは0）"],
  ["unit", "残数の単位"], ["storage", "管理者・保管状況"], ["strength", "規格"], ["form", "剤形"], ["route", "投与経路"],
  ["directions", "用法"], ["period", "対象期間"], ["provider", "処方元"], ["difference", "差異"],
  ["contact", "照会先・連絡方法"], ["answer", "回答・出所"], ["reflection", "記録への反映先"], ["reason", "対象外の理由"],
];
const DISCHARGE_HANDOFF = [["owner_id", "次の担当", "staff"], ["due_on", "再確認日", "date"]];
const dischargeClinical = () => canConfirmClinical() && rxProfession();
const dischargeName = row => [row.details.hospital, row.details.discharged_on || row.details.planned_on || "日付未定",
  row.details.cancelled_on ? "予定取消" : row.details.readmitted_on ? "再入院" : !row.details.discharged_on && "予定", "退院記録 " + row.root_id].filter(Boolean).join(" ・ ");
const dischargeLabel = counts => ["退院時の薬の照合",
  counts?.pending && `未解決 ${counts.pending}件${counts.unassigned ? "（担当未定 " + counts.unassigned + "件）" : ""}`,
  counts?.verify_posts && `投稿の再照合待ち ${counts.verify_posts}件`].filter(Boolean).join("　");

const dischargePending = row => row.stale || !["confirmed", "excluded"].includes(row.state);

function dischargeFacts(row) {
  const fields = row.transition_id ? DISCHARGE_LINE : DISCHARGE_SCHEDULE;
  const missing = row.transition_id ? {before: "未確認", observed: "未確認", used: "未確認", remaining: "未確認",
    instruction: row.prescription_id ? "処方行を参照" : "未確認"} : {document: "未受領"};
  if (row.observation) missing.observed = homeObservationText(row.observation);
  const comparison = ["before", "instruction", "observed", "used"];
  const pairs = fields.filter(([key]) => !comparison.includes(key)).map(([key, name]) =>
    [name.replace("（必須）", ""), row.details[key] || missing[key]]);
  if (row.details.meeting_id) pairs.push(["退院前の会議", row.meeting_date ?
    [row.meeting_date + " 第" + row.details.meeting_version + "版", row.discharge_planned_on && "予定 " + row.discharge_planned_on,
      row.discharge_rx_note, row.medication_handover].filter(Boolean).join(" ・ ") : "会議の版を確認できません"]);
  if (row.post_recorded) pairs.push(["根拠の投稿", row.post_recorded.replace("T", " ")]);
  if (row.post_stale) pairs.push(["根拠の投稿", "元の版を確認できません。選び直してください。"]);
  if (row.prescription_id) pairs.push(["処方の根拠", `処方 ${row.prescription_id} ・ ${row.position}行目 ・ 第${row.prescription_version}版`]);
  if (row.inquiry_id) pairs.push(["照会の根拠", `照会 ${row.inquiry_id} ・ 第${row.inquiry_version}版`],
    ["照会先", row.inquiry_target], ["照会の回答", row.inquiry_mismatch ? "別の退院記録や薬との対応を確認してください。" :
      row.inquiry_version !== row.current_inquiry_version ? "照会の版が変わりました" : row.inquiry_answer || "回答の記録なし"]);
  pairs.push(["次の担当", staffLabel(row.owner_id)], ["再確認日", row.due_on],
    ["記録者", `${staffLabel(row.actor_staff_id)} ・ ${fmt(row.created_at)} ・ 第${row.version}版`]);
  if (!row.transition_id) return kv(pairs);
  const columns = fields.filter(([key]) => comparison.includes(key)).map(([key, name]) =>
    el("div", null, "previsit-lines", el("strong", name), el("p", row.details[key] || missing[key])));
  return el("div", null, "previsit-lines", el("div", null, "period-fields", columns),
    row.observation ? el("details", null, "hc-details", el("summary", "現物確認の根拠"), homeObservationBasis(row.observation)) : null, kv(pairs));
}

async function dischargeSources(patient, entry) {
  const data = await api("hc/pharmacy/discharge", {patient, sources: "1"});
  if (data.patient_id !== patient || !Array.isArray(data.meetings) || !Array.isArray(data.posts?.items)) throw new Error(WRITE_GUARD_MOVED);
  const meetings = {"": "会議との対応なし"}, posts = {"": data.posts.state === "missing" ? "投稿は未取得・対応なし" : "投稿との対応なし"};
  const references = new Map();
  for (const item of data.meetings) {
    meetings[item.meeting_id + ":" + item.version] = [item.meeting_date, "第" + item.version + "版",
      item.discharge_planned_on && "退院予定 " + item.discharge_planned_on].filter(Boolean).join(" ・ ");
  }
  const details = entry?.details || {}, reference = details.post;
  let selected = entry?.post_stale ? "pending" : "";
  for (const {source_id, row_key, source_version, recorded, situation} of data.posts.items) {
    const key = row_key + ":" + source_id;
    posts[key] = recorded.replace("T", " ") + " ・ " + situation;
    references.set(key, {kind: "post", source_id, row_key, source_version});
    if (reference && reference.source_id === source_id && reference.row_key === row_key &&
      reference.source_version === source_version) selected = key;
  }
  if (reference && !selected) {
    selected = "saved";
    references.set(selected, reference); posts.saved = "保存済みの投稿 ・ " + entry.post_recorded.replace("T", " ");
  }
  const saved = details.meeting_id ? details.meeting_id + ":" + details.meeting_version : "";
  if (!Object.hasOwn(meetings, saved)) meetings.pending = "会議を選び直してください";
  if (selected === "pending") posts.pending = "投稿を選び直してください";
  return {spec: [["meeting", "退院前の会議", "select", meetings], ["message", "根拠の投稿（直近25件）", "select", posts]],
    defaults: {meeting: meetings.pending ? "pending" : saved, message: selected}, references};
}

async function dischargeChoices(patient, entry, header) {
  const blocked = new Set();
  const [rx, inquiries, observations] = await Promise.all([
    rxPaperChoices(patient, false, (choices, item) => {
      for (const line of item.lines) choices[[item.prescription_id, item.version, line.position].join(":")] =
        [pharmacyRxLabel(item, line.position), line.drug_name, line.route, line.usage, line.started_on, line.ended_on, "第" + item.version + "版"].filter(Boolean).join(" ・ ");
    }),
    rxPagedChoices(patient, "hc/pharmacy/inquiries", (choices, item) => {
      if (item.status !== "withdrawn" && !blocked.has(item.inquiry_id)) inquiriesChoice(choices, item);
    }),
    api("hc/pharmacy/discharge", {patient, observations: header.root_id, version: header.version}),
  ]);
  if (observations.patient_id !== patient || observations.items.some(r => r.patient_id !== patient)) throw new Error(WRITE_GUARD_MOVED);
  // Filter the first page fetched in parallel as well as later pages loaded on demand.
  for (const owner of observations.inquiry_owners) {
    if (owner.transition_id !== header.root_id || owner.root_id !== entry?.root_id) blocked.add(owner.inquiry_id);
  }
  for (const key of Object.keys(inquiries)) if (blocked.has(Number(key.split(":")[0]))) delete inquiries[key];
  const home = {"": "この退院記録で個別に入力"};
  for (const r of observations.items) home[r.observation_id + ":" + r.version] = [homeObservationText(r),
    r.targets.map(homeTargetText).join(" ／ "), "観察 " + r.observation_id].join(" ・ ");
  let linked = entry?.details.observation_id ? entry.details.observation_id + ":" + entry.details.observation_version : "";
  if (!Object.hasOwn(home, linked)) {
    home.pending = "現物の記録が変更済みです。選び直してください";
    linked = "pending";
  }
  function inquiriesChoice(choices, item) {
    choices[[item.inquiry_id, item.version].join(":")] = [item.to_whom, item.target_drug, item.content,
      item.answer || "回答の記録なし", "第" + item.version + "版"].filter(Boolean).join(" ・ ");
  }
  const saved = entry?.prescription_id ? [entry.prescription_id, entry.prescription_version, entry.position].join(":") : "";
  const asked = entry?.inquiry_id ? [entry.inquiry_id, entry.inquiry_version].join(":") : "";
  // An old or off-page source needs a deliberate choice. Never drop one on a handover.
  const missing = "元の記録を確かめて選び直してください";
  if (saved && !Object.hasOwn(rx, saved)) rx.pending = missing;
  if (asked && !Object.hasOwn(inquiries, asked)) inquiries.pending = missing;
  rx[""] = "処方行との対応なし";
  inquiries[""] = "照会記録との対応なし";
  return {spec: [["rx", "台帳の処方行", "select", rx], ["inquiry", "台帳の照会・提案", "select", inquiries],
    ["home", "訪問先で確認した現物", "select", home]],
    defaults: {home: linked, rx: rx.pending ? "pending" : saved, inquiry: inquiries.pending ? "pending" : asked}};
}

const CONTINUATION_REASONS = {
  hospital: "入院", overnight: "外泊", short_stay: "短期入所", visit_pause: "訪問の休止", readmitted: "再入院",
  open_end: "終了日が未定", same_day: "開始と終了が同じ日", check_inpatient_use: "入院中の持参薬の使用を確認",
  use_unknown: "実際の使い方が未確認", planned_only: "退院は予定の段階", plan_replaced: "変更前の退院予定",
  plan_cancelled: "取り消した退院予定", discharge_date_unknown: "実際の退院日が不明", discharged: "退院",
  check_restart: "退院後の指示を確認", instruction_difference: "退院時の指示との違いあり", check_remaining: "残数を確認",
  reconciliation_pending: "退院時の照合が未完了", evidence_changed: "根拠の記録に変更あり", target_unknown: "対象の薬が未特定",
  timing_mismatch: "処方と現物の服用時点が不一致", schedule_mismatch: "包の対象日が服用期間や指定日と不一致",
  pack_set: "包のセットあり", pack_empty: "包は空", pack_unclear: "包の状態を区別できず", not_witnessed: "職員の現認なし",
  pack_time_unknown: "包の対象日か服用時点が不明", residency_start: "施設に入居", residency_end: "施設から退居",
  previous_period_unknown: "前回の服用期間が未確定", previous_start_unknown: "前回の開始日が不明", previous_end_unknown: "前回の終了日が不明",
  proposed_end_unknown: "今回の終了日が未定", schedule_unconfirmed: "服用日の指示が未確認",
  other_source: "処方元が異なる", source_unknown: "処方元を照合できず",
};
const continuationPeriod = (start, end) => start && start === end ? start :
  start || end ? (start || "開始日不明") + " 〜 " + (end || "終了日未定") : "日付不明";

// A correction outside the checked period can remove a discharge from the result altogether.
async function continuationDischarge(ref, patient, original) {
  const data = await original("hc/pharmacy/discharge", {});
  if (data?.patient_id !== patient || !Array.isArray(data.items)) return null;
  const kept = (id, version) => data.items.find(row => row.root_id === id && row.version === version);
  const header = kept(ref.transition_id, ref.transition_version);
  const line = ref.root_id && ref.root_id !== ref.transition_id ? kept(ref.root_id, ref.version) : header;
  if (!header || !line || line !== header && line.transition_id !== header.root_id) return null;
  return {header, line};
}

// What the saved reference points at, and the exact edition to look for when it is opened.
function continuationSource(item, patient, original) {
  const ref = item.reference;
  const kept = (rows, key, id, version) => rows?.find(row => row[key] === id && row.version === version);
  const sheet = async () => {
    const data = await original("hc/patient", {});
    return data.patient?.patient_id === patient ? data : null;
  };
  if (ref.transition_id) return ["退院記録 " + ref.transition_id + " ・ 第" + ref.transition_version + "版", async () => {
    const record = await continuationDischarge(ref, patient, original);
    if (!record) return null;
    const {header, line} = record;
    return el("div", null, "previsit-lines", el("strong", dischargeName(header)),
      dischargeFacts(header), line === header ? null : dischargeFacts(line));
  }];
  if (ref.absence_id) return ["不在の記録 " + ref.absence_id + " ・ 第" + ref.version + "版", async () => {
    const row = kept((await sheet())?.absences, "absence_id", ref.absence_id, ref.version);
    return row && kv([["種類", ABSENCE_KINDS[row.kind]], ["不在期間", continuationPeriod(row.started_on, row.ended_on)], ["メモ", row.note]]);
  }];
  if (ref.residency_id) return ["入退居の記録 " + ref.residency_id + " ・ 第" + ref.version + "版", async () => {
    const data = await sheet(), stay = data?.patient.current_residency;
    // Moving to another room need not change either boundary of a stay.
    const same = (reason, day) => !item.reasons.includes(reason) || day === item.starts_on;
    return data && (stay?.residency_id === ref.residency_id ?
      Number.isSafeInteger(ref.version) && stay.version === ref.version &&
      same("residency_start", stay.started_on) && same("residency_end", stay.ended_on) &&
      kv([["入居先", stay.label], ["入居期間", continuationPeriod(stay.started_on, stay.ended_on)]]) :
      el("p", "現在の入居先の記録ではありません。施設の画面で入退居を確認してください。"));
  }];
  if (ref.observation_id) return ["訪問先の現物記録 " + ref.observation_id + " ・ 第" + ref.version + "版", async () => {
    const data = await original("hc/pharmacy/home-observations", {});
    const row = data.patient_id === patient && kept(data.items, "observation_id", ref.observation_id, ref.version);
    return row?.current === true && !row.visit_cancelled &&
      Number.isSafeInteger(ref.visit_version) && row.current_visit_version === ref.visit_version &&
      el("div", null, "previsit-lines", el("strong", homeObservationText(row)), homeObservationBasis(row));
  }];
  if (ref.prescription_id) return ["処方 " + ref.prescription_id + " ・ 第" + ref.version + "版", async () => {
    const {items} = await original("hc/pharmacy/prescriptions", {id: ref.prescription_id});
    const rx = items?.[0];
    return rx?.patient_id === patient && rx.prescription_id === ref.prescription_id && !rx.voided_at && rx.version === ref.version ?
      rxSummary(rx) : null;
  }];
  return null;
}

// Check one saved prescription against stays, discharges and packs, on demand and without writing. ``position`` and
// ``lines`` use the saved row numbers, never the display order. ``current`` is the registered new prescription.
// Nothing is kept: opening reads again, and an original is read only after the same check is still current.
// The result is null when a saved identifier is missing, so test it before appending.
function pharmacyContinuation({patient, prescription, version, position = null, through = "", current: compared = null}, active,
    {lines = [], origin = null, drug = null} = {}) {
  const id = value => Number.isSafeInteger(value) && value > 0;
  if (![patient, prescription, version].every(id) || (position === null ? origin || drug !== null || !lines.length : !id(position)) ||
      drug !== null && (typeof drug !== "string" || !drug.trim()) ||
      compared && (!id(compared.prescription_id) || !id(compared.version) || compared.prescription_id === prescription)) return null;
  const params = {patient, part: "care-transitions", prescription, version, ...(position && {position}), ...(through && {through}),
    ...(compared && {current: compared.prescription_id, current_version: compared.version})};
  const label = position ? ["この薬の継続を確認", drug, through && through + "まで"].filter(Boolean).join("　") : "前回の薬の継続を確認";
  const matches = data => data?.patient_id === patient && data.prescription_id === prescription && data.version === version &&
    (data.position ?? null) === position && (data.through || "") === through &&
    (data.current?.prescription_id ?? null) === (params.current ?? null) &&
    (data.current?.version ?? null) === (params.current_version ?? null) &&
    typeof data.revision === "string" && data.revision.trim() &&
    (!position || typeof data.drug_name === "string" && data.drug_name.trim() && (!drug || data.drug_name === drug));
  const panel = pharmacyReadPanel(patient, label, async (reload, valid, summary, original) => {
    const stop = (state, text) => {
      if (valid()) summary.textContent = label + "　" + state;
      return el("p", text, "state-note", {role: "alert"});
    };
    let data;
    try {data = await api("hc/pharmacy/discharge", params);}
    catch (error) {
      // Retrying the same edition cannot succeed. The caller has to choose the prescription again.
      if (error?.code === "version_conflict") return stop("処方が変わりました", "処方の版が変わりました。画面を更新して、処方を選び直してください。");
      throw error;
    }
    // Discharge details are free text. The prescription's own name belongs to the checked edition and stored row.
    const names = position ? new Map([[position, data?.drug_name]]) : new Map(lines.map(line => [line.position, line.drug_name]));
    if (!matches(data) || !Array.isArray(data.items) ||
        data.items.some(item => !item?.reference || !["linked", "unknown"].includes(item.scope) || typeof item.hold !== "boolean" ||
          !Array.isArray(item.reasons) || !Array.isArray(item.positions) ||
          !item.positions.length || !item.positions.every(n => names.has(n)))) {
      return stop("照合できません", "処方の行を照合できません。画面を更新して、処方を選び直してください。");
    }
    // A correction can leave the medicine untouched while replacing the discharge date or source.
    if (origin) {
      const changed = data.items.some(({reference: ref}) =>
        ref.transition_id === origin.transition_id && ref.transition_version !== origin.transition_version ||
        ref.root_id === origin.root_id && (ref.version !== origin.version || ref.transition_id !== origin.transition_id));
      const included = data.items.some(({reference: ref}) => ref.root_id === origin.root_id);
      if (changed || !included && !await continuationDischarge(origin, patient, original)) {
        if (valid()) summary.textContent = label + "　退院記録が変わりました";
        return readProblem("退院記録が変わりました。最新の記録で確認してください。", null, origin.reload, valid);
      }
    }
    // Without a proposed end the server holds every course. That is how this check was asked, not a finding about the drug.
    const items = data.items.map(item => ({...item, reasons: item.reasons.filter(reason => through || reason !== "proposed_end_unknown")}))
      .filter(item => item.reasons.length)
      .sort((a, b) => Number(b.hold) - Number(a.hold) || Number(a.scope === "unknown") - Number(b.scope === "unknown"));
    const box = el("div", null, "previsit-lines");
    if (position) box.append(el("p", `処方 ${prescription} ・ 第${version}版 ・ ${position}行目　${data.drug_name}`, "hc-quiet"));
    if (!through) box.append(el("p", "今回の終了日を指定せずに照合しています。", "hc-quiet"));
    if (!items.length) box.append(el("p", "入退院・外泊・入退居・現物の記録に、確認が必要なものは見つかりません。"));
    for (const item of items) {
      const targets = item.positions.map(n => (names.get(n) || "薬名の記録なし") + "（" + n + "行目）").join("、");
      const starts = item.reference.current_starts?.map(({starts_on, timings}) => starts_on + " " + rxTimings(timings)).join("、");
      const source = continuationSource(item, patient, original);
      const own = origin && item.reference.root_id === origin.root_id && item.reference.version === origin.version;
      // The heading already says that the drug is not identified.
      const reasons = item.reasons.filter((reason, _, all) => reason !== "target_unknown" || all.length === 1)
        .map(reason => Object.hasOwn(CONTINUATION_REASONS, reason) ? CONTINUATION_REASONS[reason] : "原本の確認が必要");
      const linked = item.scope === "linked";
      box.append(el("div", null, "previsit-lines", el("strong", linked ? "対象薬　" + targets : "対象の薬を特定できません"), kv([
        ["影響を否定できない薬", linked ? null : targets],
        ["時点・期間", (item.timing ? homeTiming(item.timing) : "服用時点は特定できません") + " ・ " + continuationPeriod(item.starts_on, item.ends_on)],
        [item.hold ? "確認が必要な理由" : "参考", [...new Set(reasons)].join("、")],
        ["今回の処方の初回", starts],
        ["元の記録", own ? "この退院記録" : source ? null : "参照先を確認できません"],
      ]), own || !source ? null : pharmacyEvidence(source[0], async () => {
        const checked = await original("hc/pharmacy/discharge", {...params, revision: data.revision});
        if (!matches(checked) || checked.revision !== data.revision || checked.drug_name !== data.drug_name) {
          reload.hold("照合の根拠が変わりました。処方を確認し直してください。");
          return null;
        }
        const node = await source[1]();
        return valid() ? node : null;
      }, reload)));
    }
    return box;
  }, {current: active, loading: "入退院・外泊・現物の記録と照合しています…", failure: "継続の確認に必要な記録を読み込めませんでした。"});
  bindDisclosureEscape(panel);
  return panel;
}

const HANDOFF_STATES = {
  before_discharge: "退院前", awaiting_visit: "退院後の初回訪問の実施記録なし", readmitted: "初回訪問の前に再入院",
  superseded: "初回訪問の前に次の退院記録あり", ambiguous_discharge: "同じ日の退院記録が複数あり、初回訪問を特定できません",
  ambiguous_visit: "初回訪問を特定できません", not_recorded: "退院記録は初回訪問より後に登録",
  unknown_time: "退院記録と初回訪問の前後を確認できません",
};
// The first visit is a past state. Keep it beside today's outstanding lines and never add the two, or its own counts, together.
function dischargeHandoff(patient, header, lines, counts) {
  const [row, ...more] = (counts || []).filter(item => item.transition_id === header.root_id);
  if (!row) return null;
  const same = !more.length && row.transition_version === header.version;
  const counted = same && ["minute", "day"].includes(row.status) &&
    [header.version, row.counted_version, row.visit_id, row.visit_version].every(n => Number.isSafeInteger(n) && n > 0) &&
    row.counted_version <= header.version;
  let then = same ? HANDOFF_STATES[row.status] || "初回訪問時の状態を確認できません" : "退院記録の版を照合できません。画面を更新してください。";
  if (counted) {
    const values = [["未照合", row.unchecked], ["担当未定", row.unassigned], ["当時の状態を確認できない", row.unknown]];
    then = values.every(([, n]) => n === 0) ? "未照合・担当未定・確認できない薬なし" :
      values.filter(([, n]) => n !== 0).map(([name, n]) => name + " " + (Number.isSafeInteger(n) && n > 0 ? n + "件" : "不明")).join(" ・ ");
    if (values.filter(([, n]) => n !== 0).length > 1) then += "（同じ薬を重ねて数えることがあります）";
  }
  const open = lines.filter(dischargePending), free = open.filter(line => !line.owner_active).length;
  return el("div", null, "previsit-lines", kv([["初回訪問時", then],
    ["集計の時点", !counted ? null : [row.status === "minute" ? "訪問の終了時刻まで" : "訪問日まで（終了時刻の記録なし）",
      row.counted_version !== header.version && "退院記録の第" + row.counted_version + "版の時点（現在は第" + header.version + "版）"]
      .filter(Boolean).join(" ・ ")],
    ["現在", open.length ? "未解決 " + open.length + "件" + (free ? "（担当未定 " + free + "件）" : "") : "未解決なし"]]),
  !counted ? null : el("div", null, "card-actions", el("button", "初回訪問を開く", "text-button", {type: "button",
    onclick: event => hcNav.openDayVisit(event.currentTarget,
      {patient, visit: row.visit_id, version: row.visit_version, label: "退院後の初回訪問"})})));
}

function dischargeEditor(patient, current, reload, header = null, entry = null) {
  const action = header ? (entry ? "照合を更新" : "薬を追加") : (entry ? "退院の記録を更新" : "新しい退院を記録");
  return rxPaperAction(action, async () => {
    const guard = patientWriteGuard(patient), qualified = dischargeClinical();
    const valid = () => current() && guard() && canWriteNonclinical() && qualified === dischargeClinical();
    const choices = header ? await dischargeChoices(patient, entry, header) : await dischargeSources(patient, entry);
    if (!valid()) throw new Error(WRITE_GUARD_MOVED);
    const spec = header ? [...choices.spec, ...DISCHARGE_LINE, ["state", "照合の状態", "select",
      qualified ? DISCHARGE_STATES : {unchecked: DISCHARGE_STATES.unchecked}]] : [...DISCHARGE_SCHEDULE, ...choices.spec];
    spec.push(...DISCHARGE_HANDOFF);
    const defaults = {...entry?.details, owner_id: entry?.owner_id, due_on: entry?.due_on, ...choices.defaults,
      state: entry?.stale ? "unchecked" : entry?.state || "unchecked"};
    const form = rxPaperForm(action, "discharge.save", spec, defaults, reload, fields => {
      const {rx, inquiry, meeting, message, home, ...values} = fields;
      if (header) {
        if (rx === "pending" || inquiry === "pending") return "元の記録を選び直してください。";
        if (home === "pending") return "現物の記録を選び直してください。";
        if (home && (values.observed || values.observed_source)) return "訪問先の記録を選んだ場合、現物と確認者は元の記録を使います。個別入力を消してください。";
        if (home) [values.observation_id, values.observation_version] = home.split(":").map(Number);
        values.transition_id = header.root_id;
        values.transition_version = header.version;
        if (rx) [values.prescription_id, values.prescription_version, values.position] = rx.split(":").map(Number);
        if (inquiry) [values.inquiry_id, values.inquiry_version] = inquiry.split(":").map(Number);
        if (inquiry && (values.contact || values.answer)) return "台帳の照会を選んだ場合、照会先と回答は元の記録を使います。重複した入力を消してください。";
        if (values.remaining && !values.unit) return "残数の単位を入力してください。";
        if (values.state === "excluded" && !values.reason) return "対象外とする理由を入力してください。";
        if (values.state === "confirmed" && !(values.evidence && (rx || values.instruction) && (home || values.observed &&
          values.observed_source) && values.used && values.use_source)) return "退院時の指示、自宅の現物、実際の使い方と、それぞれの根拠を確かめてください。";
      } else {
        if (values.cancelled_on && values.discharged_on) return "予定の取消日と実際の退院日を同時に登録できません。";
        if (meeting === "pending" || message === "pending") return "根拠を選び直してください。";
        [values.meeting_id, values.meeting_version] = meeting ? meeting.split(":").map(Number) : [null, null];
        values.post = choices.references.get(message) || null;
        if ([values.received_on, values.document, values.document_version].some(Boolean) &&
          !(values.received_on && values.document && values.document_version)) return "退院資料の名前・版・受領日を一緒に入力してください。";
      }
      return {root: entry?.root_id || null, expected_version: entry?.version || 0, values: {...values, patient_id: patient}};
    }, [rxPatient(patient), ...(header ? [["退院の記録", dischargeName(header)]] : [])], {
      draft: [patient, header?.root_id ?? null, header?.version ?? null, entry?.root_id ?? "create", entry?.version ?? 0,
        header ? null : [...choices.references.values()].map(source => [source.source_id, source.row_key, source.source_version])],
      inline: {
      current: valid, once: true, saved: reload, verify: row => row.patient_id === patient && (!entry || row.root_id === entry.root_id),
    }});
    if (header) {
      const grid = form.querySelector(".work-fields");
      for (const [group, keys] of [
        ["規格・用法・保管", ["storage", "strength", "form", "route", "directions", "period", "provider"]],
        ["照会と回答・記録への反映", ["inquiry", "contact", "answer", "reflection"]],
      ]) {
        const section = el("details", null, "hc-details", el("summary", group));
        for (const key of keys) {
          const input = grid.querySelector('[name="' + key + '"]');
          if (input.value) section.open = true;
          section.append(input.closest(".hc-field"));
        }
        grid.insertBefore(section, grid.querySelector('[name="state"]').parentNode);
      }
    }
    return form;
  });
}

function dischargeList(patient, current, data, reload, original) {
  const result = el("div", null, "hc-section-body");
  const history = row => pharmacyEvidence("訂正前の記録を見る", async () => {
    const answer = await original("hc/pharmacy/discharge", {history: row.root_id});
    if (!current() || answer.patient_id !== patient || answer.history?.[0]?.entry_id !== row.entry_id ||
        answer.history.some(item => item.patient_id !== patient || item.root_id !== row.root_id)) return null;
    return el("div", null, "", answer.history.slice(1).map(dischargeFacts));
  }, reload);
  const editable = hc.actor && canWriteNonclinical();
  const headers = data.items.filter(row => !row.transition_id).sort((a, b) => b.root_id - a.root_id);
  const pending = dischargePending;
  if (!headers.length) result.append(el("p", "退院の記録はまだありません。", "hc-quiet"));
  for (const header of headers) {
    const section = el("div", null, "hc-section-body", el("h4", dischargeName(header)));
    const lines = data.items.filter(item => item.transition_id === header.root_id).sort((a, b) => Number(pending(b)) - Number(pending(a)));
    const handoff = dischargeHandoff(patient, header, lines, data.handoff_counts);
    const details = el("details", null, "hc-details", el("summary", "退院日・資料・本人と家族の希望" + (handoff ? "・初回訪問時の確認" : "")),
      handoff, dischargeFacts(header));
    if (header.details.cancelled_on) section.append(el("p", "退院予定を " + header.details.cancelled_on +
      " に取り消しました。計画の見直し候補です。", "hc-quiet"));
    else if (header.details.previous_plan) section.append(el("p", "退院予定を " + header.details.previous_plan +
      " から変更しました。計画の見直し候補です。", "hc-quiet"));
    if (header.stale) section.append(el("p", "退院の根拠を確認できません。会議や投稿を選び直してください。", "state-note"));
    if (header.details.post) details.append(pharmacyEvidence("根拠の投稿を開く", async () => {
      const answer = await original("hc/pharmacy/discharge", {post: header.root_id, version: header.version});
      return current() && answer.patient_id === patient && answer.entry_id === header.entry_id ? el("p", answer.text) : null;
    }, reload));
    if (header.version > 1) details.append(history(header));
    if (editable) details.append(dischargeEditor(patient, current, reload, null, header));
    section.append(details);
    if (lines.some(pending) && (header !== headers[0] || header.details.readmitted_on || header.details.cancelled_on)) {
      section.append(el("h5", "前回の移行から残った確認"));
    }
    for (const line of lines) {
      const status = line.stale ? "根拠が変わりました。再確認が必要です" : DISCHARGE_STATES[line.state];
      const label = [line.details.drug, status, line.owner_active ? staffLabel(line.owner_id) : "担当未定", line.due_on].filter(Boolean).join(" ・ ");
      const row = el("details", null, "hc-details", el("summary", label), dischargeFacts(line));
      if (line.prescription_id) row.append(pharmacyEvidence("元の処方を見る", async () => {
        const {items} = await original("hc/pharmacy/prescriptions", {id: line.prescription_id});
        const rx = items?.[0];
        return current() && rx?.patient_id === patient && rx.prescription_id === line.prescription_id &&
          !rx.voided_at && rx.version === line.prescription_version ? rxSummary(rx) : null;
      }, reload));
      const continuation = pharmacyContinuation({patient, prescription: line.prescription_id,
        version: line.prescription_version, position: line.position}, current, {origin: {
          root_id: line.root_id, version: line.version, transition_id: header.root_id, transition_version: header.version, reload,
        }});
      if (continuation) {
        continuation.onReferenceInvalid = reload.onDenied;
        row.append(continuation);
      }
      if (line.version > 1) row.append(history(line));
      if (editable && (line.state === "unchecked" || dischargeClinical())) row.append(dischargeEditor(patient, current, reload, header, line));
      section.append(row);
    }
    if (editable) section.append(dischargeEditor(patient, current, reload, header));
    result.append(section);
  }
  if (editable) result.append(dischargeEditor(patient, current, reload));
  return result;
}

function pharmacyDischarge(patientId, current, counts) {
  return pharmacyReadPanel(patientId, dischargeLabel(), async (reload, valid, summary, original) => {
    const data = await api("hc/pharmacy/discharge", {patient: patientId});
    if (!valid() || data.patient_id !== patientId || !Array.isArray(data.items) ||
        data.items.some(item => item.patient_id !== patientId)) throw new Error(WRITE_GUARD_MOVED);
    summary.textContent = dischargeLabel(data.counts);
    return dischargeList(patientId, valid, data, reload, original);
  }, {current, initial: dischargeLabel(counts), className: "hc-details"});
}
