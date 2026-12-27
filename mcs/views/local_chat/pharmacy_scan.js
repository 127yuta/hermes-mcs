"use strict";

// Permission, playback and JPEG conversion can each finish after the camera was closed.
function rxScanCamera(video, ready) {
  let stream = null;
  const release = media => media?.getTracks().forEach(track => track.stop());
  const stop = () => {
    const old = stream;
    stream = video.srcObject = null;
    video.hidden = true;
    release(old);
  };
  const sized = () => Boolean(stream && video.videoWidth > 0 && video.videoHeight > 0);
  const measure = () => {if (stream) ready(sized());};
  video.addEventListener("loadedmetadata", measure);
  video.addEventListener("resize", measure);
  async function start(valid) {
    const back = {facingMode: {ideal: "environment"}};
    const open = video => navigator.mediaDevices.getUserMedia({video, audio: false});
    let media;
    try {
      media = await open({...back, width: {ideal: 3840}, height: {ideal: 2160}});
    } catch (error) {
      if (error.name !== "OverconstrainedError" || !valid()) throw error;
      media = await open(back);
    }
    if (!valid()) {release(media); return;}
    stream = media;
    video.srcObject = media;
    video.hidden = false;
    await video.play();
    if (valid() && stream === media) measure();
  }
  function capture() {
    if (!sized()) return null;
    const canvas = el("canvas");
    try {
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      return new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.93))
        .finally(() => {canvas.width = canvas.height = 0;});
    } catch (error) {
      canvas.width = canvas.height = 0;
      throw error;
    } finally {stop();}
  }
  return {start, stop, capture, sized, open: () => Boolean(stream)};
}

const RX_SCAN_BLOCK = {
  already_registered: "このコードの処方は登録済みです。重ねて登録できません。",
  patient_mismatch: "患者が一致しません。患者を確かめてください。",
  patient_unverified: "患者を照合できない資料が含まれています。患者と原本を確かめ、資料を分けて撮ってください。",
  check_original: "この資料からは入力できません。患者と原本を確かめてください。",
  institution_code_unset: "事業所の設定で薬局の医療機関等コードを登録してください。",
  not_dispensed_here: "この薬局が調剤した記録ではありません。",
  not_own_pharmacy: "別の薬局が調剤した記録です。",
  too_many_lines: "処方の行数が上限を超えています。",
};
const RX_SCAN_ERROR = {
  scan_unavailable: "読み取り機能を利用できません。",
  scan_expired: "読み取りの期限が切れました。最初から撮り直してください。",
  version_conflict: "患者情報か設定が変わりました。画面を更新してください。",
  scan_limit: "読み取りが混み合っています。少し待ってから撮り直してください。",
  scan_timeout: "時間内に読み取れませんでした。コードに近づいて撮り直してください。",
  scan_too_many: "コードが多すぎます。一度に写す数を減らしてください。",
  scan_too_large: "画像が大きすぎます。解像度を下げて撮り直してください。",
  scan_image_invalid: "写真を読み取れませんでした。別の写真を選んでください。",
};
const RX_SCAN_PROBLEM = {
  no_codes: "コードが見つかりません。コードの周りの白い余白を入れて撮り直してください。",
  unrelated: "お薬手帳か処方箋のコードを撮ってください。",
  unsupported_version: "この版のコードには対応していません。",
  unreadable: "反射やぼけを避け、コードに近づいて撮り直してください。",
  mixed: "ひと続きの記録か確認できません。資料を分けて最初から撮り直してください。",
  malformed: "コードの内容を読み取れません。原本を確認してください。",
  too_large: "読み取れる量を超えました。資料を分けて最初から撮り直してください。",
  too_many_lines: "処方の行数が上限を超えています。原本を確認してください。",
};

