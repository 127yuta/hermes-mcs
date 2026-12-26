"use strict";
// Candidate records are separate from visits. Only an explicit adoption goes through the target write.
const POST_CHANGES = {
  "core.visit_done_from_post": ["実施の候補", "done"],
  "core.visit_cancelled_from_post": ["中止の候補", "cancelled"],
};

function suggestionName(item) {
  const change = POST_CHANGES[item.kind];
  if (Array.isArray(change)) return change[0];
  const op = item.payload?.op;
  return op === "visit.create" ? "訪問の追加" : op === "visit.update" ? "訪問の変更" : "台帳の変更候補";
}

function suggestedChanges(item) {
  const request = item.payload?.body || {}, values = request.values || {};
  const labels = {visit_date: "訪問日", start_time: "開始", staff_id: "担当", status: "訪問の状態", note: "メモ",
    patient_id: "患者ID", round_id: "巡回ID", series_id: "繰り返しID", kind: "種類"};
  const display = (key, value) => {
    if (key === "status") return VISIT_STATUS[value] || value;
    if (key === "staff_id") return staffLabel(value);
    if (key === "kind") return kindLabel(value);
    if (key === "visit_date" && value) return longDay(value);
    return value == null || value === "" ? "未設定" : String(value);
  };
  const fields = [];
  for (const [key, value] of Object.entries(values)) {
    const before = item.visit && Object.hasOwn(item.visit, key) ? display(key, item.visit[key]) : null;
    const after = display(key, value);
    fields.push([labels[key] || key, before && before !== after ? `${before} → ${after}` : after]);
  }
  return fields;
}

function suggestionSource(item) {
  const {post_id, project_id} = item.evidence || {};
  if (!Number.isSafeInteger(post_id) || !Number.isSafeInteger(project_id) || item.source_current === false ||
      !scopeAllowsProject(project_id)) return null;
  return {message_id: post_id, project_id};
}

function suggestionIssue(item, source) {
  const body = item.payload?.body || {};
  if (Object.hasOwn(POST_CHANGES, item.kind)) {
    if (item.source_current === false) return "元の投稿と患者の個人部屋の対応を確認できません。";
    if (!source) return "選択中の範囲で根拠の投稿を確認できません。";
    if (!item.visit || item.visit.visit_id !== item.evidence.visit_id || item.visit.visit_id !== body.id ||
        item.visit.patient_id !== item.patient_id || item.visit.version !== body.expected_version || item.visit.status !== "planned") {
      return "候補を作成したときの訪問予定と一致しません。現在の予定を確認してください。";
    }
    if (item.payload.op !== "visit.update" || body.values?.status !== POST_CHANGES[item.kind][1]) {
      return "候補と変更内容が一致しません。";
    }
    if (body.values.status === "done" && !item.visit.staff_id) return "担当未定のため、訪問の実施は担当者を確認して訪問画面から記録してください。";
  }
  if (item.payload?.op === "visit.update" && (!item.visit || item.visit.version !== body.expected_version)) {
    return "候補の対象になった訪問が変わっています。最新の内容を確認してください。";
  }
  if (item.payload?.op === "visit.update" && body.values?.status && body.values.status !== item.visit.status &&
      !canChange("core.visit", item.visit.status, body.values.status)) {
    return "現在の訪問の状態からは、候補の状態へ変更できません。";
  }
  if (!item.payload?.op || !Object.keys(body.values || {}).length) return "反映する変更内容を確認できません。";
  if (body.values?.patient_id && body.values.patient_id !== item.patient_id) return "訪問先と候補の患者が一致しません。";
  return "";
}

function suggestionPost(source, when, current) {
  const box = el("details", null, "suggestion-source");
  const area = el("div");
  let loading = false;
  const load = async () => {
    if (loading) return;
    loading = true;
    area.replaceChildren(el("p", "根拠の投稿を読み込んでいます…", "hc-quiet"));
    try {
      const post = await readablePost(source);
      if (current()) area.replaceChildren(post);
    } catch {
      if (current()) area.replaceChildren(readProblem("投稿の全文を取得できませんでした。内容は未確認です。", null, load));
    } finally {loading = false;}
  };
  box.ontoggle = () => {if (box.open && !area.firstChild) load();};
  box.append(el("summary", null, "", "根拠の投稿を読む ", el("span", when || "日付未取得")), area);
  return box;
}

