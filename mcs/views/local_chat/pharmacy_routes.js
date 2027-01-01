"use strict";

// The date list is a capacity check. Only the second step knows travel, waiting and the final visit times.
function routeNeedText(row) {
  const source = {adjusted: "薬剤師の補正", issue_day_substituted: "発行日から推定", entered_end: "終了日を入力"};
  const when = row.preferred_start || row.preferred_end ? "希望 " + (row.preferred_start || "") + "〜" + (row.preferred_end || "") : "";
  const days = row.preferred_weekdays?.split(",").filter(Boolean).map(i => "月火水木金土日"[Number(i)]).join("");
  return ["薬切れ見込み " + dayLabel(row.runout), source[row.source] || RX_SCHEDULE_DERIVATION[row.source],
    row.partial ? "一部計算外" : "", days ? days + "曜" : "", when, row.short_notice ? "目安より遅い候補" : ""].filter(Boolean).join(" ・ ");
}

function routeCandidatesList(data, selectDay, substitute, invalidate) {
  const box = el("div", null, "suggest-candidates"), checks = [];
  const count = el("span", null, "suggest-tally", {role: "status", "aria-atomic": "true"});
  const recap = el("span", null, "suggest-tally");
  let last = null, toggle = null;
  // Count only the boxes that will actually go into this request. An urgent visit is a separate field.
  function selection() {
    const patient_ids = [], unassigned_ids = [];
    for (const {input, row} of checks) {
      if (!input.checked || input.disabled) continue;
      if (row.visit_id) unassigned_ids.push(row.visit_id);
      else patient_ids.push(row.patient_id);
    }
    return {patient_ids, unassigned_ids};
  }
  const candidates = () => checks.filter(({input, row}) => !row.visit_id && !input.disabled);
  function refresh() {
    const {patient_ids, unassigned_ids} = selection();
    const selected = ["新規 " + patient_ids.length + "件"];
    if (data.unassigned.length) selected.push("担当未定 " + unassigned_ids.length + "件");
    count.textContent = recap.textContent = selected.join(" ・ ");
    if (toggle) {
      const available = candidates().length;
      toggle.disabled = !available;
      toggle.textContent = available && patient_ids.length === available ? "新規をすべて外す" : "新規をすべて選ぶ";
    }
  }
  const check = (row, title, note, assigned) => {
    const input = el("input", null, "", {type: "checkbox", checked: !assigned});
    input.onchange = () => {last = input; refresh();};
    const urgent = assigned ? null : el("small", "緊急訪問で指定中", "suggest-urgent-note", {hidden: true});
    checks.push({input, row, urgent});
    box.append(el("label", null, "suggest-item", input, el("span", null, "", el("b", title), urgent, el("small", note))));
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
    const heading = el("h4", dayLabel(data.date) + "の新規候補　" + today.length + "件");
    if (today.length > 1) {
      toggle = mapAction("", () => {
        const available = candidates(), clear = available.every(({input}) => input.checked);
        for (const {input} of available) input.checked = !clear;
        last = toggle;
        refresh();
        invalidate();
      }, "text-button");
      box.append(el("div", null, "suggest-new", heading, toggle));
    } else box.append(heading);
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
  const conditions = el("h4", "計算条件", "", {tabIndex: -1});
  const jump = (node, block = "center") => {
    node.focus({preventScroll: true});
    node.scrollIntoView?.({block});
  };
  let review = null;
  if (checks.length) {
    refresh();
    const toConditions = mapAction("計算条件へ", () => jump(conditions, "start"));
    const back = mapAction("候補に戻る", () => {
      const target = last && !last.disabled ? last : checks.find(({input}) => !input.disabled)?.input;
      jump(target || toConditions);
    }, "text-button");
    box.prepend(el("div", null, "suggest-selection",
      el("div", null, "", el("b", "選択中"), count), toConditions));
    review = el("div", null, "suggest-selection suggest-recap", el("div", null, "", conditions, recap), back);
  }
  // A refreshed list can add or remove patients. Restore choices by identity, never by position.
  // A re-fetched visit is the same stop only while its version is unchanged (#1153).
  const key = row => `${row.patient_id}/${row.visit_id || ""}/${row.version || ""}`;
  return {box, review, selection, choices: () => new Map(checks.map(({input, row}) => [key(row), input.checked])),
    restore(choices, urgent) {
      if (urgent) prioritizeRouteVisit(checks, urgent, 0);
      for (const {input, row} of checks) if (!input.disabled && choices.has(key(row))) input.checked = choices.get(key(row));
      refresh();
    }, prioritize(patient, previous) {
      prioritizeRouteVisit(checks, patient, previous);
      refresh();
    },
    // Only a visit identity can be restored safely. A bare patient id is not unique across days.
    stash() {
      const saved = new Map();
      for (const {input, row} of checks) if (input.checked && row.visit_id) saved.set(key(row), true);
      return saved;
    }, restorable(saved) {
      let ok = 0, blocked = 0;
      for (const k of saved.keys()) {
        const found = checks.find(({row}) => key(row) === k);
        if (!found || found.input.disabled) blocked++; else ok++;
      }
      return {ok, blocked};
    }};
}

function prioritizeRouteVisit(checks, patient, previous) {
  for (const {input, row, urgent} of checks) {
    const same = patient === row.patient_id;
    input.disabled = same && !row.visit_id;
    if (urgent) urgent.hidden = !input.disabled;
    if (input.disabled || patient && !previous) input.checked = false;
    if (row.visit_id && row.can_prioritize && (same || previous === row.patient_id)) input.checked = same;
  }
}

function routeUrgentPicker(changed) {
  const minutes = el("input", null, "", {type: "number", value: visitDefault().minutes, min: 1, max: 600, disabled: true, required: true, inputMode: "numeric"});
  const summary = el("summary", "緊急訪問を追加");
  const reminder = el("p", null, "suggest-urgent-name", {hidden: true});
  const patient = scheduledPatientPicker("緊急訪問の患者", {changed: id => {
    summary.textContent = id ? "緊急訪問　" + patientRef(patient.selected())[1] : "緊急訪問を追加";
    reminder.textContent = id ? summary.textContent : "";
    reminder.hidden = !id;
    minutes.disabled = !id;
    changed(id);
  }});
  const box = el("details", null, "map-times suggest-urgent", summary, el("div", null, "map-tools",
    ...patient.fields, mapField("新規の訪問時間（分）", minutes)), patient.note,
    el("p", "緊急訪問の患者を選ぶと、ほかの候補の選択がいったん外れます。緊急を外すと、選んでいた訪問を1操作で戻せます。", "hc-quiet"),
    el("p", "同じ担当者に当日の定期・緊急訪問があれば、その訪問を優先します。連絡済みの時刻は固定します。", "hc-quiet"));
  box.ontoggle = () => {if (box.open) return patient.load();};
  // A closed section cannot show which of its fields needs attention.
  minutes.oninvalid = () => {box.open = true;};
  return {box, reminder, values: () => patient.pick.value ? {urgent_patient_id: Number(patient.pick.value), urgent_minutes: minutes.valueAsNumber} : {}};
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
    rows.replaceChildren(...items.map((item, i) => {
      const label = kindLabel(item.kind) + "　" + patientRef(item)[1];
      const remove = mapAction("外す", () => {items.splice(i, 1); draw();});
      remove.setAttribute("aria-label", label + "を案から外す");
      return el("div", null, "suggest-item", el("span", null, "", el("b", label),
        el("small", (item.start_time || "時刻を自動提案") + " ・ " + item.minutes + "分" + (item.time_confirmed ? " ・ 連絡済み" : ""))), remove);
    }));
    invalidate();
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
  const {plan, restore, write} = await visitRevertPlan(row.batch_id, row.item_count);
  if (plan.batch?.kind !== "core.route" || plan.items.some(item => !scopeAllowsPatient(item.patient_id))) throw new Error("preview");
  const count = restore.length;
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
  return {...write,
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

// The visits that keep this draft from being saved, as the server decides it. The urgent one leads.
function routeFixes(plan, request) {
  if (!plan.blocked) return {urgent: null, rows: []};
  const urgent = plan.excluded.find(row => row.visit_id === plan.urgent_visit_id) || null;
  const rows = plan.excluded.filter(row => row !== urgent && (request.unassigned_ids.includes(row.visit_id) ||
    (row.visit_id > 0 ? !["started", "in_progress", "manual_destination"].includes(row.reason) : Boolean(row.start_time))));
  return {urgent, rows: urgent ? [urgent, ...rows] : rows};
}

function routeConfirmation(plan, request, substitute, reload, expired, screen) {
  const excluded = plan.excluded.filter(row => row.visit_id < 0);
  const box = el("section", null, "suggest-confirm");
  const count = plan.changes.length;
  if (plan.over_target) box.append(el("p", "この日の訪問件数が担当者の目安を超えます。", "state-note"));
  if (plan.break_unavailable) {
    box.append(el("p", "1時間の昼休憩を確保できないため、訪問予定には反映できません。休憩時刻や予定を調整して再計算してください。", "state-note"));
    return box;
  }
  if (plan.blocked) box.append(el("p", "このままでは反映できません。「直すと反映できます」に並ぶ訪問を直して、もう一度計算してください。", "state-note"));
  else if (!count) box.append(el("p", "反映する変更はありません。", "hc-quiet"));
  if (!plan.can_apply || !count) return box;
  const actions = recordActions("訪問予定に反映", reload);
  const omitted = excluded.length ? "今回追加しない候補 " + excluded.length + "件" : "";
  const rest = plan.break_info && visitBreakLabel(plan.break_info);
  const review = () => ({
    op: "route.apply", body: {...request, confirmed: true, review: plan.review, as_of: plan.as_of,
      // Without the departure the server would choose a later one, and the plan would no longer match.
      options: {...request.options, depart_time: plan.departure}},
    verify: data => data.ok === true && data.count === count && Number.isSafeInteger(data.batch_id),
    review: {
      title: "訪問予定に" + count + "件の変更を反映しますか",
      fields: [["訪問日", longDay(plan.date)], ["担当薬剤師", staffLabel(plan.staff_id)],
        ["移動", (plan.mode === "estimate" ? "直線距離からの概算" : "地域の道路") + " ・ " + plan.departure + "発 → " + plan.return_at + "帰着"],
        ...(rest ? [[rest.title, rest.time + "　" + rest.place]] : []),
        ...(substitute ? [["代行元", staffLabel(substitute.primary) + "（ケアチームは変更しません）"]] : [])],
      description: "患者への連絡は行いません。" + (plan.over_target ? "担当者の1日の目安を超えます。" : ""),
      controls: [routeChangeList(plan), ...(omitted ? [el("h3", omitted), el("ul", null, "visit-review-list",
        excluded.map(row => {
          const {who, when, why} = routeExclusion(row);
          return el("li", null, "", el("b", who), el("span", when), el("span", why));
        }))] : [])],
      accept: count + "件を反映"
    },
    saved: "訪問予定に" + count + "件の変更を反映しました。自動提案の反映履歴から元に戻せます。",
    clearDraft: screen.saved,
    failure: error => {
      if (error.code === "outcome_unknown") {
        screen.unconfirmed(actions.message);
        return `${longDay(plan.date)}　${staffLabel(plan.staff_id)}　訪問予定に反映できたか確認できません。画面を更新して予定を確認してください。`;
      }
      if (error.code === "route_plan_expired") expired();
      return routeFailure(error, {...SUGGEST_ERRORS, other: error.message});
    },
    staleNotice: "確認中に予定・担当・位置・時刻などが変わりました。再計算してください。"
  });
  let pending = false, concealed = false;
  actions.controls.append(mapAction("変更を確認して反映", async () => {
    if (pending) return;
    pending = true;
    screen.saving(true);
    try {await actions.submit(review());}
    finally {
      pending = false;
      screen.saving(false);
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

const SUGGEST_ERRORS = {
  version_conflict: "予定や担当が変わったか、同じ患者に別の予定があります。候補を更新して確認してください。",
  not_qualified: "操作者と担当薬剤師の資格・在籍状況を確認してください。",
  route_unavailable: "薬局の位置と道路データを確認してください。位置の登録後は、直線距離でも概算できます。",
  route_failed: "ルートを計算できませんでした。対象を減らして再計算してください。",
  bad_request: "日付、稼働時間、出発・帰着時刻、休憩の開始と終了を確認してください。"
};
const routePharmacists = () => hc.staff.filter(p => p.active && p.qualifications?.includes("pharmacy.pharmacist"));

// The map and timetable of one calculated plan, and the confirmation that belongs to exactly this plan.
// ``screen`` is the part that outlives the plan: where it is shown, and how its inputs are offered again.
function routeDraftView(plan, {previous, request, substitute, read, reload, again}, screen) {
  const live = read.current;
  const {output, editor, make, stale, say} = screen;
  const map = el("div", null, "map-drawing"), result = el("div", null, "route-result");
  const detail = el("div", null, "map-place-wrap"), {urgent, rows} = routeFixes(plan, request);
  const confirmation = routeConfirmation(plan, request, substitute, reload,
    () => screen.retry(ROUTE_ERRORS.route_plan_expired, "もう一度計算する", again), screen);
  const heading = el("h4", null, "suggest-heading", el("span", "訪問ルートの自動提案"),
    el("span", longDay(plan.date)), el("span", staffLabel(plan.staff_id)));
  if (urgent) output.append(el("p", null, "state-note", {role: "alert"}, chip("緊急", "warn"),
    ` ${visitIdentity(urgent)}の緊急訪問が入っていません。${routeExclusion(urgent).why}`));
  output.append(heading, el("p", [plan.from_previous ? "直前の訪問先から出発" : "薬局から出発",
    plan.mode === "estimate" ? "直線距離からの概算" : "地域の道路で試算"].join(" ・ "), "hc-quiet"),
    el("div", null, "map-split", map, el("div", null, "map-side", detail, result)), confirmation);
  routeTable(result, plan, highlight, {previous, fixes: rows, editor, editBreak: screen.editBreak});
  const choices = el("div", null, "route-map-choices", {hidden: true, role: "group", "aria-label": "選んだ地点の訪問"});
  const entries = [...(result.querySelector(".route-list")?.children || [])];
  let drawing = visitDrawing(map, plan.map, highlight, keys => {
    if (!live() || result.hidden) return;
    showStops(keys);
  });
  // Keep the action above the touch hint. The hint reappears when the canvas loses focus.
  if (map.querySelector("canvas")) map.insertBefore(choices, map.querySelector(".map-touch-hint"));
  drawing.draw("", null, plan);
  function mark(index) {
    entries.forEach((row, i) => {
      if (index === i) row.setAttribute("aria-current", "location");
      else row.removeAttribute("aria-current");
    });
  }
  function showStops(keys, number) {
    const matches = plan.stops.map((stop, index) => ({stop, index})).filter(({stop}) => keys.includes(stop.key));
    mark(number ? number - 1 : matches.length === 1 ? matches[0].index : -1);
    choices.hidden = !matches.length;
    choices.replaceChildren(...matches.map(({stop, index}) =>
      mapAction(`${index + 1}番　${stop.arrival} の予定へ`, () => {
        if (!live() || result.hidden) return;
        mark(index);
        drawing.draw(stop.key, null, plan);
        entries[index]?.querySelector(".map-link")?.focus({preventScroll: true});
        entries[index]?.scrollIntoView?.({block: "center"});
      })));
    if (!choices.hidden && !number) choices.scrollIntoView?.({block: "nearest"});
  }
  // Only the inputs stay in use while a place is checked: this plan is out of date once the place is saved.
  function checking(on) {
    if (on) showStops([]);
    result.hidden = confirmation.hidden = editor.hidden = make.disabled = on;
  }
  async function highlight(key, number) {
    if (!live() || result.hidden) return;
    const item = plan.map.items.find(item => item.key === key);
    const refused = plan.excluded.some(row => row.key === key && ROUTE_PLACE_REASONS.has(row.reason));
    if (!item || item.position && !refused) {
      drawing.draw(key, null, plan);
      showStops([key], number);
      if (number || choices.hidden) {
        const canvas = map.querySelector("canvas");
        canvas?.focus({preventScroll: true});
        (canvas || map).scrollIntoView?.({block: "nearest"});
      }
      return;
    }
    const opener = document.activeElement;
    checking(true);
    return openVisitLocation(detail, {target: key, date: plan.date, population: "patients", staff: null, ...patientFilter()}, {
      ...read, map, edit: fn => drawing?.edit(fn) ?? false, show: point => drawing?.draw(key, point, plan),
      close: () => {
        screen.restarted();
        if (!drawing) {
          screen.clearResult(true); say("もう一度ルートを計算してください。"); make.focus(); return;
        }
        drawing.edit(null); drawing.draw("", null, plan); detail.replaceChildren();
        checking(false);
        (result.contains(opener) ? opener : output).focus();
      },
      failed: (error, saving) => {
        const text = routeFailure(error, {...SUGGEST_ERRORS, ...(saving ? PLACE_SAVE : PLACE_READ),
          version_conflict: "訪問先の情報が変わりました。再計算して位置を確認してください。"});
        if (routeRevoked(error)) screen.reset();
        else if (saving || error.code === "version_conflict") stale();
        say(text);
      },
      saved: message => {screen.restarted(); stale(); say(message + "入力した条件で再計算してください。");}
    });
  }
  function clear() {
    drawing?.clear(); drawing = null; map.replaceChildren(); result.replaceChildren();
  }
  return {clear, conceal() {
    const placing = detail.querySelector("form"), reporting = confirmation.conceal?.();
    if (!placing && !reporting) return false;
    clear();
    if (placing) detail.querySelector(".map-pick")?.remove();
    if (!reporting) confirmation.replaceChildren();
    if (!placing) output.replaceChildren(confirmation);
    return true;
  }};
}

function pharmacyRouteSuggestions(box, {date, staff, roads, current, restarted, requireReadBack}) {
  const people = routePharmacists();
  if (!people.length) {
    box.append(el("p", "在籍中の薬剤師がいません。職員の資格と在籍状況を確認してください。", "state-note"));
    return null;
  }
  const person = pickList(people.map(p => [p.staff_id, staffOptionLabel(p)]));
  person.value = String([staff, hc.actor, people[0].staff_id].find(id => people.some(p => p.staff_id === id)));
  const today = siteToday(), day = el("input", null, "", {type: "date", required: true, min: today, value: date < today ? today : date});
  const number = (value, min, max) => el("input", null, "", {type: "number", min, max, value, required: true, inputMode: "numeric"});
  const minutes = number(visitDefault().minutes, 1, 600), lead = number(2, 1, 7), buffer = number(5, 0, 60);
  const criteria = el("details", null, "map-times", el("summary", "候補日の条件・予備時間"),
    el("div", null, "map-tools", mapField("薬切れ見込みの何日前", lead), mapField("新規の訪問時間（分）", minutes),
      mapField("1件の予備時間（分）", buffer)), el("p", "駐車場からの往復の徒歩は、予備時間とは別に計算します。", "hc-quiet"));
  const top = el("form", null, "suggest-criteria", el("div", null, "map-tools", mapField("担当薬剤師", person),
    mapField("訪問日", day), el("button", "候補を更新", "button", {type: "submit"})), criteria);
  const status = el("p", null, "map-status", {role: "status"}), inputs = el("div"), history = el("div");
  const progress = el("p", null, "map-status", {role: "status"});
  const output = el("div", null, "suggest-output", {tabIndex: -1}), editor = el("div");
  box.append(top, status, inputs, progress, output, editor, history);
  const candidates = sectionRuntime({turn: 0}, "turn"), drafts = sectionRuntime({turn: 0}, "turn");
  let drawing = null, lastPlan = null, substitute = null, make = null;
  const fields = [person, day, lead, minutes, buffer];
  let applied, refreshPanel = null, saving = false, ready = false;
  const restoreCriteria = () => fields.forEach((field, i) => {field.value = applied[i];});
  function setSaving(on) {
    saving = top.inert = inputs.inert = history.inert = editor.inert = on;
    if (on) top.setAttribute("aria-busy", "true");
    else top.removeAttribute("aria-busy");
    trackEditor(top, on, "訪問予定の反映");
  }
  function clearResult(keepOrder = false) {
    drafts.cancel(); drawing?.clear(); drawing = null; output.replaceChildren(); editor.hidden = editor.inert = false;
    if (make) make.disabled = false;
    if (!keepOrder) {editor.replaceChildren(); lastPlan = null;}
    progress.textContent = keepOrder ? "順番または対象を変更しました。再計算してください。" : "";
  }
  function reset() {
    candidates.cancel(); clearResult(); inputs.replaceChildren(); history.replaceChildren(); status.textContent = "";
    refreshPanel = make = null; ready = false;
  }
  function pause() {
    if (saving) {restoreCriteria(); return;}
    candidates.cancel();
    // A changed criterion invalidates the calculation immediately, not the user's entries.
    if (!hasEditors(output)) clearResult();
    inputs.inert = history.inert = true;
  }
  function selectDay(value, id, alternate = null) {
    if (saving || !ready || inputs.inert) return;
    return leaveEditors(box, () => {
      reset();
      day.value = value; person.value = String(id); substitute = alternate;
      top.scrollIntoView?.({block: "nearest"});
      return load();
    }, {current});
  }
  async function refreshCriteria() {
    if (saving) {restoreCriteria(); return;}
    if (!top.reportValidity()) return;
    const before = applied;
    const switching = person.value !== before[0] || day.value !== before[1];
    const moved = await leaveEditors(switching ? box : output, () => {
      if (switching) {reset(); substitute = null;}
      return load();
    }, {current});
    if (moved === false && current() && before === applied) {
      restoreCriteria();
      if (ready) inputs.inert = history.inert = false;
      else return load();
    }
  }
  async function load() {
    restarted();
    applied = fields.map(field => field.value);
    pause();
    ready = false;
    if (!current() || !top.reportValidity()) return;
    const {current: active, signal} = candidates.begin(current);
    const params = {module: "pharmacy", date: day.value, staff: Number(person.value), ...patientFilter(),
      minutes: minutes.valueAsNumber, buffer: buffer.valueAsNumber, lead_days: lead.valueAsNumber};
    status.textContent = "希望時間と担当者の空きを確認しています…";
    try {
      const data = await hcPost("route.candidates", params, {quiet: true, signal});
      if (!active()) return;
      if (data.staff_id !== params.staff || data.date !== params.date) throw Object.assign(new Error(), {code: "version_conflict"});
      status.textContent = [scopeLabel(), data.work_start + "〜" + data.work_end, "1日" + data.target + "件が目安",
        "薬切れ見込みの" + params.lead_days + "日前を優先", "予備" + params.buffer + "分／件"].join(" ・ ");
      if (!refreshPanel) refreshPanel = present(data);
      refreshPanel(data, params);
      ready = true;
      inputs.inert = history.inert = false;
    } catch (error) {
      if (!active()) return;
      if (routeRevoked(error)) reset();
      status.textContent = routeFailure(error, SUGGEST_ERRORS) + (refreshPanel ? "「候補を更新」を押してください。" : "");
    }
  }
  function present(data) {
    // The save receipt belongs to the submitted day and pharmacist, even after a substitution.
    const {staff_id: savedStaff, date: savedDay} = data;
    const reload = () => changeScheduleDay(() => {
      hc.dayStaff = {actor: hc.actor, key: savedStaff};
      return savedDay;
    });
    const active = () => current() && refreshPanel === refresh && ready && !inputs.inert;
    const flexible = el("input", null, "", {type: "checkbox"});
    const from = pickList([["", "薬局"]]);
    const timing = routeTiming(data.lunch_fallback), mode = pickList([["roads", "地域の道路で計算"], ["estimate", "直線距離で概算"]]);
    mode.value = roads ? "roads" : "estimate";
    const travel = el("p", null, "hc-quiet");
    const updateTravel = () => {travel.textContent = mode.value === "estimate" ?
      "直線距離を時速30km、別の地点への移動は最短5分で概算します。実際の道路や渋滞は反映しません。" :
      "道路の種類から移動時間を見積もります。渋滞や一時的な通行止めは反映しません。";};
    updateTravel(); mode.onchange = updateTravel;
    mode.dataset.draftChange = "true";
    make = el("button", "ルートを提案", "button button-primary", {type: "submit"});
    let urgent = 0, list, params, stashed = null;
    const invalidate = () => {if (!saving) clearResult();};
    const edited = () => {invalidate(); guard.compare();};
    const activities = routeActivityPicker(data, edited);
    const restoreNote = el("span", null, "hc-quiet");
    const hideRestore = () => {restoreOffer.hidden = true;};
    const restoreButton = mapAction("選択を戻す", () => {
      // Restoring checks only what was stashed. Choices made by hand in between stay as they are.
      if (!stashed || !list) return;
      list.restore(stashed.choices, 0);
      stashed = null;
      hideRestore();
      edited();
    }, "text-button");
    const restoreOffer = el("p", null, "suggest-restore", {hidden: true}, restoreButton, restoreNote);
    const picker = !substitute && routeUrgentPicker(patient => {
      // Entering the first urgent mode is the only time the current choices are set aside.
      if (patient && !urgent && list) {
        const saved = list.stash();
        stashed = saved.size ? {choices: saved, criteria: JSON.stringify(params)} : null;
      }
      list.prioritize(patient, urgent);
      flexible.checked = Boolean(patient);
      urgent = patient;
      if (!patient && stashed && list) {
        const counts = list.restorable(stashed.choices);
        if (counts.ok) {
          restoreButton.textContent = `選択を戻す（${counts.ok}件）`;
          restoreNote.textContent = counts.blocked ? `　確定・取消などで戻せない分が${counts.blocked}件あります` : "";
          restoreOffer.hidden = false;
        } else {stashed = null; hideRestore();}
      } else hideRestore();
      make.textContent = patient ? "緊急訪問を含めて再計算" : "ルートを提案";
      edited();
    });
    const departure = el("div", null, "map-tools", mapField("出発地", from), mapField("移動時間", mode));
    const controls = el("form", null, "suggest-form", picker ? picker.box : null, activities.box, activities.rows, departure,
      travel, timing.timing, el("label", null, "hc-field hc-check", flexible, el("span", "未連絡の予定は時刻を組み直す")),
      el("p", "連絡済み・実施済み・進行の記録がある予定、開始時刻を過ぎた予定、巡回、訪問診療同行の時刻は固定します。", "hc-quiet"),
      picker?.reminder, picker ? restoreOffer : null, el("div", null, "map-buttons", make));
    const guard = guardForm(controls, "訪問ルートの案", dirty => {
      // Added activities are displayed as rows, not form fields.
      if (!dirty && activities.rows.childElementCount) trackEditor(controls, true, "訪問先の用件");
    });
    // Patient choices and the associated timing belong to a live, permission-checked list.
    if (picker) picker.box.dataset.noDraft = "true";
    activities.box.dataset.noDraft = "true";
    bindEditorDraft(controls, ["routeProposal", savedDay, savedStaff, substitute?.primary ?? null, substitute?.row?.patient_id ?? null]);
    const commitments = el("div");
    inputs.append(commitments, scheduleConference(data.date, data.staff_id, reload, {inRoute: true}), controls);
    function refresh(next, criteria) {
      if (stashed && JSON.stringify(criteria) !== stashed.criteria) {stashed = null; hideRestore();}
      params = criteria;
      const previous = from.value;
      from.replaceChildren(el("option", "薬局", "", {value: ""}));
      if (next.previous) from.append(el("option", "直前の訪問先 ・ " + patientRef(next.previous)[1], "", {value: String(next.previous.visit_id)}));
      from.value = previous && previous === String(next.previous?.visit_id) ? previous : "";
      if (previous && !from.value) status.textContent += "。直前の訪問が変わったため、出発地を薬局に戻しました。";
      timing.explain(next.lunch_fallback);
      const choices = list?.choices();
      if (list) {
        list.box.remove(); list.review?.remove();
      }
      list = routeCandidatesList(next, selectDay, substitute, edited);
      controls.insertBefore(list.box, departure);
      if (list.review) controls.insertBefore(list.review, departure);
      guard.captureAdded();
      if (choices) {
        list.restore(choices, urgent);
        guard.compare();
      }
      history.replaceChildren();
      const batches = routeHistory(next, reload);
      if (batches) history.append(batches);
      commitments.replaceChildren();
      if (next.commitments.length) {
        const fixed = el("ul", null, "visit-review-list", next.commitments.map(row => {
          const kind = hc.meta.meeting_kinds?.[row.kind] || hc.meta.event_kinds?.[row.kind] || "職員の予定";
          const time = row.start && row.end ? row.start + "〜" + row.end : "終日を確保";
          return el("li", [time, kind, row.place, meetingTravelText(row)].filter(Boolean).join("　"));
        }));
        commitments.append(el("h4", "先に確保する時間"), fixed);
      }
    }
    controls.oninput = controls.onchange = invalidate;
    controls.onsubmit = event => {event.preventDefault(); return calculate();};
    // Keep the candidate, urgent visit, activity and meeting inputs mounted while a point is checked.
    function stale() {invalidate(); make.focus();}
    // The input is unchanged, so a plan that can no longer be saved is offered again as it was asked for.
    function retry(text, label, run) {
      const again = mapAction(label, run);
      clearResult(true);
      progress.textContent = "";
      output.append(el("p", text, "state-note", {role: "alert"}), el("div", null, "map-buttons", again));
      again.focus();
    }
    const say = text => {progress.textContent = text;};
    const screen = {output, editor, make, stale, retry, reset, say, restarted, clearResult, editBreak: timing.editBreak,
      saving: setSaving, saved() {guard(); setSaving(false);},
      unconfirmed(message) {requireReadBack(message); clearResult();}};
    function draft() {
      const request = {...params, flexible: flexible.checked, ...list.selection(),
        options: {mode: mode.value, ...timing.values()}, ...(picker ? picker.values() : {})};
      if (substitute) {
        request.patient_ids.push(substitute.row.patient_id);
        request.substitute_for = substitute.primary;
        request.suggested_from = substitute.day;
      }
      if (from.value) request.from_visit = Number(from.value);
      request.activities = activities.values();
      return request;
    }
    function rejected(error, request) {
      const text = routeFailure(error, SUGGEST_ERRORS);
      if (routeRevoked(error)) {reset(); status.textContent = text; return;}
      if (error.code === "urgent_already_booked") {
        retry(text, "その患者の訪問予定を開く", () => setScreen("patients", {patient: request.urgent_patient_id, tab: "visits"}));
        return;
      }
      // An order belongs to the appointments it was made from.
      if (error.code === "version_conflict") clearResult();
      say(text);
    }
    async function calculate(extra = {}) {
      if (!active() || make.disabled || !activities.ready() || !timing.check() || !controls.reportValidity()) return;
      restarted();
      const request = draft(), previous = lastPlan;
      Object.assign(request.options, extra);
      clearResult(true);
      const read = drafts.begin(active);
      make.disabled = true; editor.inert = true;
      say("訪問順、移動と待ち時間を計算しています…");
      try {
        const plan = await requestRoute("route.suggest", request, read, say);
        if (!read.current()) return;
        make.disabled = editor.inert = false;
        if (plan.date !== params.date || plan.staff_id !== params.staff) throw Object.assign(new Error(), {code: "version_conflict"});
        drawing = routeDraftView(plan, {previous, request, substitute, read, reload,
          again: () => calculate(extra)}, screen);
        editor.replaceChildren();
        if (plan.choices.length) editor.append(routeOrderEditor(plan, request.options, calculate, () => clearResult(true)));
        lastPlan = plan;
        say(plan.break_unavailable ? `${plan.placed}件を試算しました。1時間の昼休憩を確保できないため反映できません。` :
          plan.placed + "件を配置しました。まだ訪問予定には反映していません。");
        output.focus({preventScroll: true}); output.scrollIntoView?.({block: "start"});
      } catch (error) {
        if (!read.current()) return;
        make.disabled = editor.inert = false;
        rejected(error, request);
      }
    }
    return refresh;
  }
  top.onsubmit = event => {event.preventDefault(); return refreshCriteria();};
  top.oninput = () => {
    pause();
    if (!saving && ready && fields.every((field, i) => field.value === applied[i])) inputs.inert = history.inert = false;
  };
  top.onchange = refreshCriteria;
  load();
  return {dispose: reset, conceal() {
    if (!drawing?.conceal()) clearResult(editor.children.length > 0);
    progress.textContent = "";
    if (!ready) {candidates.cancel(); status.textContent = "「候補を更新」を押してください。";}
  }};
}
