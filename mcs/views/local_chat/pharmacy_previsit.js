"use strict";
// A pharmacist's own day in place of a calculated one. It is never overwritten: the saved day is taken back first.
const SUPPLY_DATES = {next: "次回処方の見込み", runout: "薬が切れる見込み"};
const SUPPLY_STALE = "処方か補正が変わりました。保存していません。画面を更新してください。";
const canCorrectSupply = () => canConfirmClinical() && rxProfession();
const supplySource = source => [`${longDay(source.issued_on)}の処方`, source.institution || "処方元の記録なし", source.department]
  .filter(Boolean).join("　");
const supplyDay = day => day ? longDay(day) : "計算できません";
const supplyStale = error => ["supply_adjustment_exists", "already_cancelled"].includes(error.code) ||
  error.code === "invalid_fields" && ["basis_prescription_id", "observation_id"].some(key => error.fields.includes(key));
const SUPPLY_COVERS = {previous: "前の薬だけ（今回の処方は未使用）", all: "今回の処方も含む手元の全部"};
const SUPPLY_SKIPPED = {not_daily: "頓用・外用・注射など", no_start: "服用開始日が未入力", no_days: "日数が未入力",
  schedule_uncertain: "服用スケジュールから期間を特定できない", schedule_unconfirmed: "服用スケジュールが未確定",
  spacing: "間隔指定あり", unreadable: "用法を読み取れない", out_of_range: "日付を計算できない"};
const SUPPLY_COUNT_CHANGED = {recounted: "元にした残薬の記録が変わりました。", withdrawn: "元にした残薬の記録は使えなくなりました。"};
const supplyCount = row => row.remaining_days == null ? "確かめていない" :
  [row.remaining_days ? `残り${row.remaining_days}日分` : "残薬なし", `訪問日の分を${row.includes_visit_day ? "含む" : "含まない"}`,
    SUPPLY_COVERS[row.covers]].join("・");
