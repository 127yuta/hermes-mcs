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

function prioritizeRouteVisit(checks, patient, previous) {
  for (const {input, row} of checks) {
    if (patient && !previous) input.checked = false;
    const same = patient === row.patient_id;
    input.disabled = same && !row.visit_id;
    if (row.can_prioritize && (same || previous === row.patient_id)) input.checked = same;
  }
}

function routeUrgentPicker(changed) {
  const minutes = el("input", null, "", {type: "number", value: 60, min: 1, max: 600, disabled: true, inputMode: "numeric"});
  const summary = el("summary", "緊急訪問を追加");
  const patient = scheduledPatientPicker("緊急訪問の患者", {changed: id => {
    summary.textContent = id ? "緊急訪問　" + patientRef(patient.selected())[1] : "緊急訪問を追加";
    minutes.disabled = !id;
    changed(id);
  }});
  const box = el("details", null, "map-times suggest-urgent", summary, el("div", null, "map-tools",
    ...patient.fields, mapField("新規の訪問時間（分）", minutes)), patient.note,
    el("p", "同じ担当者に当日の定期・緊急訪問があれば、その訪問を優先します。連絡済みの時刻は固定します。", "hc-quiet"));
  box.ontoggle = () => {if (box.open) return patient.load();};
  return {box, values: () => patient.pick.value ? {urgent_patient_id: Number(patient.pick.value), urgent_minutes: minutes.valueAsNumber} : {}};
}

function routeActivityPicker(data, invalidate) {
  const items = [], kind = pickList(data.activities.map(code => [code, kindLabel(code)]));
  const summary = el("summary", "同行・集金・契約などを追加");
  const time = el("input", null, "", {type: "time"}), minutes = el("input", null, "",
    {type: "number", min: 1, max: 600, inputMode: "numeric", value: 30});
  const confirmed = el("input", null, "", {type: "checkbox", disabled: true});
  const resetContact = () => {confirmed.checked = false; confirmed.disabled = !time.value;};
  const patient = scheduledPatientPicker("訪問先の患者", {changed: resetContact});
  const rows = el("div", null, "suggest-activities"), note = el("p", null, "hc-quiet", {role: "status"});
  const add = mapAction("案に追加", () => {
    const row = patient.selected();
    if (!row) {note.textContent = "訪問先の患者を選択してください。"; patient.pick.focus(); return;}
    if (!minutes.value || !minutes.checkValidity() || !time.checkValidity()) {
      note.textContent = "所要時間を1〜600分で入力し、時刻を確認してください。"; return;
    }
    if (items.some(item => item.patient_id === row.patient_id && item.kind === kind.value)) {
      note.textContent = "同じ患者の同じ用件がすでに入っています。"; return;
    }
    const values = {patient_id: row.patient_id, kind: kind.value, minutes: minutes.valueAsNumber,
      start_time: time.value || null, time_confirmed: confirmed.checked};
    items.push({...values, name: row.name});
    time.value = ""; resetContact(); patient.reset(); note.textContent = "";
    draw();
  });
  time.oninput = kind.onchange = resetContact;
  const box = el("details", null, "map-times suggest-activity", summary,
    el("div", null, "map-tools", mapField("用件", kind), ...patient.fields), patient.note,
    el("div", null, "map-tools", mapField("所要時間（分）", minutes), mapField("開始時刻（空欄なら自動）", time)),
    el("label", null, "hc-field hc-check", confirmed, el("span", visitTimeSpec[1])),
    el("p", "患者宅や入居先への立ち寄りを追加します。開始時刻を入力すると、今回の案では固定します。", "hc-quiet"),
    el("div", null, "map-buttons", add, note));
  box.ontoggle = () => {if (box.open) return patient.load();};
  function draw() {
    invalidate();
    rows.replaceChildren(...items.map((item, i) => {
      const label = kindLabel(item.kind) + "　" + patientRef(item)[1];
      const remove = mapAction("外す", () => {items.splice(i, 1); draw();});
      remove.setAttribute("aria-label", label + "を案から外す");
      return el("div", null, "suggest-item", el("span", null, "", el("b", label),
        el("small", (item.start_time || "時刻を自動提案") + " ・ " + item.minutes + "分" + (item.time_confirmed ? " ・ 連絡済み" : ""))), remove);
    }));
  }
  return {box, rows, values: () => items.map(({name, ...item}) => item),
    ready() {
      if (!patient.pick.value) return true;
      box.open = true; note.textContent = "選択した用件を「案に追加」するか、患者を「選択なし」に戻してください。";
      add.focus(); return false;
    }};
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
    verify: data => data.record?.batch?.batch_id === row.batch_id && data.record.reverted?.length === count,
    review: {title: "訪問予定を" + count + "件元に戻しますか", fields: [["反映日時", postTime(row.at)], ["担当", staffLabel(data.staff_id)]],
      controls: [el("ul", null, "visit-review-list", lines)], accept: count + "件を元に戻す"},
    saved: "訪問予定を" + count + "件元に戻しました。"};
}

