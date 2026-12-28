"use strict";
// A visit may have several addressees. Names on legacy letters never identify a print group.
function pharmacyReportOutputs(month, target = null) {
  const root = el("div", null, "report-outputs actor-restricted", {tabIndex: -1});
  const range = monthDates(month + "-01"), today = siteToday();
  const day = el("input", null, "", {type: "date", min: range.start, max: range.end, required: true,
    value: today.startsWith(month) ? today : range.start, "aria-label": "印刷する訪問日"});
  const monthly = el("button", "月の確認", "button", {type: "button"});
  const daily = el("button", "1日ぶんの印刷", "button", {type: "button"});
  const body = el("div"), status = el("p", "", "hc-quiet", {role: "status"});
  const scope = careScopeGuard(), view = hc.view;
  const valid = () => scope() && hc.view === view;
  let generation = 0, printing = false, savingDay = null, writable = canWriteNonclinical();
  const current = turn => turn === generation && valid() && root.isConnected;
  let showAll = false;
  if (target?.current() && target.month === month) {
    printing = Boolean(target.day);
    if (printing) day.value = target.day;
    showAll = target.showAll;
  } else target = null;
  // A return carries the date and filter, never the selected papers, their contents or the review.
  root.reportPlace = () => ({month, day: printing ? day.value : null, showAll});
  const sameRow = row => target && row.document_id === target.id && row.patient_id === target.patient &&
    row.visit_id === target.visit && row.organization_id === target.organization &&
    row.contact_id === target.contact && row.recipient_kind === target.relation;
  root.refreshActor = () => {
    if (!valid()) {generation++; root.replaceChildren();}
    else if (printing && writable !== canWriteNonclinical()) return load();
  };
  root.append(el("div", null, "output-filters", monthly, daily, day),
    el("p", "月の確認では、訪問日の保険と訪問の種類から、報告書が見つからない宛先も示します。", "hc-quiet"), status, body);

  function instructionAlert(row) {
    const rep = row.instruction_changes?.report || row.instruction_changes;
    const items = Array.isArray(rep?.items) ? rep.items : [];
    const blocked = Array.isArray(row.blocked_reasons) ? row.blocked_reasons
      : Array.isArray(row.instruction_changes?.unconfirmed_items) ? row.instruction_changes.unconfirmed_items : [];
    if (!items.length && !blocked.length) return null;
    const ul = el("ul", null, "rx-ix-changes-list",
      ...items.map(item => el("li", null, "",
        el("span", item.unconfirmed ? "未確認" : "変更あり", "chip chip-warn"),
        el("span", item.summary || `${item.label || item.kind}`))),
      ...blocked.map(item => el("li", null, "hc-caution",
        el("span", "確認待ち", "chip chip-warn"),
        el("span", typeof item === "string" ? item : (item.summary || `${item.label || item.kind || "追加指示"}：${item.reason || "要確認"}`)))));
    return el("div", null, "rx-report-instruction-changes",
      el("p", "追加指示の変更・未確認項目があります（過去版の記録は保持されます）。", "hc-caution"), ul);
  }

  function line(row) {
    if (row.check) {
      const {reason, missing} = row.check;
      const roles = missing.map(role => role === "physician" ? "主治医" : "ケアマネジャー").join("・");
      const note = roles ? `${roles}宛ての報告書が見つかりません。必要な宛先を確認してください。` :
        (reason === "emergency_visit" ? "緊急の訪問です。依頼した医師と報告先を確認してください。" :
          "訪問日の保険が未登録です。必要な宛先を確認してください。");
      const open = el("button", "訪問記録を開く", "text-button", {type: "button", onclick: () =>
        openRegisterSearchHit({source: "records", patient_id: row.patient_id, record_id: row.record_id}, "records")});
      return el("div", null, "month-visit",
        el("b", row.visit_date + "　" + row.patient_name + "（患者ID " + row.patient_id + "）"),
        el("p", note, "hc-caution"), open);
    }
    const copy = row.chart_copied == null ? "薬歴への写しを確認できません" :
      row.chart_copied ? "薬歴へ写した日 " + row.chart_copied_on : "薬歴への写しの印なし";
    const recipient = row.recipient || ({physician: "医師", caremanager: "ケアマネジャー"}[row.recipient_kind] || "宛先未定");
    const state = reportOutputState(row);
    const item = el("div", null, "month-visit",
      el("b", row.visit_date + "　" + row.patient_name + "（患者ID " + row.patient_id + "）"),
      el("div", (row.report_id ? "旧様式　" : "") + recipient),
      el("div", state, row.message ? "hc-caution" : "hc-quiet"), el("small", "訪問記録の要点　" + copy, "hc-quiet"));
    const ixAlert = instructionAlert(row);
    if (ixAlert) item.append(ixAlert);
    if (row.document_id || row.report_id) item.append(reportDocumentLink(row));
    return item;
  }

  function drawMonth(items, count) {
    // Keep guidance separate from the documents. A gap cannot borrow a sibling's print link or receipt.
    const review = items.flatMap(row => {
      if (!row.recipient_check) return [row];
      const {patient_id, patient_name, visit_id, visit_date, record_id} = row;
      const hint = {patient_id, patient_name, visit_id, visit_date, record_id, check: row.recipient_check};
      return row.document_id || row.report_id || !hint.check.missing.length ? [hint, row] : [hint];
    });
    const all = el("input", null, "", {type: "checkbox"});
    const list = el("div");
    all.checked = Boolean(target?.showAll);
    const draw = () => {
      showAll = all.checked;
      const rows = showAll ? review : review.filter(row => row.message || row.check);
      list.replaceChildren(outputList(rows, line, "記録が見つからない訪問はありません。", "行", target ? rows.findIndex(sameRow) : -1));
    };
    all.onchange = draw;
    const attention = new Set(review.filter(row => row.message || row.check).map(row => row.visit_id));
    status.textContent = "確認が必要な訪問 " + Math.max(count, attention.size) + "件";
    body.append(el("label", null, "hc-check", all, "出力・提供の記録がある報告も表示"), list);
    draw();
  }

  function drawDay(items, turn) {
    const groups = new Map(), other = [];
    for (const row of items) {
      if (!row.document_id || row.status !== "confirmed" || !row.organization_id || !row.digest) {
        other.push(row); continue;
      }
      const key = JSON.stringify([row.organization_id, row.contact_id, row.recipient]);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(row);
    }
    writable = canWriteNonclinical();
    status.textContent = !groups.size ? "まとめて印刷できる確定版が見つかりません。" :
      !writable ? "閲覧のみのため、印刷はできません。" : !hc.actor ? "印刷するには操作者を選んでください。" :
      "出力の記録がない確定版を選択しています。宛先ごとに印刷してください。";
    // A write-level change need not change the actor. Discard the old checks before any further output.
    const canPrint = () => {
      if (!current(turn)) return false;
      if (writable !== canWriteNonclinical()) {load(); return false;}
      return writable && Boolean(hc.actor);
    };
    // A day may include several patients. Stop all of its checks until the range is read again.
    let daySheet;
    const denied = (error, reading = true) => {
      if (!current(turn) || !(reading ? patientReadDenied(error) : reportWriteDenied(error))) return false;
      generation++;
      if (daySheet && hc.printSheet === daySheet) closePrintSheet();
      status.textContent = "";
      body.replaceChildren(readProblem("表示範囲を確認して、報告書の一覧を更新してください。", null, load));
      return true;
    };
    const showPaper = (title, trigger, records, digests) => {
      const sheet = documentPrintPreview(title, trigger, records, digests, denied);
      if (sheet) daySheet = sheet;
    };
    for (const rows of groups.values()) body.append(reportPrintGroup(rows, {canPrint, reload: showDay, setSaving, denied, showPaper}));
    if (other.length) body.append(el("h4", "まとめて印刷できない報告"),
      el("p", "下書き・訂正中は確定していないため印刷できません。旧様式は報告ごとに確認してください。", "hc-quiet"),
      outputList(other, line, "", "件", target ? other.findIndex(sameRow) : -1));
  }

  async function load() {
    if (generation) target = null;
    const turn = ++generation;
    body.replaceChildren();
    day.hidden = !printing;
    monthly.setAttribute("aria-pressed", String(!printing));
    daily.setAttribute("aria-pressed", String(printing));
    if (printing && (!day.value || day.value < range.start || day.value > range.end)) {
      status.textContent = "対象月の訪問日を選んでください。"; return;
    }
    const from = printing ? day.value : range.start, to = printing ? day.value : range.end;
    status.textContent = "報告書を確認しています…";
    try {
      const result = await api("hc/pharmacy/report-status", scopeParams({from, to}));
      if (!current(turn)) return;
      if (result.from !== from || result.to !== to || !Array.isArray(result.items) ||
          result.items.some(row => row.visit_date < from || row.visit_date > to || !scopeAllowsPatient(row.patient_id)))
        throw new Error("表示範囲を照合できませんでした。");
      if (!result.items.length) {
        status.textContent = hc.officeWide && hc.scope === "all" ? "この期間に確定した訪問記録はありません。" :
          "表示範囲内に確定した訪問記録はありません。範囲外の患者は含みません。";
      } else if (printing) drawDay(result.items, turn);
      else drawMonth(result.items, result.missing_visit_count);
      if (target?.current() && result.items.filter(sameRow).length === 1 && canFocusCareReturn()) {
        const links = body.querySelectorAll(`[data-report-document="${target.id}"]`);
        if (links.length === 1) focusReadingStart(links[0]);
      }
      target = null;
    } catch (error) {
      if (!current(turn)) return;
      status.textContent = "";
      body.replaceChildren(readProblem(error.code === "project_not_allowed" ? "表示範囲外です。" :
        "報告書の状態を読み込めませんでした。", error, load));
    }
  }
  // Only the final output write owns the panel. Checks may still be cancelled and access changes always take effect.
  function setSaving(busy) {
    if (busy && savingDay !== null) return false;
    savingDay = busy ? day.value : null;
    // The month picker and other output tabs are outside this panel. Use their existing leave guard.
    if (busy) root.setAttribute("aria-busy", "true");
    else root.removeAttribute("aria-busy");
    trackEditor(root, busy, "報告書の一括印刷");
    monthly.disabled = daily.disabled = day.disabled = busy;
    for (const group of body.querySelectorAll(".report-group")) group.disabled = busy;
    return true;
  }
  function show(mode) {
    if (savingDay !== null) {day.value = savingDay; return;}
    printing = mode;
    return load();
  }
  function showDay() {return show(true);}
  monthly.onclick = () => show(false);
  daily.onclick = day.onchange = showDay;
  load();
  return root;
}

