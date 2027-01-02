"use strict";
// Output and provision of a confirmed document (api/hc/document.output, document.output-bundle, document.provided,
// document.provision-reverse). Paper opens only after its output is recorded, from the version the answer names.
// Handing a document over is recorded as a fact; nothing here sends it anywhere.
const DOCUMENT_PRINT_NOTE = "出力の記録を残してから印刷画面を開きます。印刷を取り消しても記録は残ります。" +
  "PDF にするときは、印刷画面の送信先で「PDF に保存」を選びます（Chrome の場合）。";
const DOCUMENT_CHANGED = "表示の後に文書が変わりました。表示を更新してから、もう一度操作してください。";

// Only a new human decision gets a new key. The server retains the receipt, never the printable answer.
function documentOutputRequest(op, body) {
  const key = hc.meta?.request_key_ops?.includes(op) && newRequestKey();
  return key ? {...body, request_key: Date.now() + "-" + key} : body;
}
const documentOutputStale = error => error.code === "output_already_recorded";

// A confirmed version answer (document-version, an output) for the document `shown` names, whole enough to print.
function documentVersionOf(shown, record) {
  return record?.document_id === shown.document_id && record.patient_id === shown.patient_id &&
    documentIsVersion(record) && Number.isSafeInteger(record.confirmed_version) && record.confirmed_version > 0 &&
    typeof record.digest === "string" && Array.isArray(record.form) && record.values && typeof record.values === "object";
}
// The same confirmed version, as an output answer returns it with its record number.
const documentPrinted = (version, printed) => documentVersionOf(version, printed) &&
  printed.confirmed_version === version.confirmed_version && printed.digest === version.digest &&
  printed.version === version.version && printed.current === true &&
  Number.isSafeInteger(printed.output_id) && printed.output_id > 0;
function documentFacts(record, number = record.confirmed_version) {
  const recipient = record.header?.recipient;
  return [["患者", record.header?.patient?.name || `患者ID ${record.patient_id}`], ["文書", documentPaperTitle(record)],
    ...(recipient ? [["宛先", documentRecipientText(recipient)]] : []),
    ...(/^\d{4}-\d{2}-\d{2}$/.test(record.values?.visit_date || "") ? [["対象の訪問日", longDay(record.values.visit_date)]] : []),
    ["版", `確定 第${number}版`]];
}
const outputBody = version => ({id: version.document_id, confirmed_version: version.confirmed_version,
  expected_version: version.version, expected_digest: version.digest});

function documentDeliveryProblem(error) {
  return documentReview.failure(error, documentProblem(error));
}

// Watch each read, including a late refusal after a sibling in Promise.all failed first.
// The owner may have kept a provision form across refreshes. Do not tie the check to an old list node.
function documentDeliveryReader(read, onReadError) {
  if (!onReadError) return read;
  return async (...args) => {
    const current = careScopeGuard(), {view, patient} = hc;
    try {return await read(...args);}
    catch (error) {
      if (current() && hc.view === view && hc.patient === patient) onReadError(error);
      throw error;
    }
  };
}

function documentPrintPreview(title, trigger, versions, checks, onReadError) {
  const current = careScopeGuard(), {view, patient} = hc, level = hc.meta?.write_level;
  const valid = () => current() && hc.view === view && hc.patient === patient && trigger.isConnected &&
    canWriteNonclinical() && hc.meta?.write_level === level && !!hc.actor && versions.every(v => scopeAllowsPatient(v.patient_id));
  const sheet = showPrintPreview(title, trigger, ...versions.map(v => documentPaper(v)));
  const verify = documentDeliveryReader(documentReview.stillCurrent, onReadError);
  sheet?.requirePrintCheck?.(async () => {
    if (!valid()) return false;
    const matches = await verify(versions, checks);
    if (!matches && valid()) onReadError?.({code: "source_changed"});
    return matches && valid();
  });
  return sheet;
}

