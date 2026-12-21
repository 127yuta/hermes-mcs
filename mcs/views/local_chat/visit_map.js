"use strict";
// The map only paints the points and road sections in the authenticated response.
// Names and addresses are fetched for the selected place, never placed in a URL or persisted in the browser.
const PLACE_STATE = {missing_address: "住所なし", missing: "位置未確認", confirmed: "確認済み", stale: "住所変更後"};
const placeName = (item, index) => (item.facility ? "施設" : "居宅") + " " + (index + 1);
const mapAction = (label, fn, css = "button") => el("button", label, css, {type: "button", onclick: fn});
const mapField = (label, input) => el("label", null, "hc-field", el("span", label), input);
const coordinateText = p => p ? p.map(n => n.toFixed(6)).join(", ") : "未確認";

// Request only the current viewport from the authenticated server. One request at a time;
// dragging, changing accounts or publishing a new generation cannot mix two drawings.
function visitBackdrop(canvas, background, repaint) {
  const actor = hc.actor, user = hc.user, view = hc.view;
  let lines = [], hint = "", desired = "", rendered = "", bounds, running = false, timer = null, closed = false;
  const valid = () => !closed && canvas.isConnected && actor === hc.actor && user === hc.user &&
    view === hc.view && !closingSession;
  async function refresh() {
    if (!valid() || running || desired === rendered) return;
    if (document.hidden) {
      document.addEventListener?.("visibilitychange", refresh, {once: true});
      return;
    }
    const sent = desired;
    running = true;
    try {
      const reply = await hcPost("route.background", {generation: background.generation, bounds}, {quiet: true});
      if (!valid() || sent !== desired) return;
      if (!Array.isArray(reply?.lines)) throw new Error();
      lines = reply.lines;
      hint = reply.partial ? "一部省略。拡大すると詳しく表示します" : lines.length ? "" : "この表示範囲に背景の線はありません";
    } catch (error) {
      if (!valid() || sent !== desired) return;
      lines = [];
      hint = error.code === "version_conflict" ? "地図が更新されました。開き直してください" : "背景を取得できません。地図を開き直してください";
    } finally {
      running = false;
      if (valid()) {
        if (sent === desired) {rendered = sent; repaint();}
        else if (desired !== rendered) schedule();
      }
    }
  }
  function schedule() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(refresh, 120);
  }
  return {
    frame(area) {
      const key = area.join(",");
      if (desired !== key) {bounds = area; desired = key; schedule();}
      return {lines, hint: rendered === desired ? hint : "地図を読み込んでいます…"};
    },
    clear() {
      closed = true; lines = [];
      if (timer) clearTimeout(timer);
      document.removeEventListener?.("visibilitychange", refresh);
    }
  };
}

function paintVisitBackground(context, xy, lines, pixels) {
  const layers = new Map();
  for (const [kind, p, q] of lines) {
    if (!layers.has(kind)) layers.set(kind, []);
    layers.get(kind).push([xy(p), xy(q)]);
  }
  const width = Math.max(.75, Math.min(1.6, pixels * 2));
  const stroke = (kind, color, weight) => {
    if (!layers.has(kind)) return;
    context.beginPath(); context.strokeStyle = color; context.lineWidth = weight * width;
    for (const [a, b] of layers.get(kind)) {context.moveTo(...a); context.lineTo(...b);}
    context.stroke();
  };
  stroke(2, "#79b7d7", 3.5);
  stroke(6, "#c6d2c8", 1);
  stroke(5, "#b5c5bd", 2.1); stroke(5, "#fff", 1.2);
  stroke(4, "#a1b2aa", 3.2); stroke(4, "#fff", 2);
  stroke(1, "#b89963", 4); stroke(1, "#ffe6ad", 2.8);
  stroke(3, "#77808a", 1.5); context.setLineDash([4, 5]); stroke(3, "#f8fafb", .8); context.setLineDash([]);
}

