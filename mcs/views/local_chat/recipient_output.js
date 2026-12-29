"use strict";
// Pick the person before any write. A preview has its own revision and never logs a print or a delivery.
const recipientKey = item => `${item.recipient_type}/${item.recipient_id}`;
const recipientIdLabel = type => ({patient: "患者ID", facility: "施設ID", organization: "事業所ID"})[type];
function recipientTitle(target) {
  return `${target.name}（${recipientIdLabel(target.recipient_type)} ${target.recipient_id}）`;
}
function recipientMonthPeriod(month) {
  const match = /^(\d{4})-(\d{2})$/.exec(month || "");
  if (!match) return null;
  const year = Number(match[1]), m = Number(match[2]);
  if (m < 1 || m > 12) return null;
  const lastDay = new Date(Date.UTC(year, m, 0)).getUTCDate();
  return [`${month}-01`, `${month}-${String(lastDay).padStart(2, "0")}`];
}
const hasPeriodDocument = () => Object.values(hc.meta?.document_subjects || {})
  .some(subjects => Array.isArray(subjects) && subjects.includes("period"));
async function recipientChoices(kind) {
  const route = {patient: "hc/patients", facility: "hc/facilities", organization: "hc/organizations"}[kind];
  const {items} = await api(route, kind === "patient" ? scopeParams() : {});
  const rows = kind === "patient" ? scopedRows(items, "patient").filter(row => row.in_launch_scope !== false) : items;
  return rows.map(row => ({
    recipient_type: kind, recipient_id: row[kind + "_id"], name: row.name, kana: row.kana || "",
    active: kind === "patient" ? row.status === "active" : Boolean(row.active),
  }));
}

function recipientPicker(month, start, reopen) {
  const box = el("section", null, "schedule-recipient"), list = el("div", null, "recipient-list");
  const choices = hc.scope === "all" ? Object.entries(OUTPUT_RECIPIENTS) : [["patient", OUTPUT_RECIPIENTS.patient]];
  const type = pickList(choices);
  type.setAttribute("aria-label", "予定表の相手の種類");
  const search = el("input", null, "", {type: "search", placeholder: "氏名・名称・ID", "aria-label": "予定表の相手を探す"});
  const filters = el("div", null, "output-filters", type, search);
  const note = el("p", "", "hc-quiet", {role: "status"});
  const heading = el("h2", `${monthLabel(month)}の予定表を渡す相手`);
  const browse = el("div", null, "recipient-browse", heading, filters, note, list);
  const selected = el("div", null, "recipient-selected");
  let turn = 0, candidates = [];
  box.append(browse, selected);
  const choose = async (target, trigger) => {
    const request = ++turn;
    const {recipient_type, recipient_id} = target;
    const change = el("button", "相手を選び直す", "text-button", {type: "button"});
    change.onclick = () => leaveEditors(selected, () => {
      turn++;
      selected.replaceChildren(); browse.hidden = false;
      if (trigger?.isConnected) trigger.focus();
      else {load(); search.focus();}
    }).catch(fail);
    const banner = el("div", null, "output-heading", el("span", OUTPUT_RECIPIENTS[recipient_type] + "向け", "hc-quiet"), change);
    const name = el("h2", recipientTitle(target), "", {tabIndex: -1});
    const view = el("div", null, "recipient-detail", el("p", "予定表を読み込んでいます…", "hc-quiet", {role: "status"}));
    browse.hidden = true;
    selected.replaceChildren(banner, name, view);
    if (trigger) name.focus();
    try {
      const data = await api("hc/recipient-schedule", scopeParams({month, recipient_type, recipient_id, preview: "1"}));
      if (!box.isConnected || request !== turn) return;
      if (!data.revision || !Array.isArray(data.schedule) || !Array.isArray(data.handovers) || data.recipient?.name !== target.name) {
        view.replaceChildren(el("p", "相手の情報が変わりました。選び直してから内容を確認してください。", "state-note"));
        candidates = []; list.replaceChildren(); trigger = null;
        return;
      }
      buildRecipientOutput(view, {...target, month}, data, () => reopen(target));
    } catch (error) {
      if (box.isConnected && request === turn) view.replaceChildren(readProblem("予定表を読み込めませんでした。", error, () => choose(target, trigger)));
    }
  };
  const filter = () => {
    const key = directoryKey(search.value);
    const filtered = candidates.filter(row => !key || directoryKey(row.name + row.kana).includes(key) || String(row.recipient_id) === key);
    note.textContent = `${filtered.length}件　相手を選ぶと発行前の内容を確認できます。`;
    list.replaceChildren(outputList(filtered, target => {
      const item = el("button", null, "recipient-choice", {type: "button"},
        el("span", null, "", el("b", target.name), el("small", `${recipientIdLabel(type.value)} ${target.recipient_id}`)),
        el("span", target.active ? "内容を確認" : "履歴を見る", "hc-quiet"));
      item.onclick = () => choose(target, item);
      return el("div", null, "recipient-item", item);
    }, key ? "条件に合う相手はいません。氏名・名称・IDを変えてください。" : "この種類の相手は登録されていません。"));
  };
  const load = async () => {
    const request = ++turn;
    candidates = []; search.disabled = true;
    list.replaceChildren(); note.textContent = "相手を読み込んでいます…";
    try {
      const rows = await recipientChoices(type.value);
      if (!box.isConnected || turn !== request) return;
      candidates = rows; search.disabled = false; filter();
    } catch (error) {
      if (!box.isConnected || request !== turn) return;
      note.textContent = "";
      list.replaceChildren(readProblem("相手の一覧を読み込めませんでした。", error, load));
    }
  };
  type.onchange = () => {search.value = ""; load();};
  search.oninput = filter;
  if (start && choices.some(([code]) => code === start.recipient_type)) {
    type.value = start.recipient_type;
    choose(start);
  } else load();
  return box;
}

