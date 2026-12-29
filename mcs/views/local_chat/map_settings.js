"use strict";
// The radius is a parameter of a download, independent of the unsaved office form.
const MAP_RESULTS = {running: "取得中", cancelling: "中止処理中", ready: "更新完了", current: "最新版を確認",
  cancelled: "中止", failed: "失敗", restored: "復元完了"};
const MAP_PROBLEMS = {
  interrupted: "処理が中断されました。もう一度ダウンロードしてください。",
  permission: "管理者の権限を確認できず、取得を停止しました。",
  moved: "事業所の位置が変わりました。設定の表示を更新してください。",
  outside: "配布地域に含まれていません。事業所の緯度と経度を確認してください。",
  space: "保存先の空き容量が足りません。配信元のMacで空きを増やしてください。",
  empty: "指定範囲に表示できる道がありません。事業所の位置と半径を確認してください。",
  size: "データが処理上限を超えました。半径を小さくしてお試しください。",
  timeout: "処理時間が上限に達しました。半径を小さくするか、時間をおいてお試しください。",
  network: "配布元に接続できません。通信環境を確認して再試行してください。",
  storage: "保存できません。Macの空き容量と保存先の権限を確認してください。",
  edition: "地域ごとの配布日がそろっていません。時間をおいてお試しください。"
};
function mapResultText(row) {
  if (row.status === "failed") return MAP_PROBLEMS[row.problem] || "データの検証に失敗しました。時間をおいて再試行してください。";
  return MAP_RESULTS[row.status] || "結果を確認できません";
}

const usableMap = entry => Boolean(entry?.available && !entry.moved);