const supplySkipped = skipped => Object.entries(skipped).map(([key, count]) => `${SUPPLY_SKIPPED[key]}　${count}件`).join("、");
// The days left at one visit, per prescription source. Anyone may record; only a pharmacist's own save counts as confirmed.
function visitSupplyDays(visit, current) {
  const patient = visit.patient_id;
  const box = el("details", null, "hc-details", el("summary", "残りの日数を記録する"));
  box.ontoggle = () => {
    if (!box.open || box.children.length > 1) return;
    box.append(pharmacyPart("残りの日数", current, async () => {
      const {check, supply} = await api("hc/pharmacy/residuals", {patient, visit: visit.visit_id, supply: 1});
      if (check?.patient_id !== patient || check.visit_id !== visit.visit_id || !Array.isArray(supply)) throw new Error();
      return supply;
    }, (sources, reload) => el("div", null, "", ...(sources.length ? sources.map(source => supplyDaysEntry(visit, source, reload)) :
      [el("p", "訪問日までに交付された処方がありません。", "hc-quiet")]))).box);
  };
  return box;
}
function supplyDaysEntry(visit, source, reload) {
  const saved = source.observation, patient = visit.patient_id;
  // A count entered for an older prescription of the source is replaced, never carried over to the new one.
  const held = saved?.basis_prescription_id === source.prescription_id && saved.remaining_days != null ? saved : null;
  const spec = [["state", "残り", "select", {unknown: "確かめていない", none: "残薬なし", days: "残りあり"}],
    ["days", "残りの日数", "number"],
    ["includes", "訪問日の分", "select", {"": "選択してください", yes: "含む", no: "含まない"}],
    ["covers", "数えた薬", "select", {"": "選択してください", ...SUPPLY_COVERS}]];
  const initial = held ? {state: held.remaining_days ? "days" : "none", days: held.remaining_days || "",
    includes: held.includes_visit_day ? "yes" : "no", covers: held.covers} : {state: "unknown", days: "", includes: "", covers: ""};
  const form = rxPaperForm("残りの日数を保存", "supply-observation.save", spec, initial, reload, values => {
    const known = values.state !== "unknown", days = values.state === "none" ? 0 : Number(values.days);
    const confirm = known && canCorrectSupply();
    if (!known && saved?.remaining_days == null) return "残りの状態を選んでください。";
    if (known && (!Number.isInteger(days) || days > 365 || values.state === "days" && days < 1))
      return "残りの日数を1〜365の整数で入力してください。";
    if (known && !values.includes) return "訪問日の分を含むか選んでください。";
    if (known && !values.covers) return "数えた薬を選んでください。";
    const next = {remaining_days: known ? days : null, includes_visit_day: known ? values.includes === "yes" : null,
      covers: known ? values.covers : null};
    if (held && known && held.remaining_days === days && Boolean(held.includes_visit_day) === next.includes_visit_day &&
        held.covers === next.covers && (held.confirmed_by || !confirm)) return "この内容は保存済みです。";
    return {expected_version: saved?.version || 0, expected_basis_version: source.version, confirm,
      values: {patient_id: patient, visit_id: visit.visit_id, basis_prescription_id: source.prescription_id, ...next}};
  }, [rxPatient(patient), ["訪問", visitWhen(visit)], ["処方", supplySource(source)]], {
    draft: [patient, visit.visit_id, visit.version, visit.visit_date, source.prescription_id, source.version, saved?.version ?? 0],
    preview: async ({confirm, values}) => [
    ...(values.remaining_days == null ? [] : [["見込みへの利用", confirm ? "薬剤師が確認した日数として保存" : "薬剤師の確認待ちとして保存"]]),
    ...(source.longest_days && values.remaining_days > source.longest_days ? [["確認", `処方の${source.longest_days}日分より多い残りです`]] : []),
  ]});
  const input = name => form.querySelector(`[name="${name}"]`);
  Object.assign(input("days"), {min: "1", max: "365", step: "1", inputMode: "numeric"});
  const show = () => {
    const state = input("state").value;
    for (const [name, used] of [["days", state === "days"], ["includes", state !== "unknown"], ["covers", state !== "unknown"]]) {
      input(name).parentNode.hidden = !used;
      if (!used) input(name).value = "";
    }
  };
  input("state").addEventListener("change", show);
  input("state").dataset.draftChange = "true";
  show();
  const node = el("div", null, "supply-corrected", el("strong", supplySource(source)));
  if (held) node.append(el("span", `記録済み　${supplyCount(held)}　${held.confirmed_by ? "薬剤師が確認済み" : "薬剤師の確認待ち"}`));
  const skipped = supplySkipped(source.skipped);
  if (!source.countable) node.append(el("span", `この処方の見込みは残薬から計算できません${skipped ? `（${skipped}）` : ""}`, "hc-caution"));
  node.append(form);
  return node;
}
// What the counted days give, beside the calculation. The date in use changes only by a pharmacist's correction.
function supplyObserved(patientId, sources, reload) {
  const guard = () => {
    const same = patientWriteGuard(patientId);
    return () => same() && canCorrectSupply();
  };
  const {box, controls, submit} = recordActions("残薬からの見込み", reload);
  const act = (label, name, request) => {
    if (hc.patient !== patientId) return [];
    const button = el("button", label, "button", {type: "button", "aria-label": name});
    button.onclick = () => submit({staleNotice: SUPPLY_STALE, isStale: supplyStale, ...request}, {guard: guard()});
    return [restrictToActor(button, canCorrectSupply)];
  };
  const opener = row => el("button", `${dayLabel(row.visit_date)}の訪問を見る`, "text-button", {type: "button",
    onclick: () => setScreen("patients", {patient: patientId, tab: "visits", section: {visit: row.visit_id, date: row.visit_date}})});
  for (const source of sources || []) {
    const {observed, waiting} = source, from = supplySource(source);
    if (observed) {
      const node = el("div", null, "supply-corrected", el("span", from),
        el("span", `${dayLabel(observed.visit_date)}の訪問で確認　${supplyCount(observed)}`));
      if (observed.over_days) node.append(el("span", "処方の日数より多い残りです。日数を確かめてください。", "hc-caution"));
      let differs = false;
      for (const [kind, label] of Object.entries(SUPPLY_DATES)) {
        const day = observed.dates?.[kind], {calculated, correction} = source.dates[kind];
        if (observed.dates && !day) node.append(el("span", `${label}は残薬から計算できません。`, "hc-caution"));
        if (day && correction && day !== correction.adjusted_on) {
          differs = true;
          node.append(el("strong", `${label}　残薬からは${longDay(day)}です。補正は${longDay(correction.adjusted_on)}です。`));
        }
        if (!day || correction) continue;
        const reason = `${dayLabel(observed.visit_date)}の訪問で確認（${supplyCount(observed)}）`;
        node.append(el("strong", `${label}　${longDay(day)}（残薬から・確定待ち）`), el("span", `いまの計算日　${supplyDay(calculated)}`),
          ...act("この日に確定する", `${label}（${from}）を${longDay(day)}に確定する`, {op: "pharmacy/supply.adjust",
            body: {patient: patientId, kind, date: day, reason, basis_prescription: source.prescription_id,
              expected_basis_version: source.version, observation: observed.observation_id,
              expected_observation_version: observed.version},
            review: {title: "見込み日を確定しますか？", accept: "この日に確定する", fields: [rxPatient(patientId), ["処方", from],
              ["直す日", label], ["いまの計算日", supplyDay(calculated)], ["新しい日付", longDay(day)], ["理由", reason]]},
            verify: ({record}) => record?.patient_id === patientId && record.kind === kind && record.adjusted_on === day &&
              record.basis_prescription_id === source.prescription_id && record.cancelled_at == null,
            saved: "見込み日を確定しました。"}));
      }
      if (differs) node.append(restrictToActor(el("span",
        "残薬からの日付に改めるときは、下の「補正を取り消す」を押してから、残薬からの日付を確定してください。", "hc-quiet"), canCorrectSupply));
      const skipped = supplySkipped(observed.skipped);
      if (!observed.dates) node.append(el("span", "残薬からの見込みは計算できません。", "hc-caution"));
      else if (observed.covers === "previous") node.append(el("span", "受け取った量ではなく、処方の日数で数えています。", "hc-quiet"));
      if (skipped) node.append(el("span", `計算外　${skipped}`, "hc-quiet"));
      node.append(opener(observed));
      controls.append(node);
    }
    if (waiting) controls.append(el("div", null, "supply-corrected", el("span", from),
      el("span", `${dayLabel(waiting.visit_date)}の訪問で記録　${supplyCount(waiting)}　薬剤師の確認待ち`),
      ...act("残りの日数を確認済みにする", `${from}の残りの日数を確認済みにする`, {op: "pharmacy/supply-observation.save",
        body: {expected_version: waiting.version, expected_basis_version: source.version, confirm: true,
          values: {patient_id: patientId, visit_id: waiting.visit_id, basis_prescription_id: source.prescription_id,
            remaining_days: waiting.remaining_days, includes_visit_day: waiting.includes_visit_day, covers: waiting.covers}},
        review: {title: "残りの日数を確認済みにしますか？", accept: "確認済みにする", fields: [rxPatient(patientId), ["処方", from],
          ["訪問", dayLabel(waiting.visit_date)], ["残り", supplyCount(waiting)]]},
        verify: ({record}) => record?.observation_id === waiting.observation_id && record.version === waiting.version + 1 &&
          record.confirmed_by != null, saved: "確認済みにしました。"}), opener(waiting)));
  }
  return controls.children.length ? el("div", null, "supply-corrections", box) : null;
}
function supplyCorrections(patientId, sources, reload, day = "") {
  if (!sources?.length || hc.patient !== patientId) return null;
  const node = el("div", null, "supply-corrections"), guard = () => {
    const same = patientWriteGuard(patientId);
    return () => same() && canCorrectSupply();
  };
  const undo = recordActions("見込み日の補正", reload);
  for (const source of sources) {
    for (const [kind, label] of Object.entries(SUPPLY_DATES)) {
      const {correction, calculated} = source.dates[kind];
      if (!correction) continue;
      const clear = el("button", "補正を取り消す", "text-button", {type: "button", "aria-label": `${label}（${supplySource(source)}）の補正を取り消す`});
      clear.onclick = () => undo.submit({op: "pharmacy/supply.clear",
        body: {id: correction.adjustment_id, expected_version: correction.version},
        review: {title: "補正を取り消しますか？", accept: "補正を取り消す", fields: [rxPatient(patientId), ["処方", supplySource(source)],
          [label, longDay(correction.adjusted_on)], ["理由", correction.reason], ["取り消した後", `計算日　${supplyDay(calculated)}`]]},
        verify: ({record}) => record?.adjustment_id === correction.adjustment_id && record.cancelled_at != null,
        saved: "補正を取り消しました。", staleNotice: SUPPLY_STALE, isStale: supplyStale}, {guard: guard()});
      // A recount that gives the same day changes nothing the pharmacist has to look at again.
      const changed = source.observed?.dates?.[kind] !== correction.adjusted_on && SUPPLY_COUNT_CHANGED[correction.observation_state];
      undo.controls.append(el("div", null, "supply-corrected", el("strong", `${label}　${longDay(correction.adjusted_on)}（補正）`),
        el("span", `${supplySource(source)}　計算日 ${supplyDay(calculated)}`), el("span", `理由　${correction.reason}`),
        changed ? el("span", changed, "hc-caution") : null, clear));
    }
  }
  if (undo.controls.children.length) node.append(undo.box);
  const open = source => Object.keys(SUPPLY_DATES).some(kind => !source.dates[kind].correction);
  if (sources.some(open)) {
    const add = adder("見込み日を直す", () => supplyForm(patientId, sources, reload, day, guard()));
    node.append(add.button, add.area);
  }
  return restrictToActor(node, canCorrectSupply);
}
function supplyForm(patientId, sources, reload, day, guard) {
  const form = el("form", null, "period-form supply-form", {noValidate: true}), issues = formProblems(form);
  const {box, controls, message, submit} = recordActions("見込み日を直す", () => leaveEditors(form, reload));
  const several = sources.length > 1;
  const spec = [["kind", "直す日（必須）", "select", SUPPLY_DATES],
    ["basis", "もとにする処方（必須）", "select", {...(several ? {"": "処方を選択"} : {}),
      ...Object.fromEntries(sources.map(source => [source.prescription_id, supplySource(source)]))}],
    ["date", "新しい日付（必須）", "date"], ["reason", "理由（必須・200字まで）", "textarea"]];
  const only = !several && Object.keys(SUPPLY_DATES).find(kind => !sources[0].dates[kind].correction);
  const initial = {kind: only || "next", basis: several ? "" : sources[0].prescription_id, date: day, reason: ""};
  const inputs = {}, fields = el("div", null, "period-fields"), now = el("p", "", "hc-quiet", {role: "status"});
  for (const item of spec) {
    const group = field(item, initial[item[0]], "supply");
    inputs[item[0]] = group.querySelector(`[name="${item[0]}"]`);
    fields.append(group);
  }
  inputs.reason.rows = 2; inputs.reason.maxLength = 200;
  const chosen = () => {
    const source = sources.find(row => String(row.prescription_id) === inputs.basis.value);
    return {source, held: source?.dates[inputs.kind.value]};
  };
  const show = () => {
    const {held} = chosen();
    now.textContent = !held ? "" : held.correction ? `${longDay(held.correction.adjusted_on)}に補正済みです。先に補正を取り消してください。` :
      `いまの計算日　${supplyDay(held.calculated)}`;
  };
  inputs.kind.addEventListener("change", show);
  inputs.basis.addEventListener("change", show);
  inputs.kind.dataset.draftChange = inputs.basis.dataset.draftChange = "true";
  show();
  controls.append(fields, now, el("button", "内容を確認", "button button-primary", {type: "submit"}));
  form.append(rxPatientHeading(patientId), issues.summary, box);
  form.focusEntry = () => inputs[several ? "basis" : "kind"].focus();
  const reset = guardForm(form, "見込み日を直す");
  bindEditorDraft(form, ["supplyCorrection", patientId, day, sources.map(source => [source.prescription_id, source.version])]);
  form.onsubmit = event => {
    event.preventDefault();
    message.textContent = "";
    const {source, held} = chosen(), problems = [];
    const kind = inputs.kind.value, date = inputs.date.value, reason = inputs.reason.value.trim();
    if (!source) problems.push({input: inputs.basis, text: "もとにする処方を選んでください。"});
    if (held?.correction) problems.push({input: inputs.kind, text: "補正済みです。先に補正を取り消してください。"});
    if (inputs.date.validity?.badInput || !/^\d{4}-\d\d-\d\d$/.test(date)) problems.push({input: inputs.date, text: "日付を年・月・日まで入力してください。"});
    if (!reason) problems.push({input: inputs.reason, text: "理由を入力してください。"});
    if (issues.show(problems)) return;
    return submit({op: "pharmacy/supply.adjust",
      body: {patient: patientId, kind, date, reason, basis_prescription: source.prescription_id, expected_basis_version: source.version},
      review: {title: "見込み日を直しますか？", accept: "見込み日を直す", fields: [rxPatient(patientId), ["処方", supplySource(source)],
        ["直す日", SUPPLY_DATES[kind]], ["いまの計算日", supplyDay(held.calculated)], ["新しい日付", longDay(date)], ["理由", reason]]},
      verify: ({record}) => record?.patient_id === patientId && record.kind === kind && record.adjusted_on === date &&
        record.basis_prescription_id === source.prescription_id && record.cancelled_at == null,
      clearDraft: reset, saved: "見込み日を直しました。", staleNotice: SUPPLY_STALE, isStale: supplyStale}, {guard});
  };
  return form;
}
// The chosen day of the patient calendar. Nothing is read for an operator who cannot correct a day.
function supplyDayActions(patientId, day, current, changed) {
  if (!canCorrectSupply()) return null;
  return pharmacyPart("見込み日の補正", current, async () => {
    const data = await api("hc/pharmacy/expected-next", {patient_id: patientId});
    if (!Array.isArray(data?.correctable)) throw new Error();
    return data.correctable;
  }, sources => {
    const parts = [supplyObserved(patientId, sources, changed), supplyCorrections(patientId, sources, changed, day)].filter(Boolean);
    return parts.length ? el("div", null, "supply-corrections", ...parts) : el("p", "直せる見込み日はありません。", "hc-quiet");
  }).box;
}
// The one-page review compares the newest non-temporary prescription with the one before it of the same
// source only; a selected visit pins that newest choice to the visit's issue-date boundary. A different source
// is never compared silently: the sheet says why and references it instead.
async function previsitRead(patientId, readPart, visit, part = "primary") {
  const params = {patient: patientId, part};
  if (visit) {
    if (visit.patient_id !== patientId || ![visit.visit_id, visit.version].every(n => Number.isSafeInteger(n) && n > 0))
      throw new Error("訪問を開き直してください。");
    Object.assign(params, {visit: visit.visit_id, visit_version: visit.version});
  }
  const {sheet} = await readPart("hc/pharmacy/previsit-sheet", params);
  const target = sheet?.comparison_visit;
  if (sheet?.patient_id !== patientId || Boolean(target) !== Boolean(visit) || visit &&
      (target.visit_id !== params.visit || target.version !== params.visit_version ||
       ["visit_id", "version", "visit_date", "start_time", "actual_start_time"].some(key => (target[key] ?? null) !== (visit[key] ?? null))))
    throw new Error("訪問を開き直してください。");
  return sheet;
}
// The forecast has its own lifetime and retry. The prescription comparison and record are usable while it is pending.
function previsitForecast(patientId, sheet, current, readPart, refresh = null) {
  const scope = careScopeGuard();
  const part = pharmacyPart("次回処方の見込み", () => current() && scope(), async () => {
    let data;
    try {
      data = await readPart("hc/pharmacy/expected-next", {patient_id: patientId});
    } catch (error) {
      if (patientScopeDenied(error)) throw error;
      return {sheet, expected_failed: error};
    }
    if (data?.patient_id !== patientId || !Object.hasOwn(data, "expected")) throw new Error();
    const basis = Object.hasOwn(sheet, "current_comparison_basis") ? sheet.current_comparison_basis :
      (sheet.prescription_diff.comparison_basis ?? sheet.prescription_diff.evidence[0]);
    const hasBasis = Object.hasOwn(data, "comparison_basis");
    const source = hasBasis ? data.comparison_basis :
      basis && data.correctable?.find(row => row.prescription_id === basis.prescription_id);
    if ((hasBasis || source) &&
        (source?.prescription_id !== basis?.prescription_id || source?.version !== basis?.version)) {
      return {changed: true};
    }
    return {sheet, expected_width: data.expected, earliest_runout: data.earliest_runout, correctable: data.correctable};
  }, (data, retry) => {
    if (data.changed) return readProblem("処方が変わったため、次回処方の見込みを表示できません。画面を更新してください。");
    const next = previsitNext(data, retry);
    if (refresh && !data.expected_failed) next.append(...[supplyObserved(patientId, data.correctable, refresh),
      supplyCorrections(patientId, data.correctable, refresh)].filter(Boolean));
    return next;
  });
  return part.box;
}
function previsitContactDocument(sheet) {
  const doc = sheet?.contact_document;
  if (!doc || doc.status === "delivered") return null;
  const label = doc.status === "before_first_visit" ? "緊急時の連絡先文書　" + doc.label :
    doc.source === "care_plan" ? contactDocDisplay(doc).label : doc.label;
  return el("p", label, doc.level === "confirm" ? "hc-caution" : "hc-quiet");
}
function previsitDetails(patientId, current, sheet) {
  const contact = sheet.contact_document && contactDocSlot(patientId, sheet.contact_document, current,
    doc => previsitContactDocument({contact_document: doc}));
  const nextQuestions = typeof pharmacyTranscriptNextQuestionsPanel === "function" ? (() => {
    const panel = el("details", null, "hc-details", el("summary", "前回からの聞き残し・次回確認質問"));
    const body = el("div");
    panel.append(body);
    let mounted = false;
    panel.ontoggle = () => {
      if (!panel.open || mounted) return;
      mounted = true;
      body.replaceChildren(pharmacyTranscriptNextQuestionsPanel({
        patient: patientId,
        targetVisit: sheet.comparison_visit || null,
        guard: current,
      }).panel);
    };
    return panel;
  })() : null;
  return el("div", null, "previsit-lines", ...(contact ? [contact] : []), rxMentionReview(patientId),
    pharmacyHomeObservations(patientId, current), pharmacyLifeTimeline(patientId, current),
    pharmacyDischarge(patientId, current, sheet.discharge),
    pharmacySymptoms(patientId, current),
    ...(nextQuestions ? [nextQuestions] : []));
}
async function previsitPrescription(patientId, source) {
  if (!Number.isSafeInteger(source.prescription_id) || source.prescription_id < 1 ||
      !Number.isSafeInteger(source.version) || source.version < 1) return null;
  const {items} = await api("hc/pharmacy/prescriptions", {patient: patientId, id: source.prescription_id});
  const rx = items?.[0];
  return items?.length === 1 && rx?.patient_id === patientId && rx.prescription_id === source.prescription_id &&
    rx.version === source.version && !rx.voided_at ? rx : null;
}
// A same-source prescription with missing targets is still an original the reader can open.
// It is not evidence of a completed comparison. Other sources never belong in the 前回 tab.
function previsitOriginals(diff) {
  const evidence = diff.evidence || [];
  return diff.state === "unreadable_targets" && diff.unchosen ? [...evidence, diff.unchosen] : evidence;
}
function previsitComparisonState({state, unchosen}, fallback = "") {
  if (state === "unreadable_targets") {
    const which = unchosen ? "前回" : "今回";
    return el("p", `${which}の処方で指示の対象の薬を特定できないため、比較できません。原本を確認してください。`,
      "hc-caution", {role: "status"});
  }
  const states = {none: "比較できる処方の記録がありません。", none_before_visit: "この訪問日までに発行された有効な処方の記録はありません。",
    temporary_only: "この訪問日までの有効な処方は臨時のみです。臨時の処方は比較に含めません。",
    first: "前回の処方がないため、まだ比較できません。",
    no_same_source: "同じ処方元の前回の処方はありません。処方元の違う処方とは比べていません。",
    unlinked: "処方元が記録されていないため、同じ処方元の前回の処方を確かめられません。",
    no_change: "比較した項目に違いはありません。"};
  const text = states[state] || fallback;
  return text && el("p", text, "hc-quiet");
}
// This single disclosure belongs to the source row, including all its adjustments.
// Only the prescription review can record a decision, after reading the same revision again.
function rxFollowupReference(rx, item, current, onSaved) {
  const prior = item.evidence.every(e => e.outcome === "not_dispensed") ? "前回は残薬のため交付なし" :
    item.evidence.every(e => e.outcome === "removed") ? "前回は残薬のため処方から除外" : "前回の残薬調整";
  const state = {inquiring: "照会中", answered: "回答あり・未確認", pending: "未確認"}[item.state];
  if (!state || !item.source_info?.drug_name || typeof rxZeroDispenseReview !== "function")
    return el("p", "今回記載のない薬の確認先を照合できません。", "hc-caution");
  const panel = rxZeroDispenseReview(rx, current, {focusKey: item, onSaved: () => {
    if (!current() || !panel.isConnected) return;
    if (onSaved) return onSaved();
    panel.open = false;
    panel.querySelector("summary").textContent = item.source_info.drug_name + "　確認の記録が変わりました。指図を開き直してください。";
    panel.querySelector("summary").focus();
  }});
  const title = [item.source_info.drug_name, item.source_info.strength, "今回記載なし（処方日 " + rx.issued_on + "）",
    prior, "現在 " + state].filter(Boolean).join("　");
  panel.classList.add("review-evidence");
  const summary = panel.querySelector("summary");
  summary.style.minHeight = "var(--control)";
  summary.textContent = title;
  return panel;
}

