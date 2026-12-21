"use strict";

// The date list is a capacity check. Only the second step knows travel, waiting and the final visit times.
function routeNeedText(row) {
  const source = {adjusted: "薬剤師の補正", issue_day_substituted: "発行日から推定", entered_end: "終了日を入力"};
  const when = row.preferred_start || row.preferred_end ? "希望 " + (row.preferred_start || "") + "〜" + (row.preferred_end || "") : "";
  const days = row.preferred_weekdays?.split(",").filter(Boolean).map(i => "月火水木金土日"[Number(i)]).join("");
  return ["薬切れ見込み " + dayLabel(row.runout), source[row.source], days ? days + "曜" : "", when,
    row.short_notice ? "目安より遅い候補" : ""].filter(Boolean).join(" ・ ");
}

function routeCandidatesList(data, selectDay, substitute) {
  const box = el("div", null, "suggest-candidates"), checks = [];
  const check = (row, title, note, assigned) => {
    const input = el("input", null, "", {type: "checkbox", checked: !assigned});
    checks.push({input, row});
    box.append(el("label", null, "suggest-item", input, el("span", null, "", el("b", title), el("small", note))));
  };
  const group = (title, rows, show) => {
    if (rows.length) box.append(el("details", null, "map-times", el("summary", title + "　" + rows.length + "件"), rows.map(show)));
  };
  const line = (row, action) => el("div", null, "suggest-item", el("span", null, "",
    el("b", patientRef(row)[1]), el("small", routeNeedText(row))), action);
  if (substitute) {
    const {primary, row} = substitute;
    box.append(el("p", staffLabel(primary) + " の代行案です。ケアチームの担当は変わりません。", "state-note"),
      line(row, mapAction("担当者の候補に戻る", () => selectDay(substitute.day, primary))));
  } else {
    const today = data.items.filter(row => row.day === data.date);
    box.append(el("h4", dayLabel(data.date) + "の新規候補　" + today.length + "件"));
    if (!today.length) box.append(el("p", "新規候補がなくても、登録済みの予定でルートを作れます。", "hc-quiet"));
    for (const row of today) check(row, patientRef(row)[1], routeNeedText(row), false);
    if (data.unassigned.length) box.append(el("h4", "担当未定の予定　" + data.unassigned.length + "件"));
    for (const row of data.unassigned) check(row, visitIdentity(row), [row.start_time || "時刻未定",
      row.time_confirmed ? "連絡済み・固定" : "", kindLabel(row.kind)].filter(Boolean).join(" ・ "), true);
    const other = data.items.filter(row => row.day && row.day !== data.date).sort((a, b) => a.day.localeCompare(b.day));
    group("別日の候補", other, row => line(row, mapAction(dayLabel(row.day) + "で組む", () => selectDay(row.day, data.staff_id))));
    group("代行できる薬剤師", data.items.filter(row => row.alternative), row => {
      const alt = row.alternative;
      return line(row, mapAction(dayLabel(alt.day) + " " + staffLabel(alt.staff_id) + " で試算",
        () => selectDay(alt.day, alt.staff_id, {row, primary: data.staff_id, day: data.date})));
    });
    const reasons = {due: "見込み日が訪問日以前", incomplete: "服用期間を確認", no_slot: "条件に合う空きなし"};
    group("要確認", data.items.filter(row => reasons[row.reason] && !row.alternative),
      row => line(row, el("span", reasons[row.reason], "state-note")));
    group("見込み日が不明・要確認", data.missing, row => el("p", patientRef(row)[1], "suggest-item"));
    group("訪問の登録あり", data.items.filter(row => row.reason === "scheduled"),
      row => line(row, el("span", dayLabel(row.existing) + "に登録済み")));
  }
  return {box, checks};
}

