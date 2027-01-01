"use strict";

// Why a visit is not in the route, and what the reader can do about it.
const ROUTE_REASON = {
  held: ["今回は保留にしています", "入れるには「訪問順を変更」で対象に戻してください。"],
  missing_address: ["住所が登録されていません", "台帳で住所を登録してから、位置を確認してください。"],
  missing: ["訪問先の位置が未確認です", "位置を確認して登録してください。"],
  stale: ["住所が変わり、位置の確認が必要です", "新しい住所の位置を登録してください。"],
  invalid_round: ["巡回と入居先が一致しないか、訪問が重複しています", "巡回の施設と、入居者の訪問予定を確認してください。"],
  unconnected: ["登録した位置の近くに接続できる道路がありません", "道路に面した入口か駐車地点に直してください。"],
  unreachable: ["往復できる道路が見つかりません", "登録した位置と、取得した地図の範囲を確認してください。"],
  absent: ["不在期間に入っています", "不在の記録か訪問日を確認してください。"],
  inactive: ["患者か施設が利用休止・終了になっています", "利用状況か訪問予定を確認してください。"],
  unqualified: ["担当職員に必要な資格がありません", "担当か、職員の資格の登録を確認してください。"],
  outside_work: ["担当職員の稼働曜日ではありません", "担当か訪問日を変えてください。"],
  window: ["予約の時刻に間に合いません", "時刻か担当を変えるか、訪問順を見直してください。"],
  availability: ["希望時間と担当の空きが合いません", "患者の希望時間、ほかの予定、訪問順を確認してください。"],
  return_limit: ["帰着期限を過ぎます", "帰着期限か、対象の訪問を見直してください。"],
  travel_required: ["移動時間の入力待ちです", "区間ごとの移動分数を入れてください。"],
  previous_stop: ["前の訪問が入らないため、時刻を計算していません", "前の訪問を直してから再計算してください。"],
  missing_return: ["帰りの移動時間を計算できません", "事業所へ戻る分数を入れ直してください。"],
  started: ["開始時刻を過ぎています", "予定はそのまま残ります。"],
  in_progress: ["進行の記録がある訪問です", "予定はそのまま残ります。"],
  progress_untimed: ["進行の記録がありますが、開始時刻が決まっていません", "訪問予定で開始時刻を入れてください。"],
  round_time: ["巡回の開始時刻が決まっていません", "訪問予定で巡回の開始時刻を設定してください。"],
  companion_time: ["同行の職員がいますが、開始時刻が決まっていません", "同行の職員の予定も確かめて、訪問予定で開始時刻を入れてください。"],
  manual_destination: ["訪問先を自動で決めない用件です", "訪問先を確認し、この案とは別に時間を確保してください。"]
};
const ROUTE_PLACE_REASONS = new Set(["missing_address", "missing", "stale", "unconnected", "unreachable"]);

// A read that failed changed nothing. Only these texts differ from the shared ones; a screen may add its own.
const ROUTE_ERRORS = {
  project_not_allowed: "患者の閲覧範囲が変わりました。訪問一覧を更新してください。",
  version_conflict: "計算の対象または位置が変わりました。地図を更新してからもう一度確認してください。",
  not_qualified: "地図を表示できる職員を選択してください。",
  route_unavailable: "出発地または道路データを確認するか、移動時間を手入力してください。",
  route_timeout: "時間内に終わりませんでした。もう一度押すと続きから計算します。",
  route_plan_expired: "案の出発時刻を過ぎました。もう一度計算してください。",
  payload_too_large: "地点が多いため、担当職員か患者の範囲を絞り込んでください。",
  bad_request: "担当職員、稼働時間、休憩の開始と終了、移動時間を確認してください。"
};
const PLACE_READ = {bad_request: "訪問先の住所と位置を確認してください。"};
const PLACE_SAVE = {...PLACE_READ, outcome_unknown: "登録できたか確認できませんでした。更新して、登録状態を確認してください。",
  other: "位置を登録できませんでした。入力した内容は残しています。もう一度お試しください。"};
function routeFailure({code}, texts = {}) {
  return texts[code] || ROUTE_ERRORS[code] || HC_ERRORS[code] || texts.other || "読み込めませんでした。もう一度お試しください。";
}
// Patient places may stay on the screen only while this operator may still see them.
const routeRevoked = ({code}) => ["project_not_allowed", "not_qualified", "actor_required"].includes(code);

// Roads already searched stay on the server, so the same request continues from where the time ran out.
const ROUTE_CONTINUES = 6;
async function requestRoute(op, body, {current, signal}, progress) {
  for (let turn = 1; ; turn++) {
    try {return await hcPost(op, body, {quiet: true, signal});}
    catch (error) {
      if (error.code !== "route_timeout" || turn > ROUTE_CONTINUES || !current()) throw error;
      progress(`道路を調べています（続き ${turn}回目）`);
    }
  }
}

function travelLabel(seconds, {roundUp = false} = {}) {
  if (seconds > 0 && seconds < 60) return "1分未満";
  const minutes = roundUp ? Math.ceil(seconds / 60) : Math.round(seconds / 60);
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  return (seconds % 60 ? "約" : "") + (hours ? hours + "時間" : "") + (rest || !hours ? rest + "分" : "");
}
const routeName = stop => visitIdentity(stop) + (stop.visits > 1 ? `（${stop.visits}件）` : "");
const routeKinds = stop => stop.kinds?.map(kindLabel).join("、") || "";
const routeLabel = stop => [routeName(stop), routeKinds(stop)].filter(Boolean).join(" ・ ");

function routeExclusion(row) {
  const [reason, next] = ROUTE_REASON[row.reason] || ["ルートに入れられません", "訪問予定を確認してください。"];
  const clash = row.conflict?.type === "visit" ? `${row.conflict.start_time} の訪問（${row.conflict.name}）と重なります`
    : row.conflict ? "会議・予定と重なります" : "";
  return {
    who: visitIdentity(row),
    when: [row.start_time ? row.start_time + (row.time_confirmed ? "（連絡済み）" : "") : "時刻未定",
      row.kind && kindLabel(row.kind)].filter(Boolean).join(" ・ "),
    why: (clash || reason) + "。" + next
  };
}
// People visited together at one place are left out for one reason, so they share one entry.
function routeExclusionList(rows, choose) {
  const groups = new Map();
  for (const row of rows) {
    const {who, when, why} = routeExclusion(row), group = row.key ? [row.key, when, why].join("/") : row.visit_id;
    if (groups.has(group)) groups.get(group).people.push(who);
    else groups.set(group, {row, when, why, people: [who]});
  }
  return el("ul", null, "map-unplaced", [...groups.values()].map(({row, when, why, people}) => {
    const who = people.join("、");
    const action = ROUTE_PLACE_REASONS.has(row.reason) ? "位置を確認する" : "地図で見る";
    const go = row.key ? mapAction(action, () => choose(row.key), "map-link") : null;
    go?.setAttribute("aria-label", who + "の" + action.replace("地図で", "位置を地図で"));
    return el("li", null, "", el("b", who), el("span", when + (people.length > 1 ? `（${people.length}件）` : "")), el("p", why), go);
  }));
}

