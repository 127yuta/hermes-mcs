"use strict";
// 施設の申し送り票（#572）: 変更の候補を行ごとに確かめて票を発行し、行ごとの確認を版に結ぶ。
// - 差の計算だけで票は出さない。行ごとに人が確かめ、いつから・前の薬の扱い・観察点を入れる
// - 訂正は変わった行だけ版が上がる。版が上がった行は古い版の確認では足りない（一括確認はしない）
// - 印刷・PDFは配付や施設の確認の事実にならない。内部用の情報・未確定候補は票に入れない

const SHEET_PRIOR_CHOICES = {"": "選んでください", collect: "回収する", discard: "破棄を依頼する", keep: "そのまま", none: "前の薬はない"};
const SHEET_PRIOR_LABELS = {collect: "回収する", discard: "破棄を依頼する", keep: "そのまま", none: "前の薬はない"};

function sheetLineKey(item) {
  const basis = (item.basis || []).map(row => `${row.kind}:${row.id}`).join("+");
  return `sheet:${basis || item.label}`;
}

function sheetComposeText(item, applied, prior, watch) {
  const parts = [`【何が】${item.value}`, `【いつから】${applied}`];
  if (prior) parts.push(`【前の薬】${SHEET_PRIOR_LABELS[prior]}`);
  if (watch) parts.push(`【見ていてほしいこと】${watch}`);
  return parts.join("　");
}

function sheetIssuePrint(label, trigger, facility, issueRow, detail, names) {
  const rows = detail.lines.map(line => el("tr", null, "",
    el("th", names(line.patient_id) || `患者${line.patient_id}`),
    el("td", line.content),
    el("td", line.applied_on || "—"),
    el("td", `第${line.version}版`)));
  const table = el("table", null, "sheet-print-table",
    el("thead", null, "", el("tr", null, "", el("th", "対象"), el("th", "内容"), el("th", "いつから"), el("th", "版"))),
    el("tbody", null, "", ...rows));
  const sheet = el("div", null, "sheet-print",
    el("h1", `${facility.name}　申し送り票`),
    el("p", `発行日 ${issueRow.on_date}`),
    table,
    el("p", "この紙は連絡の写しです。配付と確認の記録は台帳で別に行います。", "sheet-print-note"));
  showPrintPreview(label, trigger, sheet);
}

