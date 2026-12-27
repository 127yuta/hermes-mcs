"use strict";
// 「受け取った文書」: which copy came from which office, when, and until when it is valid (#1181). The kinds, which of
// them are orders (#1182) and how long an order may be valid come from the server; no occupation is named here. A
// register without a declared kind has no section.
const RECEIVED_STANDING = {expired: ["期限切れ", "warn"], soon: ["期限が近い", "warn"]};
const RECEIVED_STATE = {superseded: ["前の版", "muted"], reversed: ["打ち消し済み", "muted"]};

function receivedPeriod(row) {
  if (!row.valid_from && !row.valid_until) return "";
  return `${row.valid_from ? longDay(row.valid_from) : ""} 〜 ${row.valid_until ? longDay(row.valid_until) : ""}`.trim();
}
// The longest period the server accepts for this kind, in words; empty for a kind without one.
function receivedLimit(order) {
  return order?.max_days ? `${order.max_days}日` : order?.max_months ? `${order.max_months}か月` : "";
}
const receivedTitle = row => [row.label, row.document_version].filter(Boolean).join("　");

// Choices are read when the form opens, so an office linked a moment ago on the same page can be chosen.
// ``previous`` is the version a new one follows: its kind stays, its office and physician are filled in.
function receivedDocumentEditor(patient, saved, current, reload, previous = null) {
  const editor = el("div");
  async function load() {
    editor.replaceChildren(el("p", "登録の準備をしています…", "hc-quiet", {role: "status"}));
    const data = await api("hc/received-documents", {patient: patient.patient_id}).catch(() => null);
    if (!current() || !editor.isConnected) return;
    if (!Array.isArray(data?.organizations) || !Array.isArray(data.files) || !data.kinds || !data.orders) {
      editor.replaceChildren(readProblem("登録に使う一覧を読み込めませんでした。", null, load)); return;
    }
    if (!data.organizations.length) {
      editor.replaceChildren(el("p", "先に「関係機関」で、文書を受け取った相手を紐付けてください。", "hc-quiet")); return;
    }
    const kinds = Object.entries(data.kinds);
    const asksPhysician = previous ? Boolean(data.orders[previous.kind]) : Object.keys(data.orders).length > 0;
    const offices = Object.fromEntries(data.organizations.map(org => [org.organization_id, organizationLabel(org, data.organizations)]));
    const files = Object.fromEntries(data.files.map(file => [file.file_id,
      [file.title, file.taken_on, `番号 ${file.file_id}`].filter(Boolean).join(" · ")]));
    const spec = [
      ...(previous ? [] : [["kind", "文書の種類（必須）", "select", {"": "種類を選択", ...data.kinds}]]),
      ["organization_id", "受け取った相手（必須）", "organization", {"": "事業所を選択", ...offices}],
      ...(asksPhysician ? [["physician_name", "指示した医師"]] : []),
      ["received_on", "受け取った日（必須）", "date"], ["document_version", "版・番号（相手の表記）"],
      ["issued_on", "文書の日付", "date"], ["valid_from", "有効期間の開始", "date"], ["valid_until", "有効期間の終わり", "date"],
      ["file_id", "写しのファイル", "organization", {"": "指定なし", ...files}], ["note", "メモ", "textarea"],
    ];
    const form = recordForm("received-document", spec, null, saved, {idField: "receipt_id",
      fixed: {patient_id: patient.patient_id, ...(previous ? {kind: previous.kind, supersedes: previous.receipt_id} : {})},
      defaults: {kind: kinds.length === 1 ? kinds[0][0] : "", organization_id: previous?.organization_id ?? "",
        physician_name: previous?.physician_name ?? ""},
      // A name typed before the kind was changed to one without a physician is not sent.
      request: (_row, values) => ({op: "received-document.record",
        body: {values: {...values, physician_name: data.orders[values.kind] ? values.physician_name : ""}}}),
      onConflict: reload});
    const limits = {document_version: 60, note: 200, ...(asksPhysician ? {physician_name: 60} : {})};
    const input = name => form.querySelector(`[name="${name}"]`);
    for (const [name, limit] of Object.entries(limits)) input(name).maxLength = limit;
    // An order has to name its physician and its dates. The fields follow the chosen kind.
    const end = input("valid_until"), limitNote = el("span", null, "", {id: `${end.id}-limit`});
    end.closest(".hc-field").append(limitNote);
    end.setAttribute("aria-describedby", limitNote.id);
    const syncOrder = () => {
      const order = data.orders[previous ? previous.kind : input("kind").value], limit = receivedLimit(order);
      for (const name of ["physician_name", "issued_on", "valid_from", "valid_until"]) requiredField(input(name), Boolean(order));
      if (asksPhysician) input("physician_name").closest(".hc-field").hidden = !order;
      end.dataset.limit = limit;
      limitNote.hidden = !limit;
      limitNote.textContent = limit && `開始の日を含めて${limit}まで`;
    };
    input("kind")?.addEventListener("change", syncOrder);
    syncOrder();
    input("received_on").max = siteToday();
    if (previous) form.prepend(el("p", `${receivedTitle(previous)}（${longDay(previous.received_on)}受け取り）の次の版です。前の版の記録は残ります。`, "hc-quiet"));
    editor.replaceChildren(form);
  }
  load();
  return editor;
}