function reportOutputState(row) {
  const printed = row.document_id && row.confirmed_version > 0 && row.confirmed_version === row.output_version;
  return [printed && "出力の記録あり", row.provided_on && "提供の記録 " + row.provided_on,
    row.report_copied_on && `報告書 第${row.confirmed_version}版の転記記録 ${row.report_copied_on}`,
    row.message].filter(Boolean).join(" ・ ");
}

function reportDocumentLink(row, label) {
  const {patient_id, document_id, report_id} = row;
  const title = document_id ? "文書 " + document_id : "従来の報告 " + report_id;
  const item = {source: "reports", patient_id, document_id, report_id};
  const workTarget = document_id ? {patient: patient_id, visit: row.visit_id,
    documentKind: "pharmacy.visit_report", organization: row.organization_id, contact: row.contact_id,
    relation: row.recipient_kind} : null;
  const link = el("button", label || title + " を開く", "text-button", {type: "button"});
  if (document_id) link.dataset.reportDocument = String(document_id);
  link.onclick = () => {
    const place = link.closest(".report-outputs")?.reportPlace?.();
    const target = place && workTarget ? {...workTarget, back: reportReturn(place, workTarget, document_id)} : workTarget;
    return openRegisterSearchHit(item, "reports", {caption: title, openDocument: Boolean(document_id), workTarget: target});
  };
  return link;
}