// Staff-only context. Never add it to a paper field or use today's newest prescription as a fallback.
function rxVisitFollowups(patient, visit, sources, allowed, excluded = new Set()) {
  const box = el("div", null, "actor-restricted");
  const scope = careOperatorReadGuard(), actor = hc.actor;
  const current = () => box.isConnected && allowed() && scope() && actor === hc.actor &&
    hc.resident && rxProfession() && scopeAllowsPatient(patient);
  const reads = sectionRuntime({turn: 0}, "turn");
  const clear = () => {reads.cancel(); box.replaceChildren(); box.hidden = true;};
  box.refreshActor = box.refreshActorRead = () => {if (!current()) clear();};
  async function load(focus = false) {
    clear();
    if (!current() || !sources.length || !rxDoseValidDay(visit?.visit_date) || visit.status === "cancelled" ||
        !Number.isSafeInteger(visit.visit_id) || visit.visit_id < 1) return;
    const read = reads.begin(current);
    const groups = await Promise.all(sources.map(async source => {
      const {prescription_id: prescription, version, issued_on: day} = source;
      if (![prescription, version].every(n => Number.isSafeInteger(n) && n > 0) ||
          !rxDoseValidDay(day) || day > visit.visit_date) return null;
      try {
        const data = await api("hc/pharmacy/zero-dispense-followups", {patient, prescription, version}, {signal: read.signal});
        if (data?.status !== "ok" || data.current_id !== prescription || data.display_context?.patient_id !== patient ||
            data.display_context.issued_on !== day || !data.issue_versions.some(([id, v]) => id === prescription && v === version))
          return null;
        const review = rxUnlistedReview(data);
        if (review.status !== "ok") return null;
        return {rx: {...source, patient_id: patient}, review};
      } catch (error) {
        if (pharmacyReferenceDenied(error) && read.current()) clear();
        return null;
      }
    }));
    if (!read.current()) return;
    const seen = new Set();
    for (const group of groups) {
      if (!group) continue;
      const {rx, review} = group;
      for (const item of review.items) {
        if (seen.has(item.revision) || excluded.has(String(item.source_prescription_id)) ||
            item.evidence.some(e => excluded.has(String(e.prescription_id)))) continue;
        seen.add(item.revision);
        const panel = rxFollowupReference(rx, item, read.current, () => load(true));
        panel.onReferenceInvalid = () => {if (read.current()) clear();};
        box.append(panel);
      }
      if (review.held.some(item => !excluded.has(String(item.source_prescription_id)) &&
          !item.evidence?.some(e => excluded.has(String(e.prescription_id)))))
        box.append(el("p", "今回記載のない薬のうち、元の処方との照合が必要な記録があります。", "hc-caution"));
    }
    if (groups.includes(null)) box.append(readProblem("今回記載のない薬を照合できませんでした。", null, () => load(true)));
    if (focus && !box.children.length) box.append(el("p", "確認の記録を更新しました。", "hc-quiet", {role: "status"}));
    box.hidden = !box.children.length;
    if (focus && document.activeElement === document.body) {
      box.tabIndex = -1;
      box.focus({preventScroll: true});
    }
  }
  box.hidden = true;
  Promise.resolve().then(() => load());
  return box;
}

