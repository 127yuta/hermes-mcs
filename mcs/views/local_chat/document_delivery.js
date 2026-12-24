"use strict";
// Output and provision of a confirmed document (api/hc/document.output, document.output-bundle, document.provided,
// document.provision-reverse). Paper opens only after its output is recorded, from the version the answer names.
// Handing a document over is recorded as a fact; nothing here sends it anywhere.
const DOCUMENT_PRINT_NOTE = "出力の記録を残してから印刷画面を開きます。印刷を取り消しても記録は残ります。" +
  "PDF にするときは、印刷画面の送信先で「PDF に保存」を選びます（Chrome の場合）。";
const DOCUMENT_CHANGED = "表示の後に文書が変わりました。読み直してから、もう一度操作してください。";

// A confirmed version answer (document-version, an output) for the document `shown` names, whole enough to print.
function documentVersionOf(shown, record) {
  return record?.document_id === shown.document_id && record.patient_id === shown.patient_id &&
    documentIsVersion(record) && Number.isSafeInteger(record.confirmed_version) && record.confirmed_version > 0 &&
    typeof record.digest === "string" && Array.isArray(record.form) && record.values && typeof record.values === "object";
}
// The same confirmed version, as an output answer returns it with its record number.
const documentPrinted = (version, printed) => documentVersionOf(version, printed) &&
  printed.confirmed_version === version.confirmed_version && printed.digest === version.digest &&
  Number.isSafeInteger(printed.output_id);
function documentFacts(record, number = record.confirmed_version) {
  const recipient = record.header?.recipient;
  return [["患者", record.header?.patient?.name || `患者ID ${record.patient_id}`], ["文書", documentTitle(record)],
    ...(recipient ? [["宛先", documentRecipientText(recipient)]] : []), ["版", `確定 第${number}版`]];
}
const outputBody = version => ({id: version.document_id, confirmed_version: version.confirmed_version,
  expected_version: version.version, expected_digest: version.digest});

// 「印刷内容を確認」: reads the latest confirmed version, shows all of it, records the output and opens the paper of
// exactly the version recorded. A version that changed in between is not printed.
function documentPrint(record, {load, read = params => api("hc/document-version", params)}) {
  const action = recordActions("文書の出力", load);
  const print = el("button", "印刷内容を確認", "button", {type: "button"});
  const prepare = documentReview.single(record, action, print);
  print.onclick = () => action.submit(async () => {
    const {record: version} = await read({id: record.document_id});
    if (!documentVersionOf(record, version) || version.current !== true) return {notice: DOCUMENT_CHANGED, stale: true};
    return prepare(version, {op: "document.output", body: outputBody(version),
      review: {title: "この内容を印刷しますか", fields: documentFacts(version), controls: [documentPaper(version)],
        description: DOCUMENT_PRINT_NOTE, accept: "記録して印刷画面へ"},
      progress: "出力を記録しています…", failure: documentProblem, staleNotice: DOCUMENT_CHANGED,
      verify: ({record: printed}) => documentPrinted(version, printed),
      onResult: ({record: printed}) => {showPrintPreview(documentTitle(printed), print, documentPaper(printed));}});
  });
  action.controls.append(print, el("p", DOCUMENT_PRINT_NOTE, "hc-quiet"));
  return action.box;
}

// Several confirmed documents of one patient on one paper run: one output record each, all or none.
function documentBundlePrint(rows, {load, read = api}) {
  const action = recordActions("文書のまとめての出力", load);
  const print = el("button", `確定した${rows.length}件をまとめて印刷`, "button", {type: "button"});
  print.onclick = () => action.submit(async () => {
    const candidates = await Promise.all(rows.map(row => read("hc/document-version", {id: row.document_id})
      .then(answer => answer?.record)));
    if (candidates.some((version, index) => !documentVersionOf(rows[index], version) || version.current !== true ||
        version.version !== rows[index].version)) return {notice: DOCUMENT_CHANGED, stale: true};
    return documentReview.bundle(candidates, read, print, versions => {
      const patient = versions[0].header?.patient?.name || `患者ID ${versions[0].patient_id}`;
      return {op: "document.output-bundle", body: {documents: versions.map(outputBody)},
        review: {title: `${versions.length}件をまとめて印刷しますか`, fields: [["患者", patient], ...versions.map(version => [
          documentTitle(version), [documentRecipientText(version.header?.recipient), `確定 第${version.confirmed_version}版`,
            `文書 ${version.document_id}`].filter(Boolean).join(" ・ ")])],
        description: DOCUMENT_PRINT_NOTE + "文書ごとに新しいページから印刷します。", accept: "記録して印刷画面へ"},
        progress: "出力を記録しています…", failure: documentProblem, staleNotice: DOCUMENT_CHANGED,
        verify: ({records}) => Array.isArray(records) && records.length === versions.length &&
          records.every((printed, index) => documentPrinted(versions[index], printed)),
        onResult: ({records}) => {
          showPrintPreview(`文書 ${records.length}件`, print, ...records.map(printed => documentPaper(printed)));
        }};
    });
  });
  action.controls.append(print);
  return action.box;
}