function routeTotals(plan) {
  const t = plan.totals, rows = items => el("dl", null, "route-totals",
    items.filter(([, value]) => value).map(([name, value]) => el("div", null, "", el("dt", name), el("dd", value))));
  const time = items => rows(items.map(([name, seconds]) => [name, seconds && travelLabel(seconds)]));
  return [rows([["出発から帰着まで", travelLabel(t.elapsed_seconds, {roundUp: true})], ["車移動", travelLabel(t.travel_seconds)],
    [plan.mode === "estimate" ? "直線距離" : "道路距離", t.distance_m == null ? "" : (t.distance_m / 1000).toFixed(1) + " km"]]),
  el("details", null, "route-more", el("summary", "時間の内訳"), time([["徒歩", t.walk_seconds], ["訪問", t.service_seconds],
    ["予備", t.buffer_seconds], ["待機", t.wait_seconds], ["休憩", t.break_seconds], ["他の予定", t.blocked_seconds]]))];
}

function routeBreakRow(plan) {
  const rest = plan.break_info;
  if (!rest) return null;
  const {title, place, time} = visitBreakLabel(rest);
  const back = plan.legs.find(leg => leg.to === "lunch");
  const next = !rest.after_return && plan.legs[back ? plan.legs.indexOf(back) + 1 : rest.after_stop];
  const times = [];
  if (back) times.push(`${back.departure}発 → ${back.arrival} ${hc.officeLabel()}着（${travelLabel(back.travel_seconds)}）`);
  if (next) times.push(next.departure + " 再出発");
  if (rest.after_return) times.push("帰着後の休憩です。出発から帰着までの時間には含みません。");
  return el("div", null, "route-break", {tabIndex: -1},
    el("div", null, "route-break-title", el("b", title), el("strong", time), el("span", place),
      rest.automatic && rest.start !== "12:00" ? el("span", "時間を調整", "route-break-adjusted") : null),
    times.length ? el("div", times.join("　"), "route-break-times") : null);
}

function routeStop(stop, choose, number) {
  const who = el("div", null, "route-destination"), label = el("b", routeLabel(stop));
  const row = el("div", null, "route-stop", who);
  who.append(stop.key ? el("button", null, "map-link", {type: "button", onclick: () => choose(stop.key, number)}, label) : label);
  if (stop.urgent) who.append(chip("緊急", "warn"));
  if (stop.new) who.append(chip("新規", "muted"));
  if (stop.outside_preference) who.append(chip("希望の時間帯の外", "warn"));
  if (stop.start_time) who.append(el("small", (stop.time_confirmed ? "連絡済み・固定 " : stop.locked ? "固定 " : "予定 ") + stop.start_time));
  if (stop.preferred) who.append(el("small", stop.preferred_start || stop.preferred_end ?
    "希望 " + (stop.preferred_start || "") + "〜" + (stop.preferred_end || "") : "希望条件あり"));
  if (stop.car_arrival) {
    const parts = [`訪問 ${travelLabel(stop.service_seconds)}${stop.estimated ? "（目安を含む）" : ""}`, "終了 " + stop.finish];
    if (stop.walk_seconds) parts.unshift("片道徒歩 " + travelLabel(stop.walk_seconds));
    if (stop.wait_seconds) parts.unshift("待機 " + travelLabel(stop.wait_seconds));
    if (stop.minutes_review) parts.push("同じ患者の用件が複数（訪問時間を確認）");
    if (stop.buffer_seconds) parts.push("予備 " + travelLabel(stop.buffer_seconds));
    const travel = "移動 " + travelLabel(stop.travel_seconds);
    row.append(el("details", null, "route-journey",
      el("summary", travel, "", {"aria-label": `${number}番　${travel}　到着・出発と訪問の内訳`}),
      el("span", `到着 ${stop.car_arrival}　出発 ${stop.leave}`, "route-leg"),
      el("span", parts.join("　"), "route-leg")));
  }
  return row;
}

function routeJourneyToggle(list) {
  const times = [...list.querySelectorAll(".route-journey")];
  if (!times.length) return null;
  if (times.length === 1) {times[0].open = true; return null;}
  const allOpen = () => times.every(time => time.open);
  const button = el("button", null, "text-button", {type: "button", onclick: () => {
    const open = !allOpen();
    for (const time of times) time.open = open;
    sync();
  }});
  function sync() {
    const label = allOpen() ? "全件の内訳を閉じる" : "全件の内訳を開く";
    if (button.textContent !== label) button.textContent = label;
  }
  for (const time of times) time.ontoggle = sync;
  sync();
  return button;
}