function previsitChange(patientId, diff, reload, target = null) {
  const heading = target ? `訪問日（${dayLabel(target.visit_date)}）時点の処方の違い` : "前回の処方との違い";
  const change = el("div", null, "previsit-change", el("h4", heading));
  if (diff.evidence.length === 2) change.append(el("p", "同じ処方元の前回の処方と比べています。処方元の違う処方とは比べていません。", "hc-quiet"));
  const unreadable = diff.state === "unreadable_direction";
  if (unreadable) change.append(readProblem("用法を読み取れない処方があり、比較できませんでした。処方の原本を確認してください。", null, reload));
  const state = previsitComparisonState(diff);
  if (state) change.append(state);
  if (diff.items.length) {
    const list = el("ul");
    for (const item of diff.items) list.append(el("li", item));
    change.append(list);
  }
  if (diff.evidence.length === 2) {
    change.append(el("details", null, "hc-details", el("summary", "比較した項目"), el("p", RX_DIFF_FIELDS)),
      el("p", `${RX_DIFF_EXCLUDED}は比較していません。`, "hc-quiet"));
  }
  const evidenceRead = source => async () => {
    const rx = await previsitPrescription(patientId, source);
    return rx && rxSummary(rx);
  };
  previsitOriginals(diff).forEach((source, index) => {
    const current = target ? "訪問時点の今回" : "今回";
    const edition = target && source.version ? "第" + source.version + "版" : "";
    const label = [index ? "前回" : current, source.issued_on, edition, source.institution, source.department]
      .filter(Boolean).join(" ・ ");
    change.append(pharmacyEvidence(label, evidenceRead(source), reload));
    if (!index && source.version) {
      if (target && source === diff.evidence[0] && !["unreadable_targets", "unreadable_direction"].includes(diff.state))
        change.append(rxVisitFollowups(patientId, target, [source], () => change.isConnected));
      change.append(rxChangeImpact(patientId, source.prescription_id, source.version));
      change.append(pharmacyHomeObservations(patientId, () => change.isConnected,
        {target: {prescription_id: source.prescription_id, version: source.version}}));
    }
  });
  // The declined prescription of another source stays readable, plainly marked as not compared.
  if (diff.unchosen && ["no_same_source", "unlinked"].includes(diff.state)) {
    change.append(el("p", "比べていない近い日の処方があります。処方元が違う、または処方元の記録がないため、比較には使っていません。", "hc-quiet"));
    const source = diff.unchosen;
    const label = ["比較していない処方", source.issued_on, source.institution, source.department].filter(Boolean).join(" ・ ");
    change.append(pharmacyEvidence(label, evidenceRead(source), reload));
  }
  return change;
}
function previsitNext(data, reload) {
  const {sheet, expected_width: expectedWidth, expected_failed: expectedFailed, earliest_runout: earliest} = data;
  const {expected_next: expectedDay, prescription_diff: diff} = sheet;
  const unreadable = diff.state === "unreadable_direction";
  const targeted = Boolean(sheet.comparison_visit);
  const next = el("div", null, "previsit-next", el("h4", targeted ? "患者の現在の次回処方の見込み" : "次回処方の見込み"));
  const expected = expectedNextNodes(expectedFailed ? null : expectedWidth,
    expectedWidth && !expectedFailed ? expectedWidth.expected : expectedDay);
  if (expectedFailed && !expected.length) {
    next.append(readProblem("傾向による目安を読み込めませんでした。見込み日と薬剤師の補正は未確認です。", expectedFailed, reload));
    return next;
  }
  next.append(...(expected.length ? expected : [el("strong", unreadable ? "見込み日を計算できません。" : "計算できる服用期間なし")]),
    el("p", "直近の処方の服用期間から計算します。予約日とは異なります。", "hc-quiet"));
  if (targeted && sheet.current_comparison_basis)
    next.append(el("p", "計算のもと　患者の現在の処方 第" + sheet.current_comparison_basis.version + "版", "hc-quiet"));
  // The reading above speaks for the newest issue day; the supply of another source can be out before it.
  const first = expectedWidth?.first_runout?.date;
  if (earliest && (!first || earliest.date < first)) next.append(el("p", null, "rx-expected-basis rx-early",
    el("span", "先に切れる可能性　" + longDay(earliest.date)), el("span", rxSourceName(earliest))));
  if (expectedFailed) next.append(readProblem("傾向による目安を読み込めませんでした。薬剤師の補正の有無も確かめられません。", expectedFailed, reload));
  return next;
}
function previsitCarry(patientId, sheet, reload) {
  const carry = sheet.carryover;
  const [source] = carry.evidence;
  const follow = el("div", null, "previsit-carry", el("h4", source?.order_uncertain ? "直近の訪問日の確定記録から" : "直近の確定記録から"));
  if (source) {
    const time = source.actual_start_time ? "実開始 " + source.actual_start_time :
      source.start_time ? "予定 " + source.start_time : "時刻未登録";
    follow.append(el("p", ["訪問日 " + dayLabel(source.visit_date), time, kindLabel(source.visit_kind), VISIT_STATUS[source.visit_status],
      source.staff_name && "担当 " + source.staff_name].filter(Boolean).join(" ・ "), "hc-quiet"));
    if (source.order_uncertain) follow.append(el("p", "同日の訪問が複数あり、実施順は未確認です。", "hc-caution"));
    if (carry.items.length) follow.append(kv(carry.items.map(item =>
      [item.field === "patient_specific" ? "患者個別の確認結果" : item.label, item.text])));
    else follow.append(el("p", "持ち越し項目の記入はありません。", "hc-quiet"));
    follow.append(pharmacyEvidence("元の訪問記録を見る", async () => {
      if (sheet.patient_id !== patientId || ![source.record_id, source.visit_id, source.version, source.visit_version]
        .every(value => Number.isSafeInteger(value) && value > 0)) return null;
      const {records} = await api("hc/pharmacy/visit-records", {patient_id: patientId, record_id: source.record_id});
      const record = records.length === 1 && records[0];
      return record && record.patient_id === patientId && record.record_id === source.record_id &&
        record.visit_id === source.visit_id && record.status === "confirmed" && record.version === source.version &&
        record.visit_version === source.visit_version ? pharmacyRecordContents(record) : null;
    }, reload));
  } else follow.append(el("p", sheet.comparison_visit ? "この訪問より前の確定記録は見つかりません。" :
    "確定した訪問の記録がまだありません。", "hc-quiet"));
  return follow;
}
// The two preparation panels receive the same visit object for this run. Share only its pending
// primary request. Each panel validates the response and handles access loss independently.
const previsitRequests = new WeakMap();
function previsitReader(patientId, read, onError, visit) {
  const readDoc = contactDocReader(patientId, read, answer => answer.sheet?.contact_document);
  return async (route, params) => {
    try {
      if (route !== "hc/pharmacy/previsit-sheet" || params.part !== "primary") return await read(route, params);
      if (!visit) return await readDoc(() => read(route, params));
      const pending = previsitRequests.get(visit);
      if (pending && pending.read === read && pending.current() && pending.params.patient === params.patient &&
          pending.params.visit === params.visit && pending.params.visit_version === params.visit_version) return await pending.result;
      const request = {read, params, current: careScopeGuard(), result: readDoc(() => read(route, params))};
      previsitRequests.set(visit, request);
      try {return await request.result;}
      finally {if (previsitRequests.get(visit) === request) previsitRequests.delete(visit);}
    }
    catch (error) {onError(error); throw error;}
  };
}
function previsitReview(patientId, current, readPart = api, visit = null) {
  const title = "訪問前の1枚", node = card(title, [], {wide: true});
  let expired = false;
  const active = () => !expired && current();
  const read = previsitReader(patientId, readPart, error => {
    if (active() && (patientScopeDenied(error) || [401, 403].includes(error?.status))) {
      expired = true;
      node.replaceChildren(el("p", "閲覧範囲が変わりました。画面を更新してください。", "state-note"));
    }
  }, visit);
  const part = pharmacyPart(title, active, () => previsitRead(patientId, read, visit), (sheet, reload) =>
    el("div", null, "previsit-lines", el("div", null, "previsit-material", previsitChange(patientId, sheet.prescription_diff, reload, sheet.comparison_visit),
      previsitForecast(patientId, sheet, active, read, reload), previsitCarry(patientId, sheet, reload)),
    previsitDetails(patientId, active, sheet)));
  if (!expired) node.append(part.box);
  node.dataset.registerSection = "previsit";
  const refresh = () => readPart.deferRefresh ? readPart.deferRefresh(part.ready, part.refresh) : part.refresh();
  return {node, refresh: () => active() && refresh()};
}
// The same material inside 訪問前の確認, for reading only: a day is corrected on 訪問前の1枚. The parts share the first
// read; one that failed is read again by itself.
const PREVISIT_RESIDUALS = 5;
function previsitResiduals(patientId, current, readPart) {
  const request = params => readPart("hc/pharmacy/residuals", {patient: patientId, ...params});
  const totals = page => Number.isSafeInteger(page.total) && page.total >= 0 &&
    Number.isSafeInteger(page.available_total) && page.available_total >= 0 && page.available_total <= page.total;
  // Match the server's descending key order. Never splice an overlapping or a stale page into a newer list.
  const valid = (page, before) => page?.patient_id === patientId && Array.isArray(page.items) &&
    typeof page.more === "boolean" && (!page.more || page.items.length) &&
    (page.items.length === 0 || Number.isSafeInteger(page.revision) && page.revision > 0) &&
    page.items.every((row, i, rows) => row.patient_id === patientId && !row.visit_cancelled &&
      !row.recounted_on && !row.removed && Number.isSafeInteger(row.item_key) && row.item_key > 0 &&
      row.item_key < (i ? rows[i - 1].item_key : before));
  let resume = null;
  const entry = row => {
    const node = residualDescription(row);
    if (resume && (row.item_key === resume.key || row.related_item_keys?.includes(resume.key))) {
      node.dataset.countReturn = "true";
      node.tabIndex = -1;
    }
    const related = residualRelated(row, current);
    if (related) node.append(related);
    if (row.version && row.count_revision) node.append(rxPaperList("この明細の計数・持ち帰り履歴", "residual.history",
      patientId, current, residualChange, null, {item_key: row.item_key}));
    for (const visit of row.review_visits || []) {
      if (!Number.isSafeInteger(visit.visit_id) || visit.visit_id <= 0 || visit.visit_id === row.visit_id) continue;
      const reason = {declared_none: "「残薬なし」", unchecked: "残薬未確認", declaration_conflict: "回答不一致"}[visit.reason];
      const label = [visit.visit_date, "訪問 " + visit.visit_id].filter(Boolean).join(" ・ ");
      node.append(el("button", (reason || "再確認") + "の記録を見る（" + label + "）", "text-button", {type: "button",
        onclick: () => current() && node.isConnected && setScreen("patients", {patient: patientId, tab: "visits",
          section: {visit: visit.visit_id, date: visit.visit_date}})}));
    }
    if (row.visit_id) node.append(el("button", "残薬を確認した訪問を見る", "text-button", {type: "button",
      onclick: () => current() && node.isConnected && setScreen("patients", {patient: patientId, tab: "visits",
        section: {visit: row.visit_id, date: row.visit_date}})}));
    return node;
  };
  const compatible = (first, page, before, rest) => valid(page, before) && page.revision === first.revision &&
    page.total === first.total && page.available_total === first.available_total &&
    page.items.length === Math.min(rest, 50) && page.more === (rest > 50);
  const read = async () => {
    const first = await request({part: "previsit"});
    const pages = [];
    // Only an explicit retry can reload earlier pages. Never reuse rows from the expired revision.
    if (resume && totals(first) && valid(first, Infinity) && first.items.length === PREVISIT_RESIDUALS) {
      let page = first, shown = page.items.length;
      while (current() && page.more && shown <= resume.shown && page.items.at(-1).item_key > resume.key &&
             !page.items.some(r => r.related_item_keys?.includes(resume.key))) {
        const before = page.items.at(-1).item_key;
        page = await request({part: "previsit", before});
        if (!compatible(first, page, before, first.total - shown)) throw new Error();
        pages.push(page);
        shown += page.items.length;
      }
    }
    return {first, pages};
  };
  return pharmacyPart("残薬の記録", current, read, ({first, pages}, reload) => {
    const counted = "available_total" in first || "total" in first;
    if (!valid(first, Infinity) || counted && (!totals(first) || first.items.length !== Math.min(first.total, PREVISIT_RESIDUALS) ||
        first.more !== (first.total > PREVISIT_RESIDUALS)) || first.items.length > PREVISIT_RESIDUALS ||
        first.more && first.items.length !== PREVISIT_RESIDUALS) throw new Error();
    let shown = first.items.length, before = first.items.at(-1)?.item_key;
    const progress = total => counted ? `活用可能 ${first.available_total}件 ・ 履歴 ${shownCount(total, shown)}` : shownCount(total, shown);
    const count = el("p", shown ? progress(shown) : "手元に残る薬の記録は見つかりません。", "hc-quiet");
    const list = el("div", null, "previsit-residuals", el("h4", "残薬の記録"), count, ...first.items.map(entry));
    if (!first.more) return list;
    const tail = el("div"), live = () => list.isConnected && current();
    const moveTo = target => {
      if (!live() || !list.contains(target)) return;
      if (target.tagName !== "BUTTON") target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "nearest"});
    };
    const addRows = (rows, more) => {
      const last = rows.at(-1);
      if (rows.length > 1) {
        // Resolve destinations on activation. The next group may already have replaced the load button.
        const next = () => moveTo(last.nextElementSibling === tail ? tail.querySelector("button") : last.nextElementSibling);
        rows[0].prepend(el("div", null, "card-actions",
          el("span", `${shown + 1}〜${shown + rows.length}件目`, "hc-quiet"),
          more ? el("button", "続きへ", "text-button", {type: "button", onclick: next}) : null,
          el("button", "表示中の最後へ", "text-button", {type: "button", onclick: () => moveTo(tail.previousElementSibling)})));
      }
      tail.before(...rows);
      shown += rows.length;
    };
    const changed = () => {
      const waiting = tail.contains(document.activeElement);
      list.replaceChildren(readProblem("残薬の記録が変わりました。", null, () => {
        resume = {key: before, shown};
        return reload();
      }));
      if (waiting) list.querySelector("button").focus();
    };
    const showCount = total => {
      count.textContent = progress(total);
      tail.replaceChildren();
      if (shown === total) return;
      const rest = total - shown;
      const more = el("button", rest > 50 ? `次の50件を見る（残り${rest}件）` : `残り${rest}件を見る`, "text-button");
      const notice = el("div");
      tail.append(more, notice);
      bindReadButton(more, async () => {
        notice.replaceChildren();
        try {
          const page = await request({part: "previsit", before});
          if (!live()) return;
          if (!compatible(first, page, before, rest)) return changed();
          const rows = page.items.map(entry), waiting = document.activeElement === more;
          before = page.items.at(-1).item_key;
          addRows(rows, page.more);
          showCount(total);
          if (waiting) moveTo(rows[0]);
        } catch (error) {
          if (live()) notice.replaceChildren(readProblem("残薬の続きを読み込めませんでした。", error));
        }
      }, () => live() && more.isConnected);
    };
    const readCount = async () => {
      count.textContent = "5件を表示中 ・ 総数を確認しています…";
      try {
        const data = await request({part: "previsit-count"});
        if (!live()) return;
        if (data?.patient_id !== patientId || data.revision !== first.revision ||
            !Number.isSafeInteger(data.total) || data.total <= shown) return changed();
        showCount(data.total);
      } catch (error) {
        if (!live()) return;
        count.textContent = "5件を表示中 ・ 総数は未確認です。";
        tail.replaceChildren(readProblem("残薬の件数を確認できませんでした。", error, readCount));
      }
    };
    list.append(tail);
    for (const page of pages) {
      before = page.items.at(-1).item_key;
      addRows(page.items.map(entry), page.more);
    }
    if (counted) showCount(first.total);
    else readCount();
    return list;
  }, (box, focus) => {
    if (!focus || !resume) return null;
    const target = box.querySelector('[data-count-return="true"]') || box.querySelector("button");
    resume = null;
    return target;
  });
}
function pharmacyPrevisit(patientId, current, onError = () => {}, visit = null) {
  const readPart = previsitReader(patientId, api, onError, visit);
  let pending = null;
  const read = () => pending ||= previsitRead(patientId, readPart, visit).finally(() => {pending = null;});
  const compared = diff => diff.evidence.length === 2;
  const check = pharmacyPart("処方の比較", current, read, sheet => compared(sheet.prescription_diff) ? el("div") :
    el("p", "処方を前回と比べられません。理由は「処方と残薬」にあります。", "hc-caution"));
  const medicines = pharmacyPart("処方の違い", current, read, (sheet, reload) => {
    const diff = sheet.prescription_diff, count = diff.items.length;
    return el("div", null, "previsit-lines", compared(diff) ? el("p", `処方の違い　${shownCount(count, count)}`, "hc-quiet") : null,
      el("div", null, "previsit-material", previsitChange(patientId, diff, reload, sheet.comparison_visit), previsitForecast(patientId, sheet, current, readPart)),
      previsitDetails(patientId, current, sheet));
  });
  const residuals = previsitResiduals(patientId, current, readPart);
  const carry = pharmacyPart("直近の確定記録", current, read, (sheet, reload) => previsitCarry(patientId, sheet, reload));
  return {check: check.box, title: "処方と残薬", nodes: [medicines.box, residuals.box], carry: carry.box,
    ready: Promise.all([check, medicines, residuals, carry].map(part => part.ready))};
}