function receivedDocumentEntry(patient, row, current, reload, followed) {
  const title = receivedTitle(row), marks = [RECEIVED_STATE[row.state], RECEIVED_STANDING[row.standing]].filter(Boolean);
  const node = el("article", null, "contact-entry", el("h4", null, "", el("span", title), ...marks.map(mark => chip(...mark))));
  node.dataset.receipt = String(row.receipt_id);
  node.append(kv([["受け取った日", longDay(row.received_on)], ["相手", row.organization_name],
    ["指示した医師", row.physician_name], ["文書の日付", row.issued_on && longDay(row.issued_on)], ["有効期間", receivedPeriod(row)],
    ["ファイル", row.file && row.file.title + (row.file.withdrawn ? "（取り下げ済み）" : "")], ["メモ", row.note],
    ["記録", `${row.staff_name}　${postTime(row.created_at)}`],
    ["打ち消し", row.state === "reversed" && `${row.reversed_by}　${postTime(row.reversed_at)}`]].filter(([, value]) => value)));
  const actions = recordActions(`${title}の操作`, reload);
  if (row.file && !row.file.withdrawn && canOpenPatientFiles()) actions.controls.append(fileViewer(patient, row.file));
  let next = null;
  if (row.state === "current" && row.enabled) {
    next = adder("新しい版を受け取った", () => receivedDocumentEditor(patient, followed, current, reload, row));
    const undo = el("button", "この記録を打ち消す", "text-button", {type: "button", "aria-label": `${title}の記録を打ち消す`});
    undo.onclick = () => actions.submit({op: "received-document.reverse", body: {id: row.receipt_id},
      verify: ({record}) => record?.patient_id === patient.patient_id && record.reverses === row.receipt_id,
      review: {title: "この受け取りの記録を打ち消しますか", fields: [patientRef(patient), ["文書", title],
        ["受け取った日", longDay(row.received_on)], ["相手", row.organization_name]],
        description: "元の記録は残ります。" + (row.supersedes ? "前の版が今の版に戻ります。" : ""), accept: "記録を打ち消す"},
      saved: "受け取りの記録を打ち消しました。"});
    actions.controls.append(next.button, undo);
  }
  if (actions.controls.childElementCount) node.append(actions.box);
  if (next) node.append(next.area);
  return node;
}

function receivedDocumentsSection(patient, current) {
  const title = "受け取った文書", reads = sectionRuntime({turn: 0}, "turn");
  let refresh = null;
  return registerSection(title, async (box, reload, initial, add) => {
    refresh = reload;
    // Whether anything can be recorded is known only once the kinds are read: a disabled module's have none to offer.
    if (initial) add.button.hidden = true;
    if (initial) box.replaceChildren(el("p", "受け取った文書を読み込んでいます…", "hc-quiet", {role: "status"}));
    const read = reads.begin(current);
    let data = null, failure = null;
    try {data = await api("hc/received-documents", {patient: patient.patient_id});} catch (error) {failure = error;}
    if (!read.current() || preserveEditors(box, reload, title)) return;
    if (!Array.isArray(data?.items)) {
      box.replaceChildren(readProblem("受け取った文書を読み込めませんでした。", failure, reload)); return;
    }
    add.button.hidden = !Object.keys(data.kinds || {}).length;
    // The form goes with the version it followed: the focus continues at the new one.
    const followed = async ({receipt_id: id}) => {
      await reload();
      // Asked after the read: a reader may have moved on while it ran.
      const held = document.activeElement === document.body || box.contains(document.activeElement);
      const title = held && current() && box.querySelector(`[data-receipt="${id}"]`)?.querySelector("h4");
      if (!title) return;
      title.tabIndex = -1;
      title.focus({preventScroll: true});
      // The closed form was longer than what replaced it, so the new version can be above the view.
      title.scrollIntoView({block: "nearest", inline: "nearest"});
    };
    const entry = row => receivedDocumentEntry(patient, row, current, reload, followed);
    const now = data.items.filter(row => row.state === "current"), past = data.items.filter(row => row.state !== "current");
    const nodes = now.map(entry);
    if (!now.length) nodes.push(el("p", past.length ? "今の版の記録はありません。" : "記録はありません。", "hc-quiet"));
    if (past.length) nodes.push(el("details", null, "clinical-history", el("summary", `前の版・打ち消した記録（${past.length}件）`), past.map(entry)));
    const notice = canOpenPatientFiles() && sharedPdfNotice(data.items.map(row => row.file).filter(file => file && !file.withdrawn));
    if (notice) nodes.push(el("p", notice, "hc-quiet"));
    box.replaceChildren(...nodes);
  }, {label: "＋ 受け取りを記録", form: added => receivedDocumentEditor(patient, added, current, () => refresh?.())});
}