function facilitySheetIssues(facility, namer) {
  const names = id => namer?.(id) || null;
  const host = el("div", null, "sheet-issues");
  const listHost = el("div");
  const composeHost = el("div");
  host.append(listHost, composeHost);
  let day = siteToday();

  async function load() {
    listHost.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/sheet-issues", {facility: facility.facility_id}).catch(() => null);
    if (!host.isConnected) return;
    if (!data || !Array.isArray(data.items)) {
      listHost.replaceChildren(readProblem("申し送り票を読み込めませんでした。", null, load));
      return;
    }
    drawList(data);
  }

  function drawList(data) {
    const parts = [];
    if (!data.items.length) {
      parts.push(el("p", "発行した票はまだありません。", "state-note"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const row of data.items) {
        const label = `${row.on_date}　行 ${row.lines}　未確認 ${row.unconfirmed}`;
        const item = el("li", null, "", el("button", label, "text-button", {type: "button",
          "aria-label": `票を開く　${label}`,
          onclick: () => openIssue(row)}));
        list.append(item);
      }
      parts.push(list);
    }
    parts.push(el("p", data.note || "", "hc-quiet"));
    listHost.replaceChildren(card("発行済みの票", parts));
  }

  async function openIssue(row) {
    const detail = await api("hc/sheet-issue", {issue: row.sheet_issue_id}).catch(() => null);
    if (!host.isConnected || !detail) {
      if (host.isConnected) showNotice?.("票を読み込めませんでした。");
      return;
    }
    composeHost.replaceChildren();
    const lines = el("ul", null, "staff-assignments-list");
    for (const line of detail.lines) {
      const who = names(line.patient_id) || `患者${line.patient_id}`;
      const item = el("li", null, "",
        el("strong", who),
        el("span", `　${line.content}`),
        el("span", `　第${line.version}版`, "hc-quiet"));
      if (line.confirmed) {
        item.append(el("span", "　確認済み", "hc-quiet"));
      } else if (canWriteNonclinical()) {
        const actions = recordActions(`${who} 第${line.version}版の確認`, () => openIssue(row));
        const mark = el("button", "この版を確認", "text-button", {type: "button",
          "aria-label": `確認　${who} 第${line.version}版`});
        mark.onclick = () => actions.submit({
          op: "sheet-line.confirm", body: {sheet_line: line.sheet_line_id},
          review: {title: "この行のこの版を確認しますか",
            fields: [["対象", who], ["内容", line.content], ["版", `第${line.version}版`]],
            description: "確認はこの版に結びつきます。訂正で版が上がれば、新しい版の確認が要ります。", accept: "確認"},
          saved: "確認しました。",
        });
        actions.controls.append(mark);
        item.append(el("strong", "　未確認", "outbox-state-unknown"), actions.box);
      } else {
        item.append(el("strong", "　未確認", "outbox-state-unknown"));
      }
      lines.append(item);
    }
    const printBtn = el("button", "印刷の形で見る", "button", {type: "button"});
    printBtn.onclick = () => sheetIssuePrint(`${facility.name} 申し送り票`, printBtn, facility, row, detail, names);
    composeHost.append(card(`${row.on_date} の票`, [
      el("p", detail.note || "", "hc-quiet"), lines,
      el("div", null, "hc-inline", printBtn),
    ], {wide: true}));
    composeHost.scrollIntoView?.({block: "nearest"});
  }

  function composeButton() {
    const button = el("button", "＋ 票を発行", "button", {type: "button"});
    button.onclick = () => compose(button);
    return button;
  }

  async function compose(trigger) {
    composeHost.replaceChildren(el("p", "変更の候補を読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/facility-sheet", {facility: facility.facility_id, day}).catch(() => null);
    if (!host.isConnected) return;
    if (!data || !Array.isArray(data.items)) {
      composeHost.replaceChildren(readProblem("変更の候補を読み込めませんでした。", null, () => compose(trigger)));
      return;
    }
    const rows = scopedRows(data.items, "patient");
    const candidates = [];
    for (const row of rows) {
      for (const module of data.modules) {
        for (const item of (row.modules[module.module] || [])) {
          if (!item.basis?.length) continue;  // 根拠のない項目は票に入れない（未確定候補を外へ出さない）
          candidates.push({row, item});
        }
      }
    }
    if (data.unavailable?.length) {
      composeHost.replaceChildren(el("p", "読めない項目があるため、票は発行できません。すべて読めてから発行してください。", "state-note"));
      return;
    }
    if (!candidates.length) {
      composeHost.replaceChildren(el("p", "根拠のある変更の候補はありません。票は発行しません。", "state-note"));
      return;
    }
    drawCompose(trigger, candidates);
  }

  function drawCompose(trigger, candidates) {
    const entries = [];
    const list = el("ul", null, "sheet-compose-list");
    for (const {row, item} of candidates) {
      const who = row.display_name;
      const head = el("p", null, "", el("strong", who), el("span", `　${item.label}`), el("span", `　${item.value}`));
      if (item.caution) head.append(el("p", item.caution, "visit-caution"));
      const include = el("input", null, "", {type: "checkbox"});
      const appliedKind = pickList([["", "いつから（必須）"], ["date", "日付を入れる"], ["finish", "今ある分を飲み切ってから"]]);
      const appliedDate = el("input", null, "", {type: "date", hidden: true});
      appliedKind.onchange = () => {appliedDate.hidden = appliedKind.value !== "date";};
      const prior = pickList(Object.entries(SHEET_PRIOR_CHOICES));
      const watch = el("input", null, "", {type: "text", placeholder: "見ていてほしいこと（任意）", maxLength: 200});
      const fields = el("div", null, "sheet-compose-fields",
        el("label", null, "", include, el("span", " この行を入れる")),
        el("label", null, "", appliedKind, appliedDate),
        el("label", null, "", el("span", "前の薬 "), prior),
        el("label", null, "", watch));
      const rest = [...fields.querySelectorAll("label")].slice(1);
      rest.forEach(node => {node.hidden = true;});
      include.onchange = () => rest.forEach(node => {node.hidden = !include.checked;});
      const entry = {row, item, include, appliedKind, appliedDate, prior, watch};
      entries.push(entry);
      list.append(el("li", null, "sheet-compose-row", head, fields));
    }
    const message = el("p", null, "record-result", {role: "status"});
    const issueBtn = el("button", "確認して発行", "button button-primary", {type: "button"});
    issueBtn.onclick = () => {
      const chosen = [], problems = [];
      for (const entry of entries) {
        if (!entry.include.checked) continue;
        let applied = "";
        if (entry.appliedKind.value === "date") applied = entry.appliedDate.value;
        else if (entry.appliedKind.value === "finish") applied = "今ある分を飲み切ってから";
        if (!applied) {problems.push(`${entry.row.display_name}: いつからかを入れてください`); continue;}
        const prior = entry.prior.value;
        if (!prior) {problems.push(`${entry.row.display_name}: 前の薬の扱いを選んでください`); continue;}
        chosen.push({patient_id: entry.row.patient_id, change_key: sheetLineKey(entry.item),
          content: sheetComposeText(entry.item, applied, prior, entry.watch.value.trim()), applied_on: applied,
          who: entry.row.display_name});
      }
      if (problems.length) {message.textContent = problems.join("。") + "。"; message.focus(); return;}
      if (!chosen.length) {message.textContent = "行を1つ以上入れてください。差の計算だけでは票は出せません。"; message.focus(); return;}
      reviewIssue(trigger, chosen, message);
    };
    composeHost.replaceChildren(card("票に入れる行", [
      el("p", "行ごとに確かめて、入れる行だけに印を付けてください。内部用の情報や未確定の候補は入りません。差の計算だけで票は出しません。", "hc-quiet"),
      el("div", null, "table-scroll", list),
      el("div", null, "hc-inline", issueBtn), message,
    ], {wide: true}));
    trigger.scrollIntoView?.({block: "nearest"});
  }

  async function reviewIssue(trigger, chosen, message) {
    const fields = chosen.map(line => [line.who, line.content]);
    const accepted = await reviewAction({
      title: "申し送り票を発行しますか",
      fields,
      description: "同じ内容の行は版が据え置かれ、変わった行だけ版が上がります。発行のあと行ごとに確認を記録します。印刷やPDFは配付・確認の事実になりません。",
      accept: "発行",
    });
    if (!accepted) return;
    message.textContent = "発行しています…";
    try {
      await hcPost("sheet.issue", {facility: facility.facility_id, on_date: day,
        lines: chosen.map(({patient_id, change_key, content, applied_on}) => ({patient_id, change_key, content, applied_on}))}, {quiet: true});
      composeHost.replaceChildren(el("p", "発行しました。行ごとの確認を記録してください。", "state-note", {role: "status"}));
      await load();
    } catch (error) {
      message.textContent = error.message || "発行できませんでした。";
    }
  }

  const addBar = el("div", null, "hc-inline");
  if (canWriteNonclinical()) addBar.append(composeButton());
  const dayField = field(["day", "票の日付", "date"], day, "sheet-issues");
  const dayInput = dayField.querySelector("input");
  dayInput.onchange = () => {day = dayInput.value; composeHost.replaceChildren();};
  host.prepend(el("div", null, "hc-form", dayField), addBar);
  load();
  return host;
}