function visitPrescriptionChanges(diff, current, form, reload) {
  const input = form?.querySelector('[name="guidance"]');
  if (diff.state === "unreadable_direction")
    return readProblem("用法を読み取れません。処方の原本を確認してください。", null, reload);
  if (!diff.items.length) return diff.state === "no_change" ? el("p", "処方の違いはありません。", "hc-quiet") :
    previsitComparisonState(diff, "比較できる処方がそろっていません。");
  if (!form) return el("ul", null, "note-group", diff.items.map(text => el("li", text)));
  const box = el("fieldset", null, "note-group", el("legend", "処方の違い"),
    el("p", "確かめた項目に印を付けると、下書きの「指導の内容」に入ります。", "hc-quiet"));
  const message = el("p", "", "hc-quiet", {role: "status"});
  for (const text of diff.items) {
    const check = el("input", null, "", {type: "checkbox", checked: false});
    const line = "処方の違いを確認　" + text;
    let added = false;
    check.onchange = () => {
      if (box.disabled || !current() || !form.isConnected || !check.isConnected || form.closest("[inert]") ||
          form.closest(".visit-run-stage")?.hidden || input.closest("fieldset.record-actions")?.disabled ||
          // A list that saves by itself takes a change made during its write; a form being submitted does not.
          form.getAttribute("aria-busy") === "true" && !form.dataset.autosave) {check.checked = !check.checked; return;}
      const lines = input.value ? input.value.split("\n") : [];
      if (check.checked) {
        added = !lines.includes(line);
        if (added) lines.push(line);
      } else if (added && lines.includes(line)) lines.splice(lines.lastIndexOf(line), 1);
      const value = lines.join("\n");
      if (value.length > input.maxLength) {
        message.textContent = "「指導の内容」の字数を超えるため、追加できません。";
        check.checked = false;
        added = false;
        return;
      }
      input.value = value;
      input.dispatchEvent(new Event("input", {bubbles: true}));
      message.textContent = check.checked ? "「指導の内容」に入れました。" : "印を外しました。編集した文は残ります。";
    };
    box.append(el("label", null, "hc-check", check, el("span", text)));
  }
  box.append(message);
  return box;
}

