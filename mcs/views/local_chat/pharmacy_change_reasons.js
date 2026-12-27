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
  row.position + "行目", row.line.drug_name, rxDose(row.line), row.line.unreadable_direction ? "用法を確認できません" : row.line.usage,
  rxLineCount(row.line)].filter(Boolean).join("　");

function rxReasonForm(data, reload, valid) {
  const {patient_id: patient, prescription_id: prescription, version, selected, choices, sources} = data;
  const previous = {"": "開始・中止は片側のみ"};
  const basis = {"": "選択してください"}, fields = new Map();
  const keyOf = row => [row.prescription_id, row.version, row.position].join(":");
  for (const row of choices) previous[keyOf(row)] =
    [row.issued_on, row.institution, "処方" + row.prescription_id + "・第" + row.version + "版", row.position + "行目",
      row.drug_name, rxDose(row), row.unreadable_direction ? "用法を確認できません" : row.usage, rxLineCount(row)].filter(Boolean).join("　");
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

function rxReasonSide(label, row, absent) {
  const side = el("div", null, "", el("b", label));
  if (!row) {
    side.append(el("span", absent, "hc-quiet"));
    return side;
  }
  const line = row.line;
  side.append(el("div", null, "", el("strong", [line.drug_name, rxDose(line)].filter(Boolean).join("　")),
    el("span", [line.unreadable_direction ? "用法を確認できません" : line.usage, rxLineCount(line)].filter(Boolean).join("　")),
    el("div", [row.issued_on, row.institution, "処方" + row.prescription_id + "・第" + row.version + "版",
      row.position + "行目"].filter(Boolean).join("　"), "hc-quiet")));
  return side;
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
  return rxChangePanel(patient, prescription, version, "change-reasons", "薬の変更理由とその後の経過", async (read, reload, valid) => {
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
    area.append(rxChangeImpact(patient, prescription, data.current_version));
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
