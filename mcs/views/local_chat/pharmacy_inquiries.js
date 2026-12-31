"use strict";
const INQUIRY_KIND = {proposal: "処方提案", inquiry: "疑義照会"};
const INQUIRY_CATEGORY = {residual: "残薬調整", duplicate: "重複", interaction: "相互作用",
  form: "剤形", support: "服薬支援", other: "その他"};
const INQUIRY_CHANNEL = {"": "選択してください", phone: "電話", fax: "FAX", visit: "訪問", ict: "ICT"};

async function inquiryDraft(patient, reload, row = {}) {
  const [visits, prescriptions] = await Promise.all([rxPaperChoices(patient, true), rxPaperChoices(patient)]);
  // A late edit must not silently detach a reference that fell outside the recent choices.
  if (row.visit_id && !visits[row.visit_id]) visits[row.visit_id] = row.visit_date + "（登録済みの訪問）";
  if (row.prescription_id && !row.target_voided_at && !prescriptions[row.prescription_id]) prescriptions[row.prescription_id] = "登録済みの対象処方";
  const form = rxPaperForm("下書きを保存", "inquiry.save", [
    ["kind", "種類（必須）", "select", {"": "選択してください", ...INQUIRY_KIND}],
    ["category", "区分（必須）", "select", {"": "選択してください", ...INQUIRY_CATEGORY}],
    ["visit_id", "訪問", "select", visits], ["prescription_id", "対象処方", "select", prescriptions],
    ["target_drug", "対象薬剤"], ["content", "内容（必須）", "textarea"],
    ["rationale", "検討内容と薬学的根拠", "textarea"], ["to_whom", "相手の医師"],
    ["channel", "伝達方法", "select", INQUIRY_CHANNEL]
  ], row.target_voided_at ? {...row, prescription_id: ""} : row, reload, values => ({...(row.inquiry_id ? {id: row.inquiry_id, expected_version: row.version} : {}),
    values: {...values, residual_item_key: row.residual_item_key ?? null, patient_id: patient, visit_id: Number(values.visit_id) || null,
      prescription_id: Number(values.prescription_id) || null}}), [rxPatient(patient)], {
      draft: [patient, row.inquiry_id ?? "create", row.version ?? 0, row.visit_id ?? null, row.residual_item_key ?? null,
        row.prescription_id ?? null, row.target_version ?? null]});
  paperDrugSearch(form.querySelector('[name="target_drug"]'));
  return form;
}

function paperDrugSearch(drug, selected) {
  const search = el("button", "薬剤を検索", "button", {type: "button"});
  const options = el("div", null, "", {role: "status"});
  drug.parentNode.after(el("div", null, "", search, options));
  drug.addEventListener("input", () => options.replaceChildren());
  search.onclick = async () => {
    const q = drug.value.trim();
    if (!q) {drug.focus(); return;}
    search.disabled = true;
    try {
      const data = await api("hc/pharmacy/drug-search", {q});
      if (q !== drug.value.trim()) return;
      options.replaceChildren(el("p", rxDrugCount(data)));
      for (const item of data.items) {
        const choice = rxDrugChoice(item, null, data.items);
        choice.onclick = () => {drug.value = item.name; rxNotify(drug, {byStaff: true}); selected?.(item); drug.focus();};
        options.append(choice);
      }
    } catch {
      options.textContent = "候補を読み込めませんでした。薬剤名を直接入力できます。";
    } finally {search.disabled = false;}
  };
}

// Naming the recipient also leaves the contact record, so the same call is not entered twice (#655).
function inquirySend(row, label, reload, context) {
  return rxPaperAction(label, async () => {
    const data = contactsEnabled() ? await readContacts(row.patient_id).catch(() => null) : {recipients: []};
    const recipients = data?.recipients || [], spec = [["sent_at", "実施日時（必須）", "datetime-local"]];
    if (recipients.length) spec.push(["contact", "連絡の記録に残す相手", "select", {"": "残さない", ...contactChoices(recipients)}]);
    return rxPaperForm(label, "inquiry.send", spec, {sent_at: rxReceivedNow()}, reload, ({sent_at, contact}) => {
      const chosen = recipients.find(person => contactKey(person) === contact);
      return {id: row.inquiry_id, expected_version: row.version, sent_at,
        ...(row.prescription_id ? {prescription_version: row.target_version} : {}),
        ...(chosen ? {contact: {recipient_kind: chosen.kind, recipient_id: chosen.id}} : {})};
    }, data ? context : [...context, ["連絡の記録", "相手を読み込めなかったため、残しません。"]], {
      draft: [row.patient_id, row.inquiry_id, row.version, row.target_version ?? null], clock: "sent_at",
      failure: error => error.fields?.includes("sent_at") ? "実施日時を確かめてください。連絡の記録に残すときは、先の日時を使えません。" : error.message});
  });
}