// A scan may accept more photos until the operator explicitly starts the whole current set.
function openScan(patientId, onDraft, current, onClose) {
  const actor = hc.actor, csrf = hc.csrf, scope = careScopeGuard();
  const root = el("section", null, "rx-scan", {"aria-label": "お薬手帳・処方箋のQR"});
  const guide = "紙を平らに置き、QRの周りの白い余白まで大きく写してください。";
  const status = el("p", guide, "state-note", {role: "status"});
  const video = el("video", null, "", {muted: true, playsInline: true, autoplay: true, hidden: true});
  const button = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const file = el("input", null, "", {type: "file", accept: "image/*", hidden: true});
  const select = button("写真を選ぶ", () => {if (canShoot() && !file.disabled) file.click();});
  const camera = button("コードを撮る", useCamera);
  const enter = button("処方入力へ", startInput);
  const another = button("別の紙を撮る", () => {
    if (!canShoot() || !scan) return;
    clearScan();
    status.textContent = guide;
    focusAction();
  });
  const controls = el("div", null, "rx-scan-actions", camera, select, file, enter, another);
  const area = el("div"), registered = el("div");
  const cancel = button("やめる", () => exit());
  const manual = button("手入力に切り替える", () => exit("manual"));
  const copy = button("前回Doに切り替える", () => exit("copy"));
  for (const item of [manual, copy]) item.classList.add("rx-create-entry");
  const other = el("div", null, "rx-scan-actions", manual, copy);
  other.hidden = true;
  const actions = el("div", null, "rx-scan-actions", controls, cancel);
  const panel = el("div", null, "rx-scan-panel", el("div", null, "", status, actions, registered, other), video);
  root.append(panel, area);
  let scan = "", drafts = [], pending = null, closed = false, starting = false, denied = false;
  const names = new Map();
  const active = () => !closed && root.isConnected && current() && scope() && hc.resident && !hc.readOnly &&
    hc.actor === actor && hc.patient === patientId;
  const available = () => active() && !document.hidden && !controls.hidden && !pending;
  const canShoot = () => available() && !starting;
  const discard = id => {
    if (id) csrfPost("api/hc/pharmacy/prescription.scan-discard", {scan_id: id}, csrf, {keepalive: true}).catch(() => {});
  };
  const lens = rxScanCamera(video, sized => {
    if (!available()) return;
    const ready = sized && camera.disabled;
    refresh();
    if (ready) focusAction();
  });
  function refresh() {
    select.disabled = file.disabled = enter.disabled = another.disabled = Boolean(pending);
    camera.disabled = Boolean(pending) || (lens.open() && !lens.sized());
    camera.hidden = starting || denied;
    select.hidden = starting;
    camera.textContent = lens.open() ? "撮影する" : scan ? "続けて撮る" : "コードを撮る";
    enter.hidden = !drafts.length || lens.open();
    enter.textContent = starting ? "入力開始を再確認" : "処方入力へ";
    another.hidden = !scan || starting;
    enter.classList.toggle("button-primary", !enter.hidden);
    camera.classList.toggle("button-primary", enter.hidden && !camera.hidden);
    select.classList.toggle("button-primary", enter.hidden && camera.hidden);
  }
  function focusAction(target = !enter.hidden ? enter : camera.hidden || camera.disabled ? select : camera) {
    if (available()) focusReadingStart(target, panel);
  }
  // Every async step owns its slot. A later operation cannot be unlocked by an earlier response.
  function begin(network = false) {
    pending = {controller: network ? new AbortController() : null};
    other.hidden = true;
    refresh();
    return pending;
  }
  function live(job) {
    if (!active()) leave();
    return job === pending && !document.hidden;
  }
  function finish(job) {
    if (!live(job)) return false;
    pending = null;
    refresh();
    return true;
  }
  function clearScan(release = true) {
    lens.stop();
    // On the first upload the reply is the only way to learn the ID to discard.
    if (scan) pending?.controller?.abort();
    pending = null;
    if (release) discard(scan);
    scan = "";
    names.clear();
    drafts = [];
    starting = false;
    file.value = "";
    registered.replaceChildren();
    other.hidden = true;
    refresh();
  }
  function close(focus, method) {
    if (closed) return;
    closed = true;
    observer?.disconnect();
    globalThis.removeEventListener?.("pagehide", leave);
    document.removeEventListener?.("visibilitychange", pause);
    clearScan();
    root.replaceChildren();
    root.remove();
    onClose(focus, method);
  }
  function exit(method) {
    if (!active() || root.querySelector(".rx-workspace")?.holdEntry?.()) return;
    if (method && (other.hidden || (method === "copy" ? copy : manual).getClientRects?.().length === 0)) return;
    return leaveEditors(root, () => {if (active()) close(true, method);}, {closing: true});
  }
  function leave(event) {
    if (event?.type === "pagehide") pending?.controller?.abort();
    close(false);
  }
  function pause() {
    if (!document.hidden || controls.hidden) return;
    if (pending?.controller) {
      clearScan();
      status.textContent = "読み取りを中断しました。最初から撮り直してください。";
    } else {
      pending = null;
      lens.stop();
      refresh();
    }
  }
  const observer = typeof MutationObserver === "function" ? new MutationObserver(() => {if (!active()) leave();}) : null;
  observer?.observe(document.body, {childList: true, subtree: true});
  globalThis.addEventListener?.("pagehide", leave);
  document.addEventListener?.("visibilitychange", pause);
  function suggestManual(message) {
    other.hidden = false;
    root.refreshAlternatives();
    const wide = manual.getClientRects?.().length !== 0;
    status.textContent = message + (wide ? "原本を見て手入力もできます。" : "手入力には広い画面を使ってください。");
  }
  root.refreshAlternatives = () => {
    if (!active()) return leave();
    copy.hidden = !root.closest(".rx-register")?.rxStart?.hasPrevious?.();
  };
  refresh();
  function showRegistered(duplicate) {
    const id = duplicate?.prescription_id;
    if (!Number.isSafeInteger(id) || id < 1) return;
    const key = [patientId, "prescription_id", id].join(":");
    const jump = button("登録済みの処方を開く（交付日 " + duplicate.issued_on + "）", async () => {
      if (!active() || jump.disabled) return;
      jump.disabled = true;
      const valid = () => active() && registered.contains(jump);
      try {
        const history = root.closest(".card")?.querySelector(".rx-history");
        const selector = '[data-register-record="' + key + '"]';
        if (!history?.querySelector(selector)) await history?.showOlderRecord?.({id, key}, valid);
        if (!valid()) return;
        const hit = history?.querySelector(selector);
        if (!hit?.isConnected) throw new Error();
        hit.open = true;
        hit.querySelector("summary")?.focus();
      } catch {
        if (valid()) status.textContent = "登録済みの処方を開けませんでした。処方履歴の表示を更新してください。";
      } finally {jump.disabled = false;}
    });
    registered.append(jump);
  }
  function showResult(data, requested) {
    const counts = ["detected", "ignored", "unreadable", "prescription_count", "rp_count", "line_count"];
    if (typeof data.scan_id !== "string" || !data.scan_id || !Array.isArray(data.drafts) ||
        !Array.isArray(data.missing) || !data.missing.every(n => Number.isSafeInteger(n) && n > 0) ||
        !counts.every(key => Number.isSafeInteger(data[key]) && data[key] >= 0)) throw new Error();
    // A refusal or a failed assembly has already invalidated the session at the server.
    if (data.blocked) {
      clearScan(false);
      const fields = [["name", "氏名"], ["birth_date", "生年月日"]]
        .filter(([key]) => data.mismatch?.includes(key)).map(([, label]) => label);
      status.textContent = data.blocked === "patient_mismatch" && fields.length
        ? "患者の" + fields.join("・") + "が一致しません。別の患者のコードでないか確かめてください。"
        : RX_SCAN_BLOCK[data.blocked] || "この記録は使えません。";
      return;
    }
    const parts = ["この写真で検出" + data.detected + "個", data.ignored && "対象外" + data.ignored + "個",
      data.unreadable && "読めなかったコード" + data.unreadable + "個"].filter(Boolean);
    const missing = data.missing.reduce((n, count) => n + count, 0);
    const waiting = data.needs_head || data.missing_unknown || missing;
    const complete = data.reason === "complete" && !waiting && !data.unreadable;
    const incomplete = ["needs_head", "missing"].includes(data.reason) && waiting && !data.unreadable && !data.drafts.length;
    if (!complete && !incomplete) {
      if (data.drafts.length) discard(data.scan_id);
      clearScan(false);
      parts.push(RX_SCAN_PROBLEM[data.reason] || RX_SCAN_PROBLEM.mixed);
      if (["unsupported_version", "malformed"].includes(data.reason)) suggestManual(parts.join("　"));
      else status.textContent = parts.join("　");
      return;
    }
    if (requested && data.scan_id !== requested) throw new Error();
    scan = data.scan_id;
    if (incomplete) {
      parts.push(data.needs_head ? "先頭のコードを撮ってください。" :
        (data.missing_unknown ? "" : "あと" + missing + "個です。") + "同じ資料の続きのコードを撮ってください。");
    } else {
      if (data.drafts.length !== data.prescription_count) throw new Error();
      parts.push("累計　処方" + data.prescription_count + "件・RP" + data.rp_count + "・薬品" + data.line_count + "行");
      parts.push(...new Set(data.drafts.filter(d => d.blocked).map(d => RX_SCAN_BLOCK[d.blocked] || "使えない処方があります。")));
      const next = new Map();
      for (const draft of data.drafts) {
        if (draft.blocked === "already_registered") showRegistered(draft.duplicate);
        if (draft.blocked) continue;
        if (!draft.record || !draft.read_id) throw new Error();
        // The server does not retain prescriber names. Restore only the same source in this scan.
        const ref = draft.source_ref;
        const saved = requested && draft.restore_prescriber && names.get(ref);
        const record = saved ? {...draft.record, prescriber: saved} : draft.record;
        if (ref && record.prescriber) next.set(ref, record.prescriber);
        drafts.push({...draft, record});
      }
      names.clear();
      for (const [ref, name] of next) names.set(ref, name);
      if (!data.drafts.length) parts.push("処方の情報がありません。原本を確認してください。");
      else parts.push("同じ資料にほかのQRがあれば、続けて撮ってください。");
    }
    status.textContent = parts.join("　");
    refresh();
  }
  async function send(image) {
    if (!canShoot()) return;
    lens.stop();
    if (!image?.size || image.size > 12 * 1024 * 1024) {
      refresh();
      suggestManual("12MB以内の写真を選んでください。");
      focusAction(select);
      return;
    }
    drafts = [];
    registered.replaceChildren();
    status.textContent = "読み取っています…";
    const requested = scan, job = begin(true);
    let result;
    try {
      result = await csrfPost("api/hc/pharmacy/prescription.scan", image, csrf,
        {binary: true, signal: job.controller.signal, scanPatient: patientId, scanId: requested});
    } catch {result = {unknown: true};}
    const data = result.data || {};
    if (!finish(job)) {
      if (data.scan_id !== requested) discard(data.scan_id);
      return;
    }
    if (!result.ok) {
      // A decode failure leaves the previous scan unchanged. A lost response may have revoked every read ID.
      if (!["scan_limit", "scan_timeout", "scan_too_large", "scan_too_many", "scan_image_invalid"].includes(data.error)) clearScan();
      suggestManual(RX_SCAN_ERROR[data.error] || "写真を送れませんでした。最初から撮り直してください。");
    } else {
      try {showResult(data, requested);}
      catch {
        if (data.scan_id !== scan) discard(data.scan_id);
        clearScan();
        suggestManual("読み取れませんでした。最初から撮り直してください。");
      }
    }
    focusAction();
  }
  async function startInput() {
    if (!available() || !scan || !drafts.length || lens.open()) return;
    const body = {patient_id: patientId, scan_id: scan, read_ids: drafts.map(d => d.read_id)};
    starting = true;
    const job = begin(true);
    status.textContent = "入力する処方を確認しています…";
    let result;
    try {
      result = await csrfPost("api/hc/pharmacy/prescription.scan-start", body, csrf, {signal: job.controller.signal});
    } catch {result = {unknown: true};}
    if (!finish(job)) return;
    if (result.ok && result.data?.ok === true) {
      controls.hidden = true;
      names.clear();
      status.textContent = "";
      onDraft(area, drafts, () => close(true), active);
      return;
    }
    const error = result.data?.error;
    if (!error || result.unknown || error === "scan_limit") {
      // The server may already have frozen this set. Retry only the identical start on an explicit action.
      status.textContent = error === "scan_limit" ? "読み取りが混み合っています。少し待って再確認してください。" :
        "処方入力を開始できたか分かりません。再確認してください。";
    } else {
      clearScan();
      suggestManual(RX_SCAN_ERROR[error] || "入力を開始できません。患者と設定を確かめてください。");
    }
    focusAction();
  }
  async function useCamera() {
    if (!canShoot() || camera.disabled || camera.hidden) return;
    const capture = lens.open();
    const job = begin();
    try {
      if (capture) {
        const image = await lens.capture();
        if (!finish(job)) return;
        if (image) return send(image);
        suggestManual("撮影できませんでした。別の写真を選んでください。");
      } else {
        await lens.start(() => live(job));
        if (!finish(job)) return;
        status.textContent = guide;
      }
    } catch (error) {
      if (!finish(job)) return;
      lens.stop();
      if (error.name === "NotAllowedError") denied = true;
      refresh();
      suggestManual(capture ? "撮影できませんでした。別の写真を選んでください。" :
        "カメラを使えません。写真を選んでください。");
    }
    focusAction(lens.sized() ? camera : select);
  }
  file.onchange = () => {
    const image = file.files?.[0];
    file.value = "";
    if (image && canShoot()) return send(image);
  };
  root.leave = leave;
  return root;
}

function rxScanEntry(section, patientId, current, onDraft) {
  if (!hc.resident || hc.readOnly) return;
  const open = el("button", "QRを読む", "button rx-open-scan", {type: "button", hidden: true});
  const host = el("div", null, "rx-scan-entry");
  section.querySelector(".card-actions").prepend(open);
  section.insertBefore(host, section.firstChild.nextElementSibling);
  api("hc/settings", {module: "pharmacy"}).then(data => {
    if (!current() || !hc.resident || data.settings?.["pharmacy.read.enabled"]?.value !== true) return;
    section.scanEnabled = true;
    section.rxStart.refresh();
  }).catch(() => {});
  open.onclick = () => {
    if (!hc.resident || open.hidden || !hc.actor || !section.rxStart.allow()) return;
    const actor = hc.actor;
    const active = () => current() && hc.resident && hc.actor === actor;
    const panel = openScan(patientId, onDraft, active, (focus, method) => {
      section.rxStart.refresh();
      if (!focus || !active()) return;
      if (method && section.rxStart.switchTo(method)) return;
      open.focus();
    });
    host.append(panel);
    section.rxStart.refresh();
    panel.querySelector("button").focus();
  };
}
