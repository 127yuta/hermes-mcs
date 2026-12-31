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
  legacy_review: "以前の記録と一部が一致します。同じ処方か確認できないため、このQRからは登録できません。原本と処方履歴を照合してください。",
  patient_mismatch: "患者が一致しません。患者を確かめてください。",
  patient_unverified: "患者を照合できない資料が含まれています。患者と原本を確かめ、資料を分けて撮ってください。",
  check_original: "この資料からは入力できません。患者と原本を確かめてください。",
  institution_code_unset: "事業所の設定で薬局の医療機関等コードを登録してください。",
  not_dispensed_here: "この薬局が調剤した記録ではありません。",
  not_own_pharmacy: "別の薬局が調剤した記録です。",
  creator_unverified: "医療関係者が作成したと確認できないため、この記録は使えません。",
  in_hospital: "院内で調剤した記録は使えません。",
  pharmacy_unverified: "薬局コードなどがなく、調剤した薬局を確認できません。",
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
  unrelated: "処方せんQRか電子お薬手帳QRを撮ってください。",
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
  const title = "処方せんQR・電子お薬手帳QR";
  const root = el("section", null, "rx-scan", {"aria-label": title});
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
  root.append(el("h3", title), panel, area);
  let scan = "", drafts = [], pending = null, closed = false, starting = false, denied = false, queue = null;
  const names = new Map();
  const active = () => !closed && root.isConnected && current() && scope() && hc.resident && !hc.readOnly &&
    hc.actor === actor && hc.patient === patientId;
  const available = () => active() && !root.hidden && !document.hidden && !controls.hidden && !pending;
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
    if (!available()) return;
    const parked = root.closest(".rx-register")?.querySelector(".rx-unsaved-parked");
    focusReadingStart(target, parked && !parked.hidden ? parked : panel);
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
    return job === pending && !document.hidden && !controls.hidden;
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
    queue?.stop?.();
    queue = null;
    clearScan();
    root.replaceChildren();
    root.remove();
    onClose(focus, method);
  }
  function exit(method) {
    if (!active() || root.hidden || document.hidden || queue?.hold?.(!method)) return;
    const alternative = method === "copy" ? copy : manual;
    if (method && (other.hidden || alternative.hidden || alternative.getClientRects?.().length === 0)) return;
    return leaveEditors(root, () => close(true, method), {closing: true, current: active});
  }
  function leave(event) {
    if (event?.type === "pagehide") pending?.controller?.abort();
    close(false);
  }
  function pause() {
    if (document.hidden) {
      if (controls.hidden) return queue?.pause?.();
      if (pending?.controller) {
        clearScan();
        status.textContent = "読み取りを中断しました。最初から撮り直してください。";
      } else {
        pending = null;
        lens.stop();
        refresh();
      }
      return;
    }
    // Re-evaluate patient, operator, permissions and validity upon returning from an interruption.
    if (!active()) {leave(); return;}
    if (root.hidden) return;
    // A visibility change alone must not refocus a text field and open the
    // keyboard. An explicit return to this scan still resumes its queue.
    if (!queue) refresh();
  }
  const observer = typeof MutationObserver === "function" ? new MutationObserver(() => {if (!active()) leave();}) : null;
  observer?.observe(document.body, {childList: true, subtree: true});
  globalThis.addEventListener?.("pagehide", leave);
  document.addEventListener?.("visibilitychange", pause);
  let alternativeMessage = "";
  function suggestManual(message) {
    alternativeMessage = message;
    other.hidden = false;
    root.refreshAlternatives();
  }
  root.refreshAlternatives = () => {
    if (!active()) return leave();
    if (root.hidden || other.hidden) return;
    const start = root.closest(".rx-register")?.rxStart;
    manual.hidden = Boolean(start?.hasEntry());
    copy.hidden = manual.hidden || !start?.hasPrevious();
    const wide = manual.getClientRects?.().length !== 0;
    status.textContent = alternativeMessage + (manual.hidden ? "中断した入力は残っています。" :
      wide ? "原本を見て手入力もできます。" : "手入力には広い画面を使ってください。");
  };
  root.park = () => {
    if (!active() || document.hidden || pending?.controller || queue?.hold?.()) return false;
    queue?.pause?.();
    queue?.park?.();
    // Invalidate a late camera grant or frame without discarding the read IDs or the queue.
    pending = null;
    lens.stop();
    refresh();
    root.hidden = true;
    return true;
  };
  root.resume = () => {
    if (!active()) return leave();
    if (document.hidden) return;
    if (root.hidden) {
      const start = root.closest(".rx-register")?.rxStart;
      if (!start?.parkEntry()) return;
      root.hidden = false;
      start.refresh();
    }
    if (queue) queue.resume?.();
    else focusAction();
  };
  refresh();
  function showRegistered({duplicate, registered_version, fill, scanned_fill}) {
    const id = duplicate?.prescription_id;
    if (!Number.isSafeInteger(id) || id < 1) return;
    const key = [patientId, "prescription_id", id].join(":");
    const jump = button(`登録済みの処方を開く（交付日 ${duplicate.issued_on}・処方ID ${id}）`, async () => {
      if (!active() || jump.disabled) return;
      jump.disabled = true;
      const valid = () => active() && registered.contains(jump);
      try {
        const history = root.closest(".card")?.querySelector(".rx-history");
        const selector = '[data-register-record="' + key + '"]';
        if (!history?.querySelector(selector)) await history?.showOlderRecord?.({id, key}, valid);
        if (!valid()) return;
        const matches = history?.querySelectorAll(selector);
        const hit = matches?.length === 1 ? matches[0] : null;
        if (!hit?.isConnected || !Number.isSafeInteger(registered_version) || registered_version < 1 ||
            hit.registerVersion !== registered_version) {
          status.textContent = "読み取り時と同じ版の処方を確認できません。処方履歴の表示を更新してください。";
          return;
        }
        hit.open = true;
        hit.querySelector("summary")?.focus();
      } catch {
        if (valid()) status.textContent = "登録済みの処方を開けませんでした。処方履歴の表示を更新してください。";
      } finally {jump.disabled = false;}
    });
    const scanned = rxFillLabel(scanned_fill);
    // The just-scanned paper can already show the original quantities. Avoid repeating them in the saved label.
    const record = fill?.original && scanned_fill && scanned === rxFillLabel(fill.original) ? {...fill, original: null} : fill;
    const saved = rxFillLabel(record);
    const instructions = rxFillLabel({...record, registered: null});
    if (scanned_fill && scanned !== instructions) {
      // 登録量だけが残る場合も、訂正後の指示の有無と読めない場合を区別する。
      const absence = paper => paper?.kind === "ordinary" ? "分割・リフィルの記載なし" : "指示を確認できません";
      const fromPaper = scanned || absence(scanned_fill);
      const fromRecord = instructions ? saved : [absence(record), saved].filter(Boolean).join("　");
      registered.append(el("p", `今回読み取った処方せんQR　${fromPaper}　登録済みの指示　${fromRecord}`, "hc-caution"));
    } else if (saved) registered.append(el("p", saved, "hc-quiet"));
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
      if (["unsupported_version", "malformed", "no_codes", "unreadable", "unrelated", "mixed", "too_large", "too_many_lines"]
          .includes(data.reason)) suggestManual(parts.join("　"));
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
      const refusals = new Set(data.drafts.filter(d => d.blocked).map(d => RX_SCAN_BLOCK[d.blocked] || "使えない処方があります。"));
      if (RX_SCAN_BLOCK[data.document_blocked]) refusals.add(RX_SCAN_BLOCK[data.document_blocked]);
      parts.push(...refusals);
      const next = new Map(), ids = new Set();
      for (const draft of data.drafts) {
        if (draft.blocked === "already_registered") showRegistered(draft);
        if (draft.blocked) continue;
        if (!draft.record || typeof draft.read_id !== "string" || !draft.read_id || ids.has(draft.read_id)) throw new Error();
        ids.add(draft.read_id);
        // The server does not retain prescriber names. Restore only the same source in this scan.
        const ref = draft.source_ref;
        const saved = requested && draft.restore_prescriber && names.get(ref);
        const record = saved ? {...draft.record, prescriber: saved} : draft.record;
        if (ref && record.prescriber) next.set(ref, record.prescriber);
        drafts.push({...draft, record});
      }
      names.clear();
      for (const [ref, name] of next) names.set(ref, name);
      if (data.drafts.some(d => d.source_kind === "rx") && drafts.length && drafts.every(d => d.source_kind === "techo")) {
        parts.push("電子お薬手帳QRは参照用です。処方の登録状況を確認してください。");
        drafts = [];
      }
      if (data.drafts.length) parts.push("同じ資料にほかのQRがあれば、続けて撮ってください。");
      else if (!refusals.size) parts.push("処方の情報がありません。原本を確認してください。");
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
      queue = onDraft(area, drafts, close, () => {
        if (active()) return true;
        leave();
        return false;
      });
      drafts = [];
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
  root.endEntry = () => exit();
  return root;
}

