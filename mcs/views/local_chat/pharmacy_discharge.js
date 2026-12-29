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
  const pending = row => row.stale || !["confirmed", "excluded"].includes(row.state);
  if (!headers.length) result.append(el("p", "退院の記録はまだありません。", "hc-quiet"));
  for (const header of headers) {
    const section = el("div", null, "hc-section-body", el("h4", dischargeName(header)));
    const details = el("details", null, "hc-details", el("summary", "退院日・資料・本人と家族の希望"), dischargeFacts(header));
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
    const lines = data.items.filter(item => item.transition_id === header.root_id).sort((a, b) => Number(pending(b)) - Number(pending(a)));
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