function routeChangeList(plan) {
  return el("ul", null, "visit-review-list", plan.changes.map(row => {
    const when = row.visit_id ? (row.before || "時刻未定") + " → " + row.after : "新規 " + row.after;
    return el("li", [patientRef(row)[1], when, row.urgent ? "緊急対応" : "", kindLabel(row.kind), row.time_confirmed ? "連絡済み" : "",
      row.minutes ? row.minutes + "分" : "",
      row.visit_id && !row.assigned ? "担当を設定" : "", row.series ? "定期予定の今回分だけ変更" : ""].filter(Boolean).join("　"));
  }));
}

function routeConfirmation(plan, request, substitute, reload) {
  const excluded = plan.excluded.filter(row => row.visit_id < 0);
  const box = el("section", null, "suggest-confirm");
  const count = plan.changes.length;
  if (plan.over_target) box.append(el("p", "この日の訪問件数が担当者の目安を超えます。", "state-note"));
  if (plan.blocked) box.append(el("p", "登録済みの予定、固定時刻の用件、緊急訪問のいずれかが収まりません。理由を確認して、条件を調整してください。", "state-note"));
  else if (!count) box.append(el("p", "反映する変更はありません。", "hc-quiet"));
  if (!plan.can_apply || !count) return box;
  const actions = recordActions("訪問予定に反映", reload);
  const omitted = excluded.length ? "今回追加しない候補 " + excluded.length + "件" : "";
  const review = () => ({
    // The proposal's own time and departure: the clock moves on while the change is being checked.
    op: "route.apply", body: {...request, options: {...request.options, depart_time: plan.departure}, confirmed: true,
      review: plan.review, as_of: plan.as_of},
    verify: data => data.ok === true && data.count === count && Number.isSafeInteger(data.batch_id),
    review: {
      title: "訪問予定に" + count + "件の変更を反映しますか",
      fields: [["訪問日", longDay(plan.date)], ["担当薬剤師", staffLabel(plan.staff_id)],
        ["移動", (plan.mode === "estimate" ? "直線距離からの概算" : "地域の道路") + " ・ " + plan.departure + "発 → " + plan.return_at + "帰着"],
        ...(substitute ? [["代行元", staffLabel(substitute.primary) + "（ケアチームは変更しません）"]] : [])],
      description: "患者への連絡は行いません。" + (plan.over_target ? "担当者の1日の目安を超えます。" : ""),
      controls: [routeChangeList(plan), ...(omitted ? [el("h3", omitted), el("ul", null, "visit-review-list",
        excluded.map(row => el("li", visitIdentity(row) + "　" + kindLabel(row.kind) + "　" + (ROUTE_REASON[row.reason] || "要確認"))))] : [])],
      accept: count + "件を反映"
    },
    saved: "訪問予定に" + count + "件の変更を反映しました。自動提案の反映履歴から元に戻せます。",
    staleNotice: "確認中に予定・担当・位置・時刻などが変わりました。再計算してください。"
  });
  let pending = false, concealed = false;
  actions.controls.append(mapAction("変更を確認して反映", async () => {
    pending = true;
    try {await actions.submit(review());}
    finally {
      pending = false;
      // A cancelled review leaves nothing to report, so an erased proposal does not come back.
      if (concealed && !actions.message.textContent) box.remove();
    }
  }, "button button-primary"));
  // An open review or a write in flight still needs this control to report its outcome. Drop only the proposal.
  box.conceal = () => {
    if (!pending) return false;
    concealed = true; box.replaceChildren(actions.box);
    return true;
  };
  box.append(el("h4", "変更する予定　" + count + "件"), routeChangeList(plan));
  if (omitted) box.append(el("p", omitted, "state-note"));
  box.append(actions.box);
  return box;
}

