"use strict";

// Keep the opaque session until the last prescription is registered or the operator leaves.
function openScan(patientId, onDraft, current, onClose) {
  const actor = hc.actor, csrf = hc.csrf;
  const root = el("section", null, "rx-scan", {"aria-label": "お薬手帳・処方箋のQR"});
  const status = el("p", "お薬手帳か処方箋のコードを1枚ずつ撮るか、写真を選んでください。", "state-note", {role: "status"});
  const video = el("video", null, "", {muted: true, playsInline: true, autoplay: true, hidden: true});
  const button = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const file = el("input", null, "", {type: "file", accept: "image/*", hidden: true});
  const select = button("写真を選ぶ", () => file.click());
  const camera = button("コードを撮る", () => stream ? capture() : start());
  const controls = el("div", null, "rx-scan-actions", camera, select, file);
  const area = el("div");
  const registered = el("div");
  const cancel = button("やめる", () => leaveEditors(root, () => close(true), {closing: true}));
  root.append(video, controls, status, registered, cancel, area);
  let scan = "", stream = null, controller = null, closed = false, generation = 0;
  const active = () => !closed && root.isConnected && current() && hc.actor === actor && hc.patient === patientId;
  const discard = id => {
    if (id) csrfPost("api/hc/pharmacy/prescription.scan-discard", {scan_id: id}, csrf, {keepalive: true}).catch(() => {});
  };
  const stop = () => {
    stream?.getTracks().forEach(track => track.stop());
    stream = video.srcObject = null;
    video.hidden = true;
    camera.textContent = "コードを撮る";
  };
  const close = (focus, pagehide = false) => {
    if (closed) return;
    closed = true;
    generation++;
    observer?.disconnect();
    globalThis.removeEventListener?.("pagehide", leave);
    document.removeEventListener?.("visibilitychange", pause);
    // 1枚目は応答で初めて番号が分かる。閉じた後も番号を受け取り、下の !active() で捨てる。
    if (scan || pagehide) controller?.abort();
    stop();
    file.value = "";
    discard(scan);
    root.replaceChildren();
    root.remove();
    onClose(focus);
  };
  const leave = event => close(false, event?.type === "pagehide");
  const pause = () => {if (document.hidden) {generation++; stop();}};
  const observer = typeof MutationObserver === "function" ? new MutationObserver(() => {if (!active()) leave();}) : null;
  observer?.observe(document.body, {childList: true, subtree: true});
  globalThis.addEventListener?.("pagehide", leave);
  document.addEventListener?.("visibilitychange", pause);
  const busy = state => {camera.disabled = select.disabled = file.disabled = state;};
  const blocked = {
    already_registered: "このコードの処方は登録済みです。重ねて登録できません。",
    patient_mismatch: "患者が一致しません。患者を確かめてください。",
    institution_code_unset: "事業所の設定で薬局の医療機関等コードを登録してください。",
    not_dispensed_here: "この薬局が調剤した記録ではありません。",
    not_own_pharmacy: "別の薬局が調剤した記録です。",
    too_many_lines: "処方の行数が上限を超えています。",
  };
  const errors = {scan_unavailable: "読み取り機能を利用できません。手入力できます。",
    scan_expired: "読み取りの期限が切れました。最初から撮り直してください。",
    scan_limit: "読み取りが混み合っているか、上限に達しました。少し待ってから枚数を分けて撮り直してください。",
    scan_image_invalid: "写真を読み取れませんでした。別の写真を選んでください。"};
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
  async function send(image) {
    if (!active() || controller || controls.hidden) return;
    stop();
    if (!image?.size || image.size > 12 * 1024 * 1024) {
      status.textContent = "12MB以内の写真を選んでください。手入力もできます。";
      return;
    }
    busy(true);
    controller = new AbortController();
    registered.replaceChildren();
    status.textContent = "読み取っています…";
    try {
      const result = await csrfPost("api/hc/pharmacy/prescription.scan", image, csrf,
        {binary: true, signal: controller.signal, scanPatient: patientId, scanId: scan});
      const data = result.data || {};
      if (!active()) {if (data.scan_id !== scan) discard(data.scan_id); leave(); return;}
      if (!result.ok) {
        status.textContent = errors[data.error] || "写真を送れませんでした。もう一度試すか、手入力してください。";
        if (data.error === "scan_expired") scan = "";
        return;
      }
      if (!data.scan_id || !Array.isArray(data.missing) || !Array.isArray(data.drafts)) throw new Error();
      scan = data.scan_id;
      if (data.blocked) {
        const fields = [["name", "氏名"], ["birth_date", "生年月日"]]
          .filter(([key]) => data.mismatch?.includes(key)).map(([, label]) => label);
        status.textContent = data.blocked === "patient_mismatch" && fields.length
          ? "患者の" + fields.join("・") + "が一致しません。別の患者のコードでないか確かめてください。"
          : blocked[data.blocked] || "この記録は使えません。";
        return;
      }
      const missing = data.missing.reduce((n, count) => n + count, 0);
      const notices = [data.ignored && "対象外" + data.ignored + "個", data.unreadable && "読めなかったコード" + data.unreadable + "個",
        ...new Set(data.drafts.filter(d => d.blocked).map(d => blocked[d.blocked] || "使えない処方があります。"))].filter(Boolean);
      const drafts = data.drafts.filter(d => !d.blocked && d.record && d.read_id);
      for (const draft of data.drafts) if (draft.blocked === "already_registered") showRegistered(draft.duplicate);
      if (!missing && !drafts.length && data.drafts.length) {
        status.textContent = notices.join("　");
        return;
      }
      if (missing || !drafts.length) {
        const guide = [
          missing && "あと" + missing + "個です。",
          data.needs_head && "先頭のコードを撮ってください。別の紙を撮る場合は「やめる」で閉じてください。",
          !missing && !data.needs_head && "コードを撮り直すか、手入力してください。",
        ].filter(Boolean);
        status.textContent = [...notices, ...guide].join("　");
        camera.textContent = "続けて撮る";
        return;
      }
      controls.hidden = true;
      status.textContent = notices.join("　");
      onDraft(area, drafts, () => close(true), active);
    } catch {
      if (active()) {
        controls.hidden = false;
        status.textContent = "読み取れませんでした。撮り直すか、手入力してください。";
      }
    } finally {
      controller = null;
      busy(false);
    }
  }
  async function start() {
    if (!active() || camera.disabled) return;
    const turn = ++generation;
    busy(true);
    try {
      const media = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: "environment"}}, audio: false});
      if (!active() || turn !== generation || document.hidden) {media.getTracks().forEach(track => track.stop()); return;}
      stream = video.srcObject = media;
      video.hidden = false;
      await video.play();
      if (!active() || !stream) return;
      status.textContent = "コード全体を枠に入れてください。";
      camera.textContent = "撮影する";
      camera.disabled = false;
      camera.focus();
    } catch {
      stop();
      if (active()) status.textContent = "カメラを使えません。写真を選ぶか、手入力してください。";
    } finally {busy(false);}
  }
  function capture() {
    if (!video.videoWidth || camera.disabled) return;
    busy(true);
    const canvas = el("canvas");
    try {
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      canvas.toBlob(blob => {
        canvas.width = canvas.height = 0;
        busy(false);
        if (active()) send(blob);
      }, "image/jpeg", 0.93);
    } catch {
      canvas.width = canvas.height = 0;
      busy(false);
      status.textContent = "撮影できませんでした。写真を選ぶか、手入力してください。";
    } finally {stop();}
  }
  file.onchange = () => {
    const image = file.files?.[0];
    file.value = "";
    if (image) return send(image);
  };
  root.leave = leave;
  return root;
}

function rxScanEntry(section, patientId, current, onDraft) {
  if (!hc.resident || hc.readOnly) return;
  const open = el("button", "お薬手帳・処方箋のQR", "button rx-open-scan", {type: "button", hidden: true});
  const host = el("div", null, "rx-scan-entry");
  section.querySelector(".card-actions").append(open);
  section.insertBefore(host, section.firstChild.nextElementSibling);
  api("hc/settings", {module: "pharmacy"}).then(data => {
    if (!current() || data.settings?.["pharmacy.read.enabled"]?.value !== true) return;
    section.scanEnabled = true;
    const note = section.querySelector(".rx-mobile-note");
    if (note) note.textContent = "手入力と前回Doは、画面の広い端末で行えます。";
    open.hidden = false;
  }).catch(() => {});
  open.onclick = () => {
    if (!hc.resident || hc.readOnly || open.hidden || !current() || !hc.actor || hc.patient !== patientId) return;
    open.hidden = true;
    const panel = openScan(patientId, onDraft, current, focus => {
      open.hidden = false;
      if (focus && open.isConnected && current()) open.focus();
    });
    host.append(panel);
    panel.querySelector("button").focus();
  };
}