// Open whatever hides a part of the visit record: a fold, a prescription tab or another page of medicines.
function revealInVisitRecord(target, record) {
  for (let node = target; node && node !== record; node = node.parentElement) {
    if (node.tagName === "DETAILS" && !node.open) node.open = true;
    node.reveal?.();
    node.revealRow?.();
  }
}
function showInVisitRecord(target, record, move) {
  const split = record.closest(".visit-run-split");
  const open = () => {
    revealInVisitRecord(target, record);
    return move();
  };
  return split?.showPaneOf ? split.showPaneOf(target, open) : open();
}
// The way back from a counter to the very row that was pressed: the same medicine can be listed in several prescriptions.
// It reads and writes nothing, so a blank count stays blank and a counted zero stays zero.
function residualReturn(jump, record, name) {
  const back = el("button", "処方の行へ戻る", "text-button residual-return", {type: "button",
    "aria-label": name + "の処方の行へ戻る"});
  back.onclick = () => {
    // A prescription read again has new rows. Its selected tab is then the nearest place, or the part itself without tabs.
    const rx = record.querySelector(".visit-run-rx");
    const target = jump.isConnected ? jump
      : [...(rx?.querySelectorAll(".tab") || [])].find(tab => tab.getAttribute("aria-selected") === "true") || rx;
    if (!target) return back.remove();
    if (target === rx) rx.tabIndex = -1;
    return showInVisitRecord(target, record, () => {
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "nearest", inline: "nearest"});
      back.remove();
    });
  };
  return back;
}