// ``fixes`` are the excluded visits that keep a draft from being saved. They lead, ahead of the timetable.
function routeTable(result, plan, choose, {previous, fixes = [], editor, editBreak} = {}) {
  result.replaceChildren();
  if (plan.break_unavailable) {
    result.append(el("div", null, "route-break route-break-missing", {tabIndex: -1},
      el("strong", "1時間の昼休憩を確保できません"),
      el("span", "昼休憩を入れずに試算しました。休憩時刻やほかの予定を調整して、もう一度計算してください。"),
      editBreak ? mapAction("休憩時刻を調整", editBreak) : null));
  }
  if (fixes.length) result.append(el("h4", plan.break_unavailable ? `次の${fixes.length}件も調整が必要です` :
    `次の${fixes.length}件を直すと反映できます`), routeExclusionList(fixes, choose));
  if (plan.stops.length) {
    if (plan.totals) {
      const all = plan.placed === plan.targets, locations = new Set(plan.stops.map(stop => stop.key));
      result.append(el("h4", `${plan.departure} 出発　${plan.return_at} 帰着予定`),
        el("p", `${plan.targets}件中${plan.placed}件・${locations.size}か所　${all ? "全件を試算" : "一部を除外して試算"}`),
        ...routeTotals(plan));
      if (previous?.return_at && plan.version === previous.version) {
        const moved = new Set(plan.stops.filter((s, i) => previous.stops[i]?.id !== s.id).map(stop => stop.key));
        result.append(el("p", `前の案から順番が変わった地点 ${moved.size}か所　帰着 ${previous.return_at} → ${plan.return_at}　対象 ${previous.placed}件 → ${plan.placed}件`, "state-note"));
      }
    }
    const edit = editor && plan.choices?.length > 2;
    const number = (stop, index) => {
      const badge = el("span", String(index + 1), "route-num");
      if (!edit) return badge;
      return el("button", null, "route-jump", {type: "button", "aria-label": (index + 1) + "番 " + routeLabel(stop) + "の順番を編集",
        onclick: () => editor.querySelector(".route-order-box")?.focusStop(stop.id)}, badge, icon("edit"));
    };
    const pause = routeBreakRow(plan);
    const list = el("ol", null, "route-list", plan.stops.map((stop, index) =>
      el("li", null, "", number(stop, index), el("time", stop.arrival, "route-time"), routeStop(stop, choose, index + 1),
        plan.break_info?.after_stop === index + 1 && !plan.break_info.after_return ? pause : null)));
    result.append(el("div", null, "route-list-tools",
      el("p", "時刻は訪問開始の目安です。" + (edit ? "番号を押すと順番を変えられます。" : ""), "hc-quiet"),
      routeJourneyToggle(list)));
    if (pause && plan.break_info.after_stop === 0) result.append(pause);
    result.append(list);
    for (const leg of plan.legs || []) {
      if (leg.to === "office" || leg.to === "lunch" && !pause) result.append(el("p",
        (leg.to === "office" ? "帰路" : "休憩のため事業所へ") + `　${leg.departure}発 → ${leg.arrival}着（${travelLabel(leg.travel_seconds)}）`, "route-return"));
    }
    if (plan.break_info?.after_return) result.append(pause);
    if (plan.mode === "roads" && plan.legs.some(leg => !leg.line)) result.append(el("p", "長い区間の線を一部省略しています。", "state-note"));
  } else if (!plan.choices?.length) result.append(el("p", "ルートに入れられる予定の訪問がありません。"));
  const others = (plan.excluded || []).filter(row => !fixes.includes(row));
  if (others.some(row => row.reason !== "travel_required")) {
    result.append(el("h4", (fixes.length ? "ほかに" : "") + `試算に含めていない訪問　${others.length}件`), routeExclusionList(others, choose));
  }
}

// Pointer capture supports touch and mouse without putting names or coordinates on a drag clipboard.
function routeDrag(rows, index, change) {
  const grip = el("span", "⠿", "route-grip", {"aria-hidden": "true", title: "ドラッグして順番を変更"});
  let target = null, pointer = null;
  const clear = () => {
    target?.classList.remove("route-drop");
    grip.classList.remove("moving");
    pointer = target = null;
  };
  function aim(event) {
    const row = document.elementFromPoint(event.clientX, event.clientY)?.closest(".map-order-row");
    target?.classList.remove("route-drop");
    target = row?.parentElement === rows && row !== grip.parentElement ? row : null;
    target?.classList.add("route-drop");
  }
  grip.onpointerdown = event => {
    if (!event.isPrimary || event.button !== 0 || pointer !== null) return;
    event.preventDefault();
    grip.setPointerCapture(event.pointerId);
    pointer = event.pointerId;
    grip.classList.add("moving");
  };
  grip.onpointermove = event => {if (event.pointerId === pointer) aim(event);};
  grip.onpointerup = event => {
    if (event.pointerId !== pointer) return;
    aim(event);
    const to = [...rows.children].indexOf(target);
    clear();
    if (to >= 0 && to !== index) change(index, to - index);
  };
  grip.onpointercancel = grip.onlostpointercapture = clear;
  return grip;
}

