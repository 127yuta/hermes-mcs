"use strict";

const ROUTE_REASON = {
  held: "今回の試算から保留", missing_address: "住所なし", missing: "位置未確認", stale: "住所変更後の確認待ち",
  invalid_round: "巡回と入居先の不一致または重複", unconnected: "接続する道路を特定できません",
  unreachable: "往復できる道路がありません", absent: "不在期間", inactive: "利用休止・終了",
  unqualified: "担当の資格を確認", outside_work: "稼働曜日外", window: "予約の時間帯外",
  availability: "希望時間・予定と両立できません", return_limit: "帰着期限を超過",
  travel_required: "移動時間の入力待ち", previous_stop: "前の訪問から再計算が必要です",
  missing_return: "帰りの移動時間を確認してください", started: "開始時刻を過ぎた予定（変更なし）",
  round_time: "巡回の開始時刻を先に設定してください"
};
const travelLabel = seconds => Math.floor(seconds / 60) + "分" + (seconds % 60 ? seconds % 60 + "秒" : "");
const routeLabel = stop => visitIdentity(stop) + (stop.visits > 1 ? `（${stop.visits}件）` : "") +
  (stop.kinds?.length ? " ・ " + stop.kinds.map(kindLabel).join("、") : "");

function routeTable(result, plan, choose, previous) {
  result.replaceChildren();
  if (plan.stops.length) {
    if (plan.totals) {
      const t = plan.totals;
      result.append(el("h4", `${plan.departure} 出発　${plan.return_at} 帰着予定`),
        el("p", `${plan.targets}件中${plan.placed}件・${plan.stops.length}か所　${plan.ready ? "全件を試算" : "一部を除外して試算"}`),
        el("dl", null, "route-totals", [
          ["経過", t.elapsed_seconds], ["車移動", t.travel_seconds], ["徒歩", t.walk_seconds],
          ["訪問", t.service_seconds], ["予備", t.buffer_seconds], ["待機", t.wait_seconds], ["休憩", t.break_seconds], ["他の予定", t.blocked_seconds]
        ].filter(([, n]) => n).map(([name, n]) => el("div", null, "", el("dt", name), el("dd", travelLabel(n)))),
        t.distance_m == null ? null : el("div", null, "", el("dt", plan.mode === "estimate" ? "直線距離" : "道路距離"), el("dd", (t.distance_m / 1000).toFixed(1) + " km"))));
      if (previous?.return_at && plan.version === previous.version) {
        const moved = plan.stops.filter((s, i) => previous.stops[i]?.id !== s.id).length;
        result.append(el("p", `前の案から順番が変わった地点 ${moved}か所　帰着 ${previous.return_at} → ${plan.return_at}　対象 ${previous.placed}件 → ${plan.placed}件`, "state-note"));
      }
    }
    const list = el("ol", null, "route-list");
    for (const [index, stop] of plan.stops.entries()) {
      const who = el("span", null, "route-stop"), label = el("b", routeLabel(stop));
      if (stop.key) who.append(el("button", null, "map-link", {type: "button", onclick: () => choose(stop.key)}, label));
      else who.append(label);
      if (stop.urgent) who.append(chip("緊急", "warn"));
      if (stop.new) who.append(chip("新規", "muted"));
      if (stop.start_time) who.append(el("small", (stop.time_confirmed ? "連絡済み・固定 " : stop.locked ? "固定 " : "予定 ") + stop.start_time));
      if (stop.preferred) who.append(el("small", stop.preferred_start || stop.preferred_end ?
        "希望 " + (stop.preferred_start || "") + "〜" + (stop.preferred_end || "") : "希望条件あり"));
      if (stop.car_arrival) {
        const parts = ["移動 " + travelLabel(stop.travel_seconds), "車着 " + stop.car_arrival];
        if (stop.walk_seconds) parts.push("片道徒歩 " + travelLabel(stop.walk_seconds));
        if (stop.wait_seconds) parts.push("待機 " + travelLabel(stop.wait_seconds));
        parts.push(`訪問 ${travelLabel(stop.service_seconds)}${stop.estimated ? "（目安を含む）" : ""}`, "終了 " + stop.finish);
        if (stop.buffer_seconds) parts.push("予備 " + travelLabel(stop.buffer_seconds));
        parts.push("出発 " + stop.leave);
        who.append(el("span", parts.join("　"), "route-leg"));
      }
      list.append(el("li", null, "", el("span", String(index + 1), "route-num"), el("time", stop.arrival, "route-time"), who));
    }
    result.append(el("p", "番号の横は訪問開始の見込みです。", "hc-quiet"), list);
    for (const leg of plan.legs || []) {
      if (leg.to === "office" || leg.to === "lunch") result.append(el("p",
        (leg.to === "office" ? "帰路" : "休憩のため事業所へ") + `　${leg.departure}発 → ${leg.arrival}着（${travelLabel(leg.travel_seconds)}）`, "route-return"));
    }
    if (plan.mode === "roads" && plan.legs.some(leg => !leg.line)) result.append(el("p", "長い区間の線を一部省略しています。", "state-note"));
  } else if (!plan.choices?.length) result.append(el("p", "ルートに入れられる予定の訪問がありません。"));
  if (plan.invalid_round_visits?.length) result.append(el("p", `巡回と入居先の不一致・重複がある訪問が${plan.invalid_round_visits.length}件あり、ルートから外しました。`, "state-note"));
  if (plan.unscheduled.length && (!plan.excluded || plan.excluded.some(r => !["held", "travel_required", "started"].includes(r.reason)))) {
    const count = plan.excluded ? plan.excluded.filter(r => plan.unscheduled.includes(r.visit_id) &&
      !["held", "travel_required", "started"].includes(r.reason)).length : plan.unscheduled.length;
    const rule = plan.review ? "連絡済みの時刻や希望時間、移動時間を確認してください。" :
      "連絡済みの時刻は固定です。ほかに時刻指定がある場合は、予定の前後15分以内で試算します。";
    if (count) result.append(el("p", `ルートに組み込めなかった訪問が${count}件あります。` + rule, "state-note"));
  }
  if (plan.unlocated.length) result.append(el("p", `位置や道路の確認が必要な訪問が${plan.unlocated.length}件あり、ルートに入れていません。施設や患者の住所と到着地点を確認してください。`, "state-note"));
  if (plan.excluded?.length && plan.excluded.some(row => row.reason !== "travel_required")) {
    const list = el("ul", null, "map-unplaced");
    for (const row of plan.excluded) {
      const label = [row.patient_name ? visitIdentity(row) : "訪問 " + row.visit_id, row.kind && kindLabel(row.kind), row.start_time,
        ROUTE_REASON[row.reason] || "要確認"].filter(Boolean).join("　");
      list.append(el("li", null, "", row.key ? mapAction(label, () => choose(row.key), "map-link") : label));
    }
    result.append(el("h4", "試算に含めていない訪問"), list);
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
function routeOrderEditor(plan, applied, recalculate, invalidate) {
  const manual = plan.mode === "manual", rows = el("div", null, "route-order");
  const jobs = new Map(plan.choices.map(job => [job.id, job]));
  const initial = applied.order || [...new Set([...plan.stops.map(s => s.id), ...jobs.keys()])];
  let order = [...initial], hold = new Set(applied.hold || []), history = [];
  const times = new Map(), box = el("details", null, "route-order-box"), action = el("form");
  const state = el("p", null, "hc-quiet", {role: "status"});
  const submit = el("button", "この順で再計算", "button button-primary", {type: "submit"});
  const undo = mapAction("1つ戻す", () => {
    if (!history.length) return;
    ({order, hold} = history.pop()); changed();
  });
  box.open = manual && !plan.stops.length || Boolean(applied.order) || Boolean(plan.review && jobs.size > 1);
  box.append(el("summary", manual ? "順番と区間の移動時間" : "訪問順を変更"),
    el("p", "左のつまみをドラッグするか、「上へ」「下へ」で入れ替えられます。", "hc-quiet"),
    el("p", manual ? "事業所から最初の訪問先、各訪問先の間、最後の訪問先から事業所までの移動分数を入力してください。"
      : "この順で再計算すると、指定した順番を固定します。元の訪問予定は変わりません。", "hc-quiet"), action);
  action.append(rows, state, el("div", null, "map-buttons", submit, undo));
  function changed(index = null) {
    invalidate();
    draw();
    state.textContent = "順番または対象を変更しました。再計算してください。";
    if (index != null) rows.children[index]?.focus();
  }
  function change(index, shift) {
    history.push({order: [...order], hold: new Set(hold)});
    if (history.length > 40) history.shift();
    const id = order[index];
    if (!shift) {if (hold.has(id)) hold.delete(id); else hold.add(id);}
    else {order.splice(index, 1); order.splice(index + shift, 0, id);}
    changed(index + shift);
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
      const up = mapAction("上へ", () => change(i, -1)), down = mapAction("下へ", () => change(i, 1));
      up.disabled = i === 0; down.disabled = i === order.length - 1;
      const toggle = mapAction(skip ? "対象に戻す" : "保留", () => change(i, 0));
      for (const button of [up, down, toggle]) button.setAttribute("aria-label", routeLabel(job) + "を" + button.textContent);
      rows.append(el("div", null, "map-order-row", {tabIndex: -1}, routeDrag(rows, i, change),
        el("span", null, "", el("b", (i + 1) + ". " + routeLabel(job)), el("small", [
          job.urgent ? "緊急" : "", job.time_confirmed ? "連絡済み・固定" : job.locked ? "固定" : "",
          job.start_time || "時刻未定", travelLabel(job.service_seconds),
          skip ? "保留中" : ""].filter(Boolean).join(" ・ "))),
        manual && !skip ? leg(id) : null, el("div", null, "map-buttons", up, down,
          plan.review && (!job.new || job.urgent || job.locked) ? null : toggle)));
    }
    if (manual && hold.size < jobs.size) rows.append(leg("office"));
    undo.disabled = !history.length; submit.disabled = hold.size === jobs.size;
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

function routeTiming() {
  const slots = [["depart_time", "出発"], ["return_by", "帰着期限"], ["break_start", "休憩開始"], ["break_end", "休憩終了"]];
  const times = slots.map(([name]) => el("input", null, "", {name, type: "time"}));
  const lunch = el("input", null, "", {type: "checkbox", name: "lunch_return"});
  const timing = el("details", null, "map-times", el("summary", "出発・帰着・休憩の条件"),
    el("p", "時刻を省略すると、出発は設定と稼働開始の遅い方、帰着期限は稼働終了です。休憩は開始と終了を両方指定してください。", "hc-quiet"),
    el("div", null, "map-pair", slots.map(([, label], i) => mapField(label, times[i]))),
    el("label", null, "hc-field hc-check", lunch, el("span", "休憩時に事業所へ戻る")));
  const values = () => {
    const options = {};
    for (const [i, input] of times.entries()) if (input.value) options[slots[i][0]] = input.value;
    if (lunch.checked) options.lunch_return = true;
    return options;
  };
  return {timing, times, lunch, values};
}

// Bind the read and the confirmed write to one target, service date and patient scope.
async function openVisitLocation(detail, query, {current, close, preview, picking, saved, failed}) {
  detail.replaceChildren(el("p", "訪問先を確認しています…", "hc-quiet", {role: "status"}));
  const place = await hcPost("route.location", query, {quiet: true});
  if (!current()) return;
  if (place?.key !== query.target) throw Object.assign(new Error(), {code: "version_conflict"});
  const active = () => current() && detail.firstElementChild === pane;
  // A write can be answered while the page is hidden. Its outcome is reported when the page is shown again.
  const pageShown = () => document.hidden &&
    new Promise(resolve => document.addEventListener("visibilitychange", resolve, {once: true}));
  const pane = visitPlaceEditor(place, {date: query.date, close, preview, picking, save: async values => {
    if (!active()) return;
    try {
      try {await hcPost("route.location.save", {...values, ...query}, {quiet: true, verify: data => data.ok === true});}
      finally {await pageShown();}
      if (active()) await saved(values.purpose === "withdrawn" ? "位置の登録を取り消しました。" : "位置を登録しました。");
    } catch (error) {if (active()) failed(error);}
  }});
  detail.replaceChildren(pane);
  pane.focus({preventScroll: true});
  pane.scrollIntoView?.({block: "nearest"});
}

function routeCard(date) {
  if (!hc.visitMap && !hc.routes) return {card: el("section", null, "card"), pick() {}};
  const card = el("section", null, "card actor-restricted");
  const panel = el("details", null, "visit-map-panel"), summary = el("summary", "訪問マップ・ルート");
  const form = el("form", null, "route-form"), staffPick = field(["staff", "担当職員", "staff"], null, "route");
  const select = staffPick.querySelector("select"), make = el("button", "ルートを試算", "button button-primary", {type: "submit"});
  select.options[0].textContent = "全員（地図のみ）";
  const population = el("select", null, "", {name: "population"},
    el("option", "当日の訪問予定", "", {value: "visits"}), el("option", "台帳の患者・施設", "", {value: "patients"}));
  population.value = "visits";
  const mode = el("select", null, "", {name: "mode"}, el("option", "地域の道路で計算", "", {value: "roads"}),
    el("option", "移動時間を手入力", "", {value: "manual"}));
  mode.value = "roads";
  const {timing, times, lunch, values} = routeTiming();
  const result = el("div", null, "route-result", {role: "status", tabIndex: -1}), order = el("div"), hint = el("p", null, "hc-quiet");
  const status = el("p", null, "map-status", {role: "status"}), map = el("div", null, "map-drawing");
  const list = el("div", null, "map-targets"), detail = el("div", null, "map-place-wrap");
  const body = el("div", null, "map-split", map, el("div", null, "map-side", detail, list));
  const filter = el("select", null, "", {"aria-label": "一覧の絞り込み"},
    [["all", "全地点"], ["pending", "位置の確認が必要"], ["away", "不在期間"], ["facility", "施設のみ"]].map(
      ([value, label]) => el("option", label, "", {value})));
  filter.value = "all";
  const reload = mapAction("更新", () => load("", mapDropped));
  const tools = el("div", null, "map-tools", staffPick, mapField("表示対象", population), reload);
  form.append(el("p", `${longDay(date)}　${scopeLabel()}の予定を職員ごとに試算します。住所や位置は外部に送りません。`, "route-scope"),
    mapField("移動時間", mode), make, timing, hint);
  const normal = el("div", null, "route-standard", tools, status, body, form, order, result);
  const suggestions = el("div", null, "route-auto");
  const browse = mapAction("地図・訪問順の試算", () => {
    if (normal.hidden) return leaveEditors(suggestions, () => load(), {current: snapshot()});
  });
  const propose = mapAction("自動提案・緊急訪問", () => {
    if (!hc.actor) {status.textContent = HC_ERRORS.actor_required; return;}
    if (normal.hidden) return;
    clear();
    switchView(true);
    proposal = pharmacyRouteSuggestions(suggestions, {date, staff: Number(select.value), current: snapshot(),
      restarted: () => {notice.textContent = "";}});
  });
  function switchView(auto) {
    normal.hidden = auto;
    suggestions.hidden = !auto;
    browse.setAttribute("aria-pressed", String(!auto));
    propose.setAttribute("aria-pressed", String(auto));
  }
  let proposal = null;
  switchView(false);
  // Hidden as one block while the page is away: every part of it can name a patient.
  const content = el("div"), notice = el("p", null, "map-status", {role: "status"});
  panel.append(summary, notice, content);
  if (typeof pharmacyRouteSuggestions === "function" && hc.meta.visit_kinds?.["pharmacy.home_visit"]) {
    content.append(el("div", null, "map-buttons route-tabs", {role: "group", "aria-label": "ルートの操作"}, browse, propose));
  }
  content.append(normal, suggestions);
  card.append(panel);
  let revision = 0, inquiry = 0, calculating = 0, overview = null, drawing = null, selected = "", proposed = null;
  let requestedStaff = null, lastPlan = null, dirty = false, detached = false, listener = null;
  let reading = 0, picker = null, mapDropped = false, returning = null;
  const sameScreen = () => {
    const generation = revision, actor = hc.actor, user = hc.user, scope = hc.scope, view = hc.view, resolved = hc.scopeResolved;
    return () => !detached && panel.isConnected && generation === revision && actor === hc.actor && user === hc.user &&
      scope === hc.scope && view === hc.view && resolved === hc.scopeResolved && !closingSession;
  };
  const snapshot = () => {
    const same = sameScreen();
    return () => same() && !document.hidden;
  };
  const params = () => ({date, staff: requestedStaff === "none" ? "none" : Number(select.value) || null,
    population: population.value, ...patientFilter()});
  const draw = () => drawing?.draw(selected, proposed, dirty ? null : lastPlan);
  const fail = error => ({
    project_not_allowed: "患者の閲覧範囲が変わりました。訪問一覧を読み直してください。",
    version_conflict: "計算の対象または位置が変わりました。地図を更新してからもう一度確認してください。",
    not_qualified: "地図を表示できる職員を選択してください。",
    route_unavailable: "出発地または道路データを確認するか、移動時間を手入力してください。",
    outcome_unknown: "結果を確認できませんでした。更新して、登録状態を確認してください。",
    payload_too_large: "地点が多いため、担当職員か患者の範囲を絞り込んでください。",
    bad_request: "担当職員、稼働時間、休憩の開始と終了、移動時間を確認してください。"
  }[error.code] || error.message);
  function sync() {
    const manual = mode.value === "manual", legacy = overview?.state === "legacy";
    const eligible = population.value === "visits" && !!Number(select.value) && requestedStaff !== "none";
    make.disabled = !eligible || legacy || !!calculating || (panel.open === true && !overview);
    const hasOrder = !!order.querySelector("form");
    make.textContent = manual ? (hasOrder ? "入力した時間で再計算" : "訪問順と時間を入力")
      : hasOrder ? "訪問順を自動で再提案" : "ルートを試算";
    order.inert = !!calculating;
    lunch.disabled = manual;
    if (manual) lunch.checked = false;
    population.disabled = !!Number(select.value) || requestedStaff === "none";
    hint.textContent = legacy ? "旧形式の設定は停止しています。端末内用の設定に変更してください。"
      : !eligible ? "当日の訪問予定で職員を1人選ぶと、訪問順と帰着時刻を試算できます。"
      : "連絡済みの時刻は固定し、ほかの時刻は前後15分以内で計算します。試算で訪問予定は変わりません。";
  }
  function clearRoute() {
    calculating = 0; lastPlan = null; dirty = false; result.replaceChildren(); order.replaceChildren(); draw(); sync();
  }
  function invalidatePlan() {
    if (!lastPlan) {clearRoute(); return;}
    calculating = 0; dirty = true;
    result.replaceChildren(el("p", "変更した内容は再計算後に反映されます。", "state-note"));
    draw(); sync();
  }
  function close() {
    inquiry++; selected = ""; proposed = picker = null; detail.replaceChildren(); drawing?.edit(null); draw();
    for (const button of list.querySelectorAll(".map-target")) button.setAttribute("aria-pressed", "false");
  }
  function dropMap() {
    reading++; drawing?.clear(); drawing = null;
    map.replaceChildren(); list.replaceChildren(); status.textContent = "";
  }
  function clear() {
    revision++; close(); dropMap(); overview = null; mapDropped = false;
    proposal?.dispose(); proposal = null; suggestions.replaceChildren(); switchView(false);
    returning = null; content.hidden = false; notice.textContent = ""; clearRoute();
  }
  // Erase only when the reader or the plotted places are no longer valid. Any other failure can be retried as typed.
  const outdated = error => ["project_not_allowed", "not_qualified", "actor_required", "version_conflict"].includes(error.code);
  function showError(error) {
    if (outdated(error)) clear();
    status.textContent = fail(error);
  }
  function renderList() {
    list.replaceChildren(filter);
    let count = 0;
    for (const [index, item] of overview.items.entries()) {
      if (filter.value === "pending" && item.position || filter.value === "away" && !item.absent ||
          filter.value === "facility" && !item.facility) continue;
      const name = placeName(item, index);
      const button = mapAction("", () => choose(item.key), "map-target");
      button.dataset.key = item.key;
      button.setAttribute("aria-pressed", String(selected === item.key));
      button.append(el("b", name), el("span", [item.facility ? item.people + "人" : "",
        item.next_time, item.visits + "件", item.absent ? `不在${item.absent}人` : ""].filter(Boolean).join(" ・ ")),
        el("small", PLACE_STATE[item.status], item.position ? "confirmed" : "pending"));
      list.append(button); count++;
    }
    if (!count) list.append(el("p", "該当する地点はありません。", "hc-quiet"));
  }
  filter.onchange = renderList;
  async function choose(key) {
    if (!overview) return;
    close(); selected = key; draw();
    const live = snapshot(), id = ++inquiry, current = () => live() && inquiry === id;
    for (const button of list.querySelectorAll(".map-target")) button.setAttribute("aria-pressed", String(button.dataset.key === key));
    try {
      await openVisitLocation(detail, {...params(), target: key}, {
        current,
        close: () => {
          close();
          ([...list.querySelectorAll(".map-target")].find(b => b.dataset.key === key) || reload).focus();
        },
        preview: point => {proposed = point; draw();},
        picking: fn => {picker = fn; drawing?.edit(fn); if (fn) map.scrollIntoView?.({block: "nearest"});},
        saved: load, failed: showError
      });
    } catch (error) {if (current()) {close(); showError(error);}}
  }
  // keep: read the dropped map again without rebuilding the inputs that outlived it.
  async function load(message = "", keep = false) {
    if (keep) {dropMap(); notice.textContent = "";} else clear();
    if (!panel.open) return;
    if (!hc.actor) {status.textContent = HC_ERRORS.actor_required; return;}
    const live = snapshot(), id = ++reading, current = () => live() && reading === id;
    status.textContent = "訪問先を読み込んでいます…";
    try {
      const data = await hcPost("route.map", params(), {quiet: true});
      if (!current()) return;
      overview = data; mapDropped = false;
      const usable = data.state === "ready" && !!data.origin;
      mode.options[0].disabled = !usable;
      if (!keep || !usable) mode.value = usable ? "roads" : "manual";
      const available = data.items.filter(item => item.position).length;
      const state = data.state === "invalid_region" ? "地域データを検証できませんでした。"
        : data.state === "legacy" ? "外部送信を伴う旧設定は無効です。"
        : !usable ? (data.state === "ready" ? "出発地が未設定です。" : "試算用の道路がありません。") + "移動時間を手入力できます。"
        : data.background?.routing ? "移動時間は道路の種類からの目安です。渋滞や一時的な通行止めは反映されません。" : "";
      status.textContent = message + `${data.items.length}地点　位置確認済み ${available}　要確認 ${data.items.length - available}　` + state;
      drawing = visitDrawing(map, data, choose);
      if (keep) {drawing.edit(picker); draw();}
      renderList(); sync();
    } catch (error) {if (current()) showError(error);}
  }
  let serial = 0;
  async function calculate(extra = {}) {
    if (make.disabled || !Number(select.value)) return;
    const live = snapshot(), id = calculating = ++serial;
    const current = () => live() && calculating === id;
    const options = {mode: mode.value, ...extra, ...values()};
    if (overview) options.map_version = overview.map_version;
    const previous = lastPlan, restore = holdFocus(order), from = document.activeElement;
    notice.textContent = "";
    dirty = true; draw(); sync();
    result.replaceChildren(el("p", "訪問時間と移動を確認しています…", "hc-quiet"));
    try {
      const plan = await hcPost("route.plan", {date, staff: Number(select.value), ...patientFilter(), options}, {quiet: true});
      if (!current()) return;
      lastPlan = plan; dirty = false; draw();
      routeTable(result, plan, choose, previous);
      order.replaceChildren();
      if (plan.choices?.length) order.append(routeOrderEditor(plan, options, calculate, invalidatePlan));
    } catch (error) {
      if (!current()) return;
      if (outdated(error)) clear();
      // A trial stores nothing, so a lost answer needs no check of what was saved.
      result.replaceChildren(el("p", error.code === "outcome_unknown"
        ? "計算結果を受け取れませんでした。もう一度計算してください。" : fail(error), "state-note"));
    } finally {
      // Only the owner of this pending request can unlock it. Never leave a stale map on an actor change.
      if (calculating === id) {
        if (!live()) clear();
        else {calculating = 0; sync();}
      }
      // The editor was inert until here. Leave a reader who has moved on where they are.
      if (!calculating && !document.hidden && [from, document.body, null].includes(document.activeElement)) {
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
  select.addEventListener("change", () => {
    requestedStaff = Number(select.value) || null;
    if (requestedStaff) population.value = "visits";
    return load();
  });
  population.onchange = () => load();
  mode.onchange = clearRoute;
  for (const control of [...times, lunch]) control.oninput = invalidatePlan;
  function conceal() {
    if (!panel.open) return;
    panel.open = false; clear();
  }
  // The map and every result are erased as before; the inputs stay mounted, out of sight, until the same reader returns.
  function hide() {
    if (!panel.open || returning) return;
    const same = sameScreen(), focused = document.activeElement, restore = holdFocus(content);
    returning = () => {
      if (!same()) return false;
      content.hidden = false;
      if ([focused, document.body, null].includes(document.activeElement)) restore(focused);
      return true;
    };
    content.hidden = true;
    if (!detail.querySelector("form")) close();
    dropMap(); mapDropped = true;
    if (order.querySelector("form")) {invalidatePlan(); result.replaceChildren();} else clearRoute();
    proposal?.conceal();
  }
  function show() {
    if (!returning) return;
    const back = returning;
    returning = null;
    if (!back()) {conceal(); return;}
    const away = "画面を離れたため、地図と試算を消しました。入力は残っています。";
    if (proposal) {
      // Recalculating stays locked while a place is being edited.
      notice.textContent = away + (suggestions.querySelector(".map-place-form") ? "位置を登録するか入力欄を閉じてから、" : "") +
        "ルートを再計算してください。";
      return;
    }
    if (normal.hidden) return;
    if (!detail.querySelector("form") && !order.querySelector("form")) return load(away, true);
    notice.textContent = away + "「更新」で地図を読み直し、訪問順は再計算してください。";
  }
  const hidden = () => document.hidden ? hide() : show();
  function unsubscribe() {
    listener?.disconnect(); listener = null;
    document.removeEventListener?.("visibilitychange", hidden);
    globalThis.removeEventListener?.("pagehide", conceal);
  }
  summary.onclick = event => {
    if (!panel.open || !editingControls(suggestions).length) return;
    event.preventDefault();
    return leaveEditors(suggestions, () => {panel.open = false;}, {closing: true, current: snapshot()});
  };
  panel.ontoggle = () => {
    if (!panel.open) {clear(); unsubscribe(); return;}
    if (typeof MutationObserver === "function" && !listener) {
      document.addEventListener("visibilitychange", hidden);
      globalThis.addEventListener("pagehide", conceal);
      listener = new MutationObserver(() => {
        if (!panel.isConnected) {detached = true; unsubscribe(); clear();}
      });
      listener.observe(document.body, {childList: true, subtree: true});
    }
    return load();
  };
  sync();
  card.refreshActor = () => load();
  return {card, panel, pick(key) {
    const value = key === "all" ? "" : String(key);
    requestedStaff = key === "all" ? null : key;
    if (![...select.options].some(option => option.value === value)) {
      select.selectedIndex = -1; requestedStaff = "none";
    } else select.value = value;
    population.value = "visits";
    return load();
  }};
}