function routeUrgentPicker(current, changed) {
  const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "氏名・フリガナ・患者ID"});
  const pick = pickList([["", "患者を選択"]]), note = el("span", null, "hc-quiet", {role: "status"});
  const minutes = el("input", null, "", {type: "number", value: 60, min: 1, max: 600, inputMode: "numeric"});
  const summary = el("summary", "緊急訪問を追加");
  const box = el("details", null, "map-times suggest-urgent", summary, el("div", null, "map-tools",
    mapField("患者を探す", search), mapField("緊急訪問の患者", pick), mapField("新規の訪問時間（分）", minutes)), note,
    el("p", "同じ担当者に当日の予定があれば、その訪問を優先します。連絡済みの時刻は固定します。", "hc-quiet"));
  let people = null, loading = false;
  function update() {
    const patient = Number(pick.value);
    summary.textContent = patient ? "緊急訪問　" + pick.selectedOptions[0].textContent : "緊急訪問を追加";
    minutes.disabled = !patient;
    changed(patient);
  }
  function filter() {
    const key = directoryKey(search.value);
    const available = (people || []).filter(p => p.in_launch_scope !== false && scopeAllowsPatient(p.patient_id) &&
      p.status === "active" && directoryKey([p.name, p.kana, p.patient_id].join(" ")).includes(key));
    pick.replaceChildren(el("option", available.length ? "選択なし" : "該当する患者がいません", "", {value: ""}),
      ...available.map(row => el("option", patientRef(row)[1], "", {value: String(row.patient_id)})));
    pick.disabled = !available.length;
  }
  pick.disabled = minutes.disabled = true;
  box.ontoggle = async () => {
    if (!box.open || loading || people) return;
    loading = true; note.textContent = "患者を読み込んでいます…";
    try {
      const rows = await readPatientRows();
      if (current() && box.isConnected) {people = rows; filter(); note.textContent = "";}
    } catch {if (current()) note.textContent = "患者を読み込めませんでした。開き直してください。";}
    finally {loading = false;}
  };
  search.oninput = () => {const selected = pick.value; filter(); if (selected) update();};
  pick.onchange = update;
  return {box, values: () => pick.value ? {urgent_patient_id: Number(pick.value), urgent_minutes: minutes.valueAsNumber} : {}};
}

function routeHistory(data, reload) {
  if (!data.history.length) return null;
  const box = el("details", null, "map-times route-history", el("summary", "この日の反映履歴・元に戻す"));
  for (const row of data.history) {
    const label = postTime(row.at) + "　" + row.actor_name + "　" + row.item_count + "件";
    const item = el("div", null, "suggest-item", el("span", label));
    if (row.status === "confirmed") {
      const actions = recordActions(label, reload);
      actions.controls.append(mapAction("元に戻す", () => actions.submit(() => reverseRoute(row, data))));
      item.append(actions.box);
    } else item.append(chip("復元済み", "muted"));
    box.append(item);
  }
  return box;
}

async function reverseRoute(row, data) {
  const plan = await api("hc/visit-batch", {id: row.batch_id, plan: 1});
  if (plan.batch?.batch_id !== row.batch_id || plan.batch.kind !== "core.route" ||
      !completeVisitPreview(plan.items, row.item_count) || !plan.digest ||
      plan.items.some(item => typeof item.revertible !== "boolean" || !scopeAllowsPatient(item.patient_id))) throw new Error("preview");
  const count = plan.items.filter(item => item.revertible).length;
  if (!count) return {notice: "実施済み、または反映後に変更されたため、元に戻せる予定はありません。"};
  const lines = plan.items.map(item => {
    let label;
    if (!item.revertible) label = "変更なし ・ " + (BATCH_SKIPS[item.skip_reason] || "復元できません");
    else if (item.operation === "create") label = "追加した予定を取り消す";
    else {
      const before = JSON.parse(item.before_json);
      label = "→ " + (before.start_time || "時刻未定") + " " + staffLabel(before.staff_id);
    }
    return el("li", [visitIdentity(item), visitWhen(item), label].join("　"));
  });
  return {op: "visit-batch.revert", body: {id: row.batch_id, expected_digest: plan.digest},
    review: {title: "訪問予定を" + count + "件元に戻しますか", fields: [["反映日時", postTime(row.at)], ["担当", staffLabel(data.staff_id)]],
      controls: [el("ul", null, "visit-review-list", lines)], accept: count + "件を元に戻す"},
    saved: "訪問予定を" + count + "件元に戻しました。"};
}