function recipientTable(kind, schedule, fields) {
  const labels = {date: "日付", time_band: "時間帯", kind: "訪問の種類", staff: "担当職員",
    resident: kind === "facility" ? "入居者" : "患者"};
  const allowed = kind === "patient" ? ["date", "time_band", "kind", "staff"] : ["resident", "date", "time_band", "kind"];
  const keys = allowed.filter(key => fields.includes(key) && (key !== "staff" || schedule.some(row => row.staff)));
  const {table, body} = rowTable(keys.map(key => labels[key]), {label: "相手に渡す訪問予定表", className: "output-table"});
  for (const row of schedule) {
    const tr = el("tr", null, "", {role: "row"});
    for (const key of keys) {
      const value = key === "date" ? dayLabel(row.date) : row[key];
      const td = el("td", value || "—", "", {role: "cell"});
      td.dataset.label = labels[key]; tr.append(td);
    }
    body.append(tr);
  }
  return table;
}

function buildRecipientOutput(view, target, data, reopen) {
  const {month, recipient_type, recipient_id} = target;
  const {schedule, handovers, recipient, revision} = data;
  const subject = recipientTitle(target), monthText = monthLabel(month);
  const fields = [[OUTPUT_RECIPIENTS[recipient_type], subject], ["対象月", monthText],
    ["予定表", `${schedule.length}行（中止 ${schedule.filter(v => v.cancelled).length}件を含む）`]];
  const locked = {scope: hc.scope, expected_preview: revision};
  const summary = el("div", null, "output-summary", el("p", `${monthText} ・ ${schedule.length}行`, "output-totals"));
  if (data.issued_at) {
    summary.append(el("p", `前回の発行　${postTime(data.issued_at)}`, "hc-quiet"));
    if (data.issue_changed) summary.append(el("p", "発行後に予定が変わりました。", "hc-caution"));
  }
  if (handovers.some(event => !event.reversed)) {
    const last = handovers.find(event => !event.reversed);
    summary.append(el("p", `前回の記録　${handoverLabel(last)}`, "hc-quiet"));
    if (!last.same_schedule) summary.append(el("p", "渡した記録の後に予定が変わりました。", "hc-caution"));
  } else summary.append(el("p", "この月に渡した記録は見つかりません。", "hc-quiet"));
  const monthPeriod = recipient_type === "patient" ? recipientMonthPeriod(month) : null;
  if (monthPeriod && hasPeriodDocument() && scopeAllowsPatient(recipient_id)) {
    const openDocs = el("button", "この月の文書を開く", "text-button", {type: "button"});
    openDocs.onclick = () => {
      const guard = careScopeGuard();
      if (!openDocs.isConnected || !scopeAllowsPatient(recipient_id)) return;
      return openPatient(recipient_id, {tab: "sheet", workTarget: {
        patient: recipient_id, section: "documents", period: monthPeriod, current: guard,
      }});
    };
    summary.append(openDocs);
  }
  view.replaceChildren(summary);
  if (schedule.length) view.append(recipientTable(recipient_type, schedule, data.fields));
  else view.append(el("p", "この月の予定はありません。", "state-note"));
  const reset = () => leaveEditors(view, reopen).catch(fail);
  let printButton;
  if (data.partial) {
    // A partially visible schedule is read-only: issuing, handovers and their reversal confirm every row,
    // and the printed document itself carries them all (#1206).
    view.append(el("p", "閲覧範囲外の患者を含む予定表です。発行・受け渡しの記録・打ち消しには、事業所全体の起動が必要です。", "state-note"));
  }
  else if (!recipient.active) view.append(el("p", "現在利用していない相手です。履歴を確認できます。", "state-note"));
  else {
    if (schedule.length && canRecordAction("core.output", data.issued_at == null ? "new" : "issued", "output")) {
      const action = recordActions("予定表の発行", reset);
      const issue = el("button", "印刷内容を確認", "button button-primary", {type: "button"});
      printButton = issue;
      const checks = el("div", null, "document-checks", {"aria-live": "polite"});
      const hasValidReview = value => Boolean(value && typeof value.digest === "string" && /^[a-f0-9]{64}$/.test(value.digest) &&
        Array.isArray(value.issues) && Array.isArray(value.notices));
      if (hasValidReview(data.review) && (data.review.issues.length || data.review.notices.length)) {
        checks.replaceChildren(...documentReview.details({}, data.review));
      }
      action.box.append(checks);
      issue.onclick = () => action.submit(async () => {
        let freshData = null;
        const prepared = await documentReview.schedule(data, checks, {
          op: "recipient-schedule.issue", body: {month, recipient_type, recipient_id, ...locked},
          review: {title: "この予定表を発行しますか", fields, controls: [],
            description: "発行を記録して印刷画面を開きます。印刷を取り消しても発行記録は残ります。相手への送信や受け渡しの記録は行いません。",
            accept: "発行して印刷へ"},
          onReviewChanged: () => "確認中に予定表の内容が変わりました。発行していません。画面を更新してください。",
          onResult: ({issued}) => {
            if (!issued || issued.month !== month || issued.rows?.length !== schedule.length) {
              action.message.textContent = "発行結果を確認できません。再発行せず画面を更新してください。";
              action.controls.disabled = true; return;
            }
            showNotice("発行を記録しました。渡した後に、別途記録を残せます。", "done");
            const sheet = recipientTable(recipient_type, issued.rows, issued.fields);
            const print = showPrintPreview("渡す訪問予定表", issue, el("h1", `${monthText}　訪問予定表`), sheet);
            action.controls.disabled = true;
            if (print) {
              print.addEventListener("close", reset, {once: true});
              window.print();
            } else reset();
          }}, async (path, params) => {
            freshData = await api(path, params);
            return freshData;
          });
        if (prepared.stale || prepared.notice) return prepared;
        const shownDigest = hasValidReview(data.review) ? data.review.digest : null;
        const freshReview = hasValidReview(freshData?.review) ? freshData.review : null;
        if (shownDigest && freshReview?.digest !== shownDigest) {
          if (freshReview) checks.replaceChildren(...documentReview.details({}, freshReview));
          return {notice: "予定表の照合結果が変わりました。発行していません。画面を更新してください。", stale: true};
        }
        const activeReview = freshReview || (hasValidReview(data.review) ? data.review : null);
        return activeReview ? documentReview.withChecks({}, activeReview, prepared) : prepared;
      }, {guard: careScopeGuard()});
      action.controls.append(issue);
      view.append(action.box);
    }
    if (canRecordAction("core.handover", "new", "handover.record")) {
      view.append(handoverEditor(target, fields, locked, reset, active => {
        if (printButton) printButton.disabled = active;
      }));
    }
  }
  if (handovers.length) view.append(handoverHistory(target, handovers, locked, reset, view, data.partial === true));
  if (handovers.some(event => !event.reversed)) view.append(recipientCommunications(target, {month, heading: "相手の確認"}));
}

