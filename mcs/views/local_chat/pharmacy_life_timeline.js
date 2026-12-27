"use strict";
const LIFE_ORDER = {waking: "起床", breakfast: "朝食", lunch: "昼食", daycare: "通所", dinner: "夕食",
  bedtime: "就寝", other: "その他", prn: "頓用", unknown: "定時予定に置けない薬"};
function lifeOrderBasis(patient, row, original, reload) {
  const label = ["処方 " + row.prescription_id, "第" + row.prescription_version + "版", row.position + "行目",
    row.issued_on, row.institution].filter(Boolean).join(" ・ ");
  return pharmacyEvidence(label, async () => {
    const {items} = await original("hc/pharmacy/prescriptions", {id: row.prescription_id});
    const rx = items?.[0];
    return rx?.patient_id === patient && rx.prescription_id === row.prescription_id &&
      rx.version === row.prescription_version && !rx.voided_at ? rxSummary(rx) : null;
  }, reload);
}
function lifeOrder(row, patient, original, reload) {
  return el("div", null, "hc-section-body", el("strong", row.drug_name),
    row.drug_code ? el("p", "薬品コード " + row.drug_code, "hc-quiet") : null,
    row.reason ? el("p", row.reason, "state-note") : null,
    el("p", [row.usage, rxDose(row) || "量未確認"].filter(Boolean).join(" ・ ")),
    el("p", (row.start || "開始日不明") + " 〜 " + (row.end || "終了日不明"), "hc-quiet"),
    lifeOrderBasis(patient, row, original, reload));
}
function lifeScene(data, scene, original, reload, valid, saved) {
  const place = el("div", null, "hc-section-body", el("strong", "生活と分担"));
  const orders = el("div", null, "hc-section-body", el("strong", scene === "unknown" || scene === "prn" ? "処方" : "処方上の予定"));
  const rules = data.rules.filter(r => r.scene === scene), rows = data.items.filter(r => r.scene === scene);
  if (!rules.length) place.append(el("p", "時刻・担当未確認", "hc-quiet"));
  for (const rule of rules) {
    place.append(el("p", lifeTitle(rule)), lifeBasis(rule));
    if (rule.unconfirmed) place.append(el("p", "時刻・担当を確認してください。", "state-note"));
  }
  for (const change of data.exceptions.filter(c => c.scene === scene)) place.append(lifeChangeBasis(change));
  if (!rows.length) orders.append(el("p", "対応する処方を確認できません。", "hc-quiet"));
  for (const row of rows) {
    const order = lifeOrder(row, data.patient_id, original, reload);
    order.append(lifeProgress(data, row, valid, saved));
    orders.append(order);
  }
  return el("section", null, "hc-section-body", el("h4", LIFE_ORDER[scene]), el("div", null, "period-fields", place, orders));
}
function pharmacyLifeTimeline(patient, current, options = {}) {
  let day = options.day, scene = "", saved = false;
  return pharmacyReadPanel(patient, "生活と服薬", async (reload, valid, summary, original) => {
    const data = await original("hc/pharmacy/life-timeline", day ? {day} : {});
    if (data.patient_id !== patient || day && data.day !== day || data.items.some(r => r.day !== data.day)) throw new Error();
    day = data.day;
    const list = el("div", null, "previsit-lines");
    const pick = field(["scene", "場面", "select", {"": "すべての場面", ...LIFE_ORDER}], scene, "timeline");
    const input = pick.querySelector("select"), body = el("div", null, "previsit-lines");
    const move = value => {day = value; summary.focus(); reload();};
    const refresh = () => {saved = true; summary.focus(); return reload();};
    const show = () => {
      const scenes = scene ? [scene] : Object.keys(LIFE_ORDER).filter(key =>
        [data.items, data.rules, data.exceptions].some(rows => rows.some(row => row.scene === key)));
      body.replaceChildren(...scenes.map(key => lifeScene(data, key, original, reload, valid, refresh)));
      if (!scenes.length) body.append(el("p", "この日に対応する分担・処方は見つかりません。", "hc-quiet"));
    };
    input.onchange = () => {
      if (!valid() || hasEditors(list)) {input.value = scene; return;}
      scene = input.value;
      show();
    };
    show();
    if (saved) {
      list.append(el("p", "記録を保存しました。", "state-note", {role: "status"}));
      saved = false;
    }
    const update = el("button", "この日の記録を再読込", "text-button", {type: "button", onclick: () => move(day)});
    list.append(lifeDayControl(day, move, () => hasEditors(list)), pick, update, body, lifeUnmatched(data, valid, refresh));
    return list;
  }, {current, className: "hc-details"});
}