// Held sources belong to the patient's register, including folded forms and later scans.
// Retain only the newest edition and its availability, never the contents of a book.
function rxDispensingVersions(patientId, owner) {
  const latest = new Map(), writes = new Set(), requests = new Set();
  // Prescription dialogs open under document.body, outside the patient's register.
  const roots = new Set([owner]);
  function watchDialog(dialog) {
    roots.add(dialog);
    return () => roots.delete(dialog);
  }
  // A check or registration can be refused before or after the history receipt.
  // Only attribute the conflict to a write against the same book and patient versions.
  function beginChange({read_source_id: id, expected_version: version, expected_patient_version: patientVersion}) {
    let settle;
    const done = new Promise(resolve => {settle = resolve;});
    const edition = {id, version, patientVersion};
    const write = {edition, done};
    writes.add(write);
    return {
      confirm(record) {
        if (record.patient_id !== patientId || record.read_source_id !== id || record.version <= version) return;
        observe([record]);
        if (record.version !== version + 1) return;
        // A restoration can supersede this receipt before the old request has answered.
        for (const request of requests) if (request.matches(edition)) request.confirmed = true;
      },
      finish() {writes.delete(write); settle();},
    };
  }
  function beginRequest({dispensing_link: link, expected_patient_version: patientVersion}) {
    if (!link?.read_source_id) return;
    const {read_source_id: id, expected_version: version} = link;
    const matches = edition => edition.id === id && edition.version === version && edition.patientVersion === patientVersion;
    const request = {matches, confirmed: false};
    requests.add(request);
    return {
      async confirmedChange({status, code}) {
        if (status !== 409 || code !== "version_conflict") return false;
        if (!request.confirmed) await Promise.all([...writes].filter(write => matches(write.edition)).map(write => write.done));
        return request.confirmed;
      },
      finish() {requests.delete(request);},
    };
  }
  function observe(rows) {
    let changed = false, restored = false;
    for (const row of rows) {
      if (row?.patient_id !== patientId) continue;
      const {read_source_id: id, version, state} = row;
      if (!Number.isSafeInteger(id) || id < 1 || !Number.isSafeInteger(version) || version < 1) continue;
      if (latest.get(id)?.version >= version) continue;
      if (state === "pending" && latest.has(id)) restored = true;
      latest.set(id, {version, state});
      changed = true;
    }
    // Retire outstanding comparisons too, before a parked form can receive an old answer.
    if (!changed) return;
    for (const root of roots) {
      for (const view of root.querySelectorAll(".rx-workspace, .rx-dispensing-item, .rx-source-comparison")) {
        view.refreshDispensing?.(restored);
      }
    }
  }
  // The prescription projects linked editions only. The patient belongs to the
  // prescription, not to the projected rows. A same-content link can predate it.
  function observePrescription(rx, preview = null) {
    const view = (preview || rx).three_layer, books = view?.dispensing_sources;
    if (books == null) return true;
    if (!Array.isArray(books)) return false;
    if (!books.length) return true;
    // A correction has no version of its own. Check every link against the saved prescription
    // before publishing any of the editions, including links that need a new line comparison.
    const header = view.layers?.registered?.header;
    // Older history entries may omit references. A preview has to identify its source.
    const matches = (value, expected) => value === expected || (!preview && value == null);
    const sameSource = (source, book) => (source?.patient_id == null || source.patient_id === patientId) &&
      matches(source?.read_source_id, book.read_source_id) && matches(source?.version, book.version);
    if (rx.patient_id !== patientId || hc.patient !== patientId ||
        !matches(header?.prescription_id, rx.prescription_id) ||
        (header?.patient_id != null && header.patient_id !== patientId) ||
        (header?.version != null && header.version !== rx.version) ||
        new Set(books.map(book => book?.read_source_id)).size !== books.length ||
        books.some(book => !Number.isSafeInteger(book?.read_source_id) || book.read_source_id < 1 ||
          !Number.isSafeInteger(book.version) || book.version < 1 ||
          !matches(book.prescription_id, rx.prescription_id) ||
          ((preview || book.prescription_version != null) && (!Number.isSafeInteger(book.prescription_version) ||
            book.prescription_version < 1 || book.prescription_version > rx.version)) ||
          (book.patient_id != null && book.patient_id !== patientId) ||
          !sameSource(book.layer?.header, book))) return false;
    // The days shown on the prescription come from the single dispensed layer.
    const dispensed = view.layers?.dispensed;
    if (dispensed?.present && (books.length !== 1 || !sameSource(dispensed.header, books[0]))) return false;
    // Let the caller retire an obsolete view without publishing part of that same response.
    if (books.some(newer)) return true;
    observe(books.map(({read_source_id, version}) => ({patient_id: patientId, read_source_id, version, state: "linked"})));
    return true;
  }
  function unavailable(link) {
    const row = latest.get(link.read_source_id);
    if (!row || link.expected_version > row.version) return "";
    if (row.state === "pending") return link.expected_version < row.version ? "updated" : "";
    return row.state || "updated";
  }
  // History and corrections can show linked or voided editions. Only a newer edition retires one.
  function newer(source) {
    const row = latest.get(source.read_source_id);
    return row?.version > source.version ? row : null;
  }
  return {observe, observePrescription, watchDialog, unavailable, newer, superseded: sources => sources?.some(newer),
    beginChange, beginRequest};
}