// A manual time belongs to an ordered pair of stops. Reordering or holding a stop invalidates affected legs.
function routeOrderEditor(plan, applied, recalculate, invalidate, draftCurrent = null) {
  const manual = plan.mode === "manual", rows = el("div", null, "route-order");
  const jobs = new Map(plan.choices.map(job => [job.id, job]));
  const placed = new Set(plan.stops.map(s => s.id)), waiting = manual && !applied.travel_minutes;
  const later = [...jobs.values()].filter(job => !placed.has(job.id))
    .sort((a, b) => (a.start_time || "99:99").localeCompare(b.start_time || "99:99"));
  const initial = applied.order || [...placed, ...later.map(job => job.id)];
  let order = [...initial], hold = new Set(applied.hold || []), history = [];
  // Reuse one menu per slot. Its options are positions in this list, including held stops.
  const positions = order.length > 2 ? order.map((_, i) => [i, (i + 1) + "番"]) : [];
  const menus = positions.map(([i]) => {
    const menu = pickList(positions);
    menu.className = "route-position";
    menu.dataset.noDraft = "true";
    menu.onchange = () => {
      const to = Number(menu.value);
      if (menu.value && Number.isInteger(to) && to >= 0 && to < order.length && to !== i) change(i, to - i, true);
    };
    return menu;
  });
  const times = new Map(), box = el("details", null, "route-order-box"), action = el("form");
  // The timetable omits holds and stops which did not fit. Locate the job, never its displayed number.
  box.focusStop = id => {
    const index = order.indexOf(id);
    if (!menus[index]) return;
    box.open = true;
    menus[index].focus({preventScroll: true});
    rows.children[index].scrollIntoView?.({block: "center"});
  };
  const state = el("p", null, "hc-quiet", {role: "status"});
  const submit = el("button", "この順で再計算", "button button-primary", {type: "submit"});
  const undo = mapAction("1つ戻す", () => {
    if (!history.length) return;
    const previous = history.pop();
    ({order, hold} = previous);
    changed(previous.index, "直前の変更を戻しました。");
  });
  // 全復元 (#1160): every edit at once, back to the order the plan opened with.
  const restoreAll = mapAction("すべて元に戻す", () => {
    if (!history.length) return;
    order = [...initial]; hold = new Set(applied.hold || []);
    history = [];
    changed(0, "最初の案に戻しました。");
  });
  box.open = manual && !plan.stops.length || Boolean(applied.order) || Boolean(plan.review && jobs.size > 1);
  box.append(el("summary", manual ? "順番と区間の移動時間" : "訪問順を変更"));
  if (order.length > 1) box.append(el("p", (menus.length ? "番号を選ぶと、その位置に移せます。保留中の候補も番号に含みます。" : "") +
    "左のつまみをドラッグするか、「上へ」「下へ」で順番を変えられます。", "hc-quiet"));
  box.append(el("p", manual ? "事業所から最初の訪問先、各訪問先の間、最後の訪問先から事業所までの移動分数を入力してください。"
      : "この順で再計算すると、指定した順番を固定します。元の訪問予定は変わりません。", "hc-quiet"), action);
  action.append(rows, state, el("div", null, "map-buttons route-order-actions", submit, undo, restoreAll));
  function changed(index, message, focusMenu = false) {
    invalidate();
    draw();
    state.textContent = message + "再計算してください。";
    const row = rows.children[index];
    row.classList.add("route-edited");
    (focusMenu ? menus[index] : row).focus({preventScroll: true});
    row.scrollIntoView?.({block: "nearest"});
  }
  function change(index, shift, focusMenu = false) {
    history.push({order: [...order], hold: new Set(hold), index});
    if (history.length > 40) history.shift();
    const id = order[index];
    if (!shift) {if (hold.has(id)) hold.delete(id); else hold.add(id);}
    else {order.splice(index, 1); order.splice(index + shift, 0, id);}
    const message = shift ? (index + 1) + "番を" + (index + shift + 1) + "番に移しました。" :
      (index + 1) + "番を" + (hold.has(id) ? "保留にしました。" : "対象に戻しました。");
    changed(index + shift, message, focusMenu);
  }
  let fields, prefill = applied.travel_minutes;
  function draw() {
    rows.replaceChildren(); fields = [];
    let from = "office";
    function leg(to) {
      const key = from + "/" + to;
      const input = el("input", null, "", {type: "number", inputMode: "numeric", min: 0, max: 720, step: 1, required: true,
        value: times.get(key) ?? prefill?.[fields.length] ?? "", autocomplete: "off"});
      times.set(key, input.value);
      input.oninput = () => {times.set(key, input.value); invalidate();};
      fields.push(input);
      const label = from === "office" ? "出発地から（分）" : to === "office" ? "事業所へ戻る（分）" : "前の地点から（分）";
      from = to;
      return mapField(label, input);
    }
    for (const [i, id] of order.entries()) {
      const job = jobs.get(id), skip = hold.has(id);
      const menu = menus[i], label = routeLabel(job);
      if (menu) {
        menu.value = String(i);
        menu.setAttribute("aria-label", label + "の順番");
      }
      const up = mapAction("上へ", () => change(i, -1)), down = mapAction("下へ", () => change(i, 1));
      up.disabled = i === 0; down.disabled = i === order.length - 1;
      const toggle = mapAction(skip ? "対象に戻す" : "保留", () => change(i, 0));
      for (const button of [up, down, toggle]) button.setAttribute("aria-label", label + "を" + button.textContent);
      rows.append(el("div", null, "map-order-row", {tabIndex: -1}, routeDrag(rows, i, change),
        el("span", null, "route-identity", el("b", (i + 1) + ". " + routeName(job)), el("small", [
          job.urgent ? "緊急" : "", job.time_confirmed ? "連絡済み・固定" : job.locked ? "固定" : "",
          job.start_time || "時刻未定", travelLabel(job.service_seconds), routeKinds(job),
          skip ? "保留中" : waiting || placed.has(id) ? "" : "前回は入らず"].filter(Boolean).join(" ・ "))),
        manual && !skip ? leg(id) : null, el("div", null, "map-buttons", menu, up, down,
          plan.review && (!job.new || job.urgent || job.locked) ? null : toggle)));
    }
    if (manual && hold.size < jobs.size) rows.append(leg("office"));
    undo.disabled = restoreAll.disabled = !history.length; submit.disabled = hold.size === jobs.size;
    // Order and holds identify each directed leg. Restoring the minutes must never change either.
    if (manual && draftCurrent) {
      bindEditorDraft(action, ["routeMinutes", plan.date, plan.staff_id, plan.version, applied.map_version,
        [...order], order.filter(id => hold.has(id))], draftCurrent);
    }
  }
  action.onsubmit = event => {
    event.preventDefault();
    if (submit.disabled) return;
    const opts = {version: plan.version, order, hold: [...hold]};
    if (manual) opts.travel_minutes = fields.map(input => input.valueAsNumber);
    return recalculate(opts);
  };
  draw();
  prefill = null;
  return box;
}

let routeTimingSequence = 0;
function routeTiming(fallback) {
  const slots = [["depart_time", "出発"], ["return_by", "帰着期限"], ["break_start", "休憩開始"], ["break_end", "休憩終了"]];
  const times = slots.map(([name]) => el("input", null, "", {name, type: "time"}));
  const [, , start, end] = times;
  const lunch = el("input", null, "", {type: "checkbox", name: "lunch_return", checked: true});
  const returnChoice = el("label", null, "hc-field hc-check", lunch, el("span", "指定した休憩時刻に" + hc.officeLabel() + "へ戻る"));
  const policy = el("p", null, "hc-quiet"), selected = el("span", null, "route-time-summary");
  const summary = el("summary", "出発・帰着・休憩の条件", "", selected);
  const feedback = el("p", null, "hc-quiet", {role: "status", id: "route-time-hint-" + ++routeTimingSequence});
  // These are edits to the form. Discard any previous proposal through the same input event as typing.
  const setEnd = value => {
    end.value = value;
    end.dispatchEvent(new Event("input", {bubbles: true}));
    (value ? end : start).focus();
  };
  const hour = mapAction("", () => setEnd(slotClock(slotMinute(start.value) + 60)));
  const clear = mapAction("休憩の指定を解除", () => {start.value = ""; setEnd("");}, "text-button");
  const actions = el("div", null, "map-buttons", hour, clear);
  function problem(depart, by, from, to) {
    if (by <= depart) return [times[1], "帰着期限は出発より後の時刻を指定してください。"];
    if (from < depart || from >= by) return [start, "休憩開始は出発から帰着期限の間に指定してください。"];
    if (to <= from) return [end, "休憩終了は休憩開始より後の時刻を指定してください。"];
    if (to > by) return [end, "休憩終了は帰着期限までの時刻を指定してください。"];
    if (start.value && !end.value) return [end, "休憩終了を指定してください。"];
    if (!start.value && end.value) return [start, "休憩開始を指定してください。"];
    return [];
  }
  function syncBreak() {
    const minutes = times.map(input => slotMinute(input.value)), from = minutes[2], to = minutes[3];
    const custom = Boolean(start.value || end.value);
    start.required = end.required = custom;
    returnChoice.hidden = lunch.disabled || !custom;
    actions.hidden = !custom;
    const next = from + 60;
    hour.hidden = !(next < 1440) || next > minutes[1] || from < minutes[0] || next === to;
    hour.textContent = hour.hidden ? "" : slotClock(next) + "までの1時間にする";
    const [invalid, message] = problem(...minutes);
    for (const input of times) {
      if (input === invalid) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", feedback.id);
      } else {
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
      }
    }
    selected.textContent = invalid ? "要確認" : custom ? `休憩 ${start.value}〜${end.value}` : "";
    feedback.hidden = !invalid && !custom;
    feedback.className = invalid ? "hc-caution" : "hc-quiet";
    feedback.textContent = message || (custom ? "指定した休憩　" + travelLabel((to - from) * 60) : "");
    return invalid;
  }
  function explain(value, manual = false) {
    lunch.disabled = manual;
    syncBreak();
    const office = hc.officeLabel();
    const choice = value === "near_stop" ? "直前の訪問先付近で休憩します。" : "休憩時間をずらして" + office + "に戻ります。";
    policy.textContent = manual ? "移動時間を手入力する場合は、休憩の開始と終了も指定してください。休憩のための往復は計算しません。" :
      value === null ? "昼休憩の設定を読み取れません。管理者に事業所の設定の確認を依頼してください。" :
        "昼をまたぐ場合、指定がなければ12:00〜13:00に" + office + "で休憩します。戻れないときは、" + choice;
  }
  const timing = el("details", null, "map-times", summary,
    policy, el("p", "指定した時刻を優先します。省略すると、出発は設定と稼働開始の遅い方、帰着期限は稼働終了です。", "hc-quiet"),
    el("div", null, "map-pair", slots.map(([, label], i) => mapField(label, times[i]))),
    feedback, actions, returnChoice);
  for (const input of times) {
    input.addEventListener("input", syncBreak);
    input.addEventListener("invalid", () => {timing.open = true;});
  }
  explain(fallback);
  function check() {
    // The order editor is a separate form and does not run the timing form's native validation.
    const invalid = syncBreak() || times.find(input => input.validity?.valid === false);
    if (!invalid) return true;
    timing.open = true;
    focusReadingStart(invalid, timing);
    return false;
  }
  const values = () => {
    const options = {};
    for (const [i, input] of times.entries()) if (input.value) options[slots[i][0]] = input.value;
    if (!lunch.disabled && lunch.checked && (options.break_start || options.break_end)) options.lunch_return = true;
    return options;
  };
  const editBreak = () => {
    timing.open = true;
    focusReadingStart(times[2], timing);
  };
  return {timing, times, lunch, values, explain, editBreak, check};
}