// 「印刷内容を確認」: reads the latest confirmed version, shows all of it, records the output and opens the paper of
// exactly the version recorded. A version that changed in between is not printed.
function documentPrint(record, {closed, read = params => api("hc/document-version", params), onReadError} = {}) {
  const fetchVersion = documentDeliveryReader(read, onReadError);
  const readVersion = async () => {
    const {record: version} = await fetchVersion({id: record.document_id});
    return documentVersionOf(record, version) && version.current === true ? version : null;
  };
  const action = recordActions("文書の出力", async () => {
    if (!await refresh()) return;
    action.controls.disabled = false;
    action.message.replaceChildren();
    print.focus();
  });
  const print = el("button", "印刷内容を確認", "button", {type: "button"});
  const {prepare, refresh} = documentReview.single(record, action, print, readVersion, onReadError);
  print.onclick = () => action.submit(async () => {
    const version = await readVersion();
    if (!version) return {notice: DOCUMENT_CHANGED, stale: true};
    return prepare(version, check => ({op: "document.output", body: documentOutputRequest("document.output", outputBody(version)),
      onDenied: error => onReadError?.(error, false),
      review: {title: "この内容を印刷しますか", fields: documentFacts(version), controls: [documentPaper(version)],
        description: DOCUMENT_PRINT_NOTE, accept: "記録して印刷画面へ"},
      progress: "出力を記録しています…", failure: documentDeliveryProblem, isStale: documentOutputStale,
      staleNotice: "出力の記録と確定版を確認するため、画面を更新してください。",
      verify: ({record: printed}) => documentPrinted(version, printed),
      onResult: ({record: printed}) => {
        const sheet = documentPrintPreview(documentPaperTitle(printed), print, [printed], [check], onReadError);
        if (closed) sheet?.addEventListener?.("close", () => closed());
      }}));
  }, {guard: patientWriteGuard(record.patient_id)});
  action.controls.append(print, el("p", DOCUMENT_PRINT_NOTE, "hc-quiet"));
  return action.box;
}

// Patient summaries carry the revision numbers. Visit rows also carry the confirmed digest.
const documentBundleEdition = (row, version) => row.document_id === version.document_id &&
  row.patient_id === version.patient_id && row.status === "confirmed" && row.version === version.version &&
  row.confirmed_version === version.confirmed_version && (row.digest == null || row.digest === version.digest);

// Only the print controls wait for the preview to close. A new edition or a lost permission
// retires the original action immediately, even if its output receipt is still in flight.
function updateDocumentBundle(choice, rows, draw) {
  const {pending} = choice;
  if (pending?.current() && (!rows || pending.versions.every(version => rows.some(row => documentBundleEdition(row, version))))) {
    pending.redraw = draw;
    return;
  }
  choice.pending = null;
  draw();
}