function visitDrawing(box, data, choose) {
  const canvas = el("canvas", null, "visit-map-canvas", {role: "img", "aria-label": "訪問先の位置図。各地点は一覧から選べます。"});
  const note = el("p", null, "hc-quiet"), context = canvas.getContext?.("2d");
  if (!context) {
    box.append(el("p", "地図を表示できません。一覧から訪問先を選べます。"));
    return {draw() {}, clear() {}, edit() {}};
  }
  const positions = data.items.map((item, i) => ({item, index: i, point: item.position})).filter(v => v.point);
  let selected = "", candidate = null, route = null, pickPoint = null, hits = [], view = null;
  let zoom = 1, center = null, drag = null, whole = false;
  const area = data.background?.generation ? data.background : null;
  const backdrop = area ? visitBackdrop(canvas, area, paint) : null;
  if (data.preview) canvas.setAttribute("aria-label", "薬局とダウンロードした周辺地図");
  const nearer = mapAction("拡大", () => scale(1.6)), further = mapAction("縮小", () => scale(1 / 1.6));
  const reset = mapAction(data.preview ? "薬局周辺" : "全体", () => {zoom = 1; center = null; whole = false; paint();});
  const extent = area ? mapAction("取得範囲", () => {zoom = 1; center = area.center; whole = true; paint();}) : null;
  const editHint = el("span", null, "map-edit-hint");
  box.append(el("div", null, "map-buttons", nearer, further, reset, extent, editHint), canvas, note);
  if (area) box.append(el("div", null, "map-credit",
    el("span", "© OpenStreetMap contributors"), el("span", "Open Database License (ODbL) 1.0"),
    el("span", "Geofabrik · " + area.edition + " 配布")));
  function scale(factor) {
    if (!center) center = candidate || data.items.find(v => v.key === selected)?.position || null;
    zoom = Math.max(area ? 1 / 256 : 1, Math.min(128, zoom * factor));
    if (zoom === 1 && !whole) center = null;
    paint();
  }
  function paint() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const ratio = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(w * ratio); canvas.height = Math.round(h * ratio);
    context.scale(ratio, ratio);
    context.fillStyle = "#eef4f1"; context.fillRect(0, 0, w, h);
    hits = [];
    const points = positions.map(p => p.point), lines = route?.legs?.filter(l => l.line?.length) || [];
    if (data.origin) points.push(data.origin);
    if (data.start_point) points.push(data.start_point);
    if (candidate) points.push(candidate);
    for (const leg of lines) points.push(...leg.line);
    if (!points.length) {
      context.fillStyle = "#364f5c"; context.textAlign = "center"; context.font = "14px sans-serif";
      context.fillText("確認済みの地点がありません", w / 2, h / 2);
      note.textContent = "一覧から訪問先を選び、経度と緯度を確認してください。";
      view = null;
      return;
    }
    let west = 180, east = -180, north = -90, south = 90;
    for (const [lon, lat] of points) {
      west = Math.min(west, lon); east = Math.max(east, lon); north = Math.max(north, lat); south = Math.min(south, lat);
    }
    const [lon, lat] = center || [(east + west) / 2, (south + north) / 2];
    const mx = 111320 * Math.cos(lat * Math.PI / 180), my = 111320;
    const diameter = whole ? Math.max(100, Math.min(20100, area.radius) * 2000) : 0;
    const pixels = zoom * Math.min(Math.max(40, w - 80) / (diameter || Math.max(360, (east - west) * mx)),
      Math.max(40, h - 90) / (diameter || Math.max(320, (north - south) * my)));
    const xy = p => [w / 2 + (p[0] - lon) * mx * pixels, h / 2 - (p[1] - lat) * my * pixels];
    view = (x, y) => [lon + (x - w / 2) / (pixels * mx), lat - (y - h / 2) / (pixels * my)];
    context.lineWidth = 1; context.strokeStyle = "#d5e3df"; context.beginPath();
    for (let x = w / 2 % 44; x < w; x += 44) {context.moveTo(x, 0); context.lineTo(x, h);}
    for (let y = h / 2 % 44; y < h; y += 44) {context.moveTo(0, y); context.lineTo(w, y);}
    context.stroke();
    context.lineCap = "round"; context.lineJoin = "round";
    const line = (points, stroke, width, arrows = false) => {
      context.strokeStyle = stroke; context.lineWidth = width; context.beginPath();
      let previous;
      for (const p of points) {
        const [x, y] = xy(p);
        if (previous) {
          context.lineTo(x, y);
          const [a, b] = previous, length = Math.hypot(x - a, y - b);
          if (arrows && length > 50) {
            const cx = (x + a) / 2, cy = (y + b) / 2, dx = (x - a) / length, dy = (y - b) / length;
            context.moveTo(cx - 6 * dx - 5 * dy, cy - 6 * dy + 5 * dx);
            context.lineTo(cx, cy); context.lineTo(cx - 6 * dx + 5 * dy, cy - 6 * dy - 5 * dx);
            context.moveTo(x, y);
          }
        } else context.moveTo(x, y);
        previous = [x, y];
      }
      context.stroke();
    };
    const frame = backdrop?.frame([...view(0, h), ...view(w, 0)]);
    if (frame) {
      paintVisitBackground(context, xy, frame.lines, pixels);
      const r = Math.min(20100, area.radius) * 1000 * pixels;
      if (r < 100000) {
        context.beginPath(); context.arc(...xy(area.center), r, 0, Math.PI * 2);
        context.strokeStyle = "#397e70"; context.lineWidth = 1.5;
        context.setLineDash([6, 5]); context.stroke(); context.setLineDash([]);
      }
    } else for (const road of data.roads) line(road, "#a9bcb8", 3);
    for (const leg of lines) line(leg.line, "#ffffff", 7);
    for (const leg of lines) line(leg.line, typeof leg.to === "number" ? "#135eb6" : "#75508a", 3.5, true);
    function marker(p, label, bg, active = false) {
      const [x, y] = xy(p);
      context.beginPath(); context.arc(x, y, Math.max(15, label.length * 4.5 + 4), 0, Math.PI * 2);
      context.fillStyle = bg; context.fill();
      context.lineWidth = active ? 4 : 2; context.strokeStyle = active ? "#f6ab25" : "white"; context.stroke();
      context.fillStyle = "#fff"; context.font = "bold 13px sans-serif"; context.textAlign = "center";
      context.fillText(label, x, y + 4.5);
      return [x, y];
    }
    if (data.origin) marker(data.origin, data.preview || data.start_point ? "薬局" : "発", "#142e3b");
    if (data.start_point) marker(data.start_point, "発", "#142e3b");
    // A shared entrance may appear more than once in the itinerary, even for the same facility.
    const byKey = new Map(positions.map(p => [p.item.key, p.point.join(",")]));
    const numbers = new Map();
    for (const [i, stop] of (route?.stops || []).entries()) {
      const key = byKey.get(stop.key);
      if (!key) continue;
      if (!numbers.has(key)) numbers.set(key, []);
      numbers.get(key).push(i + 1);
    }
    // Coincident homes remain independently selectable in the list.
    for (const {item, point, index} of [...positions].sort((a, b) => Number(a.item.key === selected) - Number(b.item.key === selected))) {
      const stops = numbers.get(byKey.get(item.key));
      const label = stops ? (stops.length <= 3 ? stops.join("·") : stops[0] + "+" + (stops.length - 1)) :
        route?.stops.length ? "・" : String(index + 1);
      const [x, y] = marker(point, label, stops ? "#135eb6" : item.facility ? "#75508a" : "#006d63", item.key === selected);
      hits.push({x, y, item});
    }
    if (candidate) marker(candidate, "仮", "#984500", true);
    context.fillStyle = "#142e3b"; context.font = "bold 12px sans-serif"; context.textAlign = "left";
    context.fillText("↑ 北", 12, 21);
    const metres = 10 ** Math.floor(Math.log10(90 / pixels));
    context.fillRect(12, h - 13, metres * pixels, 2);
    context.fillText(metres >= 1000 ? metres / 1000 + " km" : metres + " m", 12, h - 18);
    note.textContent = [area ? "保存範囲は薬局から半径 " + area.radius + " km" : data.background?.unavailable ?
      "保存した地図を検証できません。設定を確認してください" : data.roads.length ? "端末内の道路" : "地点の位置図（背景道路なし）",
      frame?.hint, data.preview ? "" : route?.stops.length ? "青い番号は訪問順" : "番号は一覧と共通",
      [...numbers.values()].some(ids => ids.length > 1) ? "同一地点は番号を併記（＋はほかの訪問件数）" : "",
      data.start_point ? "直前の訪問先から出発し、薬局へ戻ります" : data.origin && !data.preview ? "発は出発地" : "",
      lines.length ? "紫の線は帰路" : "", data.roads_partial ? "一部の背景道路を省略" : "",
      data.attribution && !area?.routing ? data.attribution + " · " + data.edition : ""].filter(Boolean).join("　");
    nearer.disabled = zoom >= 128; further.disabled = zoom <= (area ? 1 / 256 : 1);
  }
  canvas.onpointerdown = e => {
    if (!view || !e.isPrimary || e.button !== 0) return;
    drag = {x: e.clientX, y: e.clientY, view, moved: false};
    canvas.setPointerCapture?.(e.pointerId);
  };
  canvas.onpointermove = e => {
    if (!drag || !e.isPrimary) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.hypot(dx, dy) < 7 && !drag.moved) return;
    drag.moved = true;
    center = drag.view(canvas.clientWidth / 2 - dx, canvas.clientHeight / 2 - dy);
    paint();
  };
  canvas.onpointercancel = () => {drag = null;};
  canvas.onpointerup = e => {
    if (!drag || !e.isPrimary) return;
    const moved = drag.moved; drag = null;
    if (moved || !view) return;
    const rect = canvas.getBoundingClientRect(), x = e.clientX - rect.left, y = e.clientY - rect.top;
    if (pickPoint) return pickPoint(view(x, y).map(n => Number(n.toFixed(6))));
    const found = hits.filter(hit => Math.hypot(hit.x - x, hit.y - y) <= 22);
    if (found.length === 1) choose(found[0].item.key);
    else if (found.length) note.textContent = "複数の地点が重なっています。拡大するか一覧から選んでください。";
  };
  const observer = typeof ResizeObserver === "function" ? new ResizeObserver(paint) : null;
  observer?.observe(canvas);
  paint();
  return {
    draw(key, point, plan) {
      if (key !== selected || point !== candidate || plan !== route) {center = null; zoom = 1; whole = false;}
      selected = key; candidate = point; route = plan; paint();
    },
    edit(fn) {
      pickPoint = fn;
      editHint.textContent = fn ? "地図で仮の位置を選択中" : "";
      canvas.classList.toggle("picking", !!fn);
    },
    clear() {observer?.disconnect(); backdrop?.clear(); canvas.width = 0; hits = []; route = candidate = pickPoint = view = drag = null;}
  };
}

