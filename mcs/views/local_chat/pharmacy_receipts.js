"use strict";
const RECEIPT_INSTRUCTION = ["residual_instruction", "残薬を確認した場合の対応", "select",
  {"": "未確認", none: "指示なし", inquiry: "保険医療機関へ疑義照会した上で調剤",
    reduce_inform: "調剤する薬剤を減量した上で、保険医療機関へ情報提供", inform: "保険医療機関へ情報提供（以前の様式）"}];
const RECEIPT_CHANNELS = {fax: "FAX", original: "原本", visit_physician: "訪問で医師から",
  visit_family: "訪問で患者・家族から", office: "事務所で", other: "その他"};

// Load the choices only when the operator opens the form, including after a new prescription was saved.
function rxPaperAction(label, build) {
  const add = adder(label, () => {
    const area = el("div");
    const load = async () => {
      area.replaceChildren(el("p", "読み込んでいます…", "state-note"));
      try {
        const form = await build();
        area.replaceChildren(form);
        if (document.activeElement === add.button) form.querySelector("input,select,textarea,button")?.focus();
      } catch (error) {
        area.replaceChildren(readProblem("入力欄を開けませんでした。", error, load));
      }
    };
    load();
    return area;
  });
  add.button.style.minHeight = "44px";
  return el("div", null, "", add.button, add.area);
}

function rxPaperForm(label, op, spec, defaults, reload, request, context = [], {preview = null, inline = null} = {}) {
  const form = el("form", null, "visit-task-form"), actions = recordActions(label, reload);
  const grid = el("div", null, "work-fields", spec.map(s => field(s, defaults[s[0]], "rx-paper")));
  const submit = el("button", label, "button button-primary", {type: "submit"});
  submit.style.minHeight = "44px";
  actions.controls.append(grid, submit);
  form.append(actions.box);
  const reset = guardForm(form, label, inline ? dirty => {
    actions.message.textContent = dirty ? "保存できていません。" : "";
  } : null);
  form.onsubmit = event => {
    event.preventDefault();
    const values = formValues(grid, spec);
    const fields = [...context];
    for (const [key, name, type, options] of spec) {
      const input = grid.querySelector('[name="' + key + '"]');
      if (name.endsWith("（必須）") && !String(values[key] ?? "").trim()) {
        actions.message.textContent = name + "を入力してください。";
        input.focus();
        return;
      }
      if (values[key] || key === "residual_instruction" || type === "checkbox") fields.push([name, type === "select" ? options[values[key]] :
        type === "staff" ? input.selectedOptions[0].textContent : type === "checkbox" ? (values[key] ? "はい" : "いいえ") : values[key]]);
    }
    const body = request(values);
    if (typeof body === "string") {actions.message.textContent = body; return;}
    const decision = {op: "pharmacy/" + op, body, clearDraft: reset, saved: "保存しました。",
      review: {title: "記録内容の確認", fields, accept: label},
      failure: inline ? error => "保存できていません。" + error.message : null,
      onResult: inline ? ({record}) => {
        reset();
        actions.message.textContent = "保存しました。";
        return inline.saved(record);
      } : null,
      verify: ({record}) => record?.version === (body.expected_version || 0) + 1 &&
        (!inline || inline.verify(record, body.values)) &&
        (body.item_key ? record.item_key === body.item_key : body.id ? (record.receipt_id ?? record.inquiry_id) === body.id : record.patient_id === body.values.patient_id)};
    return actions.submit(preview ? async () => {
      try {
        fields.push(...await preview(body));
        return decision;
      } catch (error) {
        return {notice: error.message, stale: error.code === "version_conflict"};
      }
    } : decision);
  };
  return form;
}

async function rxPaperChoices(patient, visits = false, records = null) {
  const data = await api(visits ? "hc/visits" : "hc/pharmacy/prescriptions", {patient});
  if (data.items.some(row => row.patient_id !== patient)) throw new Error("患者を照合できませんでした。");
  const choices = {"": "選択してください"};
  for (const row of data.items.filter(r => visits ? r.status !== "cancelled" : r.voided_at == null).slice(0, 10)) {
    if (records) records.set(row.prescription_id, row);
    if (visits) choices[row.visit_id] = [row.visit_date, row.start_time, row.staff_name].filter(Boolean).join(" ");
    else choices[row.prescription_id] = [pharmacyRxLabel(row), row.department, row.prescriber,
      row.lines?.[0]?.drug_name].filter(Boolean).join(" ");
  }
  return choices;
}