// Several confirmed documents of one patient on one paper run: one output record each, all or none.
// `closed` runs once the paper is closed and the focus is back on the button, so a stage beside it can follow.
function documentBundlePrint(rows, {load, read = api, closed = null, onReadError, choice, lockSelection,
    label = `確定した${rows.length}件をまとめて印刷`}) {
  const action = recordActions("文書のまとめての出力", load);
  const print = el("button", label, "button", {type: "button"});
  // Three reads at a time, as the chat columns do. A failed read does not stop the others, which may still be refused;
  // a read not yet started is dropped once this button is gone or another patient or range is shown.
  const waiting = [];
  let active = 0, wanted = () => true;
  const next = () => {
    while (active < 3 && waiting.length) {
      const {args, resolve, reject} = waiting.shift();
      if (!print.isConnected || !wanted()) {reject(new Error("document_read_dropped")); continue;}
      active++;
      Promise.resolve(read(...args)).then(resolve, reject).finally(() => {active--; next();});
    }
  };
  const queued = (...args) => new Promise((resolve, reject) => {waiting.push({args, resolve, reject}); next();});
  const fetchVersion = documentDeliveryReader(queued, onReadError);
  print.onclick = () => action.submit(async () => {
    const allowed = patientWriteGuard(rows[0].patient_id), {view} = hc, level = hc.meta?.write_level;
    wanted = () => allowed() && hc.view === view && canWriteNonclinical() && hc.meta?.write_level === level;
    const candidates = await Promise.all(rows.map(row => fetchVersion("hc/document-version", {id: row.document_id})
      .then(answer => answer?.record)));
    if (candidates.some((version, index) => !documentVersionOf(rows[index], version) || version.current !== true ||
        version.status !== "confirmed" || !documentBundleEdition(rows[index], version))) {
      return {notice: DOCUMENT_CHANGED, stale: true};
    }
    return documentReview.bundle(candidates, queued, print, (versions, checks) => {
      const patient = versions[0].header?.patient?.name || `患者ID ${versions[0].patient_id}`;
      const documents = versions.map((v, index) => ({...outputBody(v), expected_check: checks[index]}));
      // The preview checks the original trigger again at print time. Keep the action mounted until close.
      const pending = {versions, current: () => print.isConnected && wanted()};
      const finish = error => {
        if (!choice || choice.pending !== pending) return;
        // Preserve the refusal or read-back action until the operator responds to it.
        if (error && action.controls.disabled && pending.current()) return;
        choice.pending = null;
        lockSelection?.(false);
        if (!error && pending.current()) pending.redraw?.();
      };
      return {op: "document.output-bundle", body: documentOutputRequest("document.output-bundle", {documents}),
        blocked: () => wanted() ? "" : WRITE_GUARD_MOVED,
        // Changing the selection replaces this action. Keep it mounted from confirmation through the reply.
        hold: () => {
          if (choice) choice.pending = pending;
          lockSelection?.(true);
          return error => {if (error || !pending.current()) finish(error);};
        },
        onDenied: error => onReadError?.(error, false),
        onReadBack: () => {
          if (!pending.current() || choice?.pending && choice.pending !== pending) return;
          // Only the operator's own read-back can replace an unresolved output with a new action.
          if (choice) choice.pending = null;
          return load();
        },
        review: {title: `${versions.length}件をまとめて印刷しますか`, fields: [["患者", patient], ...versions.map(version => [
          documentPaperTitle(version), [documentRecipientText(version.header?.recipient), `確定 第${version.confirmed_version}版`,
            `文書 ${version.document_id}`].filter(Boolean).join(" ・ ")])],
        description: DOCUMENT_PRINT_NOTE + "文書ごとに新しいページから印刷します。", accept: "記録して印刷画面へ"},
        progress: "出力を記録しています…", failure: documentDeliveryProblem, isStale: documentOutputStale,
        staleNotice: "出力の記録と確定版を確認するため、画面を更新してください。",
        verify: ({records}) => Array.isArray(records) && records.length === versions.length &&
          records.every((printed, index) => documentPrinted(versions[index], printed)),
        onResult: ({records}) => {
          if (!pending.current() || (choice && choice.pending !== pending)) return;
          const sheet = documentPrintPreview(`文書 ${records.length}件`, print, records, checks, onReadError);
          if (choice && sheet?.addEventListener) sheet.addEventListener("close", () => finish(), {once: true});
          else finish();
          if (closed) sheet?.addEventListener?.("close", closed);
        }};
    }, onReadError);
  }, {guard: patientWriteGuard(rows[0].patient_id)});
  action.controls.append(print);
  return action.box;
}