// Bind the read and the confirmed write to one target, service date and patient scope. An input survives any failure
// that can be tried again. ``failed`` hears only of the others, and of a place that could not be read at all.
async function openVisitLocation(detail, query, {map, edit, show, current, signal, close, saved, failed}) {
  detail.replaceChildren(el("p", "訪問先を確認しています…", "hc-quiet", {role: "status"}));
  let place;
  try {
    place = await hcPost("route.location", query, {quiet: true, signal});
    if (!current()) return;
    if (place?.key !== query.target) throw Object.assign(new Error(), {code: "version_conflict"});
  } catch (error) {
    if (!current()) return;
    close();
    failed(error);
    return;
  }
  const active = () => current() && detail.firstElementChild === pane;
  const note = el("p", null, "state-note", {role: "status"});
  // The answer says whether the map has any point to measure a tap from.
  const picking = fn => {if (fn) map.scrollIntoView?.({block: "nearest"}); return edit(fn);};
  const pane = visitPlaceEditor(place, {date: query.date, close, preview: show, picking, save: async values => {
    if (!active()) return;
    note.textContent = "";
    try {
      try {
        await hcPost("route.location.save", {...values, ...query}, {quiet: true, verify: data => data.ok === true});
        const form = pane.querySelector("form");
        if (form) clearEditorDraft(form);
      } finally {
        // A hidden page cannot show the outcome. Never repeat the write to find out.
        if (document.hidden) await new Promise(resolve =>
          document.addEventListener("visibilitychange", resolve, {once: true}));
      }
    } catch (error) {
      if (!active()) return;
      if (routeRevoked(error) || ["version_conflict", "outcome_unknown"].includes(error.code)) failed(error, true);
      else note.textContent = routeFailure(error, PLACE_SAVE);
      return;
    }
    if (active()) await saved(values.purpose === "withdrawn" ? "位置の登録を取り消しました。" : "位置を登録しました。");
  }});
  detail.replaceChildren(pane, note);
  pane.focus({preventScroll: true});
  pane.scrollIntoView?.({block: "nearest"});
}

// The same people who see the map settings on the office screen.
const canSetUpMap = () => (hc.resident ? hc.staffAdmin === true : staffCanManage()) && hc.actor && hc.officeWide &&
  hc.visitMap && !hc.readOnly;
async function openMapSettings() {
  await setScreen("office", {section: "settings"});
  const box = hc.page?.querySelector(".map-download");
  box?.closest(".card")?.scrollIntoView?.({block: "start"});
}
const routeReady = data => data.state === "ready" && Boolean(data.origin);
// A place where every visit is only gone along on is drawn on the map, but a route never stops there.
const routeStopsAt = item => !item.joined || item.joined < item.visits;
function routeSetup(data) {
  const stops = data.items.filter(routeStopsAt), pending = stops.filter(item => !item.position).length;
  if (["legacy", "invalid_region"].includes(data.state)) {
    return el("p", "管理者に、起動時に指定した地図の設定を確認するよう依頼してください。", "hc-quiet");
  }
  const office = hc.officeLabel();
  const steps = [[office + "の位置を登録", data.origin], [office + "周辺の地図を取得", data.state === "ready"],
    ["訪問先の位置を確認" + (pending ? `（残り${pending}か所）` : ""), stops.length && !pending]];
  return el("div", null, "route-setup", el("p", "道路で試算するには、次の順に準備してください。"),
    el("ol", null, "", steps.map(([label, done]) => el("li", null, "", el("span", label), done ? chip("済み", "done") : chip("未完了", "warn")))),
    el("p", "準備が終わる前でも、位置を確認した訪問先は「移動時間を手入力」で試算できます。", "hc-quiet"),
    canSetUpMap() ? mapAction("設定を開く", openMapSettings)
      : el("p", office + "の位置と地図は、管理者に設定を依頼してください。", "hc-quiet"));
}