const LIFE_EVENTS = {prepare: "準備", carry: "持参", assist: "介助", use: "使用回との対応"};
function lifeUseLabel(use) {
  return [use.drug_name, use.observed_at?.replace("T", " ") || "使用日不明", use.informant, outcomeResult(use),
    "記録 " + use.outcome_id + " ・ 第" + use.version + "版"].filter(Boolean).join(" ・ ");
}
function lifeUseBasis(use) {
  const proposal = {patient_id: use.patient_id, inquiry_id: use.inquiry_id, version: use.inquiry_version};
  return el("details", null, "hc-details", el("summary", lifeUseLabel(use)),
    kv([["出所", OUTCOME_SOURCE[use.source_kind]], ["記録", use.evidence],
      ["元の使用回", use.use_id ? use.use_valid ? "使用 " + use.use_id + " ・ 第" + use.use_version + "版" : "訂正済み・再確認" : ""],
      ["記録日時", fmt(use.created_at)]].filter(([, value]) => value)),
    proposalOutcomes(proposal, use.kind === "use" && use.result === "used" && use.source_kind === "direct" ? use : null));
}
function lifeObservationDetail(row) {
  return el("details", null, "hc-details", el("summary", homeObservationText(row)), homeObservationBasis(row));
}
function lifeEventEditor(data, row, valid, reload, old = null, cancel = false) {
  const patient = data.patient_id, label = cancel ? "記録を取り消す" : old ? "記録を訂正" : "準備・持参・介助や使用回の対応を記録";
  const target = row || old, fixed = cancel || !row;
  const choices = {"": "選択してください"};
  const add = (kind, key, title) => {
    if (!old || old.kind === kind) choices[kind + "/" + key] = title;
  };
  for (const kind of ["prepare", "carry", "assist"]) add(kind, "", LIFE_EVENTS[kind] + "（分担の指定なし）");
  for (const r of row?.rules || []) {
    if (["prepare", "carry", "assist"].includes(r.role) && !r.unconfirmed) add(r.role, r.rule_id + ":" + r.version, lifeTitle(r));
  }
  const uses = row ? data.unmatched.filter(entry => entry.kind === "outcome").map(entry => entry.record) : [];
  if (row && old?.outcome_id) uses.push(...row.uses.filter(u => u.outcome_id === old.outcome_id));
  for (const u of uses) {
    if (u.kind === "use" && u.result === "used" && u.source_kind === "direct" && !u.use_id && u.precision !== "unknown" &&
        u.prescription_id === row.prescription_id && u.position === row.position && row.timing !== "prn")
      add("use", u.outcome_id + ":" + u.version, "使用回を結ぶ ・ " + lifeUseLabel(u));
  }
  const initial = old ? old.kind + "/" + (old.rule_id ? old.rule_id + ":" + old.rule_version :
    old.outcome_id ? old.outcome_id + ":" + old.outcome_version : "") : "";
  return rxPaperAction(label, () => {
    const guard = patientWriteGuard(patient);
    const spec = [["source", cancel ? "取消理由（必須）" : "誰が何を確認したか（必須）"]];
    if (!fixed) spec.unshift(["action", "確認したこと（必須）", "select", choices]);
    return rxPaperForm(label, "life-event.save", spec, {action: initial, source: cancel ? "" : old?.source || ""}, reload, fields => {
      if (!fields.source.trim() || !(fixed || fields.action)) return "確認した内容と出所を入力してください。";
      const [kind, ref] = (fixed ? initial : fields.action).split("/");
      const key = newRequestKey();
      if (!key) return "受付番号を作れません。画面を更新してください。";
      const values = {patient_id: patient, prescription_id: target.prescription_id, prescription_version: target.prescription_version,
        position: target.position, day: data.day, timing: target.timing, kind, source: fields.source, cancelled: cancel,
        ...lifeReference(ref, kind === "use" ? "outcome" : "rule")};
      return {values, request_key: Date.now() + "-" + key, revision: data.revision,
        supersedes: old?.event_id || null, expected_version: old?.version || 0};
    }, [rxPatient(patient), ["対象", [data.day, homeTiming(target.timing), row ? row.drug_name : LIFE_EVENTS[old.kind], "処方 " + target.prescription_id,
      "第" + target.prescription_version + "版", target.position + "行目"].join(" ・ ")],
    ...(old ? [["変更前", (choices[initial] || LIFE_EVENTS[old.kind]) + " ・ " + old.source]] : [])], {
      draft: [patient, data.day, data.revision, target.prescription_id, target.prescription_version, target.position, target.timing,
        old?.event_id || 0, old?.version || 0, cancel],
      inline: {current: () => valid() && guard() && canWriteNonclinical(), once: true,
        verify: record => record.event_id > 0 && record.patient_id === patient, saved: reload}});
  });
}
function lifeEventBasis(event) {
  return el("details", null, "hc-details", el("summary", LIFE_EVENTS[event.kind] + " ・ " + event.source),
    kv([["記録", event.event_id + " ・ 第" + event.version + "版"], ["記録者", event.actor_name + " ・ " + fmt(event.created_at)],
      ["処方", event.prescription_id + " ・ 第" + event.prescription_version + "版 ・ " + event.position + "行目"],
      ["変更元", event.supersedes && "記録 " + event.supersedes],
      ["時点", event.day + " ・ " + homeTiming(event.timing)],
      ["分担", event.rule_id && event.rule_id + " ・ 第" + event.rule_version + "版"],
      ["使用回", event.outcome_id && event.outcome_id + " ・ 第" + event.outcome_version + "版"]].filter(([, value]) => value)));
}
function lifeProgress(data, row, valid, reload) {
  const editable = hc.actor && canWriteNonclinical() && row.timing !== "unknown";
  const block = el("div", null, "previsit-lines");
  for (const kind of ["prepare", "carry", "assist", "use"]) {
    const found = row.events.filter(e => e.kind === kind);
    if (!found.length && kind !== "use") block.append(el("p", LIFE_EVENTS[kind] + "　未確認", "hc-quiet"));
    for (const event of found) {
      const detail = lifeEventBasis(event);
      if (editable) detail.append(lifeEventEditor(data, row, valid, reload, event), lifeEventEditor(data, row, valid, reload, event, true));
      block.append(detail);
    }
  }
  block.append(el("strong", row.uses.length ? "実際の使用　" + row.uses.length + "回" : "実際の使用　未確認"));
  for (const use of row.uses) block.append(lifeUseBasis(use));
  if (row.reports.length) block.append(el("p", "同じ使用回の報告・再評価", "hc-quiet"), ...row.reports.map(lifeUseBasis));
  if (row.timing !== "unknown" && row.events.some(e => e.kind === "carry") && !row.uses.length)
    block.append(el("p", "持参の記録があります。本人や持参先に、実際に使ったかを確認してください。", "state-note"));
  block.append(el("strong", row.observations.length ? "手元の薬" : "手元の薬　未確認"), ...row.observations.map(lifeObservationDetail));
  if (editable) block.append(lifeEventEditor(data, row, valid, reload));
  if (row.timing !== "unknown") block.append(pharmacyHomeObservations(data.patient_id, valid,
    {target: {prescription_id: row.prescription_id, version: row.prescription_version, position: row.position}}));
  return block;
}
function lifeUnmatched(data, valid, reload) {
  const list = el("div", null, "previsit-lines");
  if (data.unmatched.length) {
    list.append(el("h4", "時点や使用回との対応が未確認"), el("p", "処方や使用回が変わった記録も含みます。使用回数には加えません。", "hc-quiet"));
    for (const {kind, record} of data.unmatched) {
      const detail = kind === "observation" ? lifeObservationDetail(record) :
        kind === "outcome" ? lifeUseBasis(record) : lifeEventBasis(record);
      if (kind === "event" && hc.actor && canWriteNonclinical()) {
        detail.append(el("p", "元の処方や使用回との対応は変えずに、確認内容と出所を訂正できます。", "hc-quiet"),
          lifeEventEditor(data, null, valid, reload, record), lifeEventEditor(data, null, valid, reload, record, true));
      }
      list.append(detail);
    }
  }
  if (data.event_history?.length) {
    const history = el("details", null, "hc-details", el("summary", "この日の訂正・取消履歴"));
    for (const event of data.event_history) {
      history.append(el("p", event.cancelled ? "取消理由" : "変更前の記録", "hc-quiet"), lifeEventBasis(event));
    }
    list.append(history);
  }
  const review = el("details", null, "hc-details", el("summary", "観察の違いと両方の根拠を確認"));
  review.ontoggle = () => {
    if (review.open && valid() && review.children.length === 1) review.append(pharmacyStateReview(data.patient_id, valid));
  };
  list.append(review);
  return list;
}