function pharmacyRouteSuggestions(box, {date, staff, current, restarted}) {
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
  let generation = 0, calculation = 0, drawing = null, lastPlan = null, substitute = null, make = null, concealPlan = null;
  const fields = [person, day, lead, minutes, buffer];
  let applied;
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
    calculation++; drawing?.clear(); drawing = concealPlan = null; output.replaceChildren(); editor.hidden = editor.inert = false;
    if (make) make.disabled = false;
    if (!keepOrder) {editor.replaceChildren(); lastPlan = null;}
    if (keepOrder) progress.textContent = "順番または対象を変更しました。再計算してください。";
    else progress.textContent = "";
  }
  function reset() {
    generation++; clearResult(); inputs.replaceChildren(); history.replaceChildren(); status.textContent = "";
  }
  // The page is hidden: erase the map and the proposal, keep every input. A read in flight is answered to nobody.
  function conceal() {
    if (!concealPlan?.()) clearResult(editor.children.length > 0);
    progress.textContent = "";
    if (!inputs.children.length) {generation++; status.textContent = "「候補を更新」を押して読み直してください。";}
  }
  function selectDay(value, id, alternate = null) {
    return leaveEditors(inputs, () => {
      day.value = value; person.value = String(id); substitute = alternate;
      top.scrollIntoView?.({block: "nearest"});
      return load();
    }, {current});
  }
  async function refreshCriteria() {
    const before = applied;
    const moved = await leaveEditors(inputs, () => {
      if (fields.some((field, i) => field.value !== before[i])) substitute = null;
      return load();
    }, {current});
    if (moved === false && current() && before === applied) fields.forEach((field, i) => {field.value = before[i];});
  }
  async function load() {
    applied = fields.map(field => field.value);
    reset();
    if (!current() || !top.reportValidity()) return;
    restarted();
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
    make = el("button", "ルートを提案", "button button-primary", {type: "submit"});
    let urgent = 0;
    const invalidate = () => clearResult();
    const activities = routeActivityPicker(data, invalidate);
    const picker = !substitute && routeUrgentPicker(patient => {
      prioritizeRouteVisit(list.checks, patient, urgent);
      flexible.checked = Boolean(patient);
      urgent = patient;
      make.textContent = patient ? "緊急訪問を含めて再計算" : "ルートを提案";
      invalidate();
    });
    const controls = el("form", null, "suggest-form", picker ? picker.box : null, activities.box, activities.rows, list.box,
      el("div", null, "map-tools", mapField("出発地", from), mapField("移動時間", mode)),
      travel, timing.timing, el("label", null, "hc-field hc-check", flexible, el("span", "未連絡の予定は時刻を組み直す")),
      el("p", "連絡済み・実施済み・開始時刻を過ぎた予定、巡回、訪問診療同行の時刻は固定します。", "hc-quiet"),
      el("div", null, "map-buttons", make));
    const batches = routeHistory(data, reload);
    if (batches) history.append(batches);
    if (data.commitments.length) {
      const fixed = el("ul", null, "visit-review-list", data.commitments.map(row => {
        const kind = hc.meta.meeting_kinds?.[row.kind] || hc.meta.event_kinds?.[row.kind] || "職員の予定";
        const time = row.start && row.end ? row.start + "〜" + row.end : "終日を確保";
        return el("li", [time, kind, row.place, meetingTravelText(row)].filter(Boolean).join("　"));
      }));
      inputs.append(el("h4", "先に確保する時間"), fixed);
    }
    inputs.append(scheduleConference(data.date, data.staff_id, reload, {inRoute: true}), controls);
    controls.oninput = controls.onchange = invalidate;
    controls.onsubmit = event => {event.preventDefault(); return calculate();};
    // Keep the candidate, urgent visit, activity and meeting inputs mounted while a point is checked.
    function showMap(plan, previous, request, live) {
      const map = el("div", null, "map-drawing"), result = el("div", null, "route-result");
      const detail = el("div", null, "map-place-wrap"), confirmation = routeConfirmation(plan, request, substitute, reload);
      const heading = longDay(plan.date) + "　" + staffLabel(plan.staff_id);
      output.append(el("h4", heading), el("p", [plan.from_previous ? "直前の訪問先から出発" : "薬局から出発",
        plan.mode === "estimate" ? "直線距離からの概算" : "地域の道路で試算"].join(" ・ "), "hc-quiet"),
        el("div", null, "map-split", map, el("div", null, "map-side", detail, result)), confirmation);
      routeTable(result, plan, highlight, previous);
      drawing = visitDrawing(map, plan.map, highlight);
      drawing.draw("", null, plan);
      let erased = false;
      const erase = () => {
        drawing?.clear(); drawing = null; erased = true;
        map.replaceChildren(); result.replaceChildren();
      };
      concealPlan = () => {
        // An unsaved place, or a review in progress, keeps its own controls and loses the plan around them.
        const placing = detail.querySelector("form"), reporting = confirmation.conceal?.();
        if (!placing && !reporting) return false;
        erase();
        // No map comes back for this editor, so it stops offering to point at one. Coordinates can still be typed.
        [...placing?.children || []].find(node => node.type === "button" && !node.classList.contains("map-candidate"))?.remove();
        if (!reporting) confirmation.replaceChildren();
        if (!placing) output.replaceChildren(confirmation);
        return true;
      };
      async function highlight(key) {
        if (!live() || result.hidden) return;
        const item = plan.map.items.find(item => item.key === key);
        if (!item || item.position) {
          drawing.draw(key, null, plan);
          map.scrollIntoView?.({block: "nearest"});
          return;
        }
        const opener = document.activeElement;
        result.hidden = confirmation.hidden = editor.hidden = make.disabled = true;
        const close = () => {
          restarted();
          if (erased) {clearResult(true); progress.textContent = "もう一度ルートを計算してください。"; make.focus(); return;}
          drawing.edit(null); drawing.draw("", null, plan); detail.replaceChildren();
          result.hidden = confirmation.hidden = editor.hidden = make.disabled = false;
          (result.contains(opener) ? opener : output).focus();
        };
        const failed = error => {
          restarted();
          if (["project_not_allowed", "not_qualified", "actor_required"].includes(error.code)) reset();
          else if (["version_conflict", "outcome_unknown"].includes(error.code)) {invalidate(); make.focus();}
          else close();
          progress.textContent = error.code === "version_conflict" ? "訪問先の情報が変わりました。再計算して位置を確認してください。"
            : error.code === "bad_request" ? "訪問先の住所と位置を確認してください。" : failure(error);
        };
        const query = {target: key, date: plan.date, population: "patients", staff: null, ...patientFilter()};
        try {
          await openVisitLocation(detail, query, {
            current: live, close, failed,
            preview: point => drawing?.draw(key, point, plan),
            picking: fn => {drawing?.edit(fn); if (fn) map.scrollIntoView?.({block: "nearest"});},
            saved: message => {
              restarted();
              invalidate();
              progress.textContent = message + "入力した条件で再計算してください。";
              make.focus();
            }
          });
        } catch (error) {if (live()) failed(error);}
      }
    }
    async function calculate(extra = {}) {
      if (!active() || make.disabled || !activities.ready() || !controls.reportValidity()) return;
      const request = {...params, flexible: flexible.checked, patient_ids: [], unassigned_ids: [],
        options: {mode: mode.value, ...timing.values(), ...extra}, ...(picker ? picker.values() : {})};
      if (substitute) {
        request.patient_ids.push(substitute.row.patient_id);
        request.substitute_for = substitute.primary;
        request.suggested_from = substitute.day;
      }
      for (const {input, row} of list.checks) {
        if (!input.checked || input.disabled) continue;
        if (row.visit_id) request.unassigned_ids.push(row.visit_id);
        else request.patient_ids.push(row.patient_id);
      }
      if (from.value) request.from_visit = Number(from.value);
      request.activities = activities.values();
      const previous = lastPlan;
      clearResult(Boolean(extra.order));
      const token = calculation, live = () => active() && token === calculation;
      restarted();
      make.disabled = true; editor.inert = true;
      progress.textContent = "訪問順、移動と待ち時間を計算しています…";
      try {
        const plan = await hcPost("route.suggest", request, {quiet: true});
        if (!live()) return;
        if (plan.date !== params.date || plan.staff_id !== params.staff) throw new Error("提案の訪問日と担当を再確認してください。");
        showMap(plan, previous, request, live);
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
  top.onsubmit = event => {event.preventDefault(); return refreshCriteria();};
  top.oninput = () => {if (!editingControls(inputs).length) reset();};
  top.onchange = refreshCriteria;
  load();
  return {dispose: reset, conceal};
}