// The map, its list and the place being confirmed. Everything here belongs to one read and goes with it.
function visitPlaces({query, snapshot, opened, reset, loaded}) {
  const status = el("p", null, "map-status", {role: "status"}), guide = el("div", null, "route-guide");
  const map = el("div", null, "map-drawing"), list = el("div", null, "map-targets"), detail = el("div", null, "map-place-wrap");
  const body = el("div", null, "map-split", map, el("div", null, "map-side", detail, list));
  const filter = el("select", null, "", {"aria-label": "一覧の絞り込み"},
    [["all", "全地点"], ["pending", "位置の確認が必要"], ["away", "不在期間"], ["facility", "施設のみ"]].map(
      ([value, label]) => el("option", label, "", {value})));
  filter.value = "all";
  const places = sectionRuntime({turn: 0}, "turn"), maps = sectionRuntime({turn: 0}, "turn");
  let overview = null, drawing = null, selected = "", visited = "", proposed = null, plan = null;
  let picker = null, dropped = false;
  const draw = () => drawing?.draw(selected, proposed, plan);
  const buttons = () => [...list.querySelectorAll(".map-target")];
  function mark(key) {
    selected = key;
    for (const button of buttons()) button.setAttribute("aria-pressed", String(button.dataset.key === key));
  }
  function close() {
    places.cancel(); picker = proposed = null; detail.replaceChildren(); drawing?.edit(null); mark(""); draw();
  }
  function dropMap() {
    maps.cancel(); drawing?.clear(); drawing = plan = null;
    map.replaceChildren(); list.replaceChildren(); guide.replaceChildren(); status.textContent = "";
  }
  function clear() {
    close(); dropMap(); overview = null; dropped = false;
  }
  function hide() {
    if (!detail.querySelector("form")) close();
    dropMap(); dropped = true;
  }
  function fail(error, texts, before = "") {
    if (routeRevoked(error) || error.code === "version_conflict") reset();
    status.textContent = before + routeFailure(error, texts);
  }
  function renderList() {
    list.replaceChildren(filter);
    let count = 0;
    for (const [index, item] of overview.items.entries()) {
      if (filter.value === "pending" && item.position || filter.value === "away" && !item.absent ||
          filter.value === "facility" && !item.facility) continue;
      const button = mapAction("", () => choose(item.key), "map-target");
      button.dataset.key = item.key;
      button.setAttribute("aria-pressed", String(selected === item.key));
      button.append(el("b", placeName(item, index)), el("span", [item.facility ? item.people + "人" : "",
        item.next_time, item.visits + "件" + (item.joined ? `（同行${item.joined}件）` : ""), item.absent ? `不在${item.absent}人` : ""].filter(Boolean).join(" ・ ")),
        el("small", PLACE_STATE[item.status], item.position ? "confirmed" : "pending"));
      list.append(button); count++;
    }
    if (!count) list.append(el("p", "該当する地点はありません。", "hc-quiet"));
  }
  filter.onchange = renderList;
  // A place without an address waits for the ledger, so it is counted above but not opened here.
  function nextPlace() {
    const items = overview.items;
    const open = items.filter(item => routeStopsAt(item) && !item.position && item.status !== "missing_address");
    if (!open.length) return null;
    return mapAction(`次の未確認へ（残り${open.length}か所）`, () => {
      const at = items.findIndex(item => item.key === visited);
      return choose((open.find(item => items.indexOf(item) > at) || open[0]).key);
    });
  }
  // A position being entered is a draft like any other: ask before another place or person replaces it.
  const leave = proceed => leaveEditors(detail, proceed, {current: snapshot()});
  const choose = key => leave(() => open(key));
  function open(key) {
    if (!overview) return;
    close(); mark(key); visited = key; draw();
    return openVisitLocation(detail, {...query(), target: key}, {
      ...places.begin(snapshot()), map, edit: fn => {picker = fn; return drawing?.edit(fn) ?? false;},
      show: point => {proposed = point; draw();},
      close: () => {close(); buttons().find(b => b.dataset.key === key)?.focus();},
      saved: message => load(message), failed: (error, saving) => fail(error, saving ? PLACE_SAVE : PLACE_READ)
    });
  }
  async function load(message = "", keep = false) {
    const top = list.scrollTop;
    if (!keep) reset();
    if (!opened()) return;
    if (!hc.actor) {status.textContent = HC_ERRORS.actor_required; return;}
    const {signal, current} = maps.begin(snapshot());
    status.textContent = "訪問先を読み込んでいます…";
    try {
      const data = await hcPost("route.map", query(), {quiet: true, signal});
      if (!current()) return;
      if (keep && overview && overview.map_version !== data.map_version) {
        fail({code: "version_conflict"}, {}); return;
      }
      overview = data; dropped = false;
      const available = data.items.filter(item => item.position).length;
      const state = data.state === "invalid_region" ? "地域データを検証できませんでした。"
        : data.state === "legacy" ? "外部送信を伴う旧設定は無効です。"
        : data.background?.routing ? "移動時間は道路の種類からの目安です。渋滞や一時的な通行止めは反映されません。" : "";
      status.textContent = message + `${data.items.length}地点　位置確認済み ${available}　要確認 ${data.items.length - available}　` + state;
      drawing = visitDrawing(map, data, choose);
      const next = nextPlace();
      guide.append(...[routeReady(data) ? null : routeSetup(data), next].filter(Boolean));
      renderList();
      if (keep) {drawing.edit(picker); draw();}
      loaded(data, keep);
      // After a registration the reader stays at the same part of the list, one press from the next place.
      if (message) {list.scrollTop = top; (next || body).focus();}
    } catch (error) {if (current()) fail(error, {}, message);}
  }
  body.tabIndex = -1;
  return {nodes: [status, guide, body], load, clear, choose, leave, hide, overview: () => overview,
    refresh: () => dropped ? load("", true) : leave(() => load()), editing: () => !!detail.querySelector("form"),
    say: text => {status.textContent = text;}, showPlan: value => {plan = value; draw();}};
}

