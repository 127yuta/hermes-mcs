"use strict";
// Only a pharmacist can attach a selected passage to a particular line of an existing change.
const RX_CHANGE_TYPE = {start: "開始", stop: "中止", increase: "増量", decrease: "減量", direction: "用法変更",
  switch: "切替", other: "その他の変更"};
const RX_REASON_TYPE = {explicit: "情報源が明示した理由", assessment: "薬剤師の評価", related: "関連する出来事のみ", unknown: "理由の記録なし"};
const RX_REASON_FIELD = {answer: "回答", content: "照会・提案の内容", rationale: "検討の根拠", note: "訪問メモ", purpose_note: "訪問目的"};
const RX_REASON_CHECK = {pending: "確認中", confirmed: "確認済み"};
const rxReasonName = source => source.visit_id ? "訪問" + source.visit_id + "　" + source.visit_date :
  "照会・提案" + source.inquiry_id + "　" + (source.sent_at || "").replace("T", " ");
const rxChangeLine = row => [row.issued_on, row.institution, "処方" + row.prescription_id + "・第" + row.version + "版",
  row.position + "行目", row.line.drug_name, rxDose(row.line), rxReasonUsage(row.line)].filter(Boolean).join("　");

function rxReasonForm(data, reload, valid) {
  const {patient_id: patient, prescription_id: prescription, version, selected, choices, sources} = data;
  const previous = {"": "開始・中止は片側のみ"};
  const basis = {"": "選択してください"}, fields = new Map();
  const keyOf = row => [row.prescription_id, row.version, row.position].join(":");
  for (const row of choices) previous[keyOf(row)] = rxChangeLine({...row, line: row});
  for (const source of sources) {
    if (source.state === "unavailable") continue;
    const name = rxReasonName(source) + "・第" + source.version + "版";
    basis[source.cause_id + ":"] = name;
    for (const [key, value] of Object.entries(source.fields)) {
      const id = source.cause_id + ":" + key;
      basis[id] = name + "　" + RX_REASON_FIELD[key];
      fields.set(id, value);
    }
  }
  const spec = [
    ["change_kind", "変更の種類（必須）", "select", {"": "選択してください", ...RX_CHANGE_TYPE}],
    ["previous", "変更前の処方行", "select", previous],
    ["reason_kind", "理由の区分（必須）", "select", {"": "選択してください", ...RX_REASON_TYPE}],
    ["basis", "関連する訪問・照会（評価のみの場合は任意）", "select", basis],
    ["source_quote", "理由を述べた箇所（原文のまま）", "textarea"], ["speaker", "理由を述べた人"],
    ["stated_on", "発言日", "date"], ["assessment", "薬剤師の評価", "textarea"],
    ["confirmation", "確認状態（必須）", "select", {"": "選択してください", ...RX_REASON_CHECK}]];
  const prepare = values => {
    const {change_kind: change, reason_kind: reason, confirmation} = values;
    if (!RX_CHANGE_TYPE[change] || !RX_REASON_TYPE[reason] || !RX_REASON_CHECK[confirmation]) return "変更の種類、理由の区分、確認状態を選んでください。";
    const body = {prescription_id: prescription, prescription_version: version, position: selected.position,
      expected_head: data.head, change_kind: change, reason_kind: reason, confirmation};
    const review = [["変更", RX_CHANGE_TYPE[change]], [change === "stop" ? "中止する行" : "変更後", rxChangeLine(selected)],
      ["区分", RX_REASON_TYPE[reason]], ["確認状態", RX_REASON_CHECK[confirmation]]];
    if (!["start", "stop"].includes(change)) {
      const prior = choices.find(row => keyOf(row) === values.previous);
      if (!prior) return "変更前の処方行を選んでください。";
      Object.assign(body, {previous_id: prior.prescription_id, previous_version: prior.version, previous_position: prior.position});
      review.splice(1, 0, ["変更前", previous[values.previous]]);
    }
    if (["explicit", "related"].includes(reason) || (reason === "assessment" && values.basis)) {
      const [id, key] = values.basis.split(":");
      const source = sources.find(row => row.cause_id === Number(id));
      if (!source) return "年表の「変化のあった回」で訪問か照会を結び、根拠を選んでください。";
      Object.assign(body, {cause_id: source.cause_id, target_version: source.version});
      review.push(["根拠", reason === "explicit" ? basis[values.basis] : basis[source.cause_id + ":"]]);
      if (reason === "explicit") {
        if (!key || !values.source_quote.trim() || !fields.get(values.basis)?.includes(values.source_quote.trim())) {
          return "該当欄を選び、理由が分かる部分を原文のまま入力してください。";
        }
        if (!values.speaker.trim() || !values.stated_on) return "理由を述べた人と発言日を入力してください。";
        Object.assign(body, {source_field: key, source_quote: values.source_quote, speaker: values.speaker, stated_on: values.stated_on});
        review.push(["引用", body.source_quote], ["発言者", body.speaker], ["発言日", body.stated_on]);
      }
    }
    if (reason === "assessment") {
      if (!values.assessment.trim()) return "薬剤師の評価を入力してください。";
      body.assessment = values.assessment;
      review.push(["薬剤師の評価", body.assessment]);
    }
    return {body, review};
  };
  const form = clinicalReferenceForm(patient, {op: "change-reason.create", label: "変更理由を記録", spec, prepare, valid, reload,
    verify: row => row.prescription_id === prescription && row.prescription_version === version &&
      row.position === selected.position && row.version === 1 && row.reason_id > 0,
    draftKey: [prescription, version, selected.position, data.head, sources.map(s => [s.cause_id, s.version]),
      choices.map(c => [c.prescription_id, c.version, c.position])]});
  const input = name => form.querySelector('[name="' + name + '"]');
  const priorText = el("p", null, "hc-note", {role: "status"});
  input("previous").parentNode.append(priorText);
  const sourceText = el("p", null, "hc-note", {role: "status"});
  input("basis").parentNode.append(sourceText);
  const refresh = () => {
    const reason = input("reason_kind").value;
    input("previous").parentNode.hidden = ["start", "stop"].includes(input("change_kind").value);
    const choice = input("previous").value;
    priorText.textContent = choice && previous[choice] || "";
    priorText.hidden = !priorText.textContent;
    input("assessment").parentNode.hidden = reason !== "assessment";
    for (const key of ["source_quote", "speaker", "stated_on"]) input(key).parentNode.hidden = reason !== "explicit";
    input("basis").parentNode.hidden = !["explicit", "related", "assessment"].includes(reason);
    sourceText.textContent = fields.get(input("basis").value) ||
      (!sources.length ? "「変化のあった回」で訪問か照会を先に結んでください。" : "");
  };
  for (const key of ["reason_kind", "change_kind", "basis", "previous"]) {
    input(key).dataset.draftChange = "true";
    input(key).onchange = refresh;
  }
  refresh();
  return form;
}

function rxReasonOriginal(field, text) {
  const summary = el("summary", RX_REASON_FIELD[field] + "の原文");
  const original = el("details", null, "rx-change-original", summary, el("p", text, "post-body"));
  const back = () => {
    original.open = false;
    summary.focus();
    summary.scrollIntoView({block: "nearest"});
  };
  original.append(el("button", "変更理由に戻る", "text-button", {type: "button", onclick: back}));
  original.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || !original.open) return;
    event.preventDefault();
    event.stopPropagation();
    back();
  });
  return original;
}