// Only the original operator and scope can return to this row. No URL or browser storage is involved.
function reportReturn(place, target, id) {
  const allowed = careScopeGuard(), request = scopeRequest;
  const current = () => allowed() && request === scopeRequest && scopeAllowsPatient(target.patient);
  return {label: "報告の一覧に戻る", current, open: () => current() &&
    setScreen("office", {section: "outputs", reportTarget: {...place, ...target, id, current}})};
}

function reportPrintGroup(rows, {canPrint, reload, setSaving, denied, showPaper}) {
  const first = rows[0];
  const title = first.recipient + "（事業所 " + first.organization_id +
    (first.contact_id ? "・担当者 " + first.contact_id : "") + "）";
  const group = el("fieldset", null, "report-group", el("legend", title));
  const identity = row => row.patient_name + "（患者ID " + row.patient_id + "）　文書 " +
    row.document_id + "・第" + row.confirmed_version + "版";
  const message = el("div", null, "record-result", {role: "status", tabIndex: -1});
  const count = el("p", "", "hc-quiet", {role: "status"});
  let generation = 0, unknown = false;
  const print = el("button", "まとめて印刷", "button button-primary", {type: "button"});
  const selectable = canPrint();
  const selected = () => rows.filter((row, i) => checks[i].checked);
  const disablePrint = disabled => {
    print.disabled = disabled;
    print.setAttribute("aria-disabled", String(disabled));
  };
  const update = () => {
    const n = selected().length;
    count.textContent = n + "件を選択中（1回に1〜30件）";
    disablePrint(unknown || !n || n > 30 || !selectable);
  };
  const checks = rows.map(row => {
    const check = el("input", null, "", {type: "checkbox", disabled: !selectable,
      checked: selectable && row.output_version !== row.confirmed_version});
    check.onchange = () => {
      if (unknown || !canPrint()) return;
      generation++;
      message.replaceChildren();
      print.hidden = false;
      update();
    };
    const detail = el("span", identity(row), "", el("small", reportOutputState(row), "hc-quiet"));
    const repIx = row.instruction_changes?.report || row.instruction_changes;
    const ixWarn = (repIx?.has_unconfirmed || (row.blocked_reasons || []).length || (repIx?.items || []).length)
      ? el("small", "追加指示の変更・未確認あり（過去版は保持）", "hc-caution rx-report-instruction-changes") : null;
    if (ixWarn) detail.append(ixWarn);
    group.append(el("div", null, "report-select", el("label", null, "hc-check", check, detail), reportDocumentLink(row)));
    return check;
  });
  group.append(count, print, message);
  update();
  const matches = (picked, answer) => Array.isArray(answer?.records) && answer.records.length === picked.length &&
    answer.records.every((record, i) => documentPrinted(picked[i], record) && record.current === true &&
      record.status === "confirmed" && record.version === picked[i].version && record.visit_id === picked[i].visit_id &&
      record.kind === "pharmacy.visit_report" && record.recipient?.organization_id === first.organization_id &&
      record.recipient?.contact_id === first.contact_id);

  print.onclick = async () => {
    const picked = selected();
    if (!canPrint() || print.disabled || print.hidden || !picked.length || picked.length > 30 || hc.printSheet) return;
    const turn = ++generation;
    const active = () => turn === generation && canPrint();
    const ready = new Map(), separate = new Map();
    disablePrint(true);
    for (const [i, row] of picked.entries()) {
      message.replaceChildren(el("p", "点検しています（" + (i + 1) + "/" + picked.length + "件）"));
      try {
        const review = await documentReview.readCheck(row);
        if (!active()) return;
        if (review.issues.length) separate.set(row, documentReview.details(row, review));
        else ready.set(row, review);
      } catch (error) {
        if (denied(error) || !active()) return;
        separate.set(row, [el("p", documentReview.failure(error, "点検を読めませんでした。"))]);
      }
    }
    disablePrint(false);
    print.hidden = true;
    const refresh = el("button", "一覧を更新する", "text-button", {type: "button", onclick: reload});
    draw();

    function draw() {
      message.replaceChildren(el("h4", title + "　" + first.visit_date));
      if (separate.size) {
        message.append(el("h5", "先に確かめる文書 " + separate.size + "件"));
        for (const [row, details] of separate) {
          message.append(el("section", null, "month-visit", el("b", identity(row)), ...details,
            reportDocumentLink(row, "この報告書を開いて確かめる")));
        }
      }
      if (ready.size) {
        message.append(el("h5", "まとめて印刷する文書 " + ready.size + "件"));
        for (const [row, review] of ready) {
          message.append(el("p", identity(row)), ...documentReview.details(row, review));
        }
        const send = el("button", ready.size + "件を印刷する", "button button-primary", {type: "button"});
        send.onclick = () => submit(send);
        message.append(el("p", DOCUMENT_PRINT_NOTE, "hc-quiet"), send);
      }
      message.append(refresh);
      message.focus();
    }

    async function submit(send) {
      if (!active() || !send.isConnected || !ready.size || hc.printSheet) return;
      const batch = [...ready.keys()];
      const documents = batch.map(row => ({...outputBody(row), expected_check: ready.get(row).digest}));
      if (!setSaving(true)) return;
      const progress = el("p", "出力を記録しています…");
      message.append(progress);
      try {
        const answer = await hcPost("document.output-bundle", documentOutputRequest("document.output-bundle", {documents}),
          {quiet: true, verify: data => matches(batch, data)});
        if (!active()) return;
        if (!matches(batch, answer)) throw Object.assign(new Error(), {code: "outcome_unknown"});
        const digests = documents.map(entry => entry.expected_check);
        for (const row of batch) {
          const check = checks[rows.indexOf(row)];
          check.checked = false;
          check.parentElement.querySelector("small").textContent = reportOutputState({
            ...row, output_version: row.confirmed_version, message: row.provided_on ? "" : "提供の記録が見つかりません"});
        }
        ready.clear();
        update();
        send.remove();
        progress.textContent = batch.length + "件の出力を記録しました。";
        // If a navigation decision is still open, let it finish before taking focus or showing any papers.
        const preview = () => {
          if (!active()) return;
          const dialog = document.body.querySelector("dialog[open]");
          if (dialog) dialog.addEventListener("close", () => setTimeout(preview, 0), {once: true});
          else showPaper(title, refresh, answer.records, digests);
        };
        preview();
      } catch (error) {
        if (denied(error, false) || !active()) return;
        const row = batch[error.batchIndex - 1];
        if (row && ["version_conflict", "check_required"].includes(error.code)) {
          ready.delete(row);
          separate.set(row, [el("p", error.code === "version_conflict" ? "文書または点検結果が変わりました。今回の出力は取り消されました。" :
            "点検の指摘を確かめてください。今回の出力は取り消されました。")]);
          draw();
        } else {
          ready.clear();
          send.remove();
          unknown = error.code === "outcome_unknown" || documentOutputStale(error);
          if (unknown) for (const check of checks) check.disabled = true;
          progress.textContent = (row ? identity(row) + "　" : "") + (documentOutputStale(error) ?
            "この出力は記録済みです。一覧を更新してください。" : unknown ?
            "出力の記録を確認できません。再操作の前に一覧を更新してください。" : documentDeliveryProblem(error));
          message.focus();
        }
      } finally {
        setSaving(false);
      }
    }
  };
  return group;
}
