"use strict";

// Keep the opaque session until the last prescription is registered or the operator leaves.
function openScan(patientId, onDraft, current, onClose) {
  const actor = hc.actor, csrf = hc.csrf;
  const root = el("section", null, "rx-scan", {"aria-label": "お薬手帳QR"});
  const status = el("p", "お薬手帳のコードを1枚ずつ撮るか、写真を選んでください。", "state-note", {role: "status"});
  const video = el("video", null, "", {muted: true, playsInline: true, autoplay: true, hidden: true});
  const button = (label, onclick) => el("button", label, "button", {type: "button", onclick});
  const file = el("input", null, "", {type: "file", accept: "image/*", hidden: true});
  const select = button("写真を選ぶ", () => file.click());
  const camera = button("コードを撮る", () => stream ? capture() : start());
  const controls = el("div", null, "rx-scan-actions", camera, select, file);
  const area = el("div");
  const cancel = button("やめる", () => leaveEditors(root, () => close(true), {closing: true}));
  root.append(video, controls, status, cancel, area);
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
  const close = focus => {
    if (closed) return;
    closed = true;
    generation++;
    observer?.disconnect();
    globalThis.removeEventListener?.("pagehide", leave);
    document.removeEventListener?.("visibilitychange", pause);
    controller?.abort();
    stop();
    file.value = "";
    discard(scan);
    root.replaceChildren();
    root.remove();
    onClose(focus);
  };
  const leave = () => close(false);
  const pause = () => {if (document.hidden) {generation++; stop();}};
  const observer = typeof MutationObserver === "function" ? new MutationObserver(() => {if (!active()) leave();}) : null;
  observer?.observe(document.body, {childList: true, subtree: true});
  globalThis.addEventListener?.("pagehide", leave);
  document.addEventListener?.("visibilitychange", pause);
  const busy = state => {camera.disabled = select.disabled = file.disabled = state;};
  const blocked = {
    patient_mismatch: "患者が一致しません。患者を確かめてください。",
    institution_code_unset: "薬局の設定で医療機関等コードを登録してください。",
    not_dispensed_here: "この薬局が調剤した記録ではありません。",
    not_own_pharmacy: "別の薬局が調剤した記録です。",
    too_many_lines: "処方の行数が上限を超えています。",
  };
  const errors = {scan_unavailable: "読み取り機能を利用できません。手入力できます。",
    scan_expired: "読み取りの期限が切れました。最初から撮り直してください。",
    scan_limit: "読み取りの上限です。やめるを押して最初から撮り直してください。",
    scan_image_invalid: "写真を読み取れませんでした。別の写真を選んでください。"};
  async function send(image) {
    if (!active() || controller || controls.hidden) return;
    stop();
    if (!image?.size || image.size > 12 * 1024 * 1024) {
      status.textContent = "12MB以内の写真を選んでください。手入力もできます。";
      return;
    }
    busy(true);
    controller = new AbortController();
    status.textContent = "読み取っています…";
    try {
      const result = await csrfPost("api/hc/pharmacy/prescription.scan", image, csrf,
        {binary: true, signal: controller.signal, scanPatient: patientId, scanId: scan});
      const data = result.data || {};
      if (!active()) {if (data.scan_id !== scan) discard(data.scan_id); leave(); return;}
      if (!result.ok) {
        status.textContent = errors[data.error] || "写真を送れませんでした。もう一度試すか、手入力してください。";
        if (data.error === "scan_expired") {discard(scan); scan = "";}
        return;
      }
      if (!data.scan_id || !Array.isArray(data.missing) || !Array.isArray(data.drafts)) throw new Error();
      scan = data.scan_id;
      if (data.blocked) {
        status.textContent = (blocked[data.blocked] || "この記録は使えません。") + " 手入力できます。";
        discard(scan); scan = ""; return;
      }
      const missing = data.missing.reduce((n, count) => n + count, 0);
      const notices = [data.ignored && "対象外" + data.ignored + "個", data.unreadable && "読めなかったコード" + data.unreadable + "個",
        ...data.drafts.filter(d => d.blocked).map(d => blocked[d.blocked] || "使えない処方があります。")].filter(Boolean);
      const drafts = data.drafts.filter(d => !d.blocked && d.record && d.read_id);
      if (missing || !drafts.length) {
        status.textContent = [...notices, missing ? "あと" + missing + "個です。" : "お薬手帳のコードを撮り直すか、手入力してください。"].join("　");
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
  const open = el("button", "お薬手帳QR", "button rx-open-scan", {type: "button", hidden: true});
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
    if (open.hidden || !current() || !hc.actor || hc.patient !== patientId) return;
    open.hidden = true;
    const panel = openScan(patientId, onDraft, current, focus => {
      open.hidden = false;
      if (focus && open.isConnected && current()) open.focus();
    });
    host.append(panel);
    panel.querySelector("button").focus();
  };
}
