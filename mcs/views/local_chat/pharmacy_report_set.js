"use strict";
// ---------- The reports of one visit as a set: draft → confirm → output → provision, the recipients in one row ----------
// The stage of each document comes from the same read the monthly output uses (hc/pharmacy/report-status); a draft's
// stop reasons from the document itself. Each confirm and each provision is its own transaction, sent one after the
// other: a refusal keeps what was done, and a lost answer stops the run until the set is read again.
const VISIT_REPORT_SET_STAGES = {draft: "下書き", correcting: "訂正中"};
// Events of this edition remain while no provision stands: every one of them was reversed.
const visitReportSetReversed = row => row.status === "confirmed" && !row.provided_on && !row.recorded_provided_on &&
  row.provision_events > 0;
function visitReportSetStage(row) {
  if (row.status !== "confirmed") return VISIT_REPORT_SET_STAGES[row.status] || "状態を確認できない";
  if (row.provided_on) return `提供した（${row.provided_on}）`;
  if (row.recorded_provided_on) return `提供日の確認が必要（${row.recorded_provided_on}）`;
  if (visitReportSetReversed(row)) return "提供の記録は打ち消し済み";
  return row.confirmed_version > 0 && row.output_version === row.confirmed_version ? "出力した" : "確定済み";
}
// What the ledger still lacks for a confirmed edition. A reversed provision was recorded, so only the output can be missing.
const VISIT_REPORT_SET_OUTPUT = {output: "", previous_output: "訂正後の版の出力の記録が見つかりません",
  unrecorded: "出力の記録が見つかりません"};
function visitReportSetNotices(row) {
  const text = visitReportSetReversed(row) ? VISIT_REPORT_SET_OUTPUT[row.state] ?? row.message : row.message;
  return text ? [text] : [];
}
function visitReportSetName(row) {
  const name = row.recipient || (row.organization_id ? `事業所ID ${row.organization_id}` : "宛先の名称未入力");
  const relations = documentKinds["pharmacy.visit_report"].relations;
  return `${relations[row.recipient_kind] || "宛先"}　${name}`;
}
// Why a draft cannot be confirmed yet, in the editor's words.
function visitReportSetReasons(row, record) {
  if (!record) return row.message ? [row.message] : [];
  const reasons = (record.problems || []).map(code => DOCUMENT_PROBLEMS[code] || documentNotices(record) || code);
  if (record.missing?.length) {
    const finding = documentKinds["pharmacy.visit_report"].missingRule(record);
    if (finding) reasons.push(finding.reason);
    if (!finding || record.missing.length > 1) reasons.push(`未記入の必須項目が${record.missing.length}か所あります。`);
  }
  if (!record.generated) reasons.push("まだ記録から作っていません。");
  return [...new Set(reasons)];
}

// What the shared check found in a draft, shown before its paper: one press for several papers must not pass it unseen.
const visitReportSetIssues = (record, check) => check.issues.length || check.notices.length || check.unread_dates ? [el("section", null, "document-checks",
  {"aria-label": `${visitReportRunName(record)}の照合の指摘`}, el("h5", `${visitReportRunName(record)}：` +
    (check.issues.length ? `照合の指摘 ${check.issues.length}件` : "照合の注意")),
  ...documentReview.details(record, check))] : [];

function refreshVisitReportHistory(id) {
  for (const editor of documentEditors(id)) editor.querySelector(".document-provisions")?.refresh();
}