async function inquiryResolution(row, reload, context) {
  const versions = new Map();
  const prescriptions = await rxPaperChoices(row.patient_id, false, (choices, rx, label) => {
    versions.set(rx.prescription_id, rx.version);
    choices[rx.prescription_id] = label + " ・ 第" + rx.version + "版";
  });
  return rxPaperForm("結果を確定", "inquiry.resolve", [
    ["status", "結果（必須）", "select", {"": "選択してください", reflected: "反映", partial: "一部反映", rejected: "不採用"}],
    ["reflected_prescription_id", "反映・一部反映の場合の処方", "select", prescriptions],
    ["reflected_scope", "反映範囲（一部反映では必須）", "textarea"]
  ], {}, reload, values => {
    const id = Number(values.reflected_prescription_id) || null;
    if (values.status === "rejected" ? id || values.reflected_scope : !id) return "反映・一部反映の場合だけ、反映した処方を選択してください。";
    if (values.status === "partial" && !values.reflected_scope.trim()) return "反映した範囲を入力してください。";
    if (id && !Number.isSafeInteger(versions.get(id))) return "反映する処方の版を確認できません。画面を更新してください。";
    return {id: row.inquiry_id, expected_version: row.version, ...values, reflected_prescription_id: id,
      ...(id ? {prescription_version: versions.get(id)} : {})};
  }, [...context, ["回答", row.answer], ["回答の根拠", row.answer_source]]);
}

function inquiryPrescription(row, id, label, owner, reflected) {
  const sent = !reflected && Boolean(row.sent_at);
  const version = reflected ? row.current_version : sent ? row.sent_prescription_version : row.target_version;
  return pharmacyReadPanel(row.patient_id, label, async (_reload, valid, _summary, original) => {
    const current = rxPaperReadGuard();
    const [inquiries, prescriptions] = await Promise.all([
      original("hc/pharmacy/inquiries", {id: row.inquiry_id, ...(sent ? {part: "sent-prescription"} : {})}),
      sent ? null : original("hc/pharmacy/prescriptions", {id})
    ]);
    const latest = inquiries.items[0], rx = sent ? latest?.sent_prescription : prescriptions.items[0];
    if (!current() || !valid() || inquiries.items.length !== 1 || latest?.patient_id !== row.patient_id ||
        latest.inquiry_id !== row.inquiry_id || latest.version !== row.version ||
        (reflected ? latest.reflected_prescription_id : latest.prescription_id) !== id)
      return el("p", "提案・照会と処方を照合できません。画面を更新してください。", "state-note");
    if ((reflected ? latest.reflected_wrong_patient : latest.target_wrong_patient) || rx?.void_kind === "wrong_patient")
      return el("p", "患者の取り違えで取り消した処方のため、内容を表示できません。", "hc-caution");
    if ((sent ? latest.sent_prescription_version !== version || latest.target_current_version !== row.target_current_version :
          prescriptions.items.length !== 1) || rx?.patient_id !== row.patient_id || rx.prescription_id !== id ||
        !Number.isSafeInteger(version) || rx.version !== version)
      return el("p", "提案・照会と処方を照合できません。画面を更新してください。", "state-note");
    if (rx.voided_at) return el("p", "この処方は取消済みです。", "state-note");
    return el("div", null, "", el("p", "対象薬　" + row.target_drug), rxSheetEntry(rx, true));
  }, {current: () => owner.open && owner.isConnected});
}