function mapDownloadSettings(current, controls) {
  const actor = hc.actor, user = hc.user;
  const valid = () => current() && hc.actor === actor && user === hc.user && !closingSession;
  const status = el("p", "地図の状態を確認しています…", "hc-quiet", {role: "status"});
  const radius = el("input", null, "map-radius", {type: "number", inputMode: "decimal", step: "any",
    min: "0", required: true, value: "25", autocomplete: "off", name: "radius", disabled: true});
  const download = el("button", "地図をダウンロード", "button button-primary", {type: "submit", disabled: true});
  const reset = mapAction("25 kmに戻す", () => {radius.value = String(data.default_radius); radius.oninput(); radius.focus();}, "text-button");
  const location = mapAction(hc.officeLabel() + "の位置を設定", () => {
    const target = controls.get("core.office.lat").control;
    target.focus(); target.scrollIntoView?.({block: "center"});
  }, "text-button");
  const retry = mapAction("状態を再読み込み", () => load());
  const cancel = mapAction("ダウンロードを中止", () => submit("map.cancel"));
  const restore = mapAction("前の地図に戻す", () => submit("map.restore"), "text-button");
  const preview = mapAction("地図を確認", () => togglePreview());
  const intro = el("div", null, "map-installed");
  const form = el("form", null, "map-download-form", mapField(hc.officeLabel() + "からの半径（km）", radius), download, reset);
  const centerHint = el("p", "", "hc-quiet");
  const meter = el("progress", null, "map-progress", {"aria-label": "地図の取得状況"});
  // The share and the size change with every poll. Only the stage is announced.
  const amount = el("p", "", "hc-quiet");
  const announce = text => {if (status.textContent !== text) status.textContent = text;};
  const rows = el("ol", null, "map-history-rows");
  const more = mapAction("さらに前の履歴を表示", () => older());
  const historyStatus = el("p", "", "hc-quiet", {role: "status"});
  const history = el("details", null, "map-history", el("summary", "地図の更新履歴"), rows, historyStatus, more);
  const image = el("div", null, "map-preview");
  const box = card("訪問地図", [el("div", null, "map-download", intro, form,
    el("div", null, "map-center", centerHint, location), meter, amount,
    el("div", null, "map-download-state", status, retry, cancel), image, history)], {wide: true, actions: [preview]});
  let data = null, drawing = null, busy = false, sequence = 0, timer = null, failures = 0, shown = [], custom = false;
  form.noValidate = true;
  for (const control of [reset, location, retry, cancel, restore, preview, meter, amount, history, more]) control.hidden = true;

  function matchesOffice() {
    return data?.center?.every((value, i) => {
      const input = controls.get(i ? "core.office.lat" : "core.office.lon").control;
      return input.value !== "" && Number(input.value) === value;
    });
  }
  function sync() {
    const job = data?.job, locked = busy || !data || !!job;
    const changed = !!data?.center && !matchesOffice();
    download.disabled = locked || !matchesOffice();
    radius.disabled = locked;
    reset.hidden = radius.disabled || Number(radius.value) === data.default_radius;
    cancel.hidden = !job; cancel.disabled = busy || job?.status !== "running";
    preview.hidden = !usableMap(data?.current);
    restore.hidden = !data?.previous || !!job; restore.disabled = busy || changed;
    location.hidden = !data || (!!data.center && !changed);
    centerHint.textContent = !data ? "" : !data.center ? "先に事業所の緯度と経度を登録し、設定を保存してください。"
      : changed ? "画面の位置と保存済みの位置が異なります。設定を保存するか、画面を更新して保存済みの設定に戻してください。"
      : hc.officeLabel() + "の位置と患者情報は外部に送信しません。道路の情報は配信元のMacに保存します。";
  }
  for (const key of ["core.office.lon", "core.office.lat"]) controls.get(key).control.addEventListener("input", sync);
  radius.oninput = () => {custom = true; radius.setCustomValidity(""); sync();};
  form.onsubmit = e => {
    e.preventDefault();
    if (download.disabled) return;
    const value = radius.valueAsNumber;
    if (!Number.isFinite(value) || value <= 0) {
      radius.setCustomValidity("0より大きい数値を入力してください。小数も使えます。");
      radius.reportValidity(); radius.focus();
      return;
    }
    return submit("map.download", value);
  };

  function hidePreview() {
    drawing?.clear(); drawing = null; image.replaceChildren();
    preview.textContent = "地図を確認"; preview.setAttribute("aria-expanded", "false");
  }
  function togglePreview() {
    if (drawing) {hidePreview(); return;}
    const entry = data.current;
    if (!usableMap(entry)) return;
    preview.textContent = "地図を閉じる"; preview.setAttribute("aria-expanded", "true");
    drawing = visitDrawing(image, {origin: data.center, items: [], roads: [], preview: true,
      background: {generation: entry.update_id, center: data.center, radius: entry.radius, edition: entry.edition}}, () => {});
  }

  function historyRow(row) {
    const details = [postTime(row.finished || row.started), row.radius + " km", row.edition ? mapEdition(row.edition) + " 配布" : "",
      row.bytes ? fileSize(row.bytes) : ""].filter(Boolean).map(text => el("span", text));
    return el("li", null, "", el("strong", MAP_RESULTS[row.status] || "不明"),
      el("div", null, "", ...details), row.status === "failed" ? el("small", mapResultText(row)) : null);
  }
  // Polling re-reads the newest page. Only rows that differ are replaced: an older one may hold the focus.
  function showNewest(page) {
    const joint = shown.findIndex(row => row.update_id === page.history.at(-1)?.update_id);
    // A restore changes the active revision. Only a continuous history can keep its older pages.
    const restored = page.history.some(row => row.status === "restored" &&
      shown.some(old => old.update_id === row.update_id && old.status !== row.status));
    const kept = joint < 0 || restored || !page.more ? [] : shown.slice(joint + 1), next = [...page.history, ...kept];
    let same = 0;
    while (same < next.length && same < shown.length &&
      JSON.stringify(next.at(-1 - same)) === JSON.stringify(shown.at(-1 - same))) same++;
    for (const node of [...rows.children].slice(0, shown.length - same)) node.remove();
    rows.prepend(...next.slice(0, next.length - same).map(historyRow));
    shown = next;
    history.hidden = false;
    if (!kept.length) more.hidden = !page.more;
    if (same < shown.length || !shown.length) historyStatus.textContent = shown.length ? "" : "まだ更新履歴はありません。";
  }
  async function older() {
    if (!valid() || more.disabled || !shown.length) return;
    const before = shown.at(-1).update_id;
    more.disabled = true;
    try {
      const page = await api("hc/map-status", {actor, before});
      if (!valid() || shown.at(-1)?.update_id !== before) return;
      const added = page.history.map(historyRow);
      rows.append(...added); shown = [...shown, ...page.history]; more.hidden = !page.more;
      historyStatus.textContent = "";
      if (added.length) {added[0].tabIndex = -1; added[0].focus();}
    } catch {
      if (valid() && shown.at(-1)?.update_id === before) historyStatus.textContent = "履歴を取得できません。もう一度お試しください。";
    } finally {more.disabled = false;}
  }

  function render(page, note) {
    const entry = page.current, job = page.job, latest = page.history[0];
    if (data?.current?.update_id !== entry?.update_id || !usableMap(entry)) hidePreview();
    data = page;
    if (!custom) radius.value = String(job?.radius ?? entry?.radius ?? page.default_radius);
    if (entry) {
      const installed = entry.moved ? hc.officeLabel() + "の位置が変わりました。もう一度取得してください。"
        : !entry.available ? "保存した地図を読み込めません。再取得するか、前の地図に戻してください。"
        : !entry.arcs ? "地図のみ。範囲内に車で通れる道がありません。"
        : hc.routeState === "legacy" ? "旧設定のためルート計算は停止中です。"
        : hc.routeState === "invalid_region" ? "指定された道路ファイルを確認してください。"
        : hc.routeState === "ready" ? "ルート試算は指定された道路ファイルを使います。" : "ルート試算に利用できます。";
      intro.replaceChildren(el("div", null, "", el("strong", "半径 " + entry.radius + " km"),
        el("span", mapEdition(entry.edition) + " 配布　" + fileSize(entry.bytes))), el("p", installed, "hc-quiet"),
        ...(usableMap(entry) && entry.outdated ? [el("p", "地図の作り方が新しくなりました。もう一度ダウンロードすると、訪問先と道路のつながりが改善します。", "state-note")] : []),
        restore);
    } else {
      intro.replaceChildren(el("p", hc.officeLabel() + "周辺の道路・鉄道・水路を保存すると、訪問先の確認やルートの試算に使えます。"));
    }
    meter.hidden = amount.hidden = !job;
    if (job) {
      const p = job.progress;
      const stage = {checking: "配布日と対象地域を確認中", downloading: "地域データをダウンロード中",
        building: "地図と道路を作成中", verifying: "保存前に検証中"}[p?.stage] || "取得の準備中";
      const region = p?.regions > 1 && p?.region ? `（${p.region} / ${p.regions} 地域）` : "";
      let fraction = "";
      if (p?.size > 0) {
        meter.max = p.size; meter.value = p.done;
        fraction = " " + Math.floor(p.done / p.size * 100) + "%";
        if (p.stage === "downloading") fraction += "（" + fileSize(p.done) + " / " + fileSize(p.size) + "）";
      } else meter.removeAttribute("value");
      const cancelling = job.status === "cancelling";
      announce(cancelling ? "中止しています…" : stage + "。");
      amount.textContent = cancelling ? "" : `半径 ${job.radius} km${region}${fraction}。画面を閉じても処理は続きます。`;
    } else if (note) status.textContent = note;
    else if (latest?.status === "failed" || latest?.status === "cancelled") {
      status.textContent = (latest.status === "cancelled" ? "ダウンロードを中止しました。" : mapResultText(latest)) +
        (usableMap(entry) ? " 現在の地図を引き続き使えます。" : "");
    } else status.textContent = latest ? postTime(latest.finished) + "　" + mapResultText(latest) : "";
    showNewest(page);
    sync();
  }
  async function load(note = "") {
    if (!valid()) return;
    const turn = ++sequence;
    if (timer) clearTimeout(timer);
    try {
      const page = await api("hc/map-status", {actor});
      if (!valid() || turn !== sequence) return;
      if (typeof page?.revision !== "string" || !Array.isArray(page.history)) throw new Error();
      failures = 0; retry.hidden = true;
      render(page, note);
      if (page.job) timer = setTimeout(() => load(), 1600);
    } catch (error) {
      if (!valid() || turn !== sequence) return;
      retry.hidden = false;
      // The download goes on without this page. A refusal (4xx) is an answer, though, and ends the display.
      if (data?.job && !(error.status >= 400 && error.status < 500)) {
        status.textContent = "状態を確認できません。自動で確認し直しています。";
        sync();
        timer = setTimeout(() => load(note), Math.min(30000, 1600 * 2 ** ++failures));
        return;
      }
      data = null; hidePreview(); sync(); meter.hidden = amount.hidden = true;
      status.textContent = "取得状況を確認できません。再読み込みしてから操作してください。";
    }
  }
  async function submit(op, value) {
    if (!valid() || busy || !data) return;
    busy = true; ++sequence;
    if (timer) clearTimeout(timer);
    const prior = data.previous, stopping = op === "map.cancel", restoring = op === "map.restore";
    let note = "";
    try {
      if (!stopping) {
        const choice = await reviewAction(restoring ? {
          title: "前の地図に戻す", fields: [["復元する地図", mapEdition(prior.edition) + " 配布・半径 " + prior.radius + " km"]],
          description: "この事業所で使う地図を切り替えます。患者の位置や訪問予定は変わりません。", accept: "この地図に戻す",
        } : {
          title: "地図をダウンロード", fields: [["範囲", hc.officeLabel() + "から半径 " + value + " km"],
            ["緯度・経度", coordinateText([...data.center].reverse())], ["配布元", "Geofabrik（OpenStreetMap）"]],
          description: "該当する地方の公開データを取得し、Macで範囲を切り出します。地方ごとに数百MBの通信が発生することがあります。" + hc.officeLabel() + "の座標・半径や患者情報は送りません。完了すると事業所全体の地図が切り替わります。",
          accept: "ダウンロードを開始",
        });
        if (!valid() || choice !== true || !matchesOffice()) return;
      }
      if (!valid()) return;
      sync();
      const body = stopping ? {update_id: data.job.update_id} : {confirmed: true, revision: data.revision,
        ...(restoring ? {update_id: prior.update_id} : {radius: value})};
      await hcPost(op, body, {quiet: true, verify: result => result?.ok === true && Number.isSafeInteger(result.update_id)});
      if (restoring) custom = false;
    } catch (error) {
      note = error.code === "version_conflict" ? "別の操作がありました。最新の状態を確認してください。"
        : error.code === "route_unavailable" ? "事業所の位置と保存先の権限を確認してください。"
        : "操作結果を確認できません。履歴を確認してから再度お試しください。";
    } finally {
      busy = false;
      if (valid()) await load(note);
    }
  }
  void load();
  return {box, sync};
}