function visitReportSet({patientId, visitId, visitDate, visitCreatedAt, changed = () => {}, openReport = null, onDenied = null}) {
  const box = el("section", null, "visit-report-set", {"aria-label": "この訪問の報告書"}, el("h4", "この訪問の報告書"));
  const status = el("div", "", "hc-quiet", {role: "status"});
  const list = el("ul", null, "visit-report-set-list");
  const tools = el("div", null, "visit-report-set-tools");
  const message = el("div", null, "record-result", {role: "status", tabIndex: -1});
  box.append(status, list, tools, message);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const view = hc.view;
  let revoked = false;
  const valid = () => !revoked && box.isConnected && hc.view === view && hc.patient === patientId && scopeAllowsPatient(patientId);
  function onReadError(error, reading = true) {
    if (!valid() || !(reading ? pharmacyReferenceDenied(error) : reportWriteDenied(error))) return false;
    revoked = true;
    reads.cancel();
    for (const editor of editingControls(box)) trackEditor(editor, false);
    box.replaceChildren(readProblem("報告書を表示できません。患者と閲覧範囲を確認してください。"));
    if (onDenied) onDenied(error);
    else if (hc.page?.contains(box)) invalidatePatient();
    return true;
  }
  // A failed request must not hide a later denial for a different recipient in the same batch.
  function readEach(targets, current, read) {
    return Promise.all(targets.map(async target => {
      try {return await read(target);}
      catch (error) {
        if (current()) onReadError(error);
        throw error;
      }
    }));
  }
  let busy = false, deferred = false, uncertain = null, drawn = "", ready = [];
  const available = () => valid() && !busy && !tools.hidden && !uncertain;
  const canConfirmHere = current => valid() && current() && rxProfession() && canConfirmClinical();
  const printing = {};
  let print = null;
  // A provision can replace the button before or after a scope review interrupts confirmation.
  // Match only the papers to be confirmed, including a changed heading at the same revision.
  let confirmButton = null, retry = null;
  const retryKey = targets => JSON.stringify(targets.map(({row, record}) =>
    [row.document_id, row.version, row.status, record.version, record.status, record.digest]));
  function syncRetry(next = retry) {
    if (!next && !retry) return;
    if (next && (!canConfirmHere(next.current) || !hc.page?.contains(box) || !confirmButton?.isConnected ||
        ready.some(({record}) => !record.digest) || next.key !== retryKey(ready))) next = null;
    if (!next || tools.hidden) {
      retry?.note.remove();
      confirmButton?.removeAttribute("aria-describedby");
    } else if (confirmButton.nextElementSibling !== next.note) {
      confirmButton.after(next.note);
      confirmButton.setAttribute("aria-describedby", next.note.id);
    }
    retry = next;
  }
  function showTools(show) {
    tools.hidden = !show;
    syncRetry();
  }
  function lock(value) {
    busy = value;
    tools.inert = value;
    if (!busy) resume();
  }
  function unknown(documentId, op) {
    reads.cancel();
    uncertain = {documentId, op};
    showTools(false);
    const item = [...list.children].find(node => node.dataset.documentId === String(documentId));
    if (!item) return;
    const provided = op === "document.provided";
    item.showStage(provided ? "提供の記録は結果不明" : "確定は結果不明");
    if (provided) item.append(...provisionHistory(documentId, item));
  }
  // What the ledger already holds for the unanswered recipient. It only reads: nothing is sent again from here.
  function provisionHistory(documentId, item) {
    const holder = el("div", null, "visit-report-history", {role: "group", tabIndex: -1, "aria-label": "提供の記録"});
    const scope = careScopeGuard(), name = item.querySelector("strong").textContent;
    const current = () => valid() && scope() && holder.isConnected;
    const load = async () => {
      if (!current() || open.disabled) return;
      open.disabled = true;
      holder.replaceChildren(el("p", "提供の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
      try {
        const data = await api("hc/document-provisions", {id: documentId});
        if (!current()) return;
        if (!Array.isArray(data?.provisions) || !data.methods || typeof data.methods !== "object" ||
            data.provisions.some(row => row.document_id !== documentId)) throw new Error("提供の記録を照合できませんでした。");
        holder.replaceChildren(data.provisions.length ? el("ul", null, "document-provision-list", data.provisions.map(row =>
          el("li", [row.provided_on, data.methods[row.method] || row.method, `確定 第${row.confirmed_version}版`,
            row.reverses != null ? "打ち消しの記録" : row.reversed ? "打ち消し済み" : ""].filter(Boolean).join(" ・ ")))) :
          el("p", "提供の記録は見つかりません。「画面を更新する」で最新の状態を確かめてから続けてください。", "hc-quiet"));
        holder.focus();
      } catch (error) {
        if (!current() || onReadError(error)) return;
        holder.replaceChildren(readProblem("提供の記録を読み込めませんでした。", error, load));
      } finally {open.disabled = false;}
    };
    const open = el("button", "提供の記録を確かめる", "text-button", {type: "button",
      "aria-label": `${name}の提供の記録を確かめる`, onclick: load});
    return [open, holder];
  }
  const provisions = visitReportProvisions({patientId, refresh, changed, valid, message, available, lock, unknown, onReadError});
  const matches = (record, row) => record?.document_id === row.document_id && record.patient_id === patientId &&
    documentMatches(record, {visitId, kind: "pharmacy.visit_report", recipient: {
      relation: row.recipient_kind, organization_id: row.organization_id, contact_id: row.contact_id}});
  box.classList.add("actor-restricted");
  box.refreshActor = () => {
    showTools(false);
    return refresh();
  };

  async function refresh(update = null) {
    if (revoked) return;
    deferred = false;
    const scope = careScopeGuard();
    const {current, signal} = reads.begin(() => valid() && scope());
    status.replaceChildren("報告書の状態を読み込んでいます…");
    let rows, drafts;
    try {
      const answer = await api("hc/pharmacy/report-status",
        {from: visitDate, to: visitDate, scope: "all", patient_id: patientId, visit_id: visitId}, {signal});
      if (!current()) return;
      if (answer?.from !== visitDate || answer.to !== visitDate || !Array.isArray(answer.items)) {
        throw new Error("報告書の状態を照合できませんでした。");
      }
      rows = answer.items.filter(row => row.visit_id === visitId && row.patient_id === patientId &&
        (row.document_id || row.report_id));
      if (visitCreatedAt != null && rows.some(row => row.visit_created_at !== visitCreatedAt)) {
        throw new Error("対象の訪問が変わりました。報告書の一覧を更新してください。");
      }
      const open = rows.filter(row => row.document_id && row.status !== "confirmed");
      const records = await readEach(open, current, async row => {
        // Share only this operation's read-back, and only for the revision the list just returned.
        if (row.document_id === update?.documentId) {
          const record = await update.reading;
          if (!current()) return;
          if (matches(record, row) && record.version === row.version && record.status === row.status) return record;
        }
        return (await api("hc/document", {id: row.document_id}, {signal}))?.record;
      });
      if (!current()) return;
      drafts = new Map(open.map((row, index) => [row.document_id, records[index]]));
      if (open.some(row => !matches(drafts.get(row.document_id), row))) {
        throw new Error("下書きを照合できませんでした。");
      }
    } catch (error) {
      if (current()) {
        if (onReadError(error)) return;
        showTools(false);
        box.hidden = false;
        list.replaceChildren();
        status.replaceChildren(readProblem("報告書の状態を読み込めませんでした。", error, uncertain ? null : refresh));
      }
      return;
    }
    draw(rows, drafts);
    showTools(true);
    if (uncertain) {
      const {documentId, op} = uncertain;
      if (op === "document.confirm") {
        const row = rows.find(item => item.document_id === documentId);
        if (row?.status === "confirmed") refreshDocumentConfirmation(row);
      } else refreshVisitReportHistory(documentId);
      uncertain = null;
      changed();
      message.replaceChildren("更新しました。宛先ごとの結果を確かめてから続けてください。");
      message.focus();
    }
  }

  function draw(rows, drafts) {
    const current = rows.filter(row => row.document_id);
    // The visit may include immutable reports. Their identifiers are independent of document identifiers.
    box.hidden = !rows.length;
    status.replaceChildren();
    list.replaceChildren(...rows.map(row => {
      if (!row.document_id) {
        const open = el("button", "報告を開く", "text-button", {type: "button", "aria-label": `報告 ${row.report_id} を開く`});
        open.onclick = () => {
          if (!valid() || !open.isConnected) return;
          if (openReport) {
            if (!openReport(row.report_id)) message.textContent = "報告を照合できません。報告書の一覧を更新してください。";
            return;
          }
          return openRegisterSearchHit({source: "reports", patient_id: patientId, report_id: row.report_id}, "reports",
            {caption: "この訪問の報告", workTarget: {patient: patientId, visit: visitId}});
        };
        return el("li", null, "visit-report-set-row", el("strong", `${visitReportSetName(row)}　旧い様式 ・ 報告 ${row.report_id}`),
          el("span", visitReportSetStage(row)), open);
      }
      const record = drafts.get(row.document_id);
      const version = row.confirmed_version > 0 ?
        `${row.status === "correcting" ? "前の確定" : "確定"} 第${row.confirmed_version}版` : "未確定";
      const reasons = row.status === "confirmed" ? visitReportSetNotices(row) : visitReportSetReasons(row, record);
      const stage = el("span");
      const showStage = text => {stage.textContent = `${text} ・ ${version} ・ 文書 ${row.document_id}`;};
      showStage(visitReportSetStage(row));
      const item = el("li", null, "visit-report-set-row", {"data-document-id": String(row.document_id)},
        el("strong", visitReportSetName(row)), stage,
        ...(row.report_copied_on ? [el("p", "この版を薬歴へ写した記録 " + row.report_copied_on, "hc-quiet")] : []),
        ...reasons.map(text => el("p", text, "hc-caution")));
      item.showStage = showStage;
      // #1981 確定を止めている文書は、その理由の行から直接開いて直し、閉じれば同じ訪問の宛先一覧へ戻る。
      if (reasons.length && row.status !== "confirmed") {
        const opener = el("button", "開いて直す", "text-button", {type: "button",
          "aria-label": `${visitReportSetName(row)}を開いて直す`, "aria-expanded": "false"});
        const holder = el("div", null, "visit-report-paper");
        holder.dataset.editingDocument = String(row.document_id);
        opener.onclick = () => {
          if (!valid() || !opener.isConnected) return;
          if (!holder.firstChild) {
            holder.append(documentEditor(row.document_id, {patientId, visitId,
              kind: "pharmacy.visit_report",
              // 宛先は表示名ではなく区分とIDの組で照合する（このファイルの検査と同じ形）。
              recipient: {relation: row.recipient_kind, organization_id: row.organization_id, contact_id: row.contact_id},
              onChanged: () => {drawn = ""; refresh();}}));
            opener.textContent = "閉じて一覧へ戻る";
            opener.setAttribute("aria-expanded", "true");
            holder.querySelector("input, textarea, select, button")?.focus?.();
            return;
          }
          leaveEditors(holder, () => {
            holder.replaceChildren();
            opener.textContent = "開いて直す";
            opener.setAttribute("aria-expanded", "false");
            opener.focus();
          });
        };
        item.append(opener, holder);
      }
      return item;
    }));
    // The tools are drawn again only when a document moved: the focus and a provision being typed stay otherwise.
    const open = current.filter(row => row.status !== "confirmed");
    ready = open.filter(row => !visitReportSetReasons(row, drafts.get(row.document_id)).length)
      .map(row => ({row, record: drafts.get(row.document_id)}));
    const confirmed = current.filter(row => row.status === "confirmed" && row.confirmed_version > 0 && row.digest);
    provisions.update(confirmed);
    const state = JSON.stringify([hc.actor, hc.meta.write_level, hc.readOnly, current.map(row => [row.document_id, row.status, row.version, row.confirmed_version,
      row.digest, row.provided_on, row.recorded_provided_on, row.provided_date_state, visitReportSetReasons(row, drafts.get(row.document_id))])]);
    if (state === drawn) return;
    drawn = state;
    confirmButton?.removeAttribute("aria-describedby");
    confirmButton = null;
    // Refresh confirmation and provision independently of the button that owns the print preview.
    for (const child of [...tools.children]) if (child !== print && child !== provisions) child.remove();
    updateDocumentBundle(printing, confirmed, () => {
      const focused = print?.contains(document.activeElement);
      print?.remove();
      print = null;
      if (!confirmed.length || !canWriteNonclinical()) {
        provisions.remove();
        return;
      }
      const scope = careScopeGuard();
      const action = documentBundlePrint(confirmed, {choice: printing, load: () => {drawn = ""; return refresh();},
        closed: () => box.follow(), onReadError: (error, reading) => action.isConnected && scope() && onReadError(error, reading)});
      print = action;
      if (provisions.parentNode !== tools) tools.append(provisions);
      provisions.before(print);
      if (focused) print.querySelector("button")?.focus({preventScroll: true});
    });
    if (!current.length) return;
    if (!canWriteNonclinical()) {
      tools.append(el("p", "この起動方法では閲覧だけができます。", "hc-quiet"));
      return;
    }
    if (open.length) {
      const actions = [];
      if (!rxProfession()) actions.push(el("p", "確定は薬剤師が行います。", "hc-quiet"));
      else if (!canConfirmClinical()) actions.push(el("p", "この起動方法では確定できません。サインインしてから確定してください。", "hc-quiet"));
      else if (ready.length) {
        const confirm = el("button", `確定前に確認（${ready.length}通）`, "button button-primary", {type: "button"});
        confirmButton = confirm;
        confirm.onclick = () => confirmAll(ready, confirm).catch(fail);
        actions.push(confirm);
      }
      if (ready.length < open.length) actions.push(el("p", "止まっている文書は、1件ずつ開いて直してください。", "hc-quiet"));
      tools.prepend(...actions);
    }
  }

  // One review shows every paper one after another; the pharmacist's one press confirms them in order.
  async function confirmAll(targets, trigger) {
    if (!available() || !trigger.isConnected || !rxProfession() || !canConfirmClinical()) return;
    syncRetry(null);
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const current = patientWriteGuard(patientId);
    if (!current()) {message.textContent = WRITE_GUARD_MOVED; return;}
    // The editor keeps its dirty guard until the save succeeds, including while it waits for the answer.
    const editing = () => {
      for (const {row} of targets) {
        const reason = documentConfirmationBlock(row.document_id, `${visitReportSetName(row)}の書面`);
        if (reason) {message.textContent = reason; message.focus(); return true;}
      }
      return false;
    };
    if (editing()) return;
    lock(true);
    const here = () => canConfirmHere(current);
    try {
      message.replaceChildren("最新の文書を確認しています…");
      let fresh;
      try {
        fresh = await readEach(targets, current, async ({row}) => (await api("hc/document", {id: row.document_id}))?.record);
      } catch {
        if (here()) message.textContent = "最新の文書を確認できませんでした。確定していません。";
        return;
      }
      if (!here()) return;
      if (fresh.some((record, index) => !matches(record, targets[index].row) ||
          record.version !== targets[index].record.version || record.digest !== targets[index].record.digest ||
          record.status !== targets[index].record.status || visitReportSetReasons(targets[index].row, record).length)) {
        message.textContent = "表示の後に文書が変わりました。最新の内容を確かめてからもう一度押してください。";
        await refresh();
        return;
      }
      let checks;
      try {
        checks = await readEach(fresh, current, record => documentReview.readCheck(record, api, {expected_version: record.version}));
      } catch {
        if (here()) message.textContent = "下書きの照合結果を読み込めませんでした。確定していません。";
        return;
      }
      if (!here() || editing()) return;
      message.textContent = "";
      if (scopeLeavePending(box)) {
        const note = el("div", "確定していません。もう一度押してください。", "state-note",
          {role: "status", id: `visit-report-confirm-${++recordControlId}`});
        syncRetry({current, key: retryKey(targets), note});
        return;
      }
      const confirmations = new Map(fresh.map(record => [record, documentConfirmation(record)]));
      const choice = await reviewAction({title: `${fresh.length}通をこの内容で確定しますか`, owner: box,
        fields: fresh.map((record, index) => [visitReportRunName(record), [documentPaperTitle(record), `文書 ${record.document_id}`,
          checks[index].issues.length && `照合の指摘 ${checks[index].issues.length}件`].filter(Boolean).join(" ・ ")]),
        controls: fresh.flatMap((record, index) => [...visitReportSetIssues(record, checks[index]),
          ...confirmations.get(record).controls]),
        description: "宛先ごとに順に確定します。途中で断られた文書があっても、確定できた文書はそのままです。確定した版は変えられません。直すときは「訂正する」で次の版を作ります。",
        accept: `${fresh.length}通を確定する`});
      if (!here()) {if (box.isConnected) message.textContent = WRITE_GUARD_MOVED; return;}
      if (!choice) {trigger.focus(); return;}
      if (editing()) return;
      const release = holdDocumentConfirmations(fresh);
      const outcome = await visitReportRun(fresh, record => ["document.confirm",
        confirmations.get(record).body,
        data => data?.record?.document_id === record.document_id && data.record.status === "confirmed"],
      {message, here, unknown, onReadError, action: "確定", progress: "確定しています", done: "確定しました",
        skip: record => documentHasEdits(record.document_id) && "未保存の入力があるため、確定していません",
        detached: target => {
          if (current() && hc.view === view) changed({documentId: target.document_id, uncertain: true});
        },
        recorded: refreshDocumentConfirmation}).finally(release);
      if (!outcome) return;
      changed();
      await refresh();
      message.focus();
    } finally {lock(false);}
  }
  box.refresh = refresh;
  // Individual operations can finish while a provision is being typed. Coalesce them until the input is clean.
  function resume(update) {
    if (deferred && available() && !hasEditors(box)) refresh(update);
  }
  box.follow = update => {deferred = true; resume(update);};
  box.addEventListener("input", resume);
  box.addEventListener("change", resume);
  refresh();
  return box;
}

// A document-specific refusal leaves the next recipient eligible. Lost read access retires the whole set.
// An unknown result stops the run until the operator checks which writes succeeded.
const visitReportRunName = target => target.name || (target.header?.recipient ? documentRecipientText(target.header.recipient) : "") ||
  `文書 ${target.document_id}`;
async function visitReportRun(targets, request, {message, here, action, progress, done, unknown, recorded, skip, detached, onReadError,
    fieldProblem}) {
  const lines = el("ul", null, "visit-report-run");
  let completed = 0;
  message.replaceChildren(el("p", `${progress}…`), lines);
  for (const [index, target] of targets.entries()) {
    const name = visitReportRunName(target);
    const reason = skip?.(target);
    if (reason) {
      lines.append(el("li", `${name}：${reason}`, "hc-caution"));
      continue;
    }
    message.firstChild.textContent = `${progress}（${index + 1}/${targets.length}通）…`;
    const [op, body, verify] = request(target);
    // Even without edits, closing the results or leaving the page stops the rest of this run.
    const label = op === "document.confirm" ? "報告書の確定" : "報告書の提供記録";
    const warning = index + 1 < targets.length ? "（画面を離れると、未送信の分は処理しません）" : "";
    message.setAttribute("aria-busy", "true");
    trackEditor(message, true, label + warning);
    let error;
    try {await hcPost(op, body, {quiet: true, verify});}
    catch (failure) {error = failure || {code: "outcome_unknown"};}
    try {
      if (!await editorCanContinue(message)) {
        if (!error || error.code === "outcome_unknown") detached?.(target);
        return null;
      }
      if (!here()) return null;
      if (!error) {
        recorded?.(target);
        completed++;
        lines.append(el("li", `${name}：${done}`));
        continue;
      }
      if (onReadError(error, false)) return null;
      if (error.code === "outcome_unknown" || error.code === "screen_changed") {
        const uncertain = error.code === "outcome_unknown";
        if (uncertain) unknown(target.document_id, op);
        const result = uncertain ? `${action}の結果を確認できません` : screenChanged;
        lines.append(el("li", `${name}：${result}`, "hc-caution"));
        for (const rest of targets.slice(index + 1)) {
          lines.append(el("li", `${visitReportRunName(rest)}：${action}の操作はまだ行っていません`, "hc-quiet"));
        }
        // A definite refusal leaves earlier receipts valid. Refresh those stages without sending the rest.
        if (!uncertain && completed) break;
        message.firstChild.textContent = uncertain ?
          "途中で応答が届きませんでした。続ける前に、画面を更新して結果を確かめてください。" : `${action}は行われませんでした。`;
        if (uncertain) message.append(el("button", "画面を更新する", "text-button",
          {type: "button", onclick: () => message.closest(".visit-report-set")?.refresh()}));
        message.focus();
        return null;
      }
      fieldProblem?.(target, error);
      lines.append(el("li", `${name}：できませんでした（${documentProblem(error)}）`, "hc-caution"));
    } finally {
      trackEditor(message, false);
      message.removeAttribute("aria-busy");
    }
  }
  if (completed === targets.length) {
    lines.dataset.tone = "done";
    message.firstChild.textContent = `${targets.length}通の${action}が完了しました。`;
  } else if (completed) {
    message.firstChild.textContent = `${targets.length}通中${completed}通の${action}が完了しました。残り${targets.length - completed}通の理由を確認してください。`;
  } else {
    message.firstChild.textContent = `${targets.length}通の${action}ができませんでした。宛先ごとの理由を確認してください。`;
  }
  return lines;
}

// The provision of each confirmed document, recorded with its own method and day: nothing is carried over from one
// recipient to another, and one press records them in order. Recording is a fact; nothing is sent.
// The results go to the set's own message, which stays when the set is read again afterwards.
function visitReportProvisions({patientId, refresh, changed, valid, message, available, lock, unknown, onReadError}) {
  const root = el("details", null, "document-provision-sheet", el("summary", "提供したことをまとめて記録"));
  const form = el("form", null, "document-provision-form", {noValidate: true});
  const problems = formProblems(form);
  root.append(form);
  let rows = [], entries = [], methods = null, loading = false;
  root.update = next => {
    rows = next;
    if (methods) draw();
  };
  root.ontoggle = async () => {
    if (!root.open || methods || loading || !rows.length) return;
    loading = true;
    const scope = careScopeGuard();
    form.replaceChildren(el("p", "提供の方法を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("hc/document-provisions", {id: rows[0].document_id});
      if (!valid()) return;
      if (!scope()) throw new Error("操作者が変わりました。提供の方法を更新してください。");
      if (!data?.methods || typeof data.methods !== "object") throw new Error("提供の方法を照合できませんでした。");
      methods = data.methods;
    } catch (error) {
      if (valid() && root.isConnected && scope() && onReadError(error)) return;
      if (valid()) form.replaceChildren(readProblem("提供の方法を読み込めませんでした。", scope() ? error : null, () => root.ontoggle()));
      return;
    } finally {loading = false;}
    draw();
  };
  function draw() {
    const today = siteToday();
    const next = rows.map((row, index) => {
      // Keep the controls themselves, including an incomplete date and their original dirty baseline.
      const kept = entries.find(entry => entry.row.document_id === row.document_id &&
        entry.row.confirmed_version === row.confirmed_version);
      if (kept && (kept.row.provided_on === row.provided_on || hasEditors(kept.set))) {
        kept.row = row;
        kept.legend.textContent = visitReportSetName(row);
        kept.notice.textContent = notice(row);
        kept.notice.hidden = !row.provided_on && !row.recorded_provided_on;
        return kept;
      }
      const pick = el("input", null, "", {type: "checkbox", name: "provide", checked: !row.provided_on});
      const method = el("select", null, "", {name: "method"});
      for (const [code, text] of [["", "方法を選ぶ"], ...Object.entries(methods)]) method.append(el("option", text, "", {value: code}));
      const date = el("input", null, "", {type: "date", name: "provided_on", max: today, value: today});
      const id = `visit-report-provide-${index}-${++recordControlId}`;
      pick.id = id;
      const legend = el("legend", visitReportSetName(row));
      const info = el("p", notice(row), "hc-quiet", {hidden: !row.provided_on && !row.recorded_provided_on});
      const set = el("fieldset", null, "hc-group", legend,
        el("label", null, "hc-field hc-check", {htmlFor: id}, pick, el("span", `確定 第${row.confirmed_version}版の提供を記録する`)),
        info,
        el("div", null, "output-filters", reviewField("方法（必須）", method), reviewField("渡した日（必須）", date)));
      const reset = guardForm(set, "提供の記録");
      bindEditorDraft(set, ["visitReportProvision", patientId, row.document_id, row.version, row.confirmed_version, row.digest, row.provided_on ?? null]);
      return {row, pick, method, date, set, legend, notice: info, reset};
    });
    if (entries.length === next.length && next.every((entry, index) => entry === entries[index])) return;
    for (const entry of entries) if (!next.includes(entry)) entry.reset();
    entries = next;
    problems.show([]);
    form.replaceChildren(problems.summary, el("p", "宛先ごとに、実際に渡した方法と日付を選びます。送信は行いません。", "hc-quiet"),
      ...entries.map(entry => entry.set), el("button", "記録内容を確認", "button button-primary", {type: "submit"}));
  }
  function notice(row) {
    if (row.provided_on) return `提供の記録があります（${row.provided_on}）。同じ日・方法の記録は重ねません。`;
    if (row.recorded_provided_on) return `提供の記録があります（${row.recorded_provided_on}）が、日付の確認が必要です。`;
    return "";
  }
  form.onsubmit = event => {event.preventDefault(); return submit().catch(fail);};
  async function submit() {
    if (!available() || !root.isConnected || !entries.length) return;
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const chosen = entries.filter(entry => entry.pick.checked);
    const today = siteToday(), issues = [];
    if (!chosen.length) issues.push({input: entries[0].pick, text: "記録する宛先を1つ以上選んでください。"});
    for (const entry of chosen) {
      if (!Object.hasOwn(methods, entry.method.value)) issues.push({input: entry.method, text: "渡した方法を選んでください。"});
      entry.date.max = today;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(entry.date.value) || entry.date.value > today) {
        issues.push({input: entry.date, text: "渡した日を今日までの日付で選んでください。"});
      }
    }
    if (problems.show(issues)) return;
    const current = patientWriteGuard(patientId);
    const here = () => valid() && root.isConnected && current() && canWriteNonclinical();
    if (!here()) {message.textContent = WRITE_GUARD_MOVED; return;}
    lock(true);
    try {
      const choice = await reviewAction({title: `${chosen.length}通の提供を記録しますか`, owner: root,
        fields: chosen.map(entry => [visitReportSetName(entry.row),
          `${methods[entry.method.value]} ・ ${longDay(entry.date.value)} ・ 確定 第${entry.row.confirmed_version}版` +
          ` ・ 対象の訪問日 ${entry.row.provision_target_date ? longDay(entry.row.provision_target_date) : "確認できません"}`]),
        description: "宛先ごとに順に記録します。記録は上書きできません。誤って記録したときは、文書の提供の記録から打ち消せます。",
        accept: "提供を記録"});
      if (!here()) {if (root.isConnected) message.textContent = WRITE_GUARD_MOVED; return;}
      if (!choice) return;
      const targets = chosen.map(entry => ({...entry.row, entry, name: visitReportSetName(entry.row),
        values: {method: entry.method.value, provided_on: entry.date.value, note: ""}}));
      const recorded = ({entry, document_id}) => {
        entry.pick.checked = false;
        entry.method.value = "";
        entry.date.value = siteToday();
        entry.reset();
        refreshVisitReportHistory(document_id);
      };
      const outcome = await visitReportRun(targets, target => ["document.provided",
        {id: target.document_id, confirmed_version: target.confirmed_version, expected_version: target.version, values: target.values},
        data => data?.record?.document_id === target.document_id && data.record.confirmed_version === target.confirmed_version],
      {message, here, unknown, recorded, onReadError, action: "提供記録", progress: "提供を記録しています", done: "記録しました",
        fieldProblem: (target, error) => {
          const text = provisionDateErrorText(error);
          if (text && error.fields?.includes("provided_on")) problems.show([{input: target.entry.date, text}]);
        }});
      if (!outcome) return;
      changed();
      await refresh();
      message.focus();
    } finally {lock(false);}
  }
  return root;
}