// A read ID never changes owner. Keep an opened form mounted while another draft
// is in use: the rows, undo stack, selected products and pending checks belong to it.
function rxReadQueue(area, drafts, close, active, patientId, reload) {
  const book = draft => draft.source_kind ? draft.source_kind === "techo" : Boolean(draft.dispensed_on);
  const sourceLabel = draft => book(draft) ? "電子お薬手帳QR" : "処方せんQR";
  const paper = drafts.some(draft => !book(draft));
  const pending = new Map(), references = new Map();
  const versions = area.closest(".rx-register")?.rxStart?.dispensingVersions || rxDispensingVersions(patientId, area);
  // Only a single scan owns its transient read IDs.
  const dispensingReads = {...versions, books: references};
  for (const draft of drafts) {
    const {record, read_id: id} = draft;
    const origin = sourceLabel(draft);
    const date = book(draft) ? "調剤日 " + (draft.dispensed_on || "不明") : "交付日 " + (record.issued_on || "不明");
    const source = [record.institution || "処方元の記載なし", record.department, record.prescriber].filter(Boolean).join("　");
    const rps = draft.rp_count ?? new Set(record.lines.map(line => line.rp_no)).size;
    const detail = [origin, date, `RP${rps}・薬品${draft.line_count ?? record.lines.length}行`];
    if (paper && book(draft)) references.set(id, {draft, label: [source, ...detail].join("　")});
    else pending.set(id, {draft, source, detail, id, form: null, state: "", uncertain: false});
  }
  const list = el("div", null, "rx-read-queue");
  const summary = el("p", "", "hc-caution", {role: "status", tabIndex: -1});
  const dispensingHost = el("div", null, "rx-read-dispensing-host", {hidden: true});
  let dispensingPanel = null;
  const dispensingToggle = el("button", "調剤資料履歴を開く", "text-button rx-dispensing-history-toggle", {
    type: "button", "aria-expanded": "false",
    onclick: () => {
      if (!active() || document.hidden || !rxShown(list)) return;
      const opening = dispensingHost.hidden;
      dispensingHost.hidden = !opening;
      dispensingToggle.setAttribute("aria-expanded", String(opening));
      dispensingToggle.textContent = opening ? "調剤資料履歴を閉じる" : "調剤資料履歴を開く";
      if (opening) {
        const panel = rxDispensingSourcesPanel({
          patientId,
          isCurrent: () => dispensingPanel === panel && active() && !document.hidden && !dispensingHost.hidden,
          sourceVersions: versions,
          onChanged: () => reload?.(),
        });
        dispensingPanel = panel;
        dispensingHost.replaceChildren(panel);
      } else {
        dispensingPanel = null;
        dispensingHost.replaceChildren();
      }
    },
  });
  const choices = el("ol", null, "rx-read-choices");
  list.append(summary, el("div", null, "rx-scan-actions", dispensingToggle), dispensingHost, choices);
  const parked = el("div", null, "", {hidden: true});
  const editor = el("div");
  area.replaceChildren(list, editor, parked);
  const unavailable = {scan_expired: "期限切れ", read_registered: "登録済み", scan_unavailable: "読み取り停止中",
    version_conflict: "患者情報か設定が変わったため入力できません"};
  let current = null, deciding = false, fromHistory = null;
  const live = entry => pending.get(entry.id) === entry && active();
  const available = entry => !Object.hasOwn(unavailable, entry.state);
  const remaining = () => [...pending.values()].filter(available).length;
  function pause() {
    for (const actions of list.querySelectorAll(".rx-reconcile-actions")) actions.pauseCheck();
  }
  function hold(closing = false) {
    if (deciding || current?.form.rxComposing) return true;
    if (closing && current?.state === "unresolved") return false;
    return current?.form.holdEntry();
  }
  // A book can show a candidate before it has an editor of its own.
  list.entryVisibility = hidden => {
    if (hidden) for (const button of choices.querySelectorAll(".rx-match-button")) button.dismissMatches();
  };
  // Both leaving the scan and choosing another read interrupt this comparison.
  function park() {
    list.entryVisibility(true);
    current?.form.entryResume.park();
  }
  const metadata = details => el("p", null, "hc-quiet rx-read-meta", details.map(text => el("span", text)));
  function resume() {
    if (!active() || document.hidden || document.documentElement?.hidden) return;
    if (current) {
      current.form.refreshDispensing?.();
      return current.form.focusEntry();
    }
    const back = fromHistory && live(fromHistory) && available(fromHistory) && fromHistory.row?.querySelector(".rx-read-history");
    focusReadingStart(back || choices.querySelector(".rx-read-history, .rx-read-select") || summary, area.closest(".rx-scan") || list);
  }
  // Reuse this chart's history and its paging and return controls. Do not
  // create an editor or infer a new prescription from a dispensing date.
  list.patientCaution = previous => fromHistory && live(fromHistory) && available(fromHistory) ?
    fromHistory.form?.patientCaution(null, previous) : null;
  function history(entry) {
    if (!live(entry) || current || deciding || document.hidden || !available(entry)) return;
    const target = area.closest(".rx-register")?.querySelector(".rx-history");
    if (!target) {
      summary.textContent = "処方履歴を確認できません。読み取った内容を残しています。履歴の表示を更新してください。";
      return;
    }
    fromHistory = entry;
    for (const view of target.querySelectorAll(".rx-read")) view.refreshCaution?.();
    summary.textContent = "処方履歴は参照のみです。電子お薬手帳QRの内容は登録していません。";
    focusHistory(target);
  }
  function focusHistory(target) {
    const first = target.querySelector(".rx-headline");
    if (!first) target.tabIndex = -1;
    focusReadingStart(first || target, target);
  }
  // Neither a refused replay nor a duplicate found during editing identifies a version.
  // Keep the input locked and refresh only this patient's history.
  function checkHistory(entry) {
    const next = entry.form.querySelector(".rx-next"), message = next.querySelector(".state-note");
    const state = entry.state;
    let status;
    const check = el("button", "処方履歴を確認", "button button-primary");
    const valid = () => live(entry) && current === entry && !document.hidden && entry.state === state;
    const owner = area.closest(".rx-register");
    const historyList = () => owner?.querySelector(".rx-history");
    bindReadButton(check, async () => {
      status ??= message.textContent;
      const before = historyList();
      let target;
      try {
        await owner?.rxStart?.refreshHistory();
        target = historyList();
      } catch {}
      if (!valid()) return;
      if (!target || target === before) {
        message.textContent = "処方履歴を更新できませんでした。" + status;
        return;
      }
      message.textContent = status;
      if (document.activeElement === check) focusHistory(target);
    }, valid);
    const actions = el("div", null, "rx-scan-actions", check);
    next.append(actions);
    if (state !== "unresolved") return;
    actions.append(el("button", "入力を終了", "button", {type: "button", onclick: () => {
      if (valid()) return area.closest(".rx-scan")?.endEntry();
    }}));
    trackEditor(entry.form, true, "登録結果が不明な処方");
  }
  function stop() {
    for (const entry of pending.values()) drop(entry);
    current = null;
  }
  function drop(entry) {
    trackEditor(entry.form || entry.row, false);
    entry.form?.remove();
    entry.row?.remove();
    pending.delete(entry.id);
  }
  function discard(entry) {
    if (!live(entry) || current || deciding || document.hidden) return;
    deciding = true;
    const allowed = () => live(entry) && !current && !document.hidden;
    return leaveEditors(entry.form || entry.row, () => {
      drop(entry);
      showList("この下書きを破棄しました。");
    }, {closing: true, current: allowed}).finally(() => {deciding = false;});
  }
  function showList(message = "", focus = true) {
    if (!pending.size) return close(true);
    if (current) {
      park();
      parked.append(current.form);
    }
    current = null;
    list.hidden = false;
    const count = remaining();
    summary.textContent = message + (count ? `未保存の処方が${count}件あります。` +
      (paper ? "入力する処方を選んでください。" : "処方履歴は参照のみです。交付日が分からなくても確認できます。") :
      "入力できる処方はありません。「やめる」で閉じてください。");
    choices.replaceChildren();
    for (const entry of pending.values()) {
      const {source, detail, form, state} = entry;
      const title = [source, ...detail].join("　");
      const row = entry.row ||= el("li", null, "", {tabIndex: -1});
      const note = unavailable[state] || (form ? "入力中" : "未保存");
      row.replaceChildren(el("div", null, "rx-read-source", el("strong", source), metadata(detail)),
        el("span", note));
      const actions = el("div", null, "rx-scan-actions");
      if (available(entry)) {
        const matches = rxMatchButton(patientId, entry.draft, () =>
          live(entry) && !list.closest("[hidden]") && !current && !deciding && available(entry) && !entry.uncertain,
          {sourceVersions: versions, patientCaution: form?.patientCaution});
        if (matches) {
          matches.setAttribute("aria-label", matches.textContent + "　" + title);
          actions.append(matches);
        }
        const handbook = book(entry.draft);
        if (handbook) actions.append(el("button", "既存の処方を確認する", "button rx-read-history",
          {type: "button", "aria-label": "既存の処方を確認する　" + title, onclick: () => history(entry)}));
        const label = form ? "入力に戻る" : handbook ? "新しい処方として入力する" : "入力する";
        actions.append(el("button", label, "button rx-read-select", {type: "button", "aria-label": label + "　" + title,
          onclick: () => open(entry)}));
      }
      actions.append(el("button", "破棄", "text-button rx-read-discard", {type: "button",
        "aria-label": "下書きを破棄　" + title, onclick: () => discard(entry)}));
      row.append(actions);
      if (available(entry) && book(entry.draft)) {
        row.append(rxReconcileActions({
          patientId,
          readId: entry.id,
          patientUnknown: entry.draft.patient === "unknown",
          matches: Array.isArray(entry.draft.matches) ? entry.draft.matches : [],
          isCurrent: () => live(entry) && !current && !deciding && available(entry) && !entry.uncertain,
          owner: row,
          onDone: (saved, action) => {
            if (!live(entry)) return;
            drop(entry);
            dispensingPanel?.reload?.();
            const doneText = action === "hold"
              ? entry.source + "を調剤資料として保留しました。"
              : entry.source + "を既存処方へ関連付けました。";
            showList(doneText);
            reload?.();
          },
        }));
      }
      choices.append(row);
      if (!form) trackEditor(row, true, "処方の下書き　" + source);
    }
    if (focus) resume();
  }
  function update(entry, state, {interrupted = false} = {}) {
    if (!live(entry)) return;
    // Only a final status of that parked ID survives, never a decision about the active draft.
    if (interrupted && (entry === current || !["scan_expired", "read_registered"].includes(state))) return;
    if (state === "outcome_unknown" || state === "ready") entry.uncertain = state === "outcome_unknown";
    else if (state === "version_conflict" || state === "scan_unavailable") {
      for (const other of pending.values()) if (available(other)) other.state = state;
    } else if (entry.state !== state) {
      entry.state = state;
      if (entry === current && (state === "unresolved" || state === "read_registered")) checkHistory(entry);
    }
    if (!current) showList("", choices.contains(document.activeElement));
    else describe(current);
  }
  function describe(entry) {
    const {state, note, back} = entry;
    const others = remaining() - Number(available(entry));
    const warning = entry.uncertain ? "登録結果が不明" : unavailable[state];
    note.textContent = [warning, others && `ほかに未保存の処方が${others}件`].filter(Boolean).join("　");
    note.hidden = !note.textContent;
    back.hidden = pending.size === 1 && !book(entry.draft);
    back.disabled = entry.uncertain;
  }
  function open(entry) {
    if (!live(entry) || current || deciding || document.hidden || !available(entry)) return;
    pause();
    fromHistory = null;
    current = entry;
    list.hidden = true;
    if (!entry.form) {
      const {draft} = entry;
      const saved = async rx => {
        if (!live(entry) || current !== entry || rx?.patient_id !== patientId) return;
        const focus = canFocusCareTarget() || entry.form.contains(document.activeElement);
        drop(entry);
        current = null;
        if (pending.size) showList(entry.source + "の処方を登録しました。", focus);
        else close(false); // The receipt takes over. Only an explicit exit resumes a parked prescription.
        await reload?.(rx);
      };
      const origin = {kind: "read", label: sourceLabel(draft)};
      const form = entry.form = rxForm(patientId, draft.record, saved, {origin, read: draft, dispensingReads,
        canEnterRead: () => current === entry && live(entry) && !document.hidden && (entry.uncertain || available(entry)),
        onReadState: (state, options) => update(entry, state, options)});
      if (entry.row) trackEditor(entry.row, false);
      const note = entry.note = el("span", "", "hc-quiet", {role: "status"});
      const back = entry.back = el("button", pending.size === 1 ? "電子お薬手帳QRに戻る" : "ほかの処方を選ぶ", "text-button rx-read-switch", {type: "button", onclick: () => {
        if (current !== entry || !live(entry) || document.hidden || back.hidden || back.disabled || hold()) return;
        showList();
      }});
      const context = form.querySelector(".rx-context");
      if (pending.size > 1 || book(draft)) context.append(note, back);
    }
    editor.append(entry.form);
    describe(entry);
    resume();
  }
  if (pending.size === 1 && paper) open(pending.values().next().value);
  else showList();
  return {resume, park, hold, stop, pause};
}