// The provisions of one document: each with its method, day and version; a wrong one is reversed, never edited.
// Method names and the note limit come with the list, so the screen keeps no table of its own.
function documentProvisions(record, {read = api} = {}) {
  const box = el("section", null, "document-provisions", {"aria-label": "提供の記録"}, el("h5", "提供の記録"));
  const body = el("div");
  box.append(body);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  async function refresh() {
    const {current} = reads.begin(() => box.isConnected && hc.patient === record.patient_id);
    body.replaceChildren(el("p", "提供の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    let data;
    try {
      data = await read("hc/document-provisions", {id: record.document_id});
      if (!current()) return;
      if (!Array.isArray(data?.provisions) || !data.methods || typeof data.methods !== "object" ||
          data.provisions.some(row => row.document_id !== record.document_id)) {
        throw new Error("提供の記録を照合できませんでした。");
      }
    } catch (error) {
      if (current()) body.replaceChildren(readProblem("提供の記録を読み込めませんでした。", error, () => refresh()));
      return;
    }
    const form = record.header?.recipient ? documentProvisionForm(record, data, refresh) :
      el("p", "宛先の無い文書は、提供の記録を残せません。", "hc-quiet");
    const list = el("ul", null, "document-provision-list", data.provisions.map(row => documentProvisionRow(row, data, box, refresh)));
    body.replaceChildren(data.provisions.length ? list : el("p", "提供の記録はまだありません。", "hc-quiet"), form);
  }
  refresh();
  return box;
}
function documentProvisionRow(row, data, owner, refresh) {
  const method = data.methods[row.method] || row.method;
  const label = `${longDay(row.provided_on)} ・ ${method} ・ 確定 第${row.confirmed_version}版`;
  const item = el("li", null, "document-provision", {"data-provision-id": String(row.provision_id)},
    el("div", null, "", el("strong", label), ...(row.note ? [el("p", row.note, "hc-quiet")] : [])));
  if (row.reverses != null) item.append(chip("打ち消しの記録", "muted"));
  else if (row.reversed) item.append(chip("打ち消し済み", "muted"));
  else {
    if (row.superseded) item.append(chip("後の版があります"));
    const task = recordActions("提供の記録の打ち消し", refresh);
    const undo = el("button", "この記録を打ち消す", "text-button", {type: "button", "aria-label": `${label}の記録を打ち消す`});
    undo.onclick = () => {
      if (hasEditors(owner)) {
        task.message.textContent = "提供の記録を入力中です。先に記録するか、入力を元に戻してください。";
        task.message.focus();
        return;
      }
      return task.submit({op: "document.provision-reverse", body: {id: row.provision_id},
        review: {title: "この提供の記録を打ち消しますか", fields: [["渡した日", longDay(row.provided_on)], ["方法", method],
          ["版", `確定 第${row.confirmed_version}版`], ["記録番号", String(row.provision_id)]],
        description: "元の記録を残して、打ち消しの記録を足します。", accept: "記録を打ち消す"},
        saved: "提供の記録を打ち消しました。"});
    };
    task.controls.append(undo);
    item.append(task.box);
  }
  return item;
}
function documentProvisionForm(record, data, refresh) {
  const root = el("details", null, "document-provision-sheet", el("summary", "提供したことを記録"));
  const form = el("form", null, "document-provision-form", {noValidate: true});
  const issues = formProblems(form);
  const action = recordActions("提供の記録", refresh);
  const method = el("select", null, "", {name: "method"});
  for (const [code, text] of [["", "方法を選ぶ"], ...Object.entries(data.methods)]) method.append(el("option", text, "", {value: code}));
  const date = el("input", null, "", {type: "date", name: "provided_on", max: siteToday(), value: siteToday()});
  const note = el("textarea", null, "", {name: "note", rows: 2, maxLength: data.note_limit});
  action.controls.append(
    el("p", `確定 第${record.confirmed_version}版を実際に渡した方法と日付を選びます。この操作で送信は行わず、相手に届いたかどうかも記録しません。`, "hc-quiet"),
    el("div", null, "output-filters", reviewField("方法（必須）", method), reviewField("渡した日（必須）", date)),
    reviewField(`メモ（任意・${data.note_limit}字まで）`, note, "病状や薬の名前は書かないでください。"),
    el("button", "記録内容を確認", "button button-primary", {type: "submit"}));
  form.append(issues.summary, action.box);
  const reset = guardForm(form, "提供の記録");
  form.onsubmit = event => {
    event.preventDefault();
    const problems = [], today = siteToday();
    if (!Object.hasOwn(data.methods, method.value)) problems.push({input: method, text: "渡した方法を選んでください。"});
    date.max = today;
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date.value) || date.value > today) {
      problems.push({input: date, text: "渡した日を今日までの日付で選んでください。"});
    }
    if (issues.show(problems)) return;
    const values = {method: method.value, provided_on: date.value, note: note.value.trim()};
    return action.submit({op: "document.provided",
      body: {id: record.document_id, confirmed_version: record.confirmed_version, expected_version: record.version, values},
      review: {title: "提供したことを記録しますか", fields: [...documentFacts(record), ["方法", data.methods[values.method]],
        ["渡した日", longDay(values.provided_on)], ["メモ", values.note || "なし"]],
      description: "記録は上書きできません。誤って記録したときは、一覧から打ち消せます。", accept: "提供を記録"},
      failure: documentProblem, clearDraft: reset, saved: "提供したことを記録しました。"});
  };
  root.append(form);
  return root;
}

// What a confirmed document offers below the editor: printing its latest confirmed version and the provisions.
function documentDelivery(record, {load}) {
  return el("section", null, "document-delivery", {"aria-label": "出力と提供"}, el("h4", "出力と提供"),
    documentPrint(record, {load}), documentProvisions(record));
}