// One paper run holds up to 30 documents (the route's limit). With more, the operator names the ones to print: none is
// picked beforehand and none is read until its print button is pressed. `choice` ({open, picked: {document_id: edition}})
// belongs to the list, so it outlives a new read of it; a document that changed since is no longer picked.
function documentPrintChoice(rows, choice, {describe, load, onReadError}) {
  const limit = 30, {picked} = choice;
  if (rows.length <= limit && !picked.size) {
    choice.open = false;
    return documentBundlePrint(rows, {load, onReadError, choice});
  }
  const edition = row => `${row.confirmed_version}.${row.version}`;
  let lost = picked.size;
  for (const [id, chosen] of picked) {
    if (!rows.some(row => row.document_id === id && edition(row) === chosen)) picked.delete(id);
  }
  lost -= picked.size;
  const count = el("p", "", "hc-quiet", {role: "status", tabIndex: -1, "data-print-count": "1"}), print = el("div");
  const update = () => {
    const selected = rows.filter(row => picked.has(row.document_id)), n = selected.length;
    count.textContent = (lost ? `内容が変わった${lost}件を選択から外しました。` : "") +
      (n > limit ? `${n}件を選択中。${limit}件以下にしてください。` : `${n}件を選択中（1回に1〜${limit}件）`);
    print.replaceChildren(...(n && n <= limit ?
      [documentBundlePrint(selected, {load, onReadError, choice, lockSelection, label: `選んだ${n}件を印刷`})] : []));
  };
  const list = el("fieldset", null, "report-group", el("legend", "印刷する文書"));
  const checks = rows.map(row => {
    const check = el("input", null, "", {type: "checkbox", checked: picked.has(row.document_id),
      "data-print-document": String(row.document_id)});
    check.onchange = () => {
      if (check.disabled) {check.checked = picked.has(row.document_id); return;}
      if (check.checked) picked.set(row.document_id, edition(row));
      else picked.delete(row.document_id);
      lost = 0;
      update();
    };
    const [title, facts] = describe(row);
    list.append(el("div", null, "report-select",
      el("label", null, "hc-check", check, el("span", title, "", el("small", facts, "hc-quiet")))));
    return check;
  });
  list.append(count, print);
  const toggle = el("button", null, "button", {type: "button"});
  const lockSelection = locked => {
    toggle.disabled = locked;
    for (const check of checks) check.disabled = locked;
  };
  const show = open => {
    choice.open = open;
    list.hidden = !open;
    toggle.textContent = open ? "選択をやめる" : "対象を選ぶ";
    toggle.setAttribute("aria-expanded", String(open));
    update();
  };
  const clear = () => {
    lockSelection(false);
    picked.clear();
    lost = 0;
    for (const check of checks) check.checked = false;
    show(false);
  };
  toggle.onclick = () => {
    if (toggle.disabled) return;
    if (list.hidden) return show(true);
    clear();
    if (rows.length <= limit) return load();
  };
  show(choice.open);
  const box = el("div", null, "actor-restricted", el("p",
    `確定した文書は${rows.length}件です。まとめて印刷できるのは1回に${limit}件までです。`, "hc-quiet"), toggle, list);
  // The page can stay when the operator changes. A choice made before anyone was named belongs to the first one named.
  let actor = hc.actor;
  box.refreshActor = box.refreshActorRead = () => {
    if (actor && actor !== hc.actor) clear();
    actor = hc.actor;
  };
  return box;
}