function rxReasonEntry(data, item, valid, reload, editable) {
  const source = data.sources.find(s => s.cause_id === item.cause_id && s.version === item.target_version && s.state !== "unavailable");
  const original = source?.fields?.[item.source_field];
  const withdrawn = item.state === "withdrawn";
  const unavailable = item.state === "unavailable" || (item.cause_id && !source) ||
    (item.source_quote && !original?.includes(item.source_quote));
  const title = [RX_CHANGE_TYPE[item.change_kind], RX_REASON_TYPE[item.reason_kind],
    withdrawn ? "撤回済み" : unavailable ? "再確認が必要" : RX_REASON_CHECK[item.confirmation]].join("　");
  const drug = (item.pair.after || item.pair.before).line.drug_name;
  const card = el("section", null, "rx-change-entry", el("h5", data.selected ? title : drug + "　" + title));
  if (item.state === "historical") card.append(el("p", "当時の処方です。現在の行には引き継いでいません。", "hc-caution"));
  if (!withdrawn && unavailable) card.append(el("p", "根拠が変わったか、参照できません。関連する記録を確認してください。", "hc-caution"));
  if (!withdrawn && !unavailable) {
    if (item.source_quote) card.append(el("p", "「" + item.source_quote + "」", "rx-change-quote"));
    if (item.assessment) card.append(el("p", item.assessment, "hc-note"));
    if (source) {
      const basis = el("p", null, "rx-change-basis hc-quiet");
      if (item.source_quote) basis.append(el("span", item.speaker + "　" + item.stated_on + "の発言"));
      basis.append(el("span", [rxReasonName(source) + "・第" + item.target_version + "版",
        RX_REASON_FIELD[item.source_field]].filter(Boolean).join("　")));
      card.append(basis);
    }
  }
  card.append(el("div", null, "rx-change-directions",
    rxReasonSide("変更前", item.pair.before, "開始前の処方行なし"),
    rxReasonSide("変更後", item.pair.after, "中止後の処方行なし")));
  if (!withdrawn && !unavailable && original) card.append(rxReasonOriginal(item.source_field, original));
  card.append(el("p", "記録　" + item.recorder + "　" + postTime(item.created_at), "hc-quiet"));
  if (editable && item.state !== "withdrawn") card.append(rxPaperAction("この理由を撤回", () => clinicalReferenceForm(data.patient_id, {
    label: "変更理由を撤回", op: "change-reason.remove", valid, reload, draftKey: [item.reason_id, item.version],
    spec: [["withdrawal", "撤回理由（必須）", "textarea"]],
    prepare: values => values.withdrawal.trim() ? {body: {id: item.reason_id, expected_version: item.version, ...values},
      review: [["対象", title], ["処方行", rxChangeLine(item.pair.after || item.pair.before)], ["撤回理由", values.withdrawal]]} :
      "撤回理由を入力してください。",
    verify: row => row.reason_id === item.reason_id && row.version === item.version + 1 && !!row.cancelled_at &&
      row.prescription_id === data.prescription_id && row.prescription_version === item.prescription_version && row.position === item.position
  })));
  return card;
}

function rxReasonObservations(area, events) {
  if (!events?.length) return;
  area.append(el("h5", events[0].prescription_version ? "旧版の実施確認と再評価" : "この処方行の実施確認と再評価"));
  for (const event of events) area.append(el("p", [
    event.prescription_version && "第" + event.prescription_version + "版・" + event.position + "行目", event.drug_name,
    event.observed_at?.replace("T", " ") || "実施日不明", outcomeResult(event), event.informant,
    event.item, event.value, event.unit, event.evidence].filter(Boolean).join("　"), "hc-note"));
}

function rxReasonHistory(data, rows, valid, reload, canWithdraw) {
  const prior = el("section", null, "", el("h5", "当時の変更理由"));
  for (const row of rows) prior.append(rxReasonEntry(data, row, valid, reload, canWithdraw));
  if (!rows.length) prior.append(el("p", "当時の変更理由は見つかりません。", "hc-quiet"));
  rxReasonObservations(prior, data.past_observations);
  const present = el("section", null, "", el("h5", data.voided ? "取消済みの処方" : "現在の処方"));
  for (const line of data.current_lines || []) present.append(el("p", rxChangeLine(line)));
  return el("div", null, "rx-change-pair", prior, present);
}

function rxChangeReasons(patient, prescription, version, position, inquiry) {
  const params = {...(position ? {position} : {}), ...(inquiry ? {inquiry} : {})};
  return rxChangePanel(patient, prescription, version, "change-reasons", "薬の変更理由とその後の経過", async (read, reload, valid, _summary, invalidate) => {
    const data = await read(params);
    const area = el("div", null, "rx-change-reasons");
    if (data.voided || data.current_version !== version) area.append(el("p",
      "選択した処方は旧版です。現在の処方は第" + data.current_version + "版です。", "hc-caution"));
    const canWithdraw = !inquiry && canConfirmClinical();
    const editable = canWithdraw && !!data.selected;
    if (!data.items.length && data.current_version === version && !data.voided) area.append(el("p", "この版の処方行に結んだ理由は見つかりません。", "hc-quiet"));
    if (data.current_version !== version || data.voided) area.append(rxReasonHistory(data, data.items, valid, reload, canWithdraw));
    else for (const item of data.items) area.append(rxReasonEntry(data, item, valid, reload, canWithdraw));
    if (data.earlier) area.append(pharmacyReadPanel(patient, "この処方の旧版の理由と経過（全行）", async (_reload, visible) => {
      const prior = await read({});
      if (prior.current_version !== data.current_version || prior.head !== data.head) throw new Error("画面を更新してください。");
      return rxReasonHistory(prior, prior.items.filter(row => row.prescription_version !== version), visible, reload, canWithdraw);
    }, {current: valid}));
    const impact = rxChangeImpact(patient, prescription, data.current_version);
    impact.onReferenceInvalid = invalidate;
    area.append(impact);
    if (editable) area.append(rxPaperAction("変更理由を追加", async () => {
      const choices = await read({...params, choices: "1"});
      if (!valid() || choices.head !== data.head || choices.selected?.position !== position) throw new Error("画面を更新してください。");
      return rxReasonForm(choices, reload, valid);
    }));
    if (data.sources.length) area.append(el("h5", "処方に関連する出来事"));
    for (const source of data.sources) {
      const state = {legacy: "当時の版未記録", unavailable: "参照できません", changed: "関連付け後に訂正あり"}[source.state];
      area.append(el("p", [rxReasonName(source), state, source.answered_at && "回答日時　" + source.answered_at.replace("T", " ")]
        .filter(Boolean).join("　"), "hc-note"));
    }
    rxReasonObservations(area, data.observations);
    return area;
  });
}

const rxMedicationProjection = rx => rxDoseProjection(rx, {dailyOnly: false}).rows;

// A saved reference uses a display ordinal in one edition. An input row keeps its
// grid key and original course, even when a blank disappears or an RP moves.
function rxMedicationRows(grid) {
  const rx = grid.displayRx();
  return rxMedicationProjection(rx).filter(row => row.line.drug_name?.trim()).map((row, i) =>
    ({...row, rx, displayPosition: row.position, position: i + 1}));
}
function rxMedicationStored(rx) {
  return rxMedicationProjection(rx).map(({line, position, original, slots}) => ({
    line, position, slots, rx, issued_on: rx.issued_on, institution: rx.institution,
    prescription_id: original.prescription_id, version: original.version}));
}
const rxMedicationRef = row => row.prescription_id ?
  {prescription_id: row.prescription_id, version: row.version, position: row.position} : {position: row.position};
const rxMedicationClinical = () => hc.resident && canWriteQualified(["pharmacy.pharmacist"]);
const rxMedicationSameDrug = (a, b) => !!a?.drug_code && !!a.code_system &&
  a.drug_code === b?.drug_code && a.code_system === b?.code_system;

