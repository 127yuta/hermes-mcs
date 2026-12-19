"use strict";
// An authenticated screen belongs to one staff member. Only the server can change that binding.
let sessionChannel = null, closingSession = false;
function closeResidentScreen(reason = "expired") {
  if (!hc.resident || closingSession) return;
  closingSession = true;
  // Even with an unsaved editor, a revoked screen must not stay visible behind
  // a leave-page prompt or be printable while the registration page loads.
  document.documentElement.hidden = true;
  document.title = "職員認証 | ケアボード";
  window.removeEventListener("beforeunload", guardPageLeave);
  if (isSharedPC()) {
    stopSharedClock();
    // Invalidate the old document even if navigation is delayed or this becomes a back/forward entry.
    history.replaceState(null, "", "./");
    document.body.replaceChildren();
    if (reason === "signed-out" && !switchingStaff) releaseSharedBrowser();
    location.replace(reason === "signed-out" ? "./enroll#signed-out" : "./enroll#expired");
    return;
  }
  if (reason === "changed") {
    // A fragment-only navigation can leave this document in place. Discard the old patient route.
    history.replaceState(null, "", "./");
    location.reload();
    return;
  }
  if (reason === "signed-out") sessionChannel?.postMessage("signout");
  location.replace(reason === "signed-out" ? "./enroll#signed-out" : "./enroll#expired");
}
function sameResident(session) {
  return session.user.staff_id === hc.user.staff_id && session.login === hc.login &&
    session.read_only === hc.readOnly && session.staff_admin === hc.staffAdmin &&
    session.personal_viewer === hc.personalViewer && session.homecare === hc.enabled &&
    session.device?.session === hc.device?.session && session.device?.mode === hc.device?.mode;
}
// The latest check got no answer from the board (a restart, a dropped network, a stalled reply, a body cut off
// mid-read, the 502/504 a proxy gives while the board is stopped, or the board's 503 while its ledger is briefly
// unavailable — what reachServer counts as a lost connection). That proves nothing
// about the login. Any other answer, including a refusal without X-MCS-Session or a reply that is not JSON, is the
// server's: a shared PC locks as before.
let checkingSession = null, sessionRevision = 0, sessionUnreachable = false;
// The server answered that this login has ended. On a shared PC the local unlock value goes with it.
function endResidentSession() {
  if (isSharedPC()) releaseSharedBrowser();
  closeResidentScreen();
}
async function checkResidentSession({fresh = false} = {}) {
  if (!hc.resident || !hc.user || closingSession) return false;
  // A sign-out or registration can happen after an earlier check left this tab.
  // Share ordinary reads, but only the latest check can update or close this screen.
  if (checkingSession && !fresh) return checkingSession;
  ++sessionRevision;
  const current = (async () => {
    const controller = isSharedPC() ? new AbortController() : null;
    const timer = controller && setTimeout(() => controller.abort(), 10000);
    try {
      const sent = Date.now();
      const session = await api("session", {}, {signal: controller?.signal});
      if (closingSession || checkingSession !== current) return false;
      sessionUnreachable = false;
      if (session.authenticated === false) {endResidentSession(); return false;}
      if (session.resident !== true || !Number.isSafeInteger(session.user?.staff_id) || !session.login ||
          typeof session.csrf !== "string" || !session.csrf ||
          ![session.read_only, session.staff_admin, session.personal_viewer, session.homecare].every(v => typeof v === "boolean")) return false;
      if (!sameResident(session)) {
        closeResidentScreen("changed");
        return false;
      }
      hc.csrf = session.csrf;
      if (session.device) hc.device = session.device;
      if (isSharedPC()) {
        if (!armSharedClock(hc.device.idle_seconds, sent)) return false;
        if (!document.hidden && !switchingStaff) {
          document.documentElement.hidden = false;
          // armSharedClock ran while the screen was still hidden, so its warning update was
          // cancelled by the hidden guard. Re-arm it now that the screen is visible again.
          updateSharedWarn();
          if (waitingTitle) {document.title = waitingTitle; waitingTitle = "";}
        }
      }
      return true;
    } catch (error) {
      // A temporary failure cannot establish that a session ended: no reply, a proxy's 502/504, or the
      // board's 503 while its ledger is briefly unavailable. The screen stays hidden while it retries.
      const answered = Number.isInteger(error?.status) && ![502, 503, 504].includes(error.status);
      if (checkingSession === current) sessionUnreachable = !answered;
      return false;
    }
    finally {if (controller) clearTimeout(timer);}
  })();
  checkingSession = current;
  try {return await current;} finally {
    if (checkingSession === current) checkingSession = null;
  }
}
function watchResidentSession(sent = Date.now()) {
  // A message from another tab is only a hint. Verify the cookie with the server.
  const recheck = event => {
    if (!isSharedPC()) return checkResidentSession({fresh: true});
    if (event?.data?.lock === hc.device.session) return closeResidentScreen();
    return verifySharedScreen();
  };
  if (globalThis.BroadcastChannel) {
    try {
      sessionChannel = new BroadcastChannel("mcs-resident");
      sessionChannel.onmessage = recheck;
    } catch { /* The regular server check also works without cross-tab messaging. */ }
  }
  window.addEventListener("pageshow", event => {if (event.persisted) recheck();});
  if (hc.device) installDeviceButton();
  if (isSharedPC()) watchSharedPC(sent);
}
// The outcome belongs next to the decision, including when the page header is out of view.
// Only an explicit “サインアウト” submits a write. A lost response offers a session check first.
function reviewSignOut(step) {
  const check = step === "check";
  const title = check ? "サインアウトの結果が不明です" : step === "retry" ? "サインアウトしていません" : "このブラウザからサインアウトしますか";
  const description = check ? "接続を確かめてから、ログイン状態を確認してください。確認だけではサインアウトしません。" :
    (hasEditors(document.body) ? "保存していない入力は失われます。" : "") +
    "このブラウザのほかのタブもサインアウトします。ほかの端末では引き続き使えます。" +
    (hc.device ? "次回はパスキーか新しい登録コードでログインしてください。" : "再登録には新しいコードが必要です。");
  return reviewAction({title, fields: [["利用中の職員", hc.user.name], ["対象", "このブラウザのみ"]],
    description, accept: check ? "状態を確認" : "サインアウト"});
}
async function signOut(event) {
  if (isSharedPC()) return switchStaff();
  const button = event.currentTarget || event.target;
  if (button.disabled || !hc.user) return;
  let step = "confirm";
  while (!closingSession) {
    button.focus({preventScroll: true});
    if (!await reviewSignOut(step) || button.disabled || closingSession) return;
    button.disabled = true;
    try {
      if (step === "check") {
        if (await checkResidentSession({fresh: true})) step = "retry";
        continue;
      }
      await hcPost("session.signout", {}, {quiet: true, verify: data => data.revoked === true});
      closeResidentScreen("signed-out");
      return;
    } catch (error) {
      step = error.code === "screen_changed" ? "retry" : "check";
    } finally {
      if (!closingSession) button.disabled = false;
    }
  }
}