// The provisions of one document: each with its method, day and version; a wrong one is reversed, never edited.
// Method names and the note limit come with the list, so the screen keeps no table of its own. The form records
// against the latest confirmed version (api/hc/document-version): its heading, not the draft being corrected, names
// the recipient that was handed the paper. The form is made once and keeps its input while the list reads again.
function documentProvisions(record, {read = api, kept = null, onChanged, onReadError, onProvisionsLoaded = null} = {}) {
  const request = documentDeliveryReader(read, onReadError);
  const writable = canWriteNonclinical();
  const list = el("div", null, "document-provision-items", {tabIndex: -1});
  const holder = el("div");
  const box = el("section", null, "document-provisions", {"aria-label": "提供の記録"}, el("h5", "提供の記録"), list, holder);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  let form = kept;
  // Rebind even a pending submission to the new list, before either read can finish.
  if (form) {
    form.inert = !writable;
    form.refresh = refresh;
    holder.append(form);
  }
  const readVersion = async () => {
    const {record: version} = await request("hc/document-version", {id: record.document_id});
    if (!documentVersionOf(record, version) || version.current !== true) throw new Error("確定版を照合できませんでした。");
    return version;
  };
  async function refresh({focus = false} = {}) {
    const allowed = patientWriteGuard(record.patient_id), view = hc.view;
    const {current} = reads.begin(() => box.isConnected && hc.view === view && allowed());
    if (!form) list.replaceChildren(el("p", "提供の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    let data, version;
    try {
      [data, version] = await Promise.all([request("hc/document-provisions", {id: record.document_id}),
        writable ? readVersion().catch(() => null) : null]);
      if (!current()) return;
      if (!Array.isArray(data?.provisions) || !data.methods || typeof data.methods !== "object" ||
          data.provisions.some(row => row.document_id !== record.document_id)) {
        throw new Error("提供の記録を照合できませんでした。");
      }
    } catch (error) {
      if (current()) list.replaceChildren(readProblem("提供の記録を読み込めませんでした。", error, () => refresh()));
      return;
    }
    // The server lists provisions oldest first; the newest is read first here.
    const rows = [...data.provisions].reverse().map(row => documentProvisionRow(row, data, box, () => {
      onChanged?.();
      return refresh({focus: true});
    }, record.patient_id, onReadError));
    list.replaceChildren(rows.length ? el("ul", null, "document-provision-list", rows) : el("p", "提供の記録はまだありません。", "hc-quiet"));
    onProvisionsLoaded?.(data.provisions);
    if (!writable) return;
    if (!version) {
      list.append(readProblem("提供する確定版を照合できませんでした。", null, () => refresh()));
    } else if (!version.header?.recipient) {
      form = null;
      holder.replaceChildren(el("p", "宛先の無い文書は、提供の記録を残せません。", "hc-quiet"));
    } else if (!form) {
      form = documentProvisionForm(record, version, data, {readVersion, onChanged, onReadError});
      form.refresh = refresh;
      holder.replaceChildren(form);
    } else form.retarget(version);
    if (focus) list.focus();
  }
  box.refresh = refresh;
  refresh();
  return box;
}
function documentProvisionRow(row, data, owner, refresh, patientId, onReadError) {
  const method = data.methods[row.method] || row.method;
  // The recipient is the one in the heading of the version handed over, as it was confirmed.
  const recipient = row.recipient ? `宛先　${documentRecipientText(row.recipient)}` :
    row.recipient === null ? "宛先　確かめられません" : "";
  const targetDay = row.provision_target_date ? `対象の訪問日　${longDay(row.provision_target_date)}` :
    row.provided_date_state === "unknown" ? "対象の訪問日　確認できません" : "";
  const label = [recordedDay(row.provided_on), method, `確定 第${row.confirmed_version}版`, recipient, targetDay]
    .filter(Boolean).join(" ・ ");
  const item = el("li", null, "document-provision", {"data-provision-id": String(row.provision_id)},
    el("div", null, "", el("strong", label), ...(row.note ? [el("p", row.note, "hc-quiet")] : [])));
  if (["before_visit", "unknown"].includes(row.provided_date_state)) item.append(chip("日付の確認が必要", "warn"));
  if (row.reverses != null) item.append(chip("打ち消しの記録", "muted"));
  else if (row.reversed) item.append(chip("打ち消し済み", "muted"));
  else {
    if (row.superseded) item.append(chip("後の版があります"));
    if (!canWriteNonclinical()) return item;
    const task = recordActions("提供の記録の打ち消し", refresh);
    const undo = el("button", "この記録を打ち消す", "text-button", {type: "button", "aria-label": `${label}の記録を打ち消す`});
    undo.onclick = () => {
      if (hasEditors(owner)) {
        task.message.textContent = "提供の記録を入力中です。先に記録するか、入力を元に戻してください。";
        task.message.focus();
        return;
      }
      return task.submit({op: "document.provision-reverse", body: {id: row.provision_id},
        onDenied: error => onReadError?.(error, false),
        review: {title: "この提供の記録を打ち消しますか", fields: [["渡した日", recordedDay(row.provided_on)], ["方法", method],
          ["版", `確定 第${row.confirmed_version}版`], ["記録番号", String(row.provision_id)]],
        description: "元の記録を残して、打ち消しの記録を足します。", accept: "記録を打ち消す"},
        saved: "提供の記録を打ち消しました。"}, {guard: patientWriteGuard(patientId)});
    };
    task.controls.append(undo);
    item.append(task.box);
  }
  return item;
}
const DOCUMENT_VERSION_MOVED = "文書の確定版が変わりました。表示した版と宛先を確かめてから、もう一度「記録内容を確認」を押してください。" +
  "入力はそのまま残しています。";
function documentProvisionForm(record, version, data, {readVersion, onChanged, onReadError}) {
  const root = el("details", null, "document-provision-sheet", el("summary", "提供したことを記録"));
  const form = el("form", null, "document-provision-form", {noValidate: true});
  const issues = formProblems(form);
  let target = version;
  const bindDraft = () => bindEditorDraft(form, ["documentProvisionNew", record.patient_id, record.document_id,
    record.visit_id, target.version, target.confirmed_version, target.digest, documentRecipientKey(target.header?.recipient)]);
  const notice = el("p", "", "hc-caution", {role: "status", tabIndex: -1, hidden: true});
  const about = el("p", "", "hc-quiet");
  const describe = () => {
    const recipient = target.header?.recipient;
    about.textContent = `確定 第${target.confirmed_version}版（宛先　${documentRecipientText(recipient)}）を実際に渡した方法と日付を選びます。` +
      "この操作で送信は行わず、相手に届いたかどうかも記録しません。";
  };
  // Another confirmed version becomes the target and is told; the input stays as typed. A draft saved while the
  // document is being corrected moves only the document's version, which is taken over silently.
  const retarget = next => {
    const moved = next.confirmed_version !== target.confirmed_version || next.digest !== target.digest;
    const changed = moved || target.version !== next.version;
    target = next;
    if (changed) bindDraft();
    describe();
    if (moved) {notice.hidden = false; notice.textContent = DOCUMENT_VERSION_MOVED;}
    return moved;
  };
  // After a save, and after a refusal: the confirmed version is read again and the controls come back.
  // The focus moves to the list, where the record just made now stands; when another version became the target, it
  // stays on the notice that says so, next to the form to check again.
  const action = recordActions("提供の記録", async () => {
    onChanged?.();
    const moved = retarget(await readVersion());
    action.controls.disabled = false;
    await root.refresh({focus: !moved});
    if (moved) notice.focus();
  });
  const method = el("select", null, "", {name: "method"});
  for (const [code, text] of [["", "方法を選ぶ"], ...Object.entries(data.methods)]) method.append(el("option", text, "", {value: code}));
  const date = el("input", null, "", {type: "date", name: "provided_on", max: siteToday(), value: siteToday()});
  const note = el("textarea", null, "", {name: "note", rows: 2, maxLength: data.note_limit});
  describe();
  action.controls.append(about, notice,
    el("div", null, "output-filters", reviewField("方法（必須）", method), reviewField("渡した日（必須）", date)),
    reviewField(`メモ（任意・${data.note_limit}字まで）`, note, "病状や薬の名前は書かないでください。"),
    el("button", "記録内容を確認", "button button-primary", {type: "submit"}));
  form.append(issues.summary, action.box);
  const reset = guardForm(form, "提供の記録");
  bindDraft();
  // A recorded provision empties the form, so the same handing over is not recorded twice by accident.
  const cleared = () => {
    notice.hidden = true;
    notice.textContent = "";
    method.value = "";
    note.value = "";
    date.value = siteToday();
    reset();
  };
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
    return action.submit(async () => {
      if (retarget(await readVersion())) return {notice: "提供の記録はまだ保存していません。"};
      const sent = target;
      return {op: "document.provided",
        onDenied: error => onReadError?.(error, false),
        body: {id: record.document_id, confirmed_version: sent.confirmed_version, expected_version: sent.version, values},
        review: {title: !notice.hidden ? `新しい確定 第${sent.confirmed_version}版の提供として記録しますか` : "提供したことを記録しますか",
          fields: [...documentFacts(sent), ["方法", data.methods[values.method]],
          ["渡した日", longDay(values.provided_on)], ["メモ", values.note || "なし"]],
        description: "記録は上書きできません。誤って記録したときは、一覧から打ち消せます。", accept: "提供を記録"},
        failure: error => {
          const text = documentDeliveryProblem(error);
          if (["provision_before_visit", "provision_date_unknown"].includes(error.code) &&
              error.fields?.includes("provided_on")) issues.show([{input: date, text: provisionDateErrorText(error) || text}]);
          return text;
        },
        clearDraft: cleared, saved: "提供したことを記録しました。",
        staleAction: "確定版の表示を更新する",
        staleNotice: "今回は記録を追加していません。「確定版の表示を更新する」を押してください。入力は残ります。"};
    }, {guard: patientWriteGuard(record.patient_id)});
  };
  root.append(form);
  root.retarget = retarget;
  return root;
}

// The earlier confirmed versions (api/hc/document-versions), each opened on demand (document-version) to read its
// paper. Reading only: nothing is recorded, and printing and provisions stay with the latest version.
const DOCUMENT_EARLIER_NOTE = "前の版は見るだけです。印刷と提供の記録は、最新の確定版で行います。";
function documentEarlierVersions(record, {read = api} = {}) {
  const list = el("div", null, "document-earlier-items");
  const box = el("section", null, "document-earlier", {"aria-label": "前の版"}, el("h5", "前の版"),
    el("p", DOCUMENT_EARLIER_NOTE, "hc-quiet"), list);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const valid = () => box.isConnected && hc.patient === record.patient_id;
  async function refresh() {
    const {current} = reads.begin(valid);
    list.replaceChildren(el("p", "前の版を読み込んでいます…", "hc-quiet", {role: "status"}));
    let versions;
    try {
      ({versions} = await read("hc/document-versions", {id: record.document_id}));
      if (!current()) return;
      if (!Array.isArray(versions) || versions.some(item => !Number.isSafeInteger(item?.confirmed_version))) {
        throw new Error("前の版を照合できませんでした。");
      }
    } catch (error) {
      if (current()) list.replaceChildren(readProblem("前の版を読み込めませんでした。", error, () => refresh()));
      return;
    }
    const earlier = versions.filter(item => item.current !== true).sort((a, b) => b.confirmed_version - a.confirmed_version);
    list.replaceChildren(...(earlier.length ? earlier.map(item => documentEarlierVersion(record, item, read)) :
      [el("p", "前の版はありません。", "hc-quiet")]));
  }
  refresh();
  return box;
}
function documentEarlierVersion(record, item, read) {
  const number = item.confirmed_version;
  const sheet = el("details", null, "document-earlier-version",
    el("summary", `第${number}版（${fmt(item.confirmed_at, {year: "numeric", month: "long", day: "numeric"})} 確定）を見る`));
  const body = el("div");
  sheet.append(body);
  let opened = false;
  const show = async () => {
    opened = true;
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {record: version} = await read("hc/document-version", {id: record.document_id, confirmed_version: number});
      if (!sheet.isConnected || hc.patient !== record.patient_id) return;
      if (!documentVersionOf(record, version) || version.confirmed_version !== number) {
        throw new Error("前の版を照合できませんでした。");
      }
      body.replaceChildren(documentPaper(version));
    } catch (error) {
      opened = false;
      if (sheet.isConnected) body.replaceChildren(readProblem("この版を読み込めませんでした。", error, show));
    }
  };
  // Read once, the first time it is opened.
  sheet.addEventListener("toggle", () => sheet.open && !opened ? show() : undefined);
  return sheet;
}

// What a confirmed document offers below the editor: printing its latest confirmed version, the provisions, and the
// earlier versions to read once there is more than one.
function documentDelivery(record, {kept, onChanged, onReadError, onProvisionsLoaded = null} = {}) {
  const writable = canWriteNonclinical();
  const label = writable ? "出力と提供" : "確定版と提供の記録";
  const read = documentDeliveryReader(api, onReadError);
  const current = writable ? documentPrint(record, {closed: onChanged, onReadError}) :
    record.confirmed && documentEarlierVersion(record, record.confirmed, read);
  return el("section", null, "document-delivery", {"aria-label": label}, el("h4", label),
    current, documentProvisions(record, {kept, onChanged, onReadError, onProvisionsLoaded}),
    ...(record.confirmed_version > 1 ? [documentEarlierVersions(record, {read})] : []));
}
