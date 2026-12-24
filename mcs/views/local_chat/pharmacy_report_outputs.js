"use strict";
// A visit may have several addressees. Names on legacy letters never identify a print group.
function pharmacyReportOutputs(month) {
  const root = el("div", null, "report-outputs actor-restricted");
  const range = monthDates(month + "-01"), today = siteToday();
  const day = el("input", null, "", {type: "date", min: range.start, max: range.end, required: true,
    value: today.startsWith(month) ? today : range.start, "aria-label": "印刷する訪問日"});
  const monthly = el("button", "月の確認", "button", {type: "button"});
  const daily = el("button", "1日ぶんの印刷", "button", {type: "button"});
  const body = el("div"), status = el("p", "", "hc-quiet", {role: "status"});
  const valid = careScopeGuard();
  let generation = 0, printing = false;
  const current = turn => turn === generation && valid() && root.isConnected;
  root.refreshActor = () => {if (!valid()) {generation++; root.replaceChildren();}};
  root.append(el("div", null, "output-filters", monthly, daily, day),
    el("p", "確定した訪問記録と作成済みの書類を確認しています。宛先の不足は判定しません。", "hc-quiet"), status, body);

  function line(row) {
    const copy = row.chart_copied == null ? "薬歴への写しを確認できません" :
      row.chart_copied ? "薬歴へ写した日 " + row.chart_copied_on : "薬歴への写しの印なし";
    const recipient = row.recipient || ({physician: "医師", caremanager: "ケアマネジャー"}[row.recipient_kind] || "宛先未定");
    const state = row.message || (row.provided_on ? "提供の記録 " + row.provided_on : "出力の記録あり");
    const item = el("div", null, "month-visit",
      el("b", row.visit_date + "　" + row.patient_name + "（患者ID " + row.patient_id + "）"),
      el("div", (row.report_id ? "旧様式　" : "") + recipient),
      el("div", state, row.message ? "hc-caution" : "hc-quiet"), el("small", copy, "hc-quiet"));
    if (row.document_id) item.append(reportDocumentLink(row));
    return item;
  }

  function drawMonth(items, count) {
    const all = el("input", null, "", {type: "checkbox"});
    const list = el("div");
    const draw = () => list.replaceChildren(outputList(all.checked ? items : items.filter(row => row.message),
      line, "記録が見つからない訪問はありません。", "行"));
    all.onchange = draw;
    status.textContent = "確認が必要な訪問 " + count + "件";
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
    status.textContent = !groups.size ? "まとめて印刷できる確定版が見つかりません。" :
      hc.readOnly ? "閲覧のみのため、印刷はできません。" : !hc.actor ? "印刷するには操作者を選んでください。" :
      "出力の記録がない確定版を選択しています。宛先ごとに印刷してください。";
    for (const rows of groups.values()) body.append(reportPrintGroup(rows, () => current(turn), load));
    if (other.length) body.append(el("h4", "まとめて印刷できない報告"),
      el("p", "下書き・訂正中は確定していないため印刷できません。旧様式は患者の報告書から開いてください。", "hc-quiet"),
      outputList(other, line, ""));
  }

  async function load() {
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
    } catch (error) {
      if (!current(turn)) return;
      status.textContent = "";
      body.replaceChildren(readProblem(error.code === "project_not_allowed" ? "表示範囲外です。" :
        "報告書の状態を読み込めませんでした。", error, load));
    }
  }
  monthly.onclick = () => {printing = false; return load();};
  daily.onclick = () => {printing = true; return load();};
  day.onchange = load;
  load();
  return root;
}

function reportDocumentLink(row) {
  const open = el("button", "文書 " + row.document_id + " を開く", "text-button", {type: "button"});
  open.onclick = () => setScreen("patients", {patient: row.patient_id, tab: "sheet", onShown: () => {
    const list = hc.page?.querySelector(".patient-documents")?.querySelector(".document-list");
    if (!list) return;
    const valid = careScopeGuard();
    function reveal() {
      if (!list.isConnected || !valid() || hc.patient !== row.patient_id) return;
      const target = list.querySelector('[data-document="' + row.document_id + '"]');
      if (target) {target.focus(); target.click();}
      else {list.tabIndex = -1; list.focus();}
    }
    if (list.children.length) reveal();
    else {
      const observer = new MutationObserver(() => {observer.disconnect(); reveal();});
      observer.observe(list, {childList: true});
    }
  }});
  return open;
}

