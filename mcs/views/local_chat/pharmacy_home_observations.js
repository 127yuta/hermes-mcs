"use strict";
// An observation carries only the explicitly selected targets. Never seed a new visit with the previous result.
const HOME_SOURCE = {direct: "職員が現認", self: "本人の申告", family: "家族の申告", facility: "施設の報告", unknown: "確認できず"};
const HOME_RESULT = {set: "セットあり", empty: "空", unclear: "区別できず"};
const HOME_PLACE = {calendar: "カレンダー", bag: "袋", box: "薬箱", other: "その他"};
const homeTiming = key => RX_TIMINGS[key] || (key === "prn" ? "頓用" : "時点不明");
function homeTargetText(t) {
  return [t.drug_name, t.drug_code && "薬品コード " + t.drug_code, rxDose(t), t.usage, t.institution, t.issued_on, t.storage,
    t.item_key ? "残薬 " + t.item_key + " ・ 第" + t.item_version + "版" :
      "処方 " + t.prescription_id + " ・ 第" + t.prescription_version + "版 ・ " + t.position + "行目",
    t.stale && "変更前の記録"].filter(Boolean).join(" ・ ");
}
function homeObservationText(row, range = row, withinPlace = false) {
  const period = range.starts_on ? (range.starts_on === range.ends_on ? range.starts_on :
    range.starts_on + " 〜 " + range.ends_on) : "対象日不明";
  return [row.cancelled ? "取消" : !row.current ? "訂正前" : row.stale ? "変更前の記録" : "",
    !withinPlace && row.place, !withinPlace && HOME_PLACE[row.place_kind], period, homeTiming(row.timing),
    row.targets?.length === 0 && "薬を特定できず", HOME_SOURCE[row.source], HOME_RESULT[row.result]].filter(Boolean).join(" ・ ");
}
function homeObservationSummary(row, range, count) {
  const period = range.starts_on && range.starts_on !== range.ends_on ?
    range.starts_on + " 〜 " + range.ends_on : range.starts_on || "不明";
  const when = count > 1 ? count + "件の確認日時は詳細に表示" : "確認 " + (row.observed_at?.replace("T", " ") || "日時不明");
  const reasons = [];
  if (row.visit_cancelled) reasons.push("訪問取消");
  else if (row.visit_date !== row.recorded_visit_date) reasons.push(row.recorded_visit_date ? "訪問日変更" : "記録時の訪問日不明");
  if (row.targets.some(t => t.stale)) reasons.push("対象の薬の記録が変更済み");
  const status = row.cancelled ? "取消" : !row.current ? "訂正前" : row.stale ? "変更前の記録" : "";
  const place = status && [row.place, HOME_PLACE[row.place_kind]].join(" ・ ");
  const edition = count === 1 && row.supersedes && row.current ? "訂正後・第" + row.version + "版" : "";
  const source = row.source === "direct" && row.current && !row.stale && !row.witnessed ? "現物の範囲未確認" : "";
  return el("summary", null, "", el("span", null, "state-lines",
    el("span", [status, edition, place, HOME_RESULT[row.result], HOME_SOURCE[row.source]].filter(Boolean).join(" ・ ")),
    el("span", "対象 " + period + " ・ " + homeTiming(row.timing), "hc-quiet"),
    el("span", when, "hc-quiet"),
    !row.targets.length ? el("span", "薬を特定できず", "state-note") : null,
    source ? el("span", source, "state-note") : null,
    reasons.length ? el("span", reasons.join("・"), "state-note") : null));
}
function homeObservationBasis(r) {
  return kv([["対象", r.targets.map(homeTargetText).join(" ／ ") || "薬を特定できず"],
    ["確認日時", r.observed_at?.replace("T", " ") || "不明"],
    ["記録時の訪問日", (r.recorded_visit_date || "不明") + " ・ 訪問 " + r.visit_id + " ・ 第" + r.visit_version + "版"],
    ["現在の訪問日", r.visit_date !== r.recorded_visit_date && r.visit_date],
    ["記録者", r.actor_name + " ・ " + fmt(r.created_at)], ["補足", r.note],
    ["記録", "観察 " + r.observation_id + " ・ 第" + r.version + "版"], ["訂正・取消理由", r.reason]].filter(([, value]) => value));
}
// Editions share an identifier, but neither row numbers nor drug names establish a match across edits.
function homePreviousEditions(items, target) {
  const earlier = items.filter(row => row.targets.some(t => target.item_key ?
    t.item_key === target.item_key && t.item_version < target.version :
    t.prescription_id === target.prescription_id && t.prescription_version < target.version));
  if (!earlier.length) return null;
  const title = target.item_key ? "この残薬の以前の版" : "この処方の以前の版（現在の行との対応は未確認）";
  const history = el("details", null, "hc-details", el("summary", title));
  for (const row of earlier) {
    const detail = el("details", null, "hc-details", homeObservationSummary(row, row, 1));
    detail.ontoggle = () => {
      if (detail.open && detail.childElementCount === 1) detail.append(homeObservationBasis(row));
    };
    history.append(detail);
  }
  return history;
}
function homeReference(target) {
  const {prescription_id, prescription_version, position, item_key, item_version, digest} = target;
  return {prescription_id, prescription_version, position, item_key, item_version, digest};
}
function homeMatches(t, target) {
  if (!target) return true;
  if (target.item_key) return t.item_key === target.item_key && t.item_version === target.version;
  return t.prescription_id === target.prescription_id && t.prescription_version === target.version &&
    (!target.position || t.position === target.position);
}
function homeEditor(data, valid, refresh, {visit, target}, old = null, cancel = false) {
  const patient = data.patient_id;
  const title = cancel ? "観察を取り消す" : old ? "この観察を訂正" : "新しい観察を記録";
  return rxPaperAction(title, () => {
    const guard = patientWriteGuard(patient);
    const live = () => valid() && guard() && canWriteNonclinical();
    const visits = data.visits.filter(v => v.staff_id === hc.actor && (old ? v.visit_id === old.visit_id :
      !visit || v.visit_id === visit.visit_id && (!visit.version || visit.version === v.version)));
    if (!visits.length) return el("p", "担当する訪問を確認できません。画面を更新して確認してください。", "state-note");
    const choices = {"": "訪問を選択"};
    for (const v of visits) choices[v.visit_id] = [v.visit_date, v.start_time, "訪問 " + v.visit_id].filter(Boolean).join(" ・ ");
    const spec = [["visit", "訪問（必須）", "select", choices]];
    const defaults = {visit: old?.visit_id || visit?.visit_id || "", source: "", result: "unclear", timing: "unknown", place_kind: ""};
    if (!cancel) {
      spec.push(["place_kind", "置き場所の種類（必須）", "select", {"": "選択", ...HOME_PLACE}],
        ["place", "置き場所の名前（必須）"], ["starts_on", "対象の開始日（不明なら両方空欄）", "date"],
        ["ends_on", "対象の終了日（1日分なら開始日と同じ）", "date"], ["timing", "服用時点", "select", {unknown: "時点不明", ...RX_TIMINGS, prn: "頓用"}],
        ["source", "確認方法・情報源（必須）", "select", {"": "選択", ...HOME_SOURCE}],
        ["result", "確認結果", "select", HOME_RESULT], ["day", "確認日（不明なら空欄）", "date"],
        ["time", "確認時刻（不明なら空欄）", "time"], ["note", "補足"]);
      if (old) Object.assign(defaults, old, {day: old.observed_at.slice(0, 10), time: old.observed_at.slice(11), reason: ""});
    }
    if (old) spec.push(["reason", cancel ? "取消理由（必須）" : "訂正理由（必須）"]);
    const form = el("form", null, "visit-task-form"), actions = recordActions(title, () =>
      leaveEditors(form, () => refresh(), {reloading: true, current: live}));
    const grid = el("div", null, "work-fields", spec.map(s => rxPaperField(s, defaults[s[0]])));
    const selected = [], medicines = el("fieldset", null, "hc-field hc-checks", el("legend", "対象の薬（複数選択可）"));
    if (!cancel) {
      for (const t of data.targets) {
        const checked = old ? old.targets.some(prev => prev.digest === t.digest) :
          Boolean((target?.item_key || target?.position) && homeMatches(t, target));
        const input = el("input", null, "", {type: "checkbox", name: "target", value: t.digest, checked});
        selected.push({t, input});
        medicines.append(el("label", null, "", input, el("span", homeTargetText(t))));
      }
      const unknown = el("input", null, "", {type: "checkbox", name: "unidentified", checked: old?.targets.length === 0});
      medicines.append(el("label", null, "", unknown, el("span", "薬を特定できず")));
      grid.insertBefore(medicines, grid.children[1]);
    }
    const submit = el("button", title, "button button-primary", {type: "submit"});
    actions.controls.append(grid, submit);
    form.append(actions.box);
    const reset = guardForm(form, title);
    bindEditorDraft(form, ["homeObservation", patient, visits.map(v => [v.visit_id, v.version]),
      target || null, old?.observation_id || null, old?.version || 0, cancel], live);
    form.onsubmit = event => {
      event.preventDefault();
      const {visit: id, day, time, reason, ...details} = formValues(grid, spec);
      const v = visits.find(r => r.visit_id === Number(id));
      const warn = message => {actions.message.textContent = message; actions.message.focus();};
      if (!v) return warn("今回の訪問を選んでください。");
      if (old && !reason.trim()) return warn("訂正または取消の理由を入力してください。");
      const values = {patient_id: patient, visit_id: v.visit_id, visit_version: v.version};
      const review = [rxPatient(patient), ["訪問", choices[id]]];
      if (!cancel) {
        const chosen = selected.filter(r => r.input.checked).map(r => r.t);
        if (Boolean(chosen.length) === medicines.querySelector('[name="unidentified"]').checked)
          return warn("対象の薬を選ぶか、「薬を特定できず」を選んでください。");
        if (!details.place_kind || !details.place.trim() || !details.source) return warn("置き場所、名前、誰が確かめたかを入力してください。");
        if (details.source === "unknown" && details.result !== "unclear") return warn("確認できなかった場合は結果を「区別できず」にしてください。");
        if (!!details.starts_on !== !!details.ends_on || details.starts_on > details.ends_on)
          return warn("対象の開始日と終了日を日付順に入力してください。不明なら両方を空欄にします。");
        if (!day && time) return warn("確認時刻を入力する場合は確認日も選んでください。");
        Object.assign(values, details, {targets: chosen.map(homeReference), observed_at: time ? day + "T" + time : day,
          precision: time ? "minute" : day ? "day" : "unknown"});
        review.push(["対象", chosen.map(homeTargetText).join(" ／ ") || "薬を特定できず"],
          ["確認した範囲", homeObservationText({...values, current: true})], ["確認日時", values.observed_at || "不明"], ["補足", values.note]);
      }
      if (old) review.push(["元の観察", homeObservationText(old)], ["理由", reason]);
      const key = newRequestKey();
      if (!key) return warn("受付番号を作れません。画面を更新してからお試しください。");
      return actions.submit({op: "pharmacy/home-observation.save", body: {values, supersedes: old?.observation_id || null,
        expected_version: old?.version || 0, reason: reason || "", cancelled: cancel, request_key: Date.now() + "-" + key},
        review: {title: "手元の薬の確認", fields: review, accept: title},
        verify: ({record}) => record?.patient_id === patient && record.observation_id > 0 && record.version === (old?.version || 0) + 1,
        onResult: ({record}) => {
          reset(); actions.controls.disabled = true;
          actions.message.textContent = "保存しました。";
          return refresh(record);
        }}, {guard: live});
    };
    return form;
  });
}
function pharmacyHomeObservations(patient, current, options = {}) {
  const visit = typeof options.visit === "number" ? {visit_id: options.visit} : options.visit;
  let saved;
  return pharmacyReadPanel(patient, "手元を確認", async (reload, valid, summary, original) => {
    const accepted = saved;
    saved = null;
    const data = await original("hc/pharmacy/home-observations", {});
    if (data.patient_id !== patient || data.items.some(r => r.patient_id !== patient)) throw new Error(WRITE_GUARD_MOVED);
    const byId = new Map(data.items.map(r => [r.observation_id, r]));
    const result = el("div", null, "previsit-lines home-observations");
    const refresh = record => {
      if (!valid()) return;
      saved = record && {record, same: careScopeGuard()};
      summary.focus();
      return reload();
    };
    if (accepted?.same()) {
      const found = byId.get(accepted.record.observation_id);
      result.append(el("p", found?.version === accepted.record.version ? "保存しました。 " + homeObservationText(found) :
        "保存後の記録を確認できません。画面を更新してください。", "state-note", {role: "status"}));
    }
    const {target, observation} = options;
    const shown = target ? data.targets.filter(t => homeMatches(t, target)) : [];
    if (target) result.append(el("p", shown.length ? shown.map(homeTargetText).join(" ／ ") :
      "表示後に対象の版が変わりました。画面を更新してください。", "state-note"));
    const editable = hc.actor && canWriteNonclinical();
    if (editable && !observation && (!target || shown.length)) result.append(homeEditor(data, valid, refresh, {visit, target}));
    const history = el("details", null, "hc-details", el("summary", "変更前と取消の記録"));
    const sections = new Map();
    let recheck = 0;
    const latest = data.visits.find(v => data.items.some(r => r.current && r.visit_id === v.visit_id));
    const compared = visit || latest;
    const compare = Boolean(visit || latest && data.items.some(r => r.current && r.visit_id !== latest.visit_id));
    for (const group of data.groups) {
      const rows = group.ids.map(id => byId.get(id)).filter(r => r && (!observation || r.observation_id === observation) &&
        (!target || r.targets.some(t => homeMatches(t, target))));
      if (!rows.length) continue;
      const first = rows[0], label = first.place + " ・ " + HOME_PLACE[first.place_kind];
      const detail = el("details", null, "hc-details", homeObservationSummary(first, observation ? first : group, rows.length));
      for (const r of rows) {
        detail.append(homeObservationBasis(r));
        if (editable && r.current && !r.visit_cancelled && data.visits.some(v => v.visit_id === r.visit_id && v.staff_id === hc.actor)) {
          detail.append(homeEditor(data, valid, refresh, {visit}, r), homeEditor(data, valid, refresh, {visit}, r, true));
        }
      }
      if (observation) detail.open = true;
      if (!first.current || first.stale) {
        if (first.current && first.stale && !first.visit_cancelled) recheck++;
        if (observation) history.open = true;
        history.append(detail);
        continue;
      }
      if (!sections.has(label)) sections.set(label, [[], []]);
      sections.get(label)[compare && compared.visit_id !== first.visit_id ? 0 : 1].push(detail);
    }
    for (const [label, [earlier, now]] of sections) {
      const group = el("div", null, "period-fields");
      if (compare) group.append(el("div", null, "previsit-lines", el("strong", "ほかの訪問"), earlier.length ? earlier : el("p", "確認記録なし")));
      group.append(el("div", null, "previsit-lines", compare ? el("strong", visit ? "今回の訪問" : "直近の訪問 " + latest.visit_date) : null, now.length ? now : el("p", "確認記録なし")));
      result.append(el("div", null, "hc-section-body", el("h4", label), group));
    }
    if (!sections.size) result.append(el("p", "現時点の確認記録はありません。", "hc-quiet"));
    if (history.children.length > 1) {
      if (recheck) history.firstChild.append(el("span", "再確認 " + recheck + "件", "state-note"));
      result.append(history);
    }
    if (shown.length && !observation) {
      const previous = homePreviousEditions(data.items, target);
      if (previous) result.append(previous);
    }
    if (visit && editable) {
      const active = data.visits.find(v => v.visit_id === visit.visit_id && v.staff_id === hc.actor);
      if (active) result.append(rxPaperAction("未確認の範囲を申し送る", () => {
        const feedback = el("p", "", "state-note", {role: "status"});
        return el("div", null, "", nextCarryoverForm({...active, patient_id: patient}, () => {
          feedback.textContent = "次回への申し送りを追加しました。";
        }), feedback);
      }));
    }
    return result;
  }, {current, className: "hc-details", cancelReads: true});
}