function isSharedPC() {return hc.device?.mode === "shared";}

function installDeviceButton() {
  const control = $("staff-session");
  const shared = isSharedPC();
  const label = shared ? "職員切替" : "ログイン設定";
  control.hidden = false;
  $("hc-actor").closest("label").hidden = true;
  control.replaceChildren(icon("user"), el("span", hc.user.name), el("strong", label));
  control.title = shared ? "この職員をサインアウトして画面をロック" : "パスキー・端末の追加・サインアウト";
  if (!shared) control.setAttribute("aria-haspopup", "dialog");
  control.onclick = shared ? switchStaff : () => showDeviceGuide(hc.user, {
    personal: hc.personalViewer, manage: hc.staffAdmin, settings: true
  });
}

const SHARED_WARN_MS = 30000;
let idleTimer, renewTimer, warnTimer, warnBanner = null, switchingStaff = false, idleUntil = 0, waitingTitle = "";
function clearSharedWarn() {
  clearTimeout(warnTimer);
  warnTimer = null;
  if (warnBanner) {
    warnBanner.hidden = true;
    warnBanner.textContent = "";
  }
}
function ensureSharedWarnBanner() {
  if (!warnBanner || !warnBanner.isConnected) {
    warnBanner = el("div", "", "state-note shared-idle-warning", {role: "alert", "aria-live": "assertive", hidden: true});
    document.body.prepend(warnBanner);
  }
  return warnBanner;
}
function updateSharedWarn() {
  clearTimeout(warnTimer);
  warnTimer = null;
  if (closingSession || switchingStaff || !isSharedPC() || document.hidden || document.documentElement.hidden) {
    clearSharedWarn();
    return;
  }
  const remain = idleUntil - Date.now();
  if (remain <= 0) {
    clearSharedWarn();
    return;
  }
  if (remain > SHARED_WARN_MS) {
    clearSharedWarn();
    warnTimer = setTimeout(updateSharedWarn, remain - SHARED_WARN_MS);
    return;
  }
  const seconds = Math.max(1, Math.ceil(remain / 1000));
  const banner = ensureSharedWarnBanner();
  banner.hidden = false;
  banner.textContent = `操作がないため、あと${seconds}秒で画面がロックされます。続けるには画面を操作してください。`;
  warnTimer = setTimeout(updateSharedWarn, Math.min(1000, remain));
}
function stopSharedClock() {
  clearTimeout(idleTimer);
  clearTimeout(renewTimer);
  clearSharedWarn();
}