function rxScanEntry(section, patientId, current, onDraft) {
  const dispensingToggle = el("button", "調剤資料履歴", "text-button rx-open-dispensing-sources", {
    type: "button", "aria-expanded": "false",
  });
  const dispensingHost = el("div", null, "rx-dispensing-entry", {hidden: true});
  section.querySelector(".card-actions").append(dispensingToggle);
  section.insertBefore(dispensingHost, section.firstChild.nextElementSibling);
  dispensingToggle.onclick = () => {
    if (!current() || !hc.actor) return;
    const opening = dispensingHost.hidden;
    dispensingHost.hidden = !opening;
    dispensingToggle.setAttribute("aria-expanded", String(opening));
    dispensingToggle.textContent = opening ? "調剤資料履歴を閉じる" : "調剤資料履歴";
    if (opening) {
      dispensingHost.replaceChildren(rxDispensingSourcesPanel({
        patientId,
        sourceVersions: section.rxStart.dispensingVersions,
        isCurrent: () => current() && !document.hidden && !dispensingHost.hidden,
      }));
    } else {
      dispensingHost.replaceChildren();
    }
  };
  if (!hc.resident || hc.readOnly) return;
  const open = el("button", "QRを読む", "button rx-open-scan", {type: "button", hidden: true});
  const host = el("div", null, "rx-scan-entry");
  section.querySelector(".card-actions").prepend(open);
  section.insertBefore(host, section.firstChild.nextElementSibling);
  pharmacyRegisterSettings(patientId).then(data => {
    if (!current() || !hc.resident || data.settings?.["pharmacy.read.enabled"]?.value !== true) return;
    section.scanEnabled = true;
    section.rxStart.refresh();
  }).catch(() => {});
  const launch = () => {
    if (!hc.resident || !section.scanEnabled || !hc.actor || host.firstChild || !section.rxStart.parkEntry()) return;
    const actor = hc.actor;
    const active = () => current() && hc.resident && hc.actor === actor;
    const panel = openScan(patientId, onDraft, active, (focus, method) => {
      section.rxStart.refresh();
      if (!focus || !active()) return;
      if (section.rxStart.hasEntry()) return section.rxStart.resumeEntry();
      if (method && section.rxStart.switchTo(method)) return;
      open.focus();
    });
    host.append(panel);
    section.rxStart.refresh();
    panel.querySelector("button").focus();
  };
  open.onclick = () => {if (!open.hidden) launch();};
  return launch;
}