function handoverEditor(target, fields, locked, reload, onEdit) {
  const root = el("details", null, "handover-sheet", el("summary", "渡した記録を残す"));
  const form = el("form", null, "handover-editor");
  const method = pickList([["", "方法を選ぶ"], ...Object.entries(HAND_METHODS)]);
  method.name = "method"; method.required = true;
  const date = el("input", null, "", {type: "date", name: "handed_on", required: true, max: siteToday(), value: siteToday()});
  const note = el("textarea", null, "", {name: "note", rows: 2, maxLength: 200});
  const action = recordActions("渡した記録", reload);
  action.controls.append(
    el("p", "今の予定表を渡した事実を記録します。FAX・郵送では送った日を選びます。相手に届いたかどうかは記録しません。", "hc-quiet"),
    el("div", null, "output-filters", reviewField("方法（必須）", method), reviewField("渡した日（必須）", date)),
    reviewField("メモ（任意・200字まで）", note, "病状や薬の名前は書かないでください。"),
    el("button", "記録内容を確認", "button", {type: "submit"}));
  form.append(action.box);
  const reset = guardForm(form, "予定表を渡した記録", onEdit);
  bindEditorDraft(form, ["handoverCreate", target.recipient_type, target.recipient_id, target.month, locked.expected_preview]);
  form.onsubmit = event => {
    event.preventDefault();
    const {recipient_type, recipient_id, month} = target;
    const values = {recipient_type, recipient_id, month, method: method.value, handed_on: date.value, note: note.value};
    action.submit({op: "handover.record", body: {...locked, values},
      review: {title: "渡した記録を残しますか", fields: [...fields,
        ["方法", HAND_METHODS[values.method]], ["渡した日", longDay(values.handed_on)], ["メモ", values.note || "なし"]],
        description: "今の予定表と渡した内容が同じかを確かめてください。誤って記録したときは、履歴から打ち消せます。", accept: "渡した記録を保存"},
      clearDraft: reset, saved: `${recipientTitle(target)}に渡した記録を残しました。`});
  };
  root.append(form);
  return root;
}