function releaseSharedBrowser() {
  // Only erase this login's local unlock value. A stale tab must not lock a newer user.
  const prefix = "__Host-mcs_unlocked=" + hc.device.session + ".";
  if (document.cookie.split(";").some(part => part.trim().startsWith(prefix))) {
    document.cookie = "__Host-mcs_unlocked=; Path=/; Secure; SameSite=Strict; Max-Age=0";
  }
  sessionChannel?.postMessage({lock: hc.device.session});
}

async function switchStaff() {
  if (switchingStaff || closingSession || !isSharedPC()) return;
  // Require a decision only if the operator would actually discard an edit.
  return leaveEditors(document.body, async () => {
    if (switchingStaff || closingSession) return;
    switchingStaff = true;
    stopSharedClock();
    document.documentElement.hidden = true;
    window.removeEventListener("beforeunload", guardPageLeave);
    history.replaceState(null, "", "./");
    releaseSharedBrowser();
    // Even if offline, this browser can no longer use the HttpOnly cookie alone.
    // The server still accepts a CSRF-protected sign-out for this session only.
    try {
      await csrfPostRaw("api/hc/session.signout", {}, hc.csrf, {keepalive: true});
    } finally {
      closeResidentScreen("signed-out");
    }
  }, {closing: true});
}

function armSharedClock(seconds, sent) {
  if (closingSession || switchingStaff) return false;
  if (!Number.isFinite(seconds) || seconds < 0 || seconds > 300) {
    closeResidentScreen();
    return false;
  }
  clearTimeout(idleTimer);
  // Count from dispatch. Waiting for a reply must never lengthen the visible interval.
  const now = Date.now();
  idleUntil = Math.min(sent, now) + Math.floor(seconds * 1000);
  const wait = idleUntil - now;
  if (wait <= 0) {
    clearSharedWarn();
    document.documentElement.hidden = true;
  } else {
    updateSharedWarn();
  }
  idleTimer = setTimeout(verifySharedScreen, wait <= 0 ? 100 : wait);
  return wait > 0;
}

async function verifySharedScreen() {
  if (closingSession || switchingStaff) return;
  // Hide before asking. A suspended tab, a restored page or an offline browser must not
  // display the previous member's last frame while waiting for confirmation.
  document.documentElement.hidden = true;
  const check = checkResidentSession({fresh: true});
  const revision = sessionRevision;
  // A newer check may already have finished and cleared checkingSession.
  if (await check || revision !== sessionRevision || closingSession || switchingStaff) return;
  if (sessionUnreachable) {
    // An update restart or a dropped network is not a sign-out. Keep the screen hidden and ask again;
    // the unlock value is erased only when the server answers that this login has ended.
    if (!waitingTitle) {waitingTitle = document.title; document.title = "接続を待っています | ケアボード";}
    clearTimeout(idleTimer);
    idleTimer = setTimeout(verifySharedScreen, sharedRetryMs);
    return;
  }
  releaseSharedBrowser();
  closeResidentScreen();
}
const sharedRetryMs = 5000;

function watchSharedPC(sent) {
  armSharedClock(hc.device.idle_seconds, sent);
  if (closingSession) return;
  let recent = 0, lastInput = 0, inFlight = false;
  async function renew() {
    renewTimer = null;
    if (document.hidden || document.documentElement.hidden || switchingStaff || closingSession || lastInput <= recent) return;
    const now = Date.now();
    if (now >= idleUntil) return verifySharedScreen();
    // Coalesce input for ten seconds unless the current session would expire first.
    const wait = recent + 10000 - now;
    if (wait > 0 && idleUntil - now > 10000) {
      renewTimer = setTimeout(renew, wait);
      return;
    }
    inFlight = true;
    recent = now;
    try {
      const delay = Math.max(0, recent - lastInput);
      const reply = await csrfPost("api/hc/session.activity", {delay_ms: delay}, hc.csrf);
      if (!reply.ok || reply.unknown) return verifySharedScreen();
      if (!armSharedClock(reply.data.idle_seconds, recent)) return;
    } finally {inFlight = false;}
    // Only a newer trusted input can request another renewal. Keep its original timestamp.
    if (lastInput > recent) renew();
  }
  function activity(event) {
    if (!event.isTrusted || document.hidden || document.documentElement.hidden || switchingStaff || closingSession) return;
    if (Date.now() >= idleUntil) return verifySharedScreen();
    lastInput = Date.now();
    if (!inFlight && !renewTimer) renew();
  }
  for (const name of ["pointerdown", "keydown", "wheel", "input", "click"]) {
    document.addEventListener(name, activity, {capture: true, passive: true});
  }
  const hide = () => {
    clearSharedWarn();
    document.documentElement.hidden = true;
    lastInput = 0;
    clearTimeout(renewTimer);
    renewTimer = null;
  };
  window.addEventListener("pagehide", hide);
  window.addEventListener("focus", () => {
    if (!sessionChannel || Date.now() >= idleUntil) verifySharedScreen();
  });
  document.addEventListener("visibilitychange", () => document.hidden ? hide() : verifySharedScreen());
  if (document.hidden) hide();
}