// One staff member's day: the conditions, the calculated route and the order the reader may change.
function routeTrial({date, person, refusal, snapshot, places, reset, onward}) {
  const mode = el("select", null, "", {name: "mode"}, el("option", "地域の道路で計算", "", {value: "roads"}),
    el("option", "移動時間を手入力", "", {value: "manual"}));
  mode.value = "roads";
  const {timing, times, lunch, values, explain, editBreak, check} = routeTiming(), hint = el("p", null, "hc-quiet");
  const make = el("button", "ルートを試算", "button button-primary", {type: "submit"});
  const form = el("form", null, "route-form",
    el("p", `${longDay(date)}　${scopeLabel()}の予定を職員ごとに試算します。住所や位置は外部に送りません。`, "route-scope"),
    mapField("移動時間", mode), make, timing, hint);
  const result = el("div", null, "route-result", {role: "status", tabIndex: -1}), order = el("div");
  const trials = sectionRuntime({turn: 0}, "turn");
  let calculating = null, lastPlan = null;
  function sync() {
    const manual = mode.value === "manual", hasOrder = !!order.querySelector("form"), refused = refusal();
    make.disabled = !!refused || !!calculating;
    make.textContent = manual ? (hasOrder ? "入力した時間で再計算" : "訪問順と時間を入力")
      : hasOrder ? "訪問順を自動で再提案" : "ルートを試算";
    order.inert = !!calculating;
    explain(places.overview()?.lunch_fallback, manual);
    hint.textContent = refused || "連絡済みの時刻は固定し、ほかの時刻は前後15分以内で計算します。試算で訪問予定は変わりません。";
  }
  function clear() {
    trials.cancel(); calculating = lastPlan = null; result.replaceChildren(); order.replaceChildren(); places.showPlan(null); sync();
  }
  function invalidate() {
    if (!lastPlan) return clear();
    trials.cancel(); calculating = null; places.showPlan(null); sync();
    result.replaceChildren(el("p", "変更した内容は再計算後に反映されます。", "state-note"));
  }
  function present(plan, options, previous) {
    routeTable(result, plan, places.choose, {previous, editor: order, editBreak});
    const next = plan.stops.length ? onward() : null;
    if (next) result.append(el("div", null, "route-onward",
      el("p", "この結果は予定に反映されません。反映するには「自動提案・緊急訪問」で組み直します。", "hc-quiet"), next));
    order.replaceChildren();
    if (!plan.choices?.length) return;
    // Only a returned trial identifies the visits and their versions. Never infer a target from the day alone.
    const inScope = careScopeGuard();
    const draftCurrent = () => inScope() && !refusal() && lastPlan === plan && mode.value === "manual" &&
      plan.date === date && plan.staff_id === person() && options.map_version === places.overview()?.map_version;
    const identified = options.mode === "manual" && draftCurrent() && /^[a-f0-9]{64}$/.test(plan.version) &&
      /^[a-f0-9]{64}$/.test(options.map_version) &&
      (!options.version || options.version === plan.version) && Number.isSafeInteger(plan.staff_id) && plan.staff_id > 0 &&
      plan.choices.every(job => Number.isSafeInteger(job.id) && job.id > 0) &&
      new Set(plan.choices.map(job => job.id)).size === plan.choices.length;
    order.append(routeOrderEditor(plan, options, calculate, invalidate, identified ? draftCurrent : null));
  }
  async function calculate(extra = {}) {
    if (make.disabled || !check()) return;
    const live = snapshot(), read = trials.begin(live);
    calculating = read;
    const options = {mode: mode.value, ...extra, ...values()}, overview = places.overview();
    if (overview) options.map_version = overview.map_version;
    const say = text => result.replaceChildren(el("p", text, "hc-quiet"));
    const restore = holdFocus(order), from = document.activeElement, fromOrder = order.contains(from);
    places.showPlan(null); sync();
    say("訪問時間と移動を確認しています…");
    try {
      const plan = await requestRoute("route.plan", {date, staff: person(), ...patientFilter(), options}, read, say);
      if (!read.current()) return;
      const previous = lastPlan;
      lastPlan = plan; places.showPlan(plan);
      present(plan, options, previous);
      // The button pressed in the order below is gone, and its answer is above it.
      if (extra.order && !fromOrder && document.activeElement === from) {
        result.focus({preventScroll: true}); result.scrollIntoView?.({block: "start"});
      }
    } catch (error) {
      if (!read.current()) return;
      if (routeRevoked(error) || error.code === "version_conflict") reset();
      result.replaceChildren(el("p", error.code === "outcome_unknown"
        ? "計算結果を受け取れませんでした。もう一度計算してください。" : routeFailure(error), "state-note"));
    } finally {
      // Only the owner of this pending request can unlock it. Never leave a stale map on an actor change.
      if (calculating === read) {
        if (!live()) reset();
        else {calculating = null; sync();}
      }
      if (fromOrder && read.current() && !calculating && [from, document.body, null].includes(document.activeElement)) {
        restore(order.querySelector(".button-primary") || result);
      }
    }
  }
  form.onsubmit = event => {
    event.preventDefault();
    const manual = mode.value === "manual" && order.querySelector("form");
    if (!manual) return calculate();
    order.querySelector("details").open = true;
    return manual.requestSubmit();
  };
  mode.onchange = clear;
  for (const control of [...times, lunch]) control.oninput = invalidate;
  const editing = () => !!order.querySelector("form");
  return {nodes: [form, result, order], clear, sync, editing, hide() {
    if (editing()) {invalidate(); result.replaceChildren();} else clear();
  }, use(data, keep) {
    if (keep) return sync();
    mode.options[0].disabled = !routeReady(data);
    mode.value = routeReady(data) ? "roads" : "manual";
    sync();
  }};
}