// The ledger sorts the checked times by key. Portions and their codes stay paired in recorded order.
const rxMedicationTimings = timings => [...(timings || [])].sort();
function rxMedicationDoseKey({line, rx, displayPosition, position, slots}, temporary) {
  const dosage = rxReviewedDosage(line.dosage);
  const codes = dosage?.portions?.length ? rxViewPortionCodes(line, rx, displayPosition || position) : null;
  const supplements = kind => (line.direction?.supplements || []).filter(item => item.kind === kind).map(item => item.text);
  // Unlisted directions share one code. A clock instruction can also share a code
  // but specify different hours in 181. Compare the text without inferring slots.
  const course = temporary ? [line.direction?.code ?? null, line.usage || "", supplements("5"), line.per_day ?? null,
    line.started_on ?? null, line.ended_on ?? null, line.days ?? null, line.times ?? null] : null;
  // Compare the same resolved times used to check overlap, including a verified master entry.
  return [RX_EP_BASIS(line.direction?.form), dosage, rxMedicationTimings(slots ?? line.timings), codes?.some(Boolean) ? codes : null,
    line.interval_days || 1, supplements("3"), line.route || "", line.administration || "", course];
}
function rxMedicationSameDirections(left, right) {
  const reviewed = line => line && {...line, dosage: rxReviewedDosage(line.dosage)};
  return rxMedicationLineMatches(reviewed(left), reviewed(right));
}
function rxMedicationResolve(row, rows, item) {
  if (!row || row.prescription_id) return row;
  const found = rows.find(r => r.key === row.key);
  if (!found) return null;
  // RP numbers change during a move. Compare the actual directions instead.
  const source = {...row.line, rp_no: found.rp};
  if (rxMedicationSameDirections(source, found.line)) return found;
  if (item?.relation !== "care_transfer") return null;
  // A transfer follows its original row through a period correction or an Rp
  // split only if the drug and directions identify it uniquely on both sides.
  const sameDrug = line => rxMedicationSameDirections(source, {...line, rp_no: found.rp,
    days: source.days, started_on: source.started_on, ended_on: source.ended_on});
  return sameDrug(found.line) && row.rx.lines.filter(sameDrug).length === 1 &&
    rows.filter(r => sameDrug(r.line)).length === 1 ? found : null;
}
function rxMedicationValue(entry, rows) {
  const {item, before, after} = entry;
  const old = rxMedicationResolve(before, rows), next = rxMedicationResolve(after, rows, item);
  if (item.position && !next || item.previous && !old) return null;
  return {...item, ...(next && {position: next.position}), ...(old && {previous: rxMedicationRef(old)})};
}

// A paper row belongs to the same original across editions. Copy positions
// only identify the immediate source and must never be added to older rows.
function rxMedicationCourses(grid, current, rows, after) {
  const registered = rxMedicationStored(current);
  const bound = current.instructions?.length || current.medication_changes?.length;
  const trace = current.paper_origin?.trace?.row_ids;
  const copied = bound && !current.paper_origin && current.lines.some(line => line.portion_codes?.some(Boolean));
  const links = new Map();
  for (const {line, position} of registered) {
    const codes = bound && current.paper_origin ? rxViewPortionCodes(line, current, position) : line.portion_codes;
    links.set(position, {origin_position: copied ? position : trace?.[position - 1],
      portion_codes: codes?.some(Boolean) ? codes : null});
  }
  // collect omits blank rows and renumbers RPs and mixes. The display index
  // already identifies the original row even after a move or a deletion.
  const lines = grid.collect().lines.map((line, i) => ({...line, ...links.get(rows[i].original?.position)}));
  return (archived = null) => {
    // Ignore only the paper number when neither the old edition nor a prior decision binds it.
    const untraced = trace && !bound && archived && !archived.some(row => Object.hasOwn(row.line, "origin_position"));
    const revised = untraced ? lines.map(line => ({...line, origin_position: null})) : lines;
    return rxMedicationChoices(archived || registered, revised, after, archived ? null : links);
  };
}

// Match pharmacy_instructions.course_line_keys across two complete editions.
// A single course can move. Repeats are identifiable only at the same position
// with the same layout of every occurrence, including the one being corrected.
function rxMedicationChoices(source, lines, after, links) {
  const courses = [];
  function locate(line, position, side) {
    // The server derives the display dose from the structured dosage.
    const identity = [line.drug_name, line.code_system, line.drug_code, line.line_kind, rxReviewedDosage(line.dosage) ?? line.dose,
      line.route, line.administration, line.usage, line.direction, rxMedicationTimings(line.timings), line.per_day,
      line.interval_days, line.days, line.times, line.started_on, line.ended_on, line.origin_position, line.portion_codes]
      .map(value => value ?? null);
    let course = courses.find(item => rxEqual(item.identity, identity));
    if (!course) {
      course = {identity, old: [], live: []};
      courses.push(course);
    }
    course[side].push([position, line.rp_no, line.mix_no ?? null]);
    return course;
  }
  lines.forEach((line, i) => locate(line, i + 1, "live"));
  const keys = source.map(row => locate({...row.line, ...links?.get(row.position)}, row.position, "old"));
  return source.filter((row, i) => {
    const {old, live} = keys[i];
    if (old.length === 1 && live.length === 1) return live[0][0] === after?.position;
    return !rxEqual(old, live) || row.position === after?.position;
  });
}

// Resolve both display ordinals to the stored positions used by change-reasons.
// Do not copy quotes, speakers or the reason text into this prescription.
async function rxMedicationReasons(patient, current, before, after, registered) {
  if (!rxMedicationClinical() || !before && !after || before && !before.prescription_id || after && !after.original) return [];
  const archived = before && current && before.prescription_id === current.prescription_id && before.version < current.version;
  async function read(row) {
    if (!row) return {};
    const {prescription_id: prescription, version, position} = row;
    const data = await api("hc/pharmacy/change-reasons", {patient, prescription, version});
    // Archived courses use their saved order. current_lines always belongs to the live edition.
    const historical = archived && row === before;
    const target = historical ? row : data.current_lines?.[position - 1];
    if (data.patient_id !== patient || data.prescription_id !== prescription || data.version !== version ||
        data.current_version !== (historical ? current.version : version) || data.voided || target?.prescription_id !== prescription ||
        target.version !== version || !rxMedicationSameDirections(target.line, row.line)) return {};
    return {target, items: data.items};
  }
  const original = current && after && rxMedicationStored(current)[after.original.position - 1];
  if (after && (!original || original.version !== after.original.version ||
      original.prescription_id !== after.original.prescription_id)) return [];
  const [a, b] = await Promise.all([archived && after ? {target: before} : read(before), read(original)]);
  if (before && !a.target || after && !b.target) return [];
  const same = (left, right) => right ? left && rxEqual(rxMedicationRef(left), rxMedicationRef(right)) &&
    rxMedicationSameDirections(left.line, right.line) : !left;
  return (after ? b : a).items.filter(item => {
    if (item.state !== "current" && item.state !== "historical") return false;
    if (!same(item.pair.before, a.target)) return false;
    if (item.state === "current") return same(item.pair.after, b.target);
    if (!after) return archived && item.change_kind === "stop" && !item.pair.after;
    // Linking a reason advances the prescription edition. Only the verified
    // decision can retain that link. Its old row number belongs to that edition.
    const target = item.pair.after;
    return registered && registered.reason_id === item.reason_id && registered.reason_version === item.version &&
      target?.prescription_id === current.prescription_id && target.version < current.version &&
      rxMedicationSameDirections({...target.line, rp_no: b.target.line.rp_no}, b.target.line);
  });
}