// Measure complete rows of the same read-only table used for the original prescription.
// Keep the first visible drug when changing width. A single long instruction can always grow.
function visitPrescriptionSheet(rx) {
  const sheet = rxSummary(rx);
  const table = sheet.querySelector(".rx-table"), rows = [...table.querySelector("tbody").children];
  // #1978 訪問中の処方行から、その薬の残薬の計数欄へ直接移動する入口。訪問の記録の外ではCSSで隠す。
  rows.forEach((row, i) => {
    const line = rx.lines[i];
    if (!line || !row.children.length) return;
    const key = JSON.stringify([line.code_system || "", line.drug_code || line.drug_name]);
    const jump = el("button", "残薬を数える", "text-button rx-residual-jump", {type: "button",
      "aria-label": (line.drug_name || "") + "の残薬を数える", onclick: async () => {
        const record = jump.closest(".visit-run-record");
        const box = record?.querySelector(".visit-residuals");
        if (!box) return;
        // 残薬の質問の行など、間にある折りたたみも開かないと数量欄は見えない。
        return showInVisitRecord(box, record, () => openCounter(box, record));
      }});
    const openCounter = async (box, record) => {
      const offerReturn = place => {
        for (const old of box.querySelectorAll(".residual-return")) old.remove();
        place.after(residualReturn(jump, record, line.drug_name || ""));
      };
      // 計数欄は詳細を開いてから非同期に読み込まれる。現れるまで待って数量欄へ移動する。
      let found = false;
      for (let waited = 0; waited < 50 && !found; waited++) {
        await new Promise(resolve => setTimeout(resolve, 100));
        if (!box.isConnected) return;
        const counter = [...box.querySelectorAll(".residual-counter")]
          .find(node => node.dataset.drugKey === key);
        if (counter) {
          offerReturn(counter);
          const input = counter.querySelector('[name="quantity"]');
          input?.scrollIntoView?.({block: "nearest", inline: "nearest"});
          input?.focus();
          found = true;
          break;
        }
        // 読み込み中の表示（読み込んでいます…）は打ち切らない。読み込みの失敗だけ待つのをやめる。
        if (box.querySelector(".hc-caution, .read-problem")) break;
      }
      if (!found) {
        // その薬が直近の処方にないなど計数の対象にない時は、少なくとも計数の一覧自体へ移動する。
        const summary = box.querySelector("summary");
        offerReturn(summary);
        summary.scrollIntoView?.({block: "nearest"});
        summary.focus();
      }
    };
    row.children[row.children.length - 1].append(el("div", null, "rx-residual-jump-cell", jump));
  });
  if (rx.lines.length < 2 || !globalThis.ResizeObserver) return sheet;
  // A page can begin in the middle of a group. Repeat its original number on each drug.
  const numbers = rx.rp_numbers?.length === rows.length ? rx.rp_numbers : rxRpNumbers(rx.lines);
  rows.forEach((row, i) => {
    const cell = row.cells[0];
    if (cell.classList.contains("hc-none")) {
      cell.classList.remove("hc-none");
      cell.textContent = "剤" + numbers[i];
    }
  });
  const previous = el("button", "前の薬", "text-button", {type: "button"});
  const next = el("button", "次の薬", "text-button", {type: "button"});
  const count = el("span", "", "hc-quiet", {role: "status"});
  const pager = el("div", null, "visit-rx-pages", previous, count, next);
  table.after(pager);
  let pages = [0], first = 0;
  function show(index) {
    const focused = document.activeElement;
    first = pages[index];
    const end = pages[index + 1] ?? rows.length;
    rows.forEach((row, i) => {row.hidden = i < first || i >= end;});
    pager.hidden = pages.length === 1;
    previous.disabled = !first;
    next.disabled = end === rows.length;
    const label = (first + 1) + "〜" + end + " / " + rows.length + "品目";
    if (count.textContent !== label) count.textContent = label;
    if (focused !== previous && focused !== next) return;
    if (pager.hidden) {
      const heading = sheet.closest(".rx-record")?.querySelector("summary") ||
        sheet.closest(".visit-run-rx")?.querySelector('[aria-selected="true"]');
      heading?.focus({preventScroll: true});
    } else if (focused.disabled) (focused === next ? previous : next).focus({preventScroll: true});
  }
  function move(step) {
    const page = pages.indexOf(first) + step;
    if (pages[page] == null) return;
    show(page);
    const button = step > 0 ? next : previous;
    if (button.disabled) (step > 0 ? previous : next).focus({preventScroll: true});
  }
  rows.forEach((row, i) => {row.revealRow = () => row.hidden && show(pages.findLastIndex(start => start <= i));});
  previous.onclick = () => move(-1);
  next.onclick = () => move(1);
  const observer = new ResizeObserver(() => {
    if (!sheet.isConnected) {observer.disconnect(); return;}
    if (!sheet.offsetWidth) return;
    const body = sheet.closest(".visit-run-body");
    if (!body) return;
    observer.observe(body);
    rows.forEach(row => {row.hidden = false;});
    // Page a history entry from its own heading. Neither the other entries above it nor
    // the rest of the visit below the list need to fit on this page.
    const history = sheet.closest(".rx-record");
    const record = sheet.closest(".visit-run-record");
    const stage = body.querySelector(".visit-run-split");
    const after = !history && record && stage ? stage.getBoundingClientRect().bottom - record.getBoundingClientRect().bottom : 0;
    const view = body.getBoundingClientRect(), style = getComputedStyle(body);
    const top = history ? history.getBoundingClientRect().top - parseFloat(style.paddingTop) : view.top - body.scrollTop;
    const space = view.bottom - view.top - (rows[0].getBoundingClientRect().top - top) - parseFloat(style.paddingBottom) - after;
    const heights = rows.map(row => row.getBoundingClientRect().height);
    pages = [0];
    if (heights.reduce((sum, h) => sum + h, 0) > space) {
      pager.hidden = false;
      const available = Math.max(space - pager.offsetHeight, 0);
      let used = 0;
      heights.forEach((h, index) => {
        if (used && used + h > available) {pages.push(index); used = 0;}
        used += h;
      });
    }
    show(pages.findLastIndex(start => start <= first));
  });
  observer.observe(sheet);
  return sheet;
}