function routeCard(date) {
  if (!hc.visitMap && !hc.routes) return {card: el("section", null, "card"), pick() {}};
  const card = el("section", null, "card actor-restricted");
  const panel = el("details", null, "visit-map-panel"), summary = el("summary", "訪問マップ・ルート");
  const staffPick = field(["staff", "担当職員", "staff"], null, "route"), select = staffPick.querySelector("select");
  select.options[0].textContent = "全員（地図のみ）";
  const population = el("select", null, "", {name: "population"},
    el("option", "当日の訪問予定", "", {value: "visits"}), el("option", "台帳の患者・施設", "", {value: "patients"}));
  population.value = "visits";
  // null is everyone and "none" the visits without a staff member. The picker only shows this choice.
  let staff = null, revision = 0, detached = false, listener = null, proposal = null, returning = null, recovery = null;
  const sameScreen = () => {
    const generation = revision, actor = hc.actor, user = hc.user, scope = hc.scope, view = hc.view, resolved = hc.scopeResolved;
    return () => !detached && panel.isConnected && generation === revision && actor === hc.actor && user === hc.user &&
      scope === hc.scope && view === hc.view && resolved === hc.scopeResolved && !closingSession;
  };
  const snapshot = () => {
    const same = sameScreen();
    return () => same() && !document.hidden && !recovery;
  };
  const routeModule = hc.enabledModules().find(mod => mod.routeSuggestions);
  const routeSuggestions = routeModule?.routeSuggestions;
  const places = visitPlaces({query: () => ({date, staff, population: population.value, ...patientFilter()}),
    snapshot, opened: () => panel.open, reset: clear, loaded: (data, keep) => trial.use(data, keep)});
  const trial = routeTrial({date, person: () => staff, refusal, snapshot, places, reset: clear,
    // The next screen plans from today on, and only for eligible staff declared by the module.
    onward: () => routeSuggestions && date >= siteToday() && (!routeModule.routeStaffAllows || routeModule.routeStaffAllows(staff)) ?
      mapAction("この担当と日付で自動提案を開く", () => propose.onclick()) : null});
  const reload = mapAction("更新", () => {notice.textContent = ""; return places.refresh();});
  const normal = el("div", null, "route-standard",
    el("div", null, "map-tools", staffPick, mapField("表示対象", population), reload), ...places.nodes, ...trial.nodes);
  const suggestions = el("div", null, "route-auto");
  const browse = mapAction("地図・訪問順の試算", () => {
    if (normal.hidden) return leaveEditors(suggestions, () => places.load(), {current: snapshot()});
  });
  const propose = mapAction("自動提案・緊急訪問", () => {
    if (!hc.actor) return places.say(HC_ERRORS.actor_required);
    if (normal.hidden) return;
    return places.leave(() => {
      // A map that has not loaded yet says nothing about its roads, so they stay the choice.
      const shown = places.overview(), roads = shown ? routeReady(shown) : true;
      clear();
      switchView(true);
      proposal = routeSuggestions(suggestions, {date, staff, roads, current: snapshot(), requireReadBack,
        restarted: () => {notice.textContent = "";}});
    });
  });
  function refusal() {
    if (places.overview()?.state === "legacy") return "旧形式の設定は停止しています。端末内用の設定に変更してください。";
    if (population.value !== "visits" || !Number(staff)) return "当日の訪問予定で職員を1人選ぶと、訪問順と帰着時刻を試算できます。";
    if (!hc.staff.some(p => p.staff_id === staff && p.active)) return "非稼働の職員の予定は、地図だけを表示します。試算するには稼働中の職員を選んでください。";
    if (panel.open === true && !places.overview()) return "訪問先を読み込むと試算できます。";
    return "";
  }
  function switchView(auto) {
    normal.hidden = auto;
    suggestions.hidden = !auto;
    browse.setAttribute("aria-pressed", String(!auto));
    propose.setAttribute("aria-pressed", String(auto));
  }
  // A lost write belongs to the day board, not the map or its erasable trial.
  // Keep recordActions' read-back until the board is replaced, even if a reload is cancelled.
  function requireReadBack(message) {
    recovery = {message, current: sameScreen()};
    returning = null; content.hidden = true; notice.textContent = "";
    notice.after(message);
    if (document.hidden) hide();
  }
  function refresh() {
    if (!recovery?.current()) return places.load();
    if (!document.hidden) resume();
  }
  function clear() {
    recovery?.message.remove(); recovery = null;
    revision++; places.clear();
    proposal?.dispose(); proposal = null; suggestions.replaceChildren(); switchView(false);
    returning = null; content.hidden = false; notice.textContent = "";
    population.disabled = staff !== null;
    trial.clear();
  }
  switchView(false);
  const content = el("div"), notice = el("p", null, "route-resume", {role: "status"});
  panel.append(summary, notice, content);
  if (routeSuggestions) content.append(el("div", null, "map-buttons route-tabs", {role: "group", "aria-label": "ルートの操作"}, browse, propose));
  content.append(normal, suggestions);
  card.append(panel);
  function showStaff() {
    if (staff === "none") select.selectedIndex = -1;
    else select.value = staff === null ? "" : String(staff);
  }
  function show(key) {
    staff = key;
    showStaff();
    if (staff !== null) population.value = "visits";
    return refresh();
  }
  select.addEventListener("change", async () => {
    const key = Number(select.value) || null;
    if (await places.leave(() => show(key)) === false) showStaff();
  });
  population.onchange = async () => {
    if (await places.leave(() => places.load()) === false) population.value = population.value === "visits" ? "patients" : "visits";
  };
  function conceal() {
    if (!panel.open) return;
    panel.open = false;
    if (!recovery?.current()) clear();
  }
  // The map and every result are erased as before; the inputs stay mounted, out of sight, until the same reader returns.
  function hide() {
    if (!panel.open || returning) return;
    const visible = recovery?.message || content, same = recovery?.current || sameScreen();
    const focused = document.activeElement, restore = holdFocus(visible);
    returning = () => {
      if (!same()) return false;
      visible.hidden = false;
      if ([focused, document.body, null].includes(document.activeElement)) restore(focused);
      return true;
    };
    visible.hidden = true;
    if (recovery) return;
    places.hide();
    trial.hide();
    proposal?.conceal();
  }
  function resume() {
    if (!returning) return;
    const back = returning;
    returning = null;
    if (!back()) {conceal(); return;}
    if (recovery) return;
    const away = "画面を離れたため、地図と試算を消しました。入力は残っています。";
    if (proposal) {
      // Recalculating stays locked while a place is being edited.
      notice.textContent = away + (suggestions.querySelector(".map-place-form") ? "位置を登録するか入力欄を閉じてから、" : "") +
        "ルートを再計算してください。";
      return;
    }
    if (normal.hidden) return;
    if (!places.editing() && !trial.editing()) return places.load(away, true);
    notice.textContent = away + "「更新」を押して地図を確かめ、訪問順は再計算してください。";
  }
  const hidden = () => document.hidden ? hide() : resume();
  function unsubscribe() {
    listener?.disconnect(); listener = null;
    document.removeEventListener?.("visibilitychange", hidden);
    globalThis.removeEventListener?.("pagehide", conceal);
  }
  summary.onclick = event => {
    if (!panel.open || recovery?.current() || !editingControls(panel).length) return;
    event.preventDefault();
    return leaveEditors(panel, () => {panel.open = false;}, {closing: true, current: snapshot()});
  };
  panel.ontoggle = () => {
    if (!panel.open) {
      if (!recovery?.current()) clear();
      unsubscribe(); return;
    }
    if (typeof MutationObserver === "function" && !listener) {
      document.addEventListener("visibilitychange", hidden);
      globalThis.addEventListener("pagehide", conceal);
      listener = new MutationObserver(() => {
        if (!panel.isConnected) {detached = true; unsubscribe(); clear();}
      });
      listener.observe(document.body, {childList: true, subtree: true});
    }
    return refresh();
  };
  card.refreshActor = refresh;
  trial.sync();
  return {card, panel, pick(key) {
    // The day filter may name someone who has left. Their visits are still theirs, so the picker lists them too.
    if (Number(key) && ![...select.options].some(option => option.value === String(key))) {
      select.append(el("option", staffLabel(key), "", {value: String(key)}));
    }
    return show(key === "all" ? null : key);
  }};
}