function reportPrintGroup(rows, current, reload) {
  const first = rows[0];
  const title = first.recipient + "（事業所 " + first.organization_id +
    (first.contact_id ? "・担当者 " + first.contact_id : "") + "）";
  const group = el("fieldset", null, "report-group", el("legend", title));
  const identity = row => row.patient_name + "（患者ID " + row.patient_id + "）　文書 " +
    row.document_id + "・第" + row.confirmed_version + "版";
  const message = el("div", null, "record-result", {role: "status", tabIndex: -1});
  const count = el("p", "", "hc-quiet", {role: "status"});
  const print = el("button", "選択した報告を確認", "button button-primary", {type: "button"});
  const selected = () => rows.filter((row, i) => checks[i].checked);
  const update = () => {
    const n = selected().length;
    count.textContent = n + "件を選択中（1回に1〜30件）";
    print.disabled = n > 30 || !hc.actor || hc.readOnly;
    print.setAttribute("aria-disabled", String(!n || print.disabled));
  };
  const checks = rows.map(row => {
    const check = el("input", null, "", {type: "checkbox", checked: row.output_version !== row.confirmed_version});
    check.onchange = update;
    const detail = el("span", identity(row), "", el("small", row.message || (row.provided_on ?
      "提供の記録 " + row.provided_on : "出力の記録あり"), "hc-quiet"));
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
    const panel = group.closest(".report-outputs");
    if (!current() || !panel || panel.dataset.busy || print.disabled || hc.printSheet) return;
    const picked = selected();
    if (!picked.length || picked.length > 30) return;
    panel.dataset.busy = "true";
    group.disabled = true;
    message.replaceChildren();
    try {
      const accepted = await reviewAction({title: picked.length + "件をまとめて印刷しますか", owner: group,
        fields: [["宛先", title], ["訪問日", first.visit_date], ...picked.map((row, i) => [String(i + 1), identity(row)])],
        description: DOCUMENT_PRINT_NOTE, accept: "記録して印刷画面へ"});
      if (!accepted || !current()) return;
      message.textContent = "出力を記録しています…";
      const answer = await hcPost("document.output-bundle", {documents: picked.map(outputBody)},
        {quiet: true, verify: data => matches(picked, data)});
      if (!current()) return;
      if (!matches(picked, answer)) throw Object.assign(new Error(), {code: "outcome_unknown"});
      const papers = answer.records.map(record => documentPaper(record));
      message.textContent = picked.length + "件の出力を記録しました。";
      showPrintPreview(title, print, ...papers);
      for (const row of picked) {
        const check = checks[rows.indexOf(row)];
        check.checked = false;
        check.parentElement.querySelector("small").textContent = "出力の記録あり";
      }
      // Keep the trigger focusable when the paper closes.
      update();
    } catch (error) {
      if (!current()) return;
      const row = picked[error.batchIndex - 1];
      const reason = error.code === "check_required" ? "照合が必要です。この文書は1件ずつ開いて確かめてください。" :
        error.code === "version_conflict" ? DOCUMENT_CHANGED :
        error.code === "outcome_unknown" ? "出力の記録を確認できません。再操作の前に読み直してください。" : documentProblem(error);
      message.replaceChildren(el("p", (row ? identity(row) + "　" : "") + reason + " 印刷画面は開いていません。"),
        ...(row ? [reportDocumentLink(row)] : []),
        el("button", "一覧を読み直す", "text-button", {type: "button", onclick: reload}));
      if (error.code === "outcome_unknown") print.hidden = true;
    } finally {
      delete panel.dataset.busy;
      group.disabled = false;
      if (current() && !hc.printSheet && message.children.length) message.focus();
    }
  };
  return group;
}
