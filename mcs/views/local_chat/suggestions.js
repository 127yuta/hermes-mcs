"use strict";
// Candidate records are separate from visits. Only an explicit adoption goes through the target write.
const POST_CHANGES = {"core.visit_done_from_post": "done", "core.visit_cancelled_from_post": "cancelled"};
// A post can mention a stay without settling its dates, so the operator corrects them before adopting.
// `target` is the open period the change ends. A plan has no `op`: it is shown and never becomes a period.
const STAY_CHANGES = {
  "core.absence_start_from_post": {op: "absence.start", ask: "入院の言及があります。入院中にしますか。", day: "started_on", label: "開始日"},
  "core.absence_end_from_post": {op: "absence.end", ask: "退院の言及があります。入院の最終日を記録しますか。", day: "ended_on", label: "最終日",
    target: "absence"},
  "core.absence_planned_from_post": {ask: "予定の言及があります。期間は登録されません。訪問予定の調整に使ってください。"},
  "core.residency_end_from_post": {op: "residency.end", ask: "退去・転居の言及があります。入居の最終日を記録しますか。", day: "ended_on",
    label: "入居の最終日", target: "residency"},
};
const stayChange = item => Object.hasOwn(STAY_CHANGES, item.kind) ? STAY_CHANGES[item.kind] : null;

function suggestionName(item) {
  if (item.kind_label) return item.kind_label;
  const op = item.payload?.op;
  return op === "visit.create" ? "訪問の追加" : op === "visit.update" ? "訪問の変更" : "台帳の変更候補";
}

function stayFields(item, change) {
  const {event, event_day: day} = item.evidence || {}, fields = [];
  if (item.absence) fields.push(["不在期間", `${ABSENCE_KINDS[item.absence.kind]}　${periodLabel(item.absence)}`]);
  if (item.residency) fields.push(["入居先", [item.residency.facility_name, item.residency.room_label].filter(Boolean).join("　")],
    ["入居開始日", longDay(item.residency.started_on)]);
  if (!change.op) fields.push(["記載の内容", event === "discharge" ? "退院の予定" : "入院の予定"]);
  fields.push([change.op ? change.label : "予定日", day ? longDay(day) : "投稿からは確定できません"]);
  return fields;
}