function routeChangeList(plan) {
  return el("ul", null, "visit-review-list", plan.changes.map(row => {
    const when = row.visit_id ? (row.before || "時刻未定") + " → " + row.after : "新規 " + row.after;
    return el("li", [patientRef(row)[1], when, row.urgent ? "緊急対応" : "", kindLabel(row.kind),
      row.visit_id && !row.assigned ? "担当を設定" : "", row.series ? "定期予定の今回分だけ変更" : ""].filter(Boolean).join("　"));
  }));
}

function routeConfirmation(plan, request, substitute, reload) {
  const excluded = plan.excluded.filter(row => row.visit_id < 0);
  const box = el("section", null, "suggest-confirm");
  const count = plan.changes.length;
  if (plan.over_target) box.append(el("p", "この日の訪問件数が担当者の目安を超えます。", "state-note"));
  if (plan.blocked) box.append(el("p", "登録済みの予定または緊急訪問が収まりません。下の理由を確認して、条件を調整してください。", "state-note"));
  else if (!count) box.append(el("p", "反映する変更はありません。", "hc-quiet"));
  if (!plan.can_apply || !count) return box;
  const actions = recordActions("訪問予定に反映", reload);
  const omitted = excluded.length ? "今回追加しない候補 " + excluded.length + "件" : "";
  const review = () => ({
    op: "route.apply", body: {...request, confirmed: true, review: plan.review},
    verify: data => data.ok === true && data.count === count && Number.isSafeInteger(data.batch_id),
    review: {
      title: "訪問予定に" + count + "件の変更を反映しますか",
      fields: [["訪問日", longDay(plan.date)], ["担当薬剤師", staffLabel(plan.staff_id)],
        ["移動", (plan.mode === "estimate" ? "直線距離からの概算" : "地域の道路") + " ・ " + plan.departure + "発 → " + plan.return_at + "帰着"],
        ...(substitute ? [["代行元", staffLabel(substitute.primary) + "（ケアチームは変更しません）"]] : [])],
      description: "患者への連絡は行いません。" + (plan.over_target ? "担当者の1日の目安を超えます。" : ""),
      controls: [routeChangeList(plan), ...(omitted ? [el("h3", omitted), el("ul", null, "visit-review-list",
        excluded.map(row => el("li", visitIdentity(row) + "　" + (ROUTE_REASON[row.reason] || "要確認"))))] : [])],
      accept: count + "件を反映"
    },
    saved: "訪問予定に" + count + "件の変更を反映しました。自動提案の反映履歴から元に戻せます。",
    staleNotice: "確認中に予定・担当・位置・時刻などが変わりました。再計算してください。"
  });
  actions.controls.append(mapAction("変更を確認して反映", () => actions.submit(review()), "button button-primary"));
  box.append(el("h4", "変更する予定　" + count + "件"), routeChangeList(plan));
  if (omitted) box.append(el("p", omitted, "state-note"));
  box.append(actions.box);
  return box;
}