function rxMedicationInput({before, after, oldOnly, clinical, reasons, first, role, relation, evidence, confirmation,
  pending, start, end, from, to, slots, reason}, fail) {
  const next = {relation: relation.value, confirmation: confirmation.value, evidence: evidence.value,
    timings: slots.filter(input => input.checked).map(input => input.value)};
  if (!oldOnly) {
    if (!Object.hasOwn(RX_MED_ROLES, role.value)) return fail(role, "今回の指示を選んでください。");
    next.role = role.value;
    next.position = after.position;
  }
  if (!Object.hasOwn(oldOnly ? RX_MED_STOPS : RX_MED_RELATIONS, next.relation)) return fail(relation, "旧指示との関係を選んでください。");
  if (before) next.previous = rxMedicationRef(before);
  if (!before && !["none", "unknown"].includes(next.relation) || before && !before.line) return fail(first, "旧指示の処方と行を選んでください。");
  if (before && next.relation === "none" && next.role !== "continue") return fail(relation, "旧指示を指定した場合は関係を選んでください。");
  if (before && ["add", "total", "resume", "none"].includes(next.relation) &&
      !rxMedicationSameDrug(before.line, after.line)) return fail(first, "旧指示と今回の薬品コードが一致しません。両方の原本を確認してください。");
  if (!next.evidence) return fail(evidence, "根拠を選んでください。");
  const confirmed = next.confirmation === "confirmed";
  if (!next.confirmation || confirmed && (!clinical || [next.role, next.relation, next.evidence].includes("unknown"))) {
    return fail(confirmation, "不明な項目は未確認として残してください。");
  }
  if (!confirmed) {
    if (!pending.value) return fail(pending, "未確認の点を選んでください。");
    next.pending_reason = pending.value;
  }
  if (next.evidence === "change_reason") {
    const ref = reasons.get(reason.value);
    if (!clinical || !ref || confirmed && (ref.confirmation !== "confirmed" ||
        !["explicit", "assessment"].includes(ref.reason_kind) || next.relation === "resume" && ref.reason_kind !== "explicit")) {
      return fail(reason, "対象と確認状態が一致する変更理由を選んでください。再開の確定には明示された理由が必要です。");
    }
    Object.assign(next, {reason_id: ref.reason_id, reason_version: ref.version});
  }
  if (start.validity?.badInput || !start.value && (confirmed || end.value || from.value)) return fail(start, "開始日を入力してください。");
  if (end.validity?.badInput || !end.value && (confirmed && next.relation === "replace" || to.value) ||
      end.value && (end.value < start.value || ["stop", "switch"].includes(next.relation))) {
    return fail(end, ["stop", "switch"].includes(next.relation) ? "中止・切替には終了日を指定しません。" : "終了日と適用期間を確認してください。");
  }
  if (from.value && to.value && start.value === end.value && RX_MED_SLOTS.indexOf(from.value) > RX_MED_SLOTS.indexOf(to.value) ||
      next.timings.length && [from.value, to.value].some(t => t && !next.timings.includes(t))) {
    return fail(from, "初回と最終の時点を対象の範囲内で指定してください。");
  }
  for (const [key, control] of [["starts_on", start], ["ends_on", end], ["first_timing", from], ["last_timing", to]]) {
    if (control.value) next[key] = control.value;
  }
  return next;
}