function suggestionRow(item, reasons, current, reload, decided) {
  const title = suggestionName(item), source = suggestionSource(item), issue = suggestionIssue(item, source);
  const changes = suggestedChanges(item), visit = item.visit;
  const patient = item.patient_id ? patientRef({patient_id: item.patient_id, name: item.patient_name || "氏名未取得"}) :
    ["対象", "患者の指定なし"];
  const heading = el("h3", null, "suggestion-heading", el("span", patient[1]), chip(title, "info"));
  const subject = [patient];
  if (visit) {
    subject.push(["訪問日時", `${longDay(visit.visit_date)} ${visit.start_time || "時刻未定"}`],
      ["対象の訪問", `${kindLabel(visit.kind)}（訪問ID ${visit.visit_id}）`], ["現在の担当", staffLabel(visit.staff_id)]);
  }
  const fields = [...subject, ...changes];
  const row = el("article", null, "card suggestion-row", heading);
  if (fields.length > 1) row.append(kv(fields.slice(1)));
  if (source) row.append(suggestionPost(source, item.evidence.post_date, current));
  else if (item.evidence?.post_id) row.append(el("p", `根拠の投稿　${item.evidence.post_date || "日付未取得"}（投稿ID ${item.evidence.post_id}）`, "hc-quiet"));
  if (issue) row.append(el("p", issue, "state-note"));
  const task = recordActions(`候補 ${item.suggestion_id}の確認`, reload);
  const accept = el("button", "変更内容を確認", "button button-primary", {type: "button"});
  const reject = el("button", "不採用の理由を選ぶ", "button", {type: "button"});
  const base = () => scopeParams({id: item.suggestion_id, expected_version: item.version, patient_version: item.patient_version});
  if (!issue && canChange("core.suggestion", item.status, "adopted")) task.controls.append(accept);
  if (canChange("core.suggestion", item.status, "rejected")) task.controls.append(reject);
  task.controls.classList.add("decision-actions");
  row.append(task.box);
  accept.onclick = () => task.submit(async () => {
    const controls = [];
    if (source) {
      try {controls.push(await readablePost(source));}
      catch {return {notice: "根拠の投稿を取得できません。確認できるまで変更内容は反映されません。"};}
    }
    return {op: "suggestion.accept", body: base(),
      review: {title: "候補を採用して記録に反映しますか", fields, controls,
        description: source ? "投稿の記載と実際の訪問を照合してください。" : "採用すると台帳に反映されます。",
        accept: "採用して記録に反映"},
      onResult: data => decided(row, item, data, "採用して記録に反映しました。")};
  });
  reject.onclick = () => {
    const reason = pickList([["", "理由を選択"], ...Object.entries(reasons)]);
    reason.required = true;
    const note = el("textarea", null, "", {rows: 2, maxLength: 200, autocomplete: "off"});
    task.submit({op: "suggestion.reject", body: choice => ({...base(), ...choice}),
      review: {title: "この候補を不採用にしますか", fields, description: "訪問記録は変更しません。理由は台帳に残ります。",
        controls: [reviewField("不採用の理由（必須）", reason), reviewField("補足（任意・200文字まで）", note)],
        collect: () => reason.value ? {reason: reason.value, note: note.value.trim()} : null, accept: "不採用を記録"},
      onResult: data => decided(row, item, data, "不採用を記録しました。")});
  };
  return row;
}