function pharmacyRouteSuggestions(box, {date, staff, current, locate}) {
  const people = hc.staff.filter(p => p.active && p.qualifications?.includes("pharmacy.pharmacist"));
  if (!people.length) {
    box.append(el("p", "在籍中の薬剤師がいません。職員の資格と在籍状況を確認してください。", "state-note"));
    return null;
  }
  const person = pickList(people.map(p => [p.staff_id, staffOptionLabel(p)]));
  person.value = String([staff, hc.actor, people[0].staff_id].find(id => people.some(p => p.staff_id === id)));
  const today = siteToday(), day = el("input", null, "", {type: "date", required: true, min: today, value: date < today ? today : date});
  const number = (value, min, max) => el("input", null, "", {type: "number", min, max, value, required: true, inputMode: "numeric"});
  const minutes = number(60, 1, 600), lead = number(2, 1, 7), buffer = number(5, 0, 60);
  const criteria = el("details", null, "map-times", el("summary", "候補日の条件・予備時間"),
    el("div", null, "map-tools", mapField("薬切れ見込みの何日前", lead), mapField("新規の訪問時間（分）", minutes),
      mapField("1件の予備時間（分）", buffer)), el("p", "駐車場からの往復の徒歩は、予備時間とは別に計算します。", "hc-quiet"));
  const top = el("form", null, "suggest-criteria", el("div", null, "map-tools", mapField("担当薬剤師", person),
    mapField("訪問日", day), el("button", "候補を更新", "button", {type: "submit"})), criteria);
  const status = el("p", null, "map-status", {role: "status"}), inputs = el("div"), history = el("div");
  const progress = el("p", null, "map-status", {role: "status"});
  const output = el("div", null, "suggest-output", {tabIndex: -1}), editor = el("div");
  box.append(top, status, inputs, progress, output, editor, history);
  let generation = 0, calculation = 0, drawing = null, lastPlan = null, substitute = null;
  const reload = () => changeScheduleDay(day.value);
  const failure = error => ({
    project_not_allowed: "表示できる患者の範囲が変わりました。画面を読み直してください。",
    version_conflict: "予定や担当が変わったか、同じ患者に別の予定があります。候補を更新して確認してください。",
    not_qualified: "操作者と担当薬剤師の資格・在籍状況を確認してください。",
    route_unavailable: "薬局の位置と道路データを確認してください。位置の登録後は、直線距離でも概算できます。",
    route_failed: "ルートを計算できませんでした。対象を減らして再計算してください。",
    payload_too_large: "訪問件数が多すぎます。対象を絞ってください。",
    bad_request: "日付、稼働時間、出発・帰着時刻、休憩の開始と終了を確認してください。"
  }[error.code] || error.message);
  function clearResult(keepOrder = false) {
    calculation++; drawing?.clear(); drawing = null; output.replaceChildren();
    if (!keepOrder) {editor.replaceChildren(); lastPlan = null;}
    if (keepOrder) progress.textContent = "順番または対象を変更しました。再計算してください。";
    else progress.textContent = "";
  }
  function reset() {
    generation++; clearResult(); inputs.replaceChildren(); history.replaceChildren(); status.textContent = "";
  }
  function selectDay(value, id, alternate = null) {
    day.value = value; person.value = String(id); substitute = alternate;
    load();
    top.scrollIntoView?.({block: "nearest"});
  }
  async function load() {
    reset();
    if (!current() || !top.reportValidity()) return;
    const token = generation, active = () => current() && token === generation;
    const params = {module: "pharmacy", date: day.value, staff: Number(person.value), ...patientFilter(),
      minutes: minutes.valueAsNumber, buffer: buffer.valueAsNumber, lead_days: lead.valueAsNumber};
    status.textContent = "希望時間と担当者の空きを確認しています…";
    try {
      const data = await hcPost("route.candidates", params, {quiet: true});
      if (!active()) return;
      if (data.staff_id !== params.staff || data.date !== params.date) throw new Error("候補を更新してください。");
      status.textContent = [scopeLabel(), data.work_start + "〜" + data.work_end, "1日" + data.target + "件が目安",
        "薬切れ見込みの" + params.lead_days + "日前を優先", "予備" + params.buffer + "分／件"].join(" ・ ");
      present(data, params, active);
    } catch (error) {if (active()) status.textContent = failure(error);}
  }
  function present(data, params, active) {
    const list = routeCandidatesList(data, selectDay, substitute);
    const flexible = el("input", null, "", {type: "checkbox"});
    const from = pickList([["", "薬局"]]);
    if (data.previous) from.append(el("option", "直前の訪問先 ・ " + patientRef(data.previous)[1], "", {value: String(data.previous.visit_id)}));
    const timing = routeTiming(), mode = pickList([["roads", "地域の道路で計算"], ["estimate", "直線距離で概算"]]);
    const travel = el("p", null, "hc-quiet");
    const updateTravel = () => {travel.textContent = mode.value === "estimate" ?
      "直線距離を時速30km、別の地点への移動は最短5分で概算します。実際の道路や渋滞は反映しません。" :
      "道路の種類から移動時間を見積もります。渋滞や一時的な通行止めは反映しません。";};
    updateTravel(); mode.onchange = updateTravel;
    const make = el("button", "ルートを提案", "button button-primary", {type: "submit"});
    let urgent = 0;
    const picker = !substitute && routeUrgentPicker(active, patient => {
      if (patient && !urgent) {
        for (const {input} of list.checks) input.checked = false;
      }
      for (const {input, row} of list.checks) {
        const same = patient === row.patient_id;
        input.disabled = same && !row.visit_id;
        if (same) input.checked = Boolean(row.visit_id);
      }
      flexible.checked = Boolean(patient);
      urgent = patient;
      make.textContent = patient ? "緊急訪問を含めて再計算" : "ルートを提案";
      clearResult();
    });
    const controls = el("form", null, "suggest-form", picker ? picker.box : null, list.box,
      el("div", null, "map-tools", mapField("出発地", from), mapField("移動時間", mode)),
      travel, timing.timing, el("label", null, "hc-field hc-check", flexible, el("span", "未連絡の予定は時刻を組み直す")),
      el("p", "連絡済み・実施済み・開始時刻を過ぎた予定と巡回の時刻は固定します。反映前に変更点を確認できます。", "hc-quiet"),
      el("div", null, "map-buttons", make));
    const batches = routeHistory(data, reload);
    if (batches) history.append(batches);
    inputs.append(controls);
    controls.oninput = () => {make.disabled = false; clearResult();};
    controls.onsubmit = event => {event.preventDefault(); return calculate();};
    async function calculate(extra = {}) {
      if (!active() || make.disabled || !controls.reportValidity()) return;
      const request = {...params, flexible: flexible.checked, patient_ids: [], unassigned_ids: [],
        options: {mode: mode.value, ...timing.values(), ...extra}, ...(picker ? picker.values() : {})};
      if (substitute) {
        request.patient_ids.push(substitute.row.patient_id);
        request.substitute_for = substitute.primary;
      }
      for (const {input, row} of list.checks) {
        if (!input.checked || input.disabled) continue;
        if (row.visit_id) request.unassigned_ids.push(row.visit_id);
        else request.patient_ids.push(row.patient_id);
      }
      if (from.value) request.from_visit = Number(from.value);
      const previous = lastPlan;
      clearResult(Boolean(extra.order));
      const token = calculation, live = () => active() && token === calculation;
      make.disabled = true; editor.inert = true;
      progress.textContent = "訪問順、移動と待ち時間を計算しています…";
      try {
        const plan = await hcPost("route.suggest", request, {quiet: true});
        if (!live()) return;
        const map = el("div", null, "map-drawing"), result = el("div", null, "route-result");
        const highlight = key => {
          if (!live()) return;
          const item = plan.map.items.find(item => item.key === key);
          if (item && !item.position) return locate(key);
          drawing?.draw(key, null, plan);
          map.scrollIntoView?.({block: "nearest"});
        };
        const heading = longDay(plan.date) + "　" + staffLabel(plan.staff_id);
        output.append(el("h4", heading), el("p", [plan.from_previous ? "直前の訪問先から出発" : "薬局から出発",
          plan.mode === "estimate" ? "直線距離からの概算" : "地域の道路で試算"].join(" ・ "), "hc-quiet"),
          el("div", null, "map-split", map, result));
        routeTable(result, plan, highlight, previous);
        drawing = visitDrawing(map, plan.map, highlight);
        drawing.draw("", null, plan);
        output.append(routeConfirmation(plan, request, substitute, reload));
        editor.replaceChildren();
        if (plan.choices.length) editor.append(routeOrderEditor(plan, request.options, calculate, () => clearResult(true)));
        lastPlan = plan;
        progress.textContent = plan.placed + "件を配置しました。まだ訪問予定には反映していません。";
        output.focus({preventScroll: true}); output.scrollIntoView?.({block: "start"});
      } catch (error) {
        if (!live()) return;
        drawing?.clear(); drawing = null; output.replaceChildren();
        progress.textContent = failure(error);
        if (["project_not_allowed", "not_qualified", "actor_required"].includes(error.code)) {reset(); status.textContent = failure(error);}
      } finally {
        if (live()) {make.disabled = false; editor.inert = false;}
      }
    }
  }
  top.onsubmit = event => {event.preventDefault(); return load();};
  top.oninput = () => {substitute = null; reset();};
  top.onchange = () => load();
  load();
  return reset;
}