function rxMedicationEditor(grid, patient, current, prescriptionKind) {
  const panel = el("div", null, "rx-medication");
  panel.dataset.noDraft = "true";
  const button = (label, onclick, cls = "text-button") => el("button", label, cls, {type: "button", onclick});
  const stop = button("中止・休止を指定", () => open());
  const list = el("div", null, "rx-med-list"), hints = el("div", null, "rx-med-hints");
  const heading = el("summary", null, "text-button");
  const targets = el("div", null, "rx-med-targets", {role: "group"});
  const disclosure = el("details", null, "rx-med-details", heading);
  const editor = el("div", null, "rx-med-editor", {hidden: true});
  panel.append(stop, hints, list, editor);
  editor.addEventListener("keydown", event => {
    if (event.key === "Escape" && !rxEditingKey(event)) {
      event.preventDefault();
      event.stopPropagation();
      if (drafting.impact) drafting.impact.open = false;
      focus(drafting.first);
    }
  });
  let entries, saved, removed, drafting, previous, signature, originals, reviewSerial = 0;
  const buttons = new Map(), withdrawalButtons = new Map();
  const focus = node => {
    revealEditorField(node);
    node.focus();
    node.scrollIntoView?.({block: "nearest"});
  };
  function load(rx) {
    current = rx;
    disclosure.open = false;
    previous = null;
    drafting = null;
    editor.replaceChildren();
    editor.hidden = true;
    removed = new Map();
    const rows = rxMedicationRows(grid);
    originals = new Map(rows.filter(r => r.original && r.original.prescription_id === rx?.prescription_id &&
      r.original.version === rx.version && r.original.patient_id === patient).map(row => [row.original.position, row]));
    entries = (rx?.medication_changes || []).map((item, i) => ({
      number: i + 1, reviewId: "saved:" + (i + 1), item, after: item.position && originals.get(item.position),
      before: item.previous?.prescription_id ? item.previous : item.previous && originals.get(item.previous.position),
    }));
    saved = new Map(entries.map(entry => [entry.number, entry]));
    signature = null;
    render(rows);
  }
  function collect() {
    if (!entries.length && !removed.size) return {};
    const rows = rxMedicationRows(grid);
    // A broken binding is an input error. Never send its previous ordinal.
    const medication_changes = entries.map(entry => rxMedicationValue(entry, rows));
    const medication_withdrawals = [...removed].map(([number, reason]) => ({number, reason}));
    return {medication_changes, ...(removed.size && {medication_withdrawals})};
  }
  function reviewEntries() {
    const rows = rxMedicationRows(grid);
    const clean = (key, value) => key === "position" ? undefined : value;
    const corrections = new Set(entries.map(entry => entry.corrects).filter(Boolean));
    const targetText = entry => {
      const row = entry.after || entry.before;
      const target = row?.line?.drug_name || (row && `処方${row.prescription_id}・第${row.version}版・${row.position}行目`);
      const times = entry.item.timings?.length ? entry.item.timings.map(t => RX_TIMINGS[t]).join("・") : "";
      return [target, times].filter(Boolean).join("　");
    };
    const changes = entries.map(entry => ({
      type: "薬ごとの変更", label: "薬ごとの変更", detail: targetText(entry),
      identity: entry.reviewId || entry,
      item: entry, target: () => buttons.get(entry), openTarget: true,
      signature: JSON.stringify(["change", rxMedicationValue(entry, rows)], clean),
    }));
    const withdrawals = [...removed].filter(([number]) => !corrections.has(number)).map(([number, reason]) => ({
      type: "薬ごとの変更", label: "薬ごとの変更の撤回", detail: `変更${number}　${RX_MED_WITHDRAW[reason]}`,
      identity: "saved:" + number, target: () => withdrawalButtons.get(number) || null,
      signature: JSON.stringify(["withdrawal", number, reason]),
    }));
    const medication_changes = entries.map(entry => rxMedicationValue(entry, rows));
    const medication_withdrawals = [...removed].map(([number, reason]) => ({number, reason}));
    const current = !entries.length && !removed.size ? {} :
      {medication_changes, ...(removed.size && {medication_withdrawals})};
    return {items: [...changes, ...withdrawals], serialized: JSON.stringify(current, clean)};
  }
  function unlinked(entry) {
    if (entry.corrects) return "この訂正を取り消し、登録時の判断を確認してください。";
    if (entry.number) return "原本を確認し、必要なら登録済みの変更を撤回してください。";
    return "この変更を外し、原本から指定し直してください。";
  }
  const needsPharmacist = ({item}) => item.relation === "care_transfer" || item.confirmation === "confirmed" || item.reason_id;
  function problems(issue, fields) {
    if (drafting) issue(drafting.first, "薬の変更を反映するか「やめる」を選んでください。");
    if (!entries.length && !removed.size) return;
    const rows = rxMedicationRows(grid), clinical = rxMedicationClinical(), currentRows = grid.displayRevision();
    for (const [index, entry] of entries.entries()) {
      const target = buttons.get(entry);
      const value = rxMedicationValue(entry, rows);
      const changed = value ? "" : "薬・用量・用法か対象行が変わりました。";
      // Search the same named rows that passed validation. A previous edition's
      // ordinal never identifies a row in this prescription.
      const positions = [value?.position, !value?.previous?.prescription_id && value?.previous?.position].filter(Boolean);
      target.rxTargets = () => currentRows() && buttons.get(entry) === target ?
        positions.map(position => rows[position - 1].source) : [];
      if (!clinical && needsPharmacist(entry)) {
        const where = positions.length ? positions.map(n => n + "行目").join("・") : "薬の変更" + (index + 1);
        issue(target, changed + "確定権限のある薬剤師に訂正を依頼してください。",
          where + "　", null, {pharmacistTarget: "対象の薬"});
      } else if (changed) issue(target, changed + unlinked(entry));
    }
    if (removed.size && !clinical) issue(stop, "撤回には薬剤師の確定権限が必要です。", "", null,
      {pharmacistTarget: "中止・休止の指定"});
    for (const field of fields) {
      const [kind, index, part] = field.split(".");
      if (kind !== "medication_changes" && kind !== "medication_withdrawals") continue;
      const text = {timings: "対象の行に共通する服用時点を指定してください。", previous: "旧指示の版、行、薬品コードを確認し、必要なら「履歴から選ぶ」で選び直してください。",
        reason_id: "変更理由の対象と版を確認してください。", starts_on: "期間と初回・最終の時点を確認してください。"};
      issue(buttons.get(entries[+index - 1] || entries[0]) || stop,
        text[part] || "薬ごとの変更と訂正前の行を確認してください。", entries[+index - 1] ? "薬の変更" + index + "　" : "");
    }
  }
  const restoreNotice = el("p", null, "hc-caution", {role: "alert", tabIndex: -1});
  function otherTransfer(row, except) {
    return entries.find(entry => entry !== except && entry.item.relation === "care_transfer" && entry.after?.key === row.key);
  }
  function restore(number, close) {
    const original = saved.get(number);
    if (!original || !removed.has(number) || !rxMedicationClinical()) return;
    if (original.item.relation === "care_transfer") {
      // Undo replaces this decision's own correction, never another transfer on the same row.
      const correction = entries.find(entry => entry.corrects === number);
      const row = rxMedicationResolve(original.after, rxMedicationRows(grid), original.item);
      const conflict = row && otherTransfer(row, correction);
      if (conflict || !row && !correction) {
        restoreNotice.textContent = conflict ?
          `${row.position}行目には転院の指定（発効日 ${conflict.item.starts_on}）があります。` +
          "元に戻すには、この指定を開いて「この変更を外す」を押し、もう一度撤回を取り消してください。" :
          "転院の対象薬が変わりました。薬と用量・用法を元に戻してから撤回を取り消してください。";
        if (conflict) buttons.get(conflict).before(restoreNotice);
        else list.append(restoreNotice);
        focus(restoreNotice);
        return;
      }
    }
    close?.();
    removed.delete(number);
    entries = entries.filter(entry => entry.corrects !== number);
    const index = entries.findIndex(entry => (entry.number || entry.corrects || Infinity) > number);
    entries.splice(index < 0 ? entries.length : index, 0, original);
    commit(original);
  }
  function renderEntries(changes) {
    buttons.clear();
    withdrawalButtons.clear();
    list.replaceChildren();
    entries.forEach((entry, i) => {
      const item = changes[i], row = entry.after || entry.before;
      const target = row?.line?.drug_name || (row && `処方${row.prescription_id}・第${row.version}版・${row.position}行目`);
      const position = item?.position || (!entry.before?.prescription_id && item?.previous?.position);
      const label = [item ? "" : "対象を再確認", position && position + "行目", target,
        rxMedicationLabel(entry.item)].filter(Boolean).join("　");
      const edit = button(label, () => open(entry.after?.source, entry));
      edit.rxItem = entry;
      buttons.set(entry, edit);
      list.append(edit);
    });
    for (const [n, reason] of removed) {
      const allowed = grid.changeScope(), sameEdition = grid.editionScope();
      const undo = button(`変更${n}の${RX_MED_WITHDRAW[reason]}を取り消す`, () => {
        if (!drafting && allowed() && sameEdition() && Array.from(list.children).includes(undo)) restore(n);
      });
      withdrawalButtons.set(n, undo);
      list.append(undo);
    }
  }
  function render(rows, compared = previous) {
    if (compared && (compared.patient_id !== patient || compared.voided_at || !compared.version)) compared = null;
    const changes = entries.map(entry => rxMedicationValue(entry, rows));
    const temporary = prescriptionKind.value === "temporary";
    const doseKey = row => rxMedicationDoseKey(row, temporary);
    const doses = rows.map(doseKey);
    const next = JSON.stringify([changes, [...removed], doses, rows.map(r =>
      [r.key, r.line.drug_name, r.line.code_system, r.line.drug_code, r.line.started_on, r.line.ended_on])]);
    if (signature === next && previous === compared) return;
    // A late comparison changes only the hints. Keep the exact buttons held by the open review.
    if (signature !== next) renderEntries(changes);
    previous = compared;
    signature = next;
    // A shared code can call attention to a possible overlap. It never sets the relation.
    const matches = [];
    const prior = compared ? rxMedicationStored(compared).map(row =>
      ({...row, reviewedDose: doseKey(row)})) : [];
    for (const row of rows) {
      const a = row.line;
      const possible = other => {
        const b = other.line;
        return rxMedicationSameDrug(a, b) && !(a.started_on && b.ended_on && a.started_on > b.ended_on ||
          b.started_on && a.ended_on && b.started_on > a.ended_on) &&
          !(row.slots?.length && other.slots?.length && !row.slots.some(slot => other.slots.includes(slot)));
      };
      const local = rows.slice(0, row.position - 1).filter(possible);
      const dose = doses[row.position - 1];
      const matching = prior.filter(other => possible(other) && !rxEqual(dose, other.reviewedDose));
      const candidates = [...local, ...matching].filter(other => !changes.some(item => item &&
        (item.position === row.position && rxEqual(item.previous, rxMedicationRef(other)) ||
        !other.prescription_id && item.position === other.position && item.previous?.position === row.position &&
          !item.previous.prescription_id)));
      if (!candidates.length) continue;
      const name = `${row.position}行目 ${a.drug_name}`;
      const target = button(name, () => open(row.source, null, candidates.length === 1 ? candidates[0] : null));
      target.hintSource = row.source;
      target.setAttribute("aria-label", name + "　同じ薬の指示を照合");
      matches.push(target);
    }
    // A late comparison can move the same drug across the disclosure threshold.
    const active = document.activeElement;
    const focused = hints.contains(active) && (active === heading || active.hintSource);
    const replacement = focused && matches.find(target => target.hintSource === active.hintSource);
    if (matches.length <= 3) {
      disclosure.open = false;
      hints.replaceChildren();
    }
    if (matches.length === 1) {
      matches[0].textContent = matches[0].getAttribute("aria-label");
      hints.append(matches[0]);
    } else if (matches.length) {
      const label = "同じ薬の指示を照合　" + matches.length + "行";
      targets.setAttribute("aria-label", label);
      targets.replaceChildren(...matches);
      if (matches.length <= 3) hints.append(el("span", label, "hc-quiet"), targets);
      else {
        if (replacement) disclosure.open = true;
        heading.textContent = label;
        if (targets.parentNode !== disclosure) disclosure.append(targets);
        if (hints.firstChild !== disclosure) hints.replaceChildren(disclosure);
        else hints.querySelector(".hc-caution")?.remove();
      }
    }
    if (focused && (active !== heading || matches.length <= 3)) {
      focus(replacement || (matches.length > 3 ? heading : matches[0] || stop));
    }
  }
  function commit(target) {
    signature = null;
    render(rxMedicationRows(grid));
    grid.edited();
    focus(buttons.get(target) || stop);
  }
  // Corrections and scans do not load the previous-Do menu. Only the edition
  // named by this preview can supply an overlap hint, even outside the first page.
  async function compare(ref, records, valid) {
    const rows = rxMedicationRows(grid);
    if (!ref || ref.prescription_id === current?.prescription_id || !Number.isSafeInteger(ref.prescription_id) ||
        !Number.isSafeInteger(ref.version) || ref.prescription_id < 1 || ref.version < 1) return render(rows, null);
    const matches = rx => rx?.patient_id === patient && rx.prescription_id === ref.prescription_id &&
      rx.version === ref.version && !rx.voided_at && rx.issued_on === ref.issued_on && Array.isArray(rx.lines) && rx.lines.length;
    const prior = records.get(ref.prescription_id);
    if (matches(prior)) return render(rows, prior);
    render(rows, null);
    if (!rows.some(({line}) => line.drug_code && line.code_system)) return;
    const editing = current;
    try {
      const page = await api("hc/pharmacy/prescriptions", {patient, id: ref.prescription_id});
      if (!valid() || current !== editing) return;
      if (page.items?.length !== 1 || !matches(page.items[0])) throw new Error();
      render(rxMedicationRows(grid), page.items[0]);
      records.set(ref.prescription_id, page.items[0]);
    } catch {
      if (valid() && current === editing) {
        signature = null;
        hints.append(el("p", "前回の薬を照合できません。処方履歴を確認してください。", "hc-caution"));
      }
    }
  }
  function open(source, entry, suggested) {
    if (drafting) return focus(drafting.first);
    if (entry && !entries.includes(entry)) return;
    const allowed = grid.changeScope(), sameEdition = grid.editionScope();
    if (!allowed() || !canWriteNonclinical() || grid.prepInput || grid.instructionInput) return;
    const rows = rxMedicationRows(grid);
    const after = entry ? rxMedicationResolve(entry.after, rows, entry.item) || entry.after : rows.find(row => row.source === source);
    if (source && !after) return;
    const item = entry?.item || {};
    const oldOnly = entry ? !item.position : !after;
    const clinical = rxMedicationClinical();
    const first = rxSelect("med_previous", {"": oldOnly ? "旧指示を選択" : "指定なし"});
    restoreNotice.remove();
    const session = drafting = {first};
    const valid = () => drafting === session && allowed() && sameEdition() && canWriteNonclinical() && clinical === rxMedicationClinical();
    const sameRows = (actual = rxMedicationRows(grid)) => actual.length === rows.length &&
      rows.every((row, i) => row.rp === actual[i].rp && row.line.mix_no === actual[i].line.mix_no &&
        rxMedicationResolve(row, actual)?.position === i + 1);
    const original = entry?.before || suggested;
    const signed = after && originals.get(after.original?.position);
    const canLinkReason = clinical && (oldOnly || signed && signed.key === after.key && rxMedicationResolve(signed, rows));
    const options = new Map();
    const pair = el("div", null, "rx-med-pair");
    const feedback = el("p", "", "hc-caution", {role: "alert"});
    let invalid;
    const clearError = () => {
      invalid?.removeAttribute("aria-invalid");
      invalid = null;
      feedback.textContent = "";
    };
    const fail = (input, message) => {
      clearError();
      invalid = input;
      input.setAttribute("aria-invalid", "true");
      input.closest(".rx-field").append(feedback);
      feedback.textContent = message;
      focus(input);
    };
    const showPair = () => {
      if (transfer()) return pair.replaceChildren(rxMedicationPair({relation: "care_transfer"}, null, after));
      const selected = options.get(first.value);
      pair.replaceChildren(rxMedicationPair({previous: selected, position: !oldOnly}, selected?.line && selected, after));
    };
    const add = row => {
      const key = JSON.stringify(rxMedicationRef(row));
      const label = !row.line ? `処方${row.prescription_id}・第${row.version}版・${row.position}行目` :
        row.prescription_id ? rxChangeLine(row) :
        ["今回", row.position + "行目", row.line.drug_name, rxDose(row.line), rxReasonUsage(row.line)].join("　");
      if (!options.has(key)) first.append(el("option", label, "", {value: key}));
      else if (!options.get(key).line && row.line) Array.from(first.options).find(o => o.value === key).textContent = label;
      options.set(key, row);
      return key;
    };
    for (const row of rows) if (row.key !== after?.key) add(row);
    const choicesFor = current && rxMedicationCourses(grid, current, rows, after);
    if (choicesFor) for (const row of choicesFor()) add(row);
    if (previous) for (const row of rxMedicationStored(previous)) add(row);
    if (original) {
      const selected = rxMedicationResolve(original, rows) || original;
      const key = JSON.stringify(rxMedicationRef(selected));
      first.value = options.has(key) ? key : add(selected);
    }
    let offset = 0, revision;
    const history = button("履歴から選ぶ", async () => {
      if (!valid()) return;
      const label = history.textContent;
      clearError();
      pair.before(feedback);
      history.disabled = true;
      history.textContent = "処方履歴を読み込んでいます…";
      try {
        const page = await api("hc/pharmacy/prescriptions", {patient, offset});
        if (!valid() || transfer() || !sameRows()) return;
        if (offset && page.history_revision !== revision || !Array.isArray(page.items)) throw new Error();
        revision = page.history_revision;
        for (const rx of page.items) {
          if (rx.patient_id !== patient || rx.voided_at || !rx.version || !rx.prescription_id ||
              rx.prescription_id === current?.prescription_id) continue;
          for (const row of rxMedicationStored(rx)) add(row);
        }
        offset += page.items.length;
        history.hidden = !page.more;
        clearError();
        if (!options.size) feedback.textContent = "選べる処方は見つかりません。";
        showPair();
        focus(first);
      } catch {
        if (valid() && !transfer()) {
          feedback.textContent = "処方履歴を読み込めません。もう一度お試しください。";
          focus(first);
        }
      } finally {
        history.disabled = false;
        if (!history.hidden) history.textContent = offset ? "さらに前の履歴を読む" : label;
      }
    });
    const select = (name, labels, value = item[name]) => rxSelect("med_" + name, {"": "選択してください", ...labels}, value);
    // A transfer is a separate decision about this row. Never convert an existing
    // instruction or inherit its dates, previous row, evidence or timing limits.
    const recordedTransfer = item.relation === "care_transfer";
    const offerTransfer = clinical && after && !entry;
    const role = select("role", offerTransfer ?
      {...RX_MED_ROLES, care_transfer: rxMedicationLabel({relation: "care_transfer"})} : RX_MED_ROLES);
    const transfer = () => recordedTransfer || offerTransfer && role.value === "care_transfer";
    const effective = el("input", null, "", {name: "med_transfer_on", type: "date", max: "9999-12-31",
      value: recordedTransfer ? item.starts_on : "", "aria-required": "true"});
    const relation = select("relation", oldOnly ? RX_MED_STOPS : RX_MED_RELATIONS);
    const evidence = select("evidence", {prescription: "今回の処方", unknown: "不明",
      ...((canLinkReason || item.reason_id) && {change_reason: "登録済みの変更理由"})});
    const confirmation = select("confirmation", clinical || item.confirmation === "confirmed" ?
      RX_MED_CONFIRM : {pending: "未確認", conflict: "矛盾"}, item.confirmation || "pending");
    const pending = select("pending_reason", RX_MED_PENDING);
    const day = name => el("input", null, "", {name: "med_" + name, type: "date", value: item[name] || ""});
    const start = day("starts_on"), end = day("ends_on");
    const timing = name => rxSelect("med_" + name, {"": "指定なし",
      ...Object.fromEntries(RX_MED_SLOTS.map(t => [t, RX_TIMINGS[t]]))}, item[name]);
    const from = timing("first_timing"), to = timing("last_timing");
    const slots = RX_MED_SLOTS.map(value => el("input", null, "", {
      type: "checkbox", value, name: "med_timings", checked: !!item.timings?.includes(value)}));
    const reason = select("reason", {}), reasons = new Map();
    const wrappingChoice = (label, input, cls) => {
      const text = el("span", null, cls, {"aria-hidden": "true"});
      const show = () => {
        text.textContent = [...input.options].find(option => option.value === input.value)?.textContent || "";
      };
      show();
      return {field: rxLabeled(label, el("span", null, "scope-choice", text, icon("chevron"), input)), show};
    };
    const {field: evidenceField, show: showEvidence} = wrappingChoice("根拠", evidence);
    const {field: reasonField, show: showReason} = wrappingChoice("変更理由", reason, "rx-med-reason-detail");
    const pendingField = rxLabeled("未確認の点", pending);
    reason.onchange = showReason;
    const advice = el("p", "", "hc-note");
    const refresh = () => {
      pendingField.hidden = confirmation.value === "confirmed";
      reasonField.hidden = evidence.value !== "change_reason";
      advice.textContent = {add: "旧指示も残します。今回の量は追加分です。", total: "今回の量が変更後の総量です。旧指示の量は足しません。",
        replace: "期間内だけ置き換えます。旧指示の再開には別の指示が必要です。", hold: "期間が過ぎても自動で再開しません。",
        resume: "再開の指示に書かれた薬・量・時点を確認してください。"}[relation.value] || "";
      advice.hidden = !advice.textContent;
    };
    const registeredPrevious = first.value;
    const retainedOnly = value => after && value?.state === "historical";
    let lookup = 0, registered, waitingForRow;
    const readReasons = async (restore = false) => {
      const turn = ++lookup;
      refresh();
      const before = options.get(first.value);
      waitingForRow = !!before && !before.line;
      reason.replaceChildren(el("option", "選択してください", "", {value: ""}));
      reasons.clear();
      reason.value = "";
      showReason();
      if (!canLinkReason || reasonField.hidden || waitingForRow || !valid()) return;
      reasonField.append(feedback);
      feedback.textContent = "変更理由を読み込んでいます。";
      try {
        const choices = await rxMedicationReasons(patient, current, before, after,
          first.value === registeredPrevious && registered);
        if (!valid() || turn !== lookup || !sameRows()) return;
        for (const value of choices) {
          const key = String(value.reason_id);
          reasons.set(key, value);
          const label = retainedOnly(value) ? "登録時の理由" : "理由";
          reason.append(el("option", `${label}${key}・第${value.version}版　${RX_CHANGE_TYPE[value.change_kind]}　${RX_REASON_TYPE[value.reason_kind]}　${RX_REASON_CHECK[value.confirmation]}`, "", {value: key}));
          if (restore && item.reason_id === value.reason_id && item.reason_version === value.version) reason.value = key;
        }
        showReason();
        feedback.textContent = choices.length ? "" : "この版と行の組に結び付く変更理由は見つかりません。";
      } catch {if (valid() && turn === lookup) feedback.textContent = "変更理由を取得できません。";}
    };
    first.onchange = () => {clearError(); showPair(); return readReasons();};
    evidence.onchange = () => {showEvidence(); return readReasons();};
    confirmation.onchange = relation.onchange = refresh;
    const close = () => {
      drafting = null;
      editor.hidden = true;
      editor.replaceChildren();
      feedback.textContent = "";
      grid.editorClosed?.();
    };
    const cancel = button("やめる", () => {
      if (drafting !== session) return;
      close();
      grid.changed();
      focus(buttons.get(entry) || source?.inputs.drug_name || stop);
    });
    const undoCorrection = () => {
      if (!valid()) return;
      restore(entry.corrects, close);
    };
    function transferInput() {
      if (!clinical || !after) return fail(effective, "薬剤師の確定権限と対象薬を確認してください。");
      if (!effective.value || effective.validity?.valid === false) return fail(effective, "転院の発効日を入力してください。");
      if (otherTransfer(after, entry)) {
        return fail(effective, "この薬には転院の指定があります。「やめる」で戻り、指定済みの変更を開いてください。");
      }
      return {relation: "care_transfer", position: after.position, starts_on: effective.value, timings: [],
        confirmation: "confirmed", evidence: "pharmacist"};
    }
    const apply = button(entry?.number ? "訂正して反映" : "変更を反映", () => {
      if (drafting !== session) return;
      if (!valid()) return fail(session.first, "入力画面か権限が変わりました。「やめる」で閉じ、もう一度指定してください。");
      const before = transfer() ? null : options.get(first.value);
      const live = rxMedicationRows(grid);
      const active = entry && rxMedicationValue(entry, live);
      if (!sameRows(live) || entry && !active) {
        return fail(session.first, "対象行が変わりました。閉じて原本から指定し直してください。");
      }
      const next = transfer() ? transferInput() : rxMedicationInput({before, after, oldOnly, clinical, reasons, first, role,
        relation, evidence, confirmation, pending, start, end, from, to, slots, reason}, fail);
      if (!next) return;
      if (rxEqual(active, next)) return cancel.click();
      // Compare both references in the live order, never against the original ordinals.
      if (entry?.corrects && rxEqual(rxMedicationValue(saved.get(entry.corrects), live), next)) return undoCorrection();
      if (next.reason_id && retainedOnly(reasons.get(reason.value))) {
        return fail(reason, "判断を変えるときは登録時の変更理由を使えません。今回の根拠を選び直してください。");
      }
      if (entry?.number && !clinical) return fail(first, "登録済みの変更の訂正には薬剤師の確定権限が必要です。");
      const updated = {before, after, item: next, corrects: entry?.number || entry?.corrects,
        reviewId: entry?.reviewId || "new:" + ++reviewSerial};
      if (entry?.number) removed.set(entry.number, "correction");
      if (entry) entries.splice(entries.indexOf(entry), 1, updated);
      else entries.push(updated);
      close();
      commit(updated);
    }, "button");
    const actions = el("div", null, "rx-med-actions", apply, cancel);
    if (entry?.corrects) actions.append(button("この訂正を取り消す", undoCorrection));
    else if (entry) {
      const remove = why => {
        if (!valid() || entry.number && !clinical) return;
        if (entry.number) removed.set(entry.number, why);
        entries.splice(entries.indexOf(entry), 1);
        close();
        commit();
      };
      if (!entry.number) actions.append(button("この変更を外す", () => remove()));
      else if (clinical) actions.append(button("この変更を撤回", () => remove("withdrawn")),
        button("対象違いで撤回", () => remove("wrong_target")));
    }
    // A different medicine may already occupy the old ordinal. Show the original
    // decision alone, without allowing a select to resolve the new occupant.
    if (entry && (!rxMedicationValue(entry, rows) || entry.number && !clinical)) {
      const message = entry.number && !clinical ? "登録済みの変更の訂正には薬剤師の確定権限が必要です。" :
        "元の行と照合できません。" + unlinked(entry);
      apply.remove();
      session.first = cancel;
      pair.append(rxMedicationPair(item, original?.line && original, entry.after));
      editor.replaceChildren(el("strong", rxMedicationLabel(item)), el("p", rxMedicationTerms(item)),
        pair, el("p", message, "hc-caution"), feedback, actions);
      editor.hidden = false;
      focus(cancel);
      if (entry.number) rxMedicationOriginals(current).then(({events}) => {
        if (!valid()) return;
        const event = events.get(entry.number);
        pair.replaceChildren(rxMedicationPair(item, event.before, event.after));
      }).catch(() => {if (valid()) feedback.textContent = "記録時の指示を取得できません。";}).finally(() => {
        const target = document.activeElement;
        if (valid() && actions.contains(target)) target.scrollIntoView?.({block: "nearest"});
      });
      return;
    }
    const fields = (...children) => el("div", null, "rx-med-fields", ...children);
    const selections = fields(rxLabeled("旧指示", first), history);
    const editions = [];
    if (current?.version > 1) {
      const max = current.version - 1;
      const edition = max > 1 && el("input", null, "", {type: "number", name: "med_edition", min: "1", max: String(max), value: String(max)});
      const read = button(edition ? "旧版を読む" : "この処方の第1版を読む", async () => {
        if (!valid() || read.disabled) return;
        const version = edition ? Number(edition.value) : 1;
        if (!Number.isSafeInteger(version) || version < 1 || version > max) return fail(edition, "訂正前の版を指定してください。");
        clearError();
        read.disabled = true;
        if (edition) edition.disabled = true;
        pair.before(feedback);
        feedback.textContent = "旧版の処方を読み込んでいます。";
        try {
          const archived = await rxMedicationOriginals(current, version);
          if (!valid() || transfer() || !sameRows()) return;
          const choices = choicesFor(archived.lines);
          for (const row of choices) add(row);
          feedback.textContent = choices.length ? `第${version}版の行を「旧指示」から選んでください。` :
            "この版の行は今回の処方に残っています。「旧指示」で今回の行を選んでください。";
          focus(first);
        } catch {
          if (valid() && !transfer()) feedback.textContent = "旧版の処方を照合できません。版と処方履歴を確認してください。";
        } finally {
          read.disabled = false;
          if (edition) edition.disabled = false;
        }
      });
      if (edition) editions.push(fields(rxLabeled(`この処方の旧版（1〜${max}）`, edition), read));
      else selections.append(read);
    }
    for (const control of [role, relation, start, end, from, to, evidence, reason, confirmation, pending, effective]) {
      control.addEventListener("input", clearError);
    }
    const relationField = rxLabeled("旧指示との関係", relation);
    const conditions = [
      fields(rxLabeled("開始日", start), rxLabeled("初回", from), rxLabeled("終了日", end), rxLabeled("最終", to)),
      el("fieldset", null, "rx-med-slots", el("legend", "対象の時点（指定がなければ原指示どおり）"),
        ...slots.map(input => el("label", null, "", input, RX_TIMINGS[input.value]))),
      fields(evidenceField, reasonField, rxLabeled("確認状態", confirmation), pendingField),
    ];
    const dateField = rxLabeled("転院の発効日（必須）", effective);
    const transferNote = el("p", "発効日以降の定期処方で、この薬だけ確認します。転院の指定で薬は中止になりません。", "hc-note");
    const notice = el("p", "薬ごとの変更は下書きに保存されません。", "hc-quiet");
    if (recordedTransfer) {
      session.first = effective;
      editor.replaceChildren(el("strong", rxMedicationLabel(item)), pair, transferNote, fields(dateField), notice, actions);
    } else {
      const choice = wrappingChoice("今回の指示", role);
      editor.replaceChildren(el("strong", oldOnly ? "中止・休止する薬" : "薬ごとの指示と変更"),
        selections, ...editions, feedback, pair, fields(oldOnly ? null : choice.field, relationField, offerTransfer ? dateField : null),
        advice, ...(offerTransfer ? [transferNote] : []), ...conditions, notice, actions);
      dateField.hidden = transferNote.hidden = true;
      role.onchange = () => {
        choice.show();
        const selected = transfer();
        if (!offerTransfer || selected === (session.first === effective)) return;
        clearError();
        session.first = selected ? effective : first;
        for (const node of [selections, ...editions, relationField, ...conditions]) node.hidden = selected;
        dateField.hidden = transferNote.hidden = !selected;
        refresh();
        if (selected) {
          ++lookup;
          advice.hidden = true;
        } else if (!reasonField.hidden) readReasons();
        showPair();
        if (document.activeElement === role) role.scrollIntoView?.({block: "nearest"});
      };
    }
    if ((entry?.number || entry?.corrects) && current?.patient_id === patient) {
      session.impact = rxChangeImpact(patient, current.prescription_id, current.version, {
        current: valid, owner: editor.closest("form") || editor, returnToEdit: () => valid() && focus(session.first)});
      pair.after(session.impact);
    }
    editor.hidden = false;
    showPair();
    refresh();
    focus(session.first);
    if (entry?.number && (original && !original.line || item.reason_id)) {
      feedback.textContent = "記録時の指示を読み込んでいます。";
      rxMedicationOriginals(current).then(({events}) => {
        if (!valid() || !sameRows()) return;
        const event = events.get(entry.number);
        if (!event.issues.length) registered = event.item;
        if (event.before) add(event.before);
        showPair();
        // A changed pair or evidence owns its lookup, including an explicit empty
        // selection. Only resume a lookup that lacked the original row itself.
        if (first.value !== registeredPrevious || lookup && !waitingForRow) return;
        feedback.textContent = event.issues.length ? "旧指示の版か根拠を再確認してください。" : "";
        if (!reasonField.hidden) readReasons(lookup === 0);
      }).catch(() => {
        if (valid() && first.value === registeredPrevious && !invalid) feedback.textContent = "記録時の指示を取得できません。";
      });
    } else if (item.reason_id) readReasons(true);
  }
  load(current);
  return {panel, load, open, collect, problems, compare, reviewEntries,
    get editing() {return drafting?.first;},
    canSubmit: () => rxMedicationClinical() || !removed.size && !entries.some(needsPharmacist),
    targets: () => [...buttons.values()],
    async review(checked) {
      const result = [];
      // Reordering can renumber the same drug, or a correction can reuse its number for another drug.
      // Follow the preview's decision and keep the original comparison for older responses.
      const kept = checked.period_confirmation_kept;
      const corrected = kept === false && checked.medication_withdrawals?.length > 0;
      if (current?.period_confirmed_at && kept !== true &&
          (corrected || !rxEqual(current.medication_changes || [], checked.medication_changes))) {
        result.push(el("p", "薬ごとの変更を保存すると、服用期間の確定が解除されます。", "hc-caution"));
      }
      const events = saved.size ? (await rxMedicationOriginals(current)).events : new Map();
      const line = position => position && {line: checked.lines[position - 1], position, rx: checked};
      for (const [i, entry] of entries.entries()) {
        const item = checked.medication_changes[i], prior = entry.number && events.get(entry.number);
        const before = item.previous?.prescription_id ? prior?.before || entry.before : line(item.previous?.position);
        const change = el("section", null, "rx-change-entry", el("strong", "薬の変更" + (i + 1) + "　" + rxMedicationLabel(item)),
          el("p", rxMedicationTerms(item)), rxMedicationPair(item, before?.line && before, line(item.position)));
        if (prior?.issues.length) change.append(el("p", "旧指示の版か根拠を再確認してください。", "hc-caution"));
        result.push(change);
      }
      for (const [n, reason] of removed) {
        const {item, before, after} = events.get(n);
        result.push(el("section", null, "rx-change-entry",
          el("strong", `第${current.version}版・変更${n}を${RX_MED_WITHDRAW[reason]}　` + rxMedicationLabel(item)),
          el("p", rxMedicationTerms(item)), rxMedicationPair(item, before, after)));
      }
      return result;
    }};
}

rxRowAction({label: "臨時・変更を指定", hint: "R", keys: ["r", "R"],
  disabled: (row, grid) => !row.inputs.drug_name.value.trim() || !!grid.prepInput || !!grid.instructionInput || !!grid.medication?.editing,
  run: (row, grid) => grid.medication.open(row)});