function suggestionReport(report) {
  const panel = el("div", null, "suggestion-report", {tabIndex: -1, role: "status"});
  panel.append(el("strong", `新しい候補 ${report.made}件`),
    el("p", `対象の予定 ${report.overdue}件のうち、個人部屋で確認 ${report.examined}件・部屋なし ${report.no_room}件・共有部屋 ${report.shared_rooms || 0}件`));
  if (report.missing) panel.append(el("p", `個人部屋のうち${report.missing}件は未取得の投稿があるか、読み込めませんでした。`, "state-note"));
  return panel;
}
async function showSuggestions(report = null) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("候補", "投稿と訪問予定を見比べて、記録への反映を決める");
  const reload = () => {if (current()) return showSuggestions(report);};
  const page = el("div", null, "suggestion-page");
  const make = recordActions("投稿から訪問の候補を作成", reload);
  const generate = el("button", "投稿から候補を作る", "button", {type: "button"});
  const sub = el("p", "選択範囲内で昨日までの訪問予定と個人部屋の投稿を照合します。候補を作っても訪問記録は変わりません。", "hc-quiet");
  make.controls.append(generate, sub);
  make.controls.classList.add("suggestion-generate");
  generate.onclick = () => make.submit({op: "visit-suggestions.generate", body: scopeParams({upto_day: siteToday()}),
    review: {title: "投稿から候補を作りますか", fields: [["患者の範囲", $("hc-scope").selectedOptions[0]?.textContent || "全体"],
      ["訪問日", `${longDay(shiftDay(siteToday(), -1))}まで`], ["照合する投稿", "訪問当日と翌日の保存済みの親投稿"]],
      description: "実施や中止に関する記載を探します。返信と施設の共有部屋は対象外です。訪問予定やMCSの既読状態は変わりません。",
      accept: "確認待ちの候補を作る"},
    onResult: async data => {if (current()) await showSuggestions(data);}});
  page.append(make.box);
  if (report) page.append(suggestionReport(report));
  const tools = el("div", null, "suggestion-tools");
  const search = el("input", null, "", {type: "search", placeholder: "氏名・患者ID", "aria-label": "表示中の候補から患者を探す", autocomplete: "off"});
  const category = pickList([["", "すべての候補"], ...Object.entries(POST_CHANGES).map(([key, [text]]) => [key, text]), ["other", "その他"]]);
  category.setAttribute("aria-label", "候補の種類");
  const count = el("p", null, "hc-quiet", {role: "status"});
  const receipt = el("p", null, "decision-receipt", {role: "status", tabIndex: -1});
  const list = el("div", null, "suggestion-list");
  const tail = el("div", null, "suggestion-next");
  tools.append(search, category);
  tools.hidden = true;
  page.append(tools, count, receipt, list, tail);
  hcMain(officePage("suggestions", page));
  const rows = new Map();
  let before = null, busy = false, days = 0;
  const filter = () => {
    const key = directoryKey(search.value);
    let visible = 0;
    for (const [row, item] of rows) {
      const group = Object.hasOwn(POST_CHANGES, item.kind) ? item.kind : "other";
      row.hidden = (category.value && group !== category.value) ||
        !directoryKey(`${item.patient_name || ""} ${item.patient_id || ""}`).includes(key);
      if (!row.hidden) visible++;
    }
    const period = days ? `直近${days}日間の候補` : "候補";
    count.textContent = rows.size || before ? `${period}　${visible} / ${rows.size}件を表示${before ? "（続きあり）" : ""}` :
      `${period}に確認待ちはありません。`;
    if (!visible && rows.size) count.textContent += "　読み込み済みの候補に一致するものがありません。";
  };
  search.oninput = category.onchange = filter;
  const decided = (row, item, data, message) => {
    if (!current()) return;
    const warning = (data.result?.warnings || []).map(visitWarning).filter(Boolean).join("。");
    const name = item.patient_name ? `${item.patient_name}（患者ID ${item.patient_id}）` : `候補 ${item.suggestion_id}`;
    receipt.textContent = `${name}　${message}${warning}`;
    rows.delete(row); row.remove(); filter(); receipt.focus();
  };
  const load = async () => {
    if (busy || !current()) return;
    busy = true;
    tail.replaceChildren(el("p", "候補を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("hc/suggestions", scopeParams({before}));
      if (!current()) return;
      if (!Array.isArray(data.items)) throw new Error();
      let first = null;
      for (const item of data.items) {
        if (hc.scope !== "all" && !scopeAllowsPatient(item.patient_id)) continue;
        const row = suggestionRow(item, data.reject_reasons || {}, current, reload, decided);
        rows.set(row, item); list.append(row);
        first ||= row;
      }
      if (before && first) {first.tabIndex = -1; first.focus();}
      before = data.next_before; days = data.retention_days;
      tools.hidden = !rows.size && !before;
      filter();
      tail.replaceChildren();
      if (before) tail.append(el("button", "次の候補を読み込む", "button", {type: "button", onclick: load}));
    } catch (error) {
      if (current()) tail.replaceChildren(readProblem("確認待ちの候補を取得できませんでした。", error, load));
    } finally {busy = false;}
  };
  if (report) page.querySelector(".suggestion-report").focus();
  await load();
}
officeScreens.register("suggestions", {label: "候補", order: 20, show: () => showSuggestions()});