function suggestedChanges(item) {
  const stay = stayChange(item);
  if (stay) return stayFields(item, stay);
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

function stayIssue(item, source, change) {
  if (item.source_current === false) return "元の投稿と患者の個人部屋の対応を確認できません。";
  if (!source) return "選択中の範囲で根拠の投稿を確認できません。";
  if (item.post_state === "changed") return "元の投稿が変わりました。この候補は採用できません。投稿を確かめ、必要なら患者や施設の画面から記録してください。";
  if (item.post_state) return "元の投稿の現在の内容を確認できません。確認できるまで、この候補は採用できません。必要なら患者や施設の画面から記録してください。";
  if (!change.op) return "";
  const {op, body = {}} = item.payload || {}, target = change.target && item[change.target];
  if (op !== change.op) return "候補と変更内容が一致しません。";
  if (change.target ? !target || target.ended_on || target.version !== body.expected_version :
    body.values?.patient_id !== item.patient_id) return "候補を作成した後に記録が変わりました。現在の記録を確認してください。";
  return "";
}

// The kind of absence and its day stay correctable here; the write checks them again.
function stayDecision(item, change) {
  const target = change.target && item[change.target], today = siteToday();
  const day = reviewDate(change.label, item.evidence?.event_day || "", {min: target?.started_on, max: today});
  const kind = change.op === "absence.start" ? pickList(Object.entries(ABSENCE_KINDS)) : null;
  if (kind) kind.value = item.payload.body.values.kind;
  return {
    controls: [...(kind ? [reviewField("不在の種類（必須）", kind)] : []), day.node],
    collect: () => ({overrides: kind ? {values: {...item.payload.body.values, kind: kind.value, [change.day]: day.input.value}} :
      {[change.day]: day.input.value}}),
  };
}

function suggestionIssue(item, source) {
  const stay = stayChange(item);
  if (stay) return stayIssue(item, source, stay);
  const body = item.payload?.body || {};
  if (Object.hasOwn(POST_CHANGES, item.kind)) {
    if (item.source_current === false) return "元の投稿と患者の個人部屋の対応を確認できません。";
    if (!source) return "選択中の範囲で根拠の投稿を確認できません。";
    if (!item.visit || item.visit.visit_id !== item.evidence.visit_id || item.visit.visit_id !== body.id ||
        item.visit.patient_id !== item.patient_id || item.visit.version !== body.expected_version || item.visit.status !== "planned") {
      return "候補を作成したときの訪問予定と一致しません。現在の予定を確認してください。";
    }
    if (item.payload.op !== "visit.update" || body.values?.status !== POST_CHANGES[item.kind]) {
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
  const changes = suggestedChanges(item), visit = item.visit, stay = stayChange(item);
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
  if (stay) row.append(el("p", stay.ask));
  if (fields.length > 1) row.append(kv(fields.slice(1)));
  if (source) row.append(suggestionPost(source, item.evidence.post_date, current));
  else if (item.evidence?.post_id) row.append(el("p", `根拠の投稿　${item.evidence.post_date || "日付未取得"}（投稿ID ${item.evidence.post_id}）`, "hc-quiet"));
  if (issue) row.append(el("p", issue, "state-note"));
  const task = recordActions(`候補 ${item.suggestion_id}の確認`, reload);
  const accept = el("button", "変更内容を確認", "button button-primary", {type: "button"});
  const reject = el("button", "不採用の理由を選ぶ", "button", {type: "button"});
  const base = () => scopeParams({id: item.suggestion_id, expected_version: item.version, patient_version: item.patient_version});
  if (!issue && (!stay || stay.op) && canChange("core.suggestion", item.status, "adopted")) task.controls.append(accept);
  if (canChange("core.suggestion", item.status, "rejected")) task.controls.append(reject);
  task.controls.classList.add("decision-actions");
  row.append(task.box);
  accept.onclick = () => task.submit(async () => {
    const controls = [];
    if (source) {
      try {controls.push(await readablePost(source));}
      catch {return {notice: "根拠の投稿を取得できません。確認できるまで変更内容は反映されません。"};}
    }
    const decision = stay && stayDecision(item, stay);
    if (decision) controls.push(...decision.controls);
    const compare = stay ? "投稿の記載と日付を照合してください。訪問予定は変わりません。" : "投稿の記載と実際の訪問を照合してください。";
    return {op: "suggestion.accept", body: choice => ({...base(), ...(decision ? choice : {})}),
      review: {title: "候補を採用して記録に反映しますか", fields: stay ? fields.slice(0, -1) : fields, controls,
        description: source ? compare : "採用すると台帳に反映されます。",
        ...(decision && {collect: decision.collect}), accept: "採用して記録に反映"},
      // An edited post stays edited: reading the screen again does not make this candidate adoptable.
      staleNotice: stay && "候補を作った後に投稿か記録が変わったため、保存していません。画面を更新しても採用できないときは、患者や施設の画面から記録してください。",
      onResult: data => decided(row, item, data, `採用して記録に反映しました。${stay?.op === "absence.end" ? AFTER_RETURN : ""}`)};
  });
  reject.onclick = () => {
    const reason = pickList([["", "理由を選択"], ...Object.entries(reasons)]);
    reason.required = true;
    const note = el("textarea", null, "", {rows: 2, maxLength: 200, autocomplete: "off"});
    task.submit({op: "suggestion.reject", body: choice => ({...base(), ...choice}),
      review: {title: "この候補を不採用にしますか", fields, description: "台帳の記録は変更しません。理由は台帳に残ります。",
        controls: [reviewField("不採用の理由（必須）", reason), reviewField("補足（任意・200文字まで）", note)],
        collect: () => reason.value ? {reason: reason.value, note: note.value.trim()} : null, accept: "不採用を記録"},
      onResult: data => decided(row, item, data, "不採用を記録しました。")});
  };
  return row;
}

function suggestionReport(report) {
  const panel = el("div", null, "suggestion-report", {tabIndex: -1, role: "status"});
  const stays = report.absences;
  panel.append(el("strong", `新しい候補 ${report.made + (stays?.made || 0)}件`),
    el("p", `訪問　新しい候補 ${report.made}件。対象の予定 ${report.overdue}件のうち、個人部屋で確認 ${report.examined}件・部屋なし ${report.no_room}件・共有部屋 ${report.shared_rooms || 0}件`));
  if (report.missing) panel.append(el("p", `個人部屋のうち${report.missing}件は未取得の投稿があるか、読み込めませんでした。`, "state-note"));
  if (!stays) {
    panel.append(el("p", "入院・退院・退去の投稿は確認していません。", "state-note"));
    return panel;
  }
  panel.append(el("p", `入院・退院・退去　新しい候補 ${stays.made}件。個人部屋がある患者 ${stays.examined}人`));
  if (stays.missing) panel.append(el("p", `${stays.missing}人の部屋には、未取得か解析できていない投稿があります。`, "state-note"));
  return panel;
}
async function showSuggestions(report = null) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("候補", "投稿と台帳を見比べて、記録への反映を決める");
  const reload = () => {if (current()) return showSuggestions(report);};
  const page = el("div", null, "suggestion-page");
  const make = recordActions("投稿から候補を作成", reload);
  const generate = el("button", "投稿から候補を作る", "button", {type: "button"});
  const sub = el("p", "選択範囲の個人部屋の投稿から、訪問の実施・中止と、入院・退院・退去の記載を探します。候補を作っても台帳は変わりません。", "hc-quiet");
  make.controls.append(generate, sub);
  make.controls.classList.add("suggestion-generate");
  generate.onclick = () => {
    const period = pickList([[7, "直近7日"], [14, "直近14日"], [30, "直近30日"]]);
    period.value = "14";
    make.submit({op: "visit-suggestions.generate", body: days => scopeParams({upto_day: siteToday(), post_days: days}),
      review: {title: "投稿から候補を作りますか", fields: [["患者の範囲", $("hc-scope").selectedOptions[0]?.textContent || "全体"],
        ["訪問", `${longDay(shiftDay(siteToday(), -1))}までの予定と、当日・翌日の親投稿`]],
        controls: [reviewField("入院・退院・退去を探す投稿の期間", period)], collect: () => Number(period.value),
        description: "施設の共有部屋は対象外です。入院・退院・退去は返信も確認し、自事業所の投稿を除きます。台帳やMCSの既読状態は変わりません。",
        accept: "確認待ちの候補を作る"},
      onResult: async data => {if (current()) await showSuggestions(data);}});
  };
  page.append(make.box);
  if (report) page.append(suggestionReport(report));
  const tools = el("div", null, "suggestion-tools");
  const search = el("input", null, "", {type: "search", placeholder: "氏名・患者ID", "aria-label": "表示中の候補から患者を探す", autocomplete: "off"});
  const category = pickList([["", "すべての候補"]]);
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
  let before = null, busy = false, days = 0, appliedSearch = "";
  const filter = () => {
    const key = directoryKey(appliedSearch);
    let visible = 0;
    for (const [row, item] of rows) {
      const group = item.kind_label ? item.kind : "other";
      row.hidden = (category.value && group !== category.value) ||
        !directoryKey(`${item.patient_name || ""} ${item.patient_id || ""}`).includes(key);
      if (!row.hidden) visible++;
    }
    const period = days ? `直近${days}日間の候補` : "候補";
    const text = rows.size || before ? `${period}　${visible} / ${rows.size}件を表示${before ? "（続きあり）" : ""}` :
      `${period}に確認待ちはありません。`;
    count.textContent = !visible && rows.size ? text + "　読み込み済みの候補に一致するものがありません。" : text;
  };
  category.onchange = filter;
  bindDebouncedSearch(search, () => appliedSearch, next => {
    appliedSearch = next;
    filter();
  }, {delay: 0});
  const decided = (row, item, data, message) => {
    if (!current()) return;
    const warning = (data.result?.warnings || []).map(visitWarning).filter(Boolean).join("。");
    const name = item.patient_name ? `${item.patient_name}（患者ID ${item.patient_id}）` : `候補 ${item.suggestion_id}`;
    receipt.textContent = `${name}　${message}${warning}`;
    // Disabling the submitter can leave focus on body. Keep a reader who moved elsewhere in place.
    const resume = row.contains(document.activeElement) || document.activeElement === document.body;
    const visible = [...rows.keys()].filter(candidate => !candidate.hidden);
    const index = visible.indexOf(row);
    rows.delete(row); row.remove(); filter();
    if (resume && index >= 0) {
      const target = visible[index + 1] || visible[index - 1] || receipt;
      target.tabIndex = -1;
      target.focus();
    }
  };
  const load = async () => {
    if (busy || !current()) return;
    busy = true;
    tail.replaceChildren(el("p", "候補を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("hc/suggestions", scopeParams({before}));
      if (!current()) return;
      if (!Array.isArray(data.items)) throw new Error();
      const kinds = data.kinds || {};
      if (category.options.length === 1) {
        for (const [key, text] of [...Object.entries(kinds), ["other", "その他"]]) category.append(el("option", text, "", {value: key}));
      }
      let first = null;
      for (const item of data.items) {
        if (hc.scope !== "all" && !scopeAllowsPatient(item.patient_id)) continue;
        item.kind_label = kinds[item.kind];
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