// A schedule that covers a patient outside the launch scope comes without the method and the time of the record.
const handoverLabel = row => [dayLabel(row.date), HAND_METHODS[row.method]].filter(Boolean).join(" ・ ");
function handoverHistory(target, rows, locked, reload, owner, readOnly = false) {
  const heading = el("h3", `渡した履歴（${rows.length}件）`);
  const list = outputList(rows, row => {
    const entry = el("div", null, "handover-entry", el("h4", handoverLabel(row)));
    if (row.at != null) entry.append(el("p", `記録日時　${postTime(row.at)}`, "hc-quiet"));
    if (row.reversed) entry.append(chip("打ち消し済み", "muted"));
    else if (!readOnly && canRecordAction("core.handover", "recorded", "handover.reverse")) {
      const task = recordActions("渡した記録の打ち消し", reload);
      const change = el("button", "この記録を打ち消す", "text-button", {type: "button"});
      change.onclick = () => {
        if (hasEditors(owner)) {
          task.message.textContent = "渡した記録を入力中です。先に記録を保存するか、入力を元に戻してください。";
          task.message.focus(); return;
        }
        task.submit({op: "handover.reverse", body: {id: row.id, ...locked}, saved: "選んだ記録を打ち消しました。",
          review: {title: "選んだ記録を打ち消しますか", fields: [[OUTPUT_RECIPIENTS[target.recipient_type], recipientTitle(target)],
            ["対象月", monthLabel(target.month)], ["渡した日", longDay(row.date)], ["方法", HAND_METHODS[row.method]],
            ["記録日時", postTime(row.at)], ["記録番号", String(row.id)]],
            description: "元の記録を残して、打ち消しの記録を追加します。打ち消しを元に戻すには改めて記録してください。", accept: "記録を打ち消す"}});
      };
      task.controls.append(change);
      entry.append(task.box);
    }
    return entry;
  }, "この月の記録はありません。");
  return el("section", null, "handover-history", heading, list);
}

function changedSchedules(month, open, reload) {
  const box = el("section", null, "changed-schedules", el("p", "予定の変更を調べています…", "hc-quiet", {role: "status"}));
  const load = async () => {
    try {
      const [{stale}, {handovers}] = await Promise.all([api("hc/recipient-schedule-stale", {month}), api("hc/handover-changed", {month})]);
      const groups = new Map(stale.map(row => [recipientKey(row), {...row, issued: true}]));
      for (const row of handovers.changed) groups.set(recipientKey(row), {...groups.get(recipientKey(row)), ...row});
      const types = new Set(Array.from(groups.values(), row => row.recipient_type));
      const people = new Map((await Promise.all([...types].map(recipientChoices))).flat().map(person => [recipientKey(person), person]));
      if (!box.isConnected) return;
      const heading = el("h2", `${monthLabel(month)} ・ 変更のある相手 ${groups.size}件`);
      const note = el("p", "訪問の追加・日付・時間帯・中止などを、最後の発行時と渡した記録の時点に分けて比較します。担当職員の変更だけでは一覧に出ません。", "hc-quiet");
      const summary = month < siteToday().slice(0, 7) ? "過去の月は発行後の変更だけを確認できます。" :
        `発行後に渡した記録が見つからない相手は${handovers.unrecorded_count}件です。記録の有無だけでは、渡したかどうかは分かりません。`;
      box.replaceChildren(heading, note, el("p", summary, "hc-quiet"),
        outputList([...groups.values()], row => {
          const person = people.get(recipientKey(row));
          const item = el("div", null, "changed-recipient",
            el("b", person ? recipientTitle(person) : `${recipientIdLabel(row.recipient_type)} ${row.recipient_id}`));
          if (row.issued) item.append(chip("発行後に変更", "info"));
          if (row.handed_on) item.append(chip(`${dayLabel(row.handed_on)}に渡した後に変更`, "warn"));
          if (person) item.append(el("button", "現在の予定表を確認", "text-button", {type: "button", onclick: () => open(person)}));
          else item.append(el("p", "相手の現在の登録を確認できません。", "hc-quiet"));
          return item;
        }, "比較できた予定表に変更は見つかりません。"));
    } catch (error) {
      if (box.isConnected) box.replaceChildren(readProblem("変更のある相手を読み込めませんでした。", error, reload));
    }
  };
  load();
  return box;
}