function visitPrescriptionHistory(current, page) {
  return pharmacyPart("処方歴", current, () => page(0), (data, reload) => {
    if (!data.items.length) return el("p", "処方の記録はまだありません。", "hc-quiet");
    const list = el("div", null, "rx-history");
    const entry = rx => {
      const reason = rxVoidKinds()[rx.void_kind] || rx.void_kind;
      const details = el("details", null, "rx-record", rxHeadline(rx, reason));
      details.ontoggle = () => {
        if (current() && details.open && details.children.length === 1) details.append(visitPrescriptionSheet(rx));
      };
      return details;
    };
    const more = historyPages(list, data, entry, page, "以前の処方を表示", current, reload);
    return el("div", null, "", list, more);
  }).box;
}

// The comparison defines the two source versions. It deliberately excludes temporary
// prescriptions. The full history opens on request and may reveal a newer version.
function pharmacyRunDiff(visit, current, form) {
  const patient = visit.patient_id;
  const valid = () => current() && scopeAllowsPatient(patient);
  const part = pharmacyPart("処方の違い", valid, () => previsitRead(patient, api, visit, "prescription_diff"),
    (sheet, reload) => {
      const diff = sheet.prescription_diff;
      const target = sheet.comparison_visit;
      const originals = previsitOriginals(diff);
      const [now, before] = originals;
      if (form && diff.items.length && (diff.state !== "ok" || diff.evidence?.length !== 2 ||
          !now || !before || now.prescription_id === before.prescription_id)) {
        return readProblem("比較した2件の処方を確認できません。画面を更新してください。", null, reload);
      }
      const latest = el("div"), previous = el("div"), history = el("div");
      // A checked item immediately enters the auto-saving draft. Verify both originals
      // and every requested history page even when the reader has switched tabs.
      const pending = new Set(form && diff.items.length ? [latest, previous] : []);
      const changes = visitPrescriptionChanges(diff, () => valid() && part.box.contains(changes), form, reload);
      const status = el("p", "原本を照合中です。まだ印は付けられません。", "hc-quiet", {role: "status"});
      const checking = pending.size ? el("div", null, "", status) : null;
      if (checking) changes.disabled = true;
      const active = target => valid() && target.isConnected && part.box.contains(target);
      const verify = async (target, title, read) => {
        if (checking) {
          pending.add(target);
          checking.hidden = false;
          changes.disabled = true;
        }
        let data;
        try {
          data = await read();
        } catch (error) {
          if (checking && active(target))
            checking.replaceChildren(readProblem(title + "を照合できません。原本の表示を更新してください。", null, reload));
          throw error;
        }
        if (!active(target)) return data;
        if (!data) {
          const focused = part.box.contains(document.activeElement);
          part.box.replaceChildren(readProblem("処方が変わりました。最新の処方を確認してください。", null, reload));
          if (focused) part.box.querySelector("button")?.focus();
        } else if (pending.delete(target) && !pending.size) {
          checking.hidden = true;
          checking.replaceChildren(status);
          changes.disabled = false;
        }
        return data;
      };
      const open = (target, title, source) => {
        if (target.children.length || !valid()) return;
        if (!source) {
          target.append(previsitComparisonState(diff, "比較できる処方がそろっていません。"));
          return;
        }
        target.append(pharmacyPart(title, () => active(target),
          () => verify(target, title, () => previsitPrescription(patient, source)), visitPrescriptionSheet).box);
      };
      const page = offset => verify(history, "処方歴", async () => {
        const data = await api("hc/pharmacy/prescriptions", {patient, offset});
        if (data.items.some(rx => rx.patient_id !== patient)) throw new Error();
        for (const rx of data.items) {
          const source = originals.find(item => item.prescription_id === rx.prescription_id);
          if (source && (rx.version !== source.version || rx.voided_at)) return null;
        }
        return data;
      });
      const compare = diff.evidence?.length === 2 && el("div", null, "hc-quiet",
        el("p", "同じ処方元の前回の処方と比べています。臨時の処方は「処方歴」で確認できます。"),
        el("details", null, "hc-details", el("summary", "比較した項目"), el("p", RX_DIFF_FIELDS),
          el("p", RX_DIFF_EXCLUDED + "は比較していません。")));
      const currentName = target ? "訪問時点" : "今回";
      const items = [
        ["current", currentName, [latest]],
        ["previous", "前回", [previous]],
        ["history", "処方歴", [history]],
        ["changes", diff.items.length ? "変更点 " + diff.items.length + "件" : "変更点",
          [checking, changes, compare].filter(Boolean)],
      ];
      const select = key => {
        if (!valid()) return;
        if (key === "current") open(latest, currentName + "の処方", now);
        if (key === "previous" || (key === "changes" && pending.has(previous))) open(previous, "前回の処方", before);
        if (key === "history" && !history.children.length)
          history.append(visitPrescriptionHistory(() => active(history), page));
      };
      const initial = now && diff.state !== "unreadable_targets" ? "current" : "changes";
      const panel = tabbedPanels(items, initial, {label: "処方の内容", onSelect: select});
      select(initial);
      return panel.node;
    });
  part.box.classList.add("visit-run-rx");
  return part.box;
}