function inquiryEntry(row, reload, {readOnly = false} = {}) {
  const kind = INQUIRY_KIND[row.kind], state = inquiryState(row);
  const target = row.target_wrong_patient ? "患者の取り違えで対象処方を取消済み" : row.target_voided_at && "対象処方は取消済み";
  const change = row.reflected_wrong_patient ? "患者の取り違えで反映先の処方を取消済み" :
    row.reflected_voided_at ? "反映先の処方は取消済み" :
    row.content_changed ? "反映後に処方の内容が変わりました" : "";
  const summary = el("summary", [kind, row.target_drug, state, change, target, row.sent_at?.slice(0, 10),
    row.answered_at && "回答 " + row.answered_at.slice(0, 10)].filter(Boolean).join("・"));
  summary.style.minHeight = "44px";
  const node = el("details", null, "rx-record", summary);
  const facts = el("div", null, "rx-inquiry-facts", el("p", `${kind} ${row.inquiry_id} ・ 第${row.version}版`, "hc-quiet"));
  const context = [rxPatient(row.patient_id), [kind, row.content], ["根拠", row.rationale],
    ["相手", row.to_whom], ["伝達方法", INQUIRY_CHANNEL[row.channel] || "未記入"]];
  const recorded = ["partial", "reflected", "rejected"].includes(row.status);
  const resolved = recorded && (row.status === "rejected" || row.reflected_version) && row.resolved_at;
  const at = time => time?.replace("T", " ");
  const resultTime = resolved ? fmt(resolved, {year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit"}).replaceAll("/", "-") : "時刻未確認";
  for (const [name, value] of [[kind + "日時", at(row.sent_at)], ...context.slice(1),
    ["区分", INQUIRY_CATEGORY[row.category]], ["訪問", row.visit_date], ["実施者", row.sender],
    ["回答日時", at(row.answered_at)], ["回答", row.answer], ["回答の根拠", row.answer_source],
    ["結果確定（" + state + "）", recorded && resultTime],
    ["反映範囲", row.reflected_scope], ["訂正・取消理由", row.reason]]) {
    if (value) facts.append(el("p", name + "　" + value));
  }
  if (row.prescription_id && row.sent_at && !row.target_wrong_patient) {
    const sent = row.sent_prescription_version ? "伝達時は第" + row.sent_prescription_version + "版" : "伝達時の版は未確認";
    const current = row.target_current_version ? "現在は第" + row.target_current_version + "版" : "現在の版は未確認";
    facts.append(el("p", `対象の処方 ・ ${sent} ・ ${current}`));
  }
  if (row.reflected_prescription_id && !row.reflected_wrong_patient) {
    const current = row.current_version ? "現在は第" + row.current_version + "版" : "現在の版は未確認";
    const then = row.reflected_version ? "反映時は第" + row.reflected_version + "版" : "反映時の版は未確認";
    facts.append(el("p", `反映先の処方 ・ ${then} ・ ${current}`));
  }
  const compare = el("div", null, "rx-inquiry-compare", facts);
  node.append(compare);
  if (readOnly) return node;
  const panels = [];
  const distinct = row.prescription_id !== row.reflected_prescription_id || row.sent_prescription_version !== row.current_version;
  if (row.prescription_id && !row.target_wrong_patient && distinct && (!row.sent_at || row.sent_prescription_version))
    panels.push(inquiryPrescription(row, row.prescription_id, row.sent_at ? "伝達時の対象処方を開く" : "対象の処方を開く", node, false));
  if (row.reflected_prescription_id && !row.reflected_wrong_patient) panels.push(inquiryPrescription(row, row.reflected_prescription_id,
    row.current_version !== row.reflected_version ? "反映先の現在の処方を開く" : "反映した処方を開く", node, true));
  if (panels.length) {
    compare.append(el("div", null, "rx-inquiry-sources", panels));
    node.ontoggle = () => {if (!node.open) for (const panel of panels) panel.refreshActorRead();};
  }
  node.append(...removalHistory(row));
  if (row.channel === "ict" && row.answered_at) node.append(inquiryReplyEvidence(row));
  const base = {id: row.inquiry_id, expected_version: row.version};
  const clinical = control => restrictToActor(control, () => hc.resident && rxProfession());
  const action = (label, op, spec, defaults = {}, options) => {
    const control = rxPaperAction(label, () =>
      rxPaperForm(label, "inquiry." + op, spec, defaults, reload, values => ({...base, ...values}), context,
        {...options, draft: [row.patient_id, base.id, base.expected_version, "manual"], clock: op === "answer" && !row.answered_at ? "answered_at" : null}));
    node.append(op === "withdraw" && row.status === "sent" ? clinical(control) : control);
  };
  if (row.status === "draft") {
    node.append(rxPaperAction("下書きを直す", () => inquiryDraft(row.patient_id, reload, row)));
    if (row.target_voided_at) node.append(el("p", "下書きで対象処方の選択を見直してください。"));
    else if (row.rationale && row.to_whom && row.channel) {
      node.append(clinical(inquirySend(row, kind + "の実施を記録", reload, context)));
    } else node.append(el("p", "実施の記録には、根拠・相手の医師・伝達方法を入力してください。"));
  }
  if (row.status === "sent") {
    const spec = [["answered_at", "回答日時（必須）", "datetime-local"], ["answer", "回答要点（必須）", "textarea"],
      ["answer_source", "回答者・確認方法（必須）"]];
    if (row.answered_at) {
      const preview = values => [["answered_at", "回答日時"], ["answer", "回答要点"], ["answer_source", "回答者・確認方法"]]
        .filter(([key]) => values[key] !== row[key])
        .map(([key, name]) => [name + "の訂正", row[key] + " → " + values[key]]);
      spec.push(["reason", "訂正理由（必須）"]);
      action("回答を訂正", "answer", spec, {...row, reason: ""}, {preview});
    } else action("回答を記録", "answer", spec, {...row, answered_at: rxReceivedNow()});
    if (!row.answered_at && row.channel === "ict") {
      const showSaved = (saved, notice) => {
        if (!node.isConnected || hasEditors(node)) return false;
        const next = inquiryEntry(saved, reload), heading = next.querySelector("summary");
        next.open = node.open;
        heading.after(notice);
        const focused = node.contains(document.activeElement);
        node.after(next);
        node.remove();
        if (focused) heading.focus({preventScroll: true});
        return true;
      };
      node.append(inquiryReplyPicker(row, reload, context, spec, showSaved));
    }
    if (row.answered_at) node.append(clinical(rxPaperAction("結果を確定", () => inquiryResolution(row, reload, context))));
  }
  if (contactsEnabled() && canWriteNonclinical() && ["draft", "sent"].includes(row.status)) {
    node.append(rxPaperAction("伝える文面を作る", () =>
      contactTextPanel(row.patient_id, "pharmacy.proposal", {drug: row.target_drug, proposal: row.content}, row.inquiry_id, row.version, row.visit_id)));
  }
  if (["draft", "sent"].includes(row.status)) action("記録を取り消す", "withdraw", [["reason", "取消理由（必須）"]]);
  if (row.kind === "proposal" && row.sent_at) node.append(proposalOutcomes(row));
  return node;
}

function pharmacyInquiries(patient, current) {
  return rxPaperList("提案・照会", "inquiries", patient, current, inquiryEntry,
    reload => el("div", null, "", proposalOutcomeList(patient, current), rxPaperAction("下書きを作る", () => inquiryDraft(patient, reload))));
}
pharmacyInquiries.recordOutcomes = record => proposalOutcomes({
  patient_id: record.patient_id, record_id: record.record_id, version: record.version, source_kind: "visit_record"});

function rxInquiryLinks(rx, reference = null) {
  const {patient_id: patient, prescription_id: prescription} = rx;
  const route = "inquiries.of-prescription", id = reference?.id;
  const current = reference?.current || (() => true);
  const matches = row => row?.patient_id === patient &&
    (row.prescription_id === prescription && !row.target_wrong_patient &&
      (row.target_current_version == null || row.target_current_version === rx.version) ||
     row.reflected_prescription_id === prescription && !row.reflected_wrong_patient &&
      (row.current_version == null || row.current_version === rx.version));
  if (id != null) {
    const original = rx.reconciliation.basis.inquiries?.items?.filter(row => row.inquiry_id === id);
    // A course decision can cite a residual proposal. A prior inquiry still requires an inquiry.
    const label = reference.course ? "提案・照会" : "照会";
    return pharmacyEvidence(label + id + "の内容を開く", async () => {
      if (!current() || original?.length !== 1 || !Number.isSafeInteger(original[0].version)) return null;
      const {items} = await api("hc/pharmacy/" + route, {patient, prescription, id});
      const item = items?.length === 1 && items[0];
      if (!current() || !matches(item) || item.inquiry_id !== id || original[0].version !== item.version) return null;
      if (item.kind !== "inquiry" && !(reference.course && item.kind === "proposal" && item.category === "residual")) return null;
      const entry = inquiryEntry(item, null, {readOnly: true});
      entry.open = true;
      return entry;
    }, reference.reload);
  }
  const render = row => matches(row) ? inquiryEntry(row, null, {readOnly: true}) :
    el("p", "対象の処方を確認できません。残薬調整を再読み込みしてください。", "hc-caution");
  return rxPaperList("この処方の提案・照会", route, patient, current,
    reference ? render : inquiryEntry, null, {prescription}, rx.inquiry_count);
}

function visitProposals(visit, current, changed) {
  const patient = visit.patient_id;
  return visitPaperSection(visit, current, changed, "処方の提案・疑義照会", "inquiries",
    row => [INQUIRY_KIND[row.kind], row.target_drug, row.content,
      inquiryState(row)].filter(Boolean).join(" ・ "),
    inline => rxPaperForm("下書きを保存", "inquiry.save", [
      ["kind", "種類（必須）", "select", INQUIRY_KIND],
      ["category", "区分（必須）", "select", {"": "選択してください", ...INQUIRY_CATEGORY}],
      ["target_drug", "対象薬剤"], ["content", "内容（必須）", "textarea"], ["rationale", "検討内容と薬学的根拠", "textarea"]
    ], {kind: "proposal"}, changed, values => ({values: {...values, patient_id: patient, visit_id: visit.visit_id}}),
    [rxPatient(patient), ["訪問", visitWhen(visit)]], {draft: [patient, "create", visit.visit_id, visit.version, visit.visit_date], inline: {...inline,
      verify: (row, values) => row.inquiry_id > 0 && row.visit_id === visit.visit_id && row.status === "draft" &&
        row.kind === values.kind && row.content === values.content.trim()}}), true);
}