function rxPaperList(title, route, patient, current, render, create = null, params = {}, count = null) {
  const root = el("details", null, "rx-estimate-source");
  const summary = el("summary", count == null ? title : title + "（" + count + "件）");
  summary.style.minHeight = "44px";
  root.append(summary);
  root.ontoggle = () => {
    if (!root.open || root.children.length > 1) return;
    const fetchPage = offset => api("hc/pharmacy/" + route, {patient, offset, ...params});
    const part = pharmacyPart(title, current, () => fetchPage(0), (data, reload) => {
      const list = el("div");
      if (params.prescription) summary.textContent = title + "（" + data.items.length + (data.more ? "件以上" : "件") + "）";
      if (data.profile_status) list.append(el("p", "プロフィールでの処方箋の状況　" + data.profile_status, "hc-quiet"));
      if (create) list.append(create(reload));
      if (!data.items.length) list.append(el("p", "該当する記録はありません。", "hc-quiet"));
      const more = historyPages(list, data, row => render(row, reload), fetchPage, "さらに表示", current, reload);
      return el("div", null, "", list, more);
    });
    root.append(part.box);
  };
  return root;
}

function receiptEntry(row, reload, office) {
  const state = row.cancelled_at != null ? "取消" : row.voided_at != null ? "処方は取消済み" :
    row.prescription_id ? "入力済" : "未入力";
  const label = [row.received_at.replace("T", " "), RECEIPT_CHANNELS[row.channel], state].join("・");
  const node = el("div", null, "hc-section-body");
  if (office && !scopeAllowsPatient(row.patient_id)) {
    node.append(...coopScopedOpen("未入力の処方箋", false, pharmacyPatientOpen(row.patient_id, "prescriptions")));
    return node;
  }
  node.append(el("strong", label), el("p", [row.name, row.receiver && "受領者 " + row.receiver,
    row.visit_date && "訪問 " + row.visit_date, row.institution, row.prescriber,
    row.issued_on && "交付日 " + row.issued_on, row.prescription_date && "登録処方 " + row.prescription_date,
    row.note].filter(Boolean).join("・")));
  const instruction = RECEIPT_INSTRUCTION[3][row.residual_instruction] || "未確認";
  node.append(el("p", RECEIPT_INSTRUCTION[1] + "　" + instruction));
  if (row.cancelled_at != null) return node;
  const base = {id: row.receipt_id, expected_version: row.version};
  const context = [["患者", row.name], ["受取", label]];
  node.append(rxPaperAction("残薬の指示を訂正", () => rxPaperForm("指示を訂正", "receipt.instruction",
    [RECEIPT_INSTRUCTION, ["reason", "訂正理由（必須）"]], row, reload,
    values => ({...base, ...values}), [...context, ["訂正前", instruction]])));
  const reason = (text, op) => rxPaperAction(text, () => rxPaperForm(text, op,
    [["reason", "理由（必須）"]], {}, reload, values => ({...base, ...values}), context));
  if (row.prescription_id) node.append(reason("処方との紐付けを解除", "receipt.unlink"));
  else {
    if (office) {
      const entry = el("button", "処方を入力", "button rx-create-entry", {type: "button",
        onclick: pharmacyPatientOpen(row.patient_id, "prescriptions")});
      entry.style.minHeight = "44px";
      node.append(entry);
    }
    node.append(rxPaperAction("既存の処方に結ぶ", async () => rxPaperForm("処方に結ぶ", "receipt.link",
      [["prescription", "登録済みの処方（必須）", "select", await rxPaperChoices(row.patient_id)]],
      {}, reload, values => ({...base, prescription: Number(values.prescription)}), context)));
  }
  node.append(reason("受取を取り消す", "receipt.cancel"));
  return node;
}

function pharmacyReceipts(patient, current) {
  if (!patient) return card("処方箋", [rxPaperList("未入力の処方箋", "receipts.pending", null, current,
    (row, reload) => receiptEntry(row, reload, true))], {wide: true});
  return rxPaperList("処方箋の受取", "receipts", patient, current, receiptEntry, reload =>
    rxPaperAction("受取を記録", async () => rxPaperForm("受取を記録", "receipt.record", [
      ["received_at", "受取日時（必須）", "datetime-local"],
      ["channel", "経路（必須）", "select", {"": "選択してください", ...RECEIPT_CHANNELS}],
      ["visit_id", "訪問で受け取った場合の訪問", "select", await rxPaperChoices(patient, true)],
      ["received_by", "受領者（必須）", "staff"], ["issued_on", "交付日", "date"],
      RECEIPT_INSTRUCTION, ["institution", "医療機関"], ["prescriber", "処方医"], ["note", "メモ", "textarea"]
    ], {received_at: rxReceivedNow(), received_by: hc.actor}, reload, values => {
      if (values.channel.startsWith("visit_") !== Boolean(values.visit_id)) return "訪問で受け取った場合だけ、訪問を選択してください。";
      return {values: {...values, patient_id: patient, visit_id: Number(values.visit_id) || null, issued_on: values.issued_on || null}};
    }, [rxPatient(patient)])));
}