function visitPlaceEditor(detail, {date, close, preview, picking, save}) {
  const dismiss = mapAction("閉じる", close), day = longDay(date);
  const head = el("div", null, "map-place-head", el("h4", detail.name), dismiss);
  const pane = el("section", null, "map-place", {tabIndex: -1}, head,
    el("p", "地図の基準日　" + day, "hc-quiet"),
    el("p", detail.address || "住所が未登録です。台帳で住所を登録してください。"));
  for (const patient of detail.members) {
    pane.append(el("p", [ledgerIdentity(patient.name, patient.patient_id), patient.absent ? "不在期間" : "",
      patient.next ? "次の予定 " + patient.next : "次の予定なし",
      patient.staff.length ? "担当 " + patient.staff.join("、") : ""].filter(Boolean).join("　"), "hc-quiet"));
  }
  if (detail.position) pane.append(el("p", [
    detail.purpose === "parking" ? `駐車地点・片道徒歩${detail.walk_minutes}分` : "入口",
    coordinateText(detail.position), fmt(detail.confirmed_at, {year: "numeric", month: "numeric", day: "numeric"}) + " 確認"
  ].join("　")));
  if (!detail.can_edit) {
    if (detail.address) pane.append(el("p", "共有の施設地点は全体を閲覧できる起動環境で変更してください。", "state-note"));
    return pane;
  }
  const form = el("form", null, "map-place-form", {autocomplete: "off"});
  const number = (name, min, max, step, value) => el("input", null, "", {type: "number", name, min, max, step,
    value: value ?? "", required: true, inputMode: step === 1 ? "numeric" : "decimal"});
  const lon = number("longitude", 122, 154, "any", detail.position?.[0]);
  const lat = number("latitude", 20, 46, "any", detail.position?.[1]);
  const walk = number("walk_minutes", 0, 60, 1, detail.walk_minutes);
  const kind = el("select", null, "", {name: "purpose"}, el("option", "入口", "", {value: "entrance"}),
    el("option", "駐車地点", "", {value: "parking"}));
  kind.value = detail.purpose || "entrance";
  const foot = mapField("片道徒歩（分）", walk), message = el("p", null, "hc-quiet", {role: "status"});
  const sync = () => {foot.hidden = walk.disabled = kind.value !== "parking";};
  kind.onchange = sync; sync();
  let source = "manual", pick = false;
  function coordinates(point, origin) {
    source = origin;
    if (point) {lon.value = String(point[0]); lat.value = String(point[1]);}
    const position = [lon.valueAsNumber, lat.valueAsNumber];
    if (!lon.validity.valid || !lat.validity.valid) {message.textContent = "経度と緯度を確認してください。"; preview(null); return;}
    preview(position);
    let text = "仮の位置 " + coordinateText(position);
    if (detail.position) {
      const dx = (position[0] - detail.position[0]) * Math.cos(position[1] * Math.PI / 180);
      text += "　登録位置から約" + Math.round(111320 * Math.hypot(dx, position[1] - detail.position[1])) + "m";
    }
    message.textContent = text;
  }
  lon.oninput = lat.oninput = () => coordinates(null, "manual");
  function toggle() {
    pick = !pick;
    picking(pick ? p => {coordinates(p, "manual"); toggle();} : null);
    onMap.textContent = pick ? "地図での指定をやめる" : "地図で位置を指定";
    onMap.setAttribute("aria-pressed", String(pick));
  }
  const onMap = mapAction("地図で位置を指定", toggle);
  if (detail.candidates.length) {
    form.append(el("p", "候補を選び、位置を確認してから登録してください。", "hc-quiet"));
    for (const row of detail.candidates) form.append(mapAction(
      (row.source === "region" ? "住所辞書" : "以前の検索") + "　" + coordinateText(row.position),
      () => coordinates(row.position, row.source), "button map-candidate"));
  }
  const submit = el("button", "位置を確認して登録", "button button-primary", {type: "submit"});
  const remove = mapAction("登録を取り消す", () => confirmPosition(true));
  form.append(el("div", null, "map-pair", mapField("経度", lon), mapField("緯度", lat)),
    el("div", null, "map-pair", mapField("到着地点", kind), foot), onMap, message,
    el("div", null, "map-buttons", submit, detail.position ? remove : null));
  async function confirmPosition(withdraw) {
    const position = [lon.valueAsNumber, lat.valueAsNumber];
    const purpose = withdraw ? "withdrawn" : kind.value, minutes = purpose === "parking" ? walk.valueAsNumber : 0;
    const operation = withdraw ? "登録を取り消す" : "位置を登録する";
    const fields = [["地図の基準日", day], ["訪問先", detail.name], ["住所", detail.address],
      ["現在の位置", coordinateText(detail.position)]];
    if (!withdraw) fields.push(["登録する位置（経度、緯度）", coordinateText(position)],
      ["到着地点", purpose === "parking" ? `駐車地点、片道徒歩${minutes}分` : "入口"],
      ["入力元", {manual: "手入力", region: "地域の住所辞書", legacy: "以前の検索結果"}[source]]);
    if (submit.disabled) return;
    dismiss.disabled = submit.disabled = remove.disabled = true;
    try {
      if (await reviewAction({title: "訪問先の位置を確認", fields,
          description: detail.facility ? "この施設の共通の到着地点を変更します。" : "この訪問先のルート計算に反映されます。",
          accept: operation}) && pane.isConnected) {
        await save({target: detail.key, expected_version: detail.version, confirmed: true, purpose,
          ...(withdraw ? {} : {position, source, walk_minutes: minutes})});
      }
    } finally {dismiss.disabled = submit.disabled = remove.disabled = false;}
  }
  form.onsubmit = event => {event.preventDefault(); return confirmPosition(false);};
  pane.append(form);
  return pane;
}
