"use strict";
// An authenticated screen belongs to one staff member. Only the server can change that binding.
let sessionChannel = null;
// Where an expired login comes back to after the next sign-in. The position rides in the sign-in page's own
// fragment (never browser storage, never sent to the server) and keeps only the screen keys of the address:
// IDs and fixed words, never free text or a name. enroll.html checks them again, opens the address only for the
// same staff member, and the screen then reads through the server's scope checks as usual.
const RETURN_ID = /^[1-9]\d{0,15}$/;
const RETURN_RULES = {screen: /^[a-z][a-z0-9_.-]{0,39}$/, view: /^(?:mcs|register|unified)$/,
  scope: /^(?:all|mine|home|(?:facility|unit):[1-9]\d{0,15})$/, patient: RETURN_ID, id: RETURN_ID, project: RETURN_ID,
  section: /^[a-z][a-z0-9_-]{0,39}$/, filter: /^(?:waiting|mine|unlinked|summary_missing|summary_stale)$/,
  date: /^\d{4}-\d{2}-\d{2}$/, cols: /^[1-9]\d{0,15}(?:,[1-9]\d{0,15}){0,19}$/};
function returnPosition(hash) {
  if (/^#item=[0-9a-f]{32}$/.test(hash)) return hash;
  const kept = new URLSearchParams();
  for (const [key, value] of new URLSearchParams(String(hash || "").slice(1))) {
    if (Object.hasOwn(RETURN_RULES, key) && !kept.has(key) && RETURN_RULES[key].test(value)) kept.set(key, value);
  }
  const text = kept.toString();
  return text && text.length < 512 ? "#" + text : "";
}
// "./enroll#expired" plus "&back=<position>&staff=<id>" when this screen has a position to come back to.
function enrollAddress(word) {
  const back = returnPosition(location.hash || ""), staff = hc.user?.staff_id;
  return `./enroll#${word}` + (back && Number.isSafeInteger(staff) ? `&back=${encodeURIComponent(back)}&staff=${staff}` : "");
}
function closeResidentScreen(reason = "expired") {
  if (!hc.resident || closingSession) return;
  closingSession = true;
  // Even with an unsaved editor, a revoked screen must not stay visible behind
  // a leave-page prompt or be printable while the registration page loads.
  document.documentElement.hidden = true;
  if (typeof checkCareSearchScope === "function") checkCareSearchScope();
  if (typeof collabState !== "undefined") collabState.pendingReplies.clear();
  hideConnectionWait();
  document.title = "職員認証 | まちそい";
  // Read before the address is cleared below. A sign-out or a change of staff starts from the first screen,
  // and so does an expired one whose position cannot be read.
  let ended = reason === "signed-out" ? "./enroll#signed-out" : "";
  if (reason === "expired") try {ended = enrollAddress("expired");} catch { /* The first screen. */ }
  window.removeEventListener("beforeunload", guardPageLeave);
  if (isSharedPC()) {
    stopSharedClock();
    // Invalidate the old document even if navigation is delayed or this becomes a back/forward entry.
    history.replaceState(null, "", "./");
    document.body.replaceChildren();
    if (reason === "signed-out" && !switchingStaff) releaseSharedBrowser();
    location.replace(ended || "./enroll#expired");
    return;
  }
  if (reason === "changed") {
    // A fragment-only navigation can leave this document in place. Discard the old patient route.
    history.replaceState(null, "", "./");
    location.reload();
    return;
  }
  if (reason === "signed-out") sessionChannel?.postMessage("signout");
  location.replace(ended || "./enroll#expired");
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
// Keep only the comparison fields for this login. A background session read
// between the receipt and publication must not restore the old send buttons.
const stampOperatorChanges = new WeakMap();
// Both the receipt and publication can lag behind a settings request. Keep
// only the closed settings, receipt identifiers, in-flight receipt read and
// fixed refusal codes for this login. Never store a form, free text or token.
const installAccessChanges = new WeakMap();
function installAccessState() {
  const entry = installAccessChanges.get(hc.user);
  return entry?.login === hc.login ? entry : undefined;
}
function pendingInstallAccess() {
  const switches = installAccessState()?.switches;
  return switches?.size ? switches : undefined;
}
function sessionStampPermission(value) {
  if (pendingInstallAccess()?.has("stamps.enabled")) return null;
  const change = stampOperatorChanges.get(hc.user);
  return value === true && change && !change.allowed && change.staff_id === hc.user.staff_id ? null : value;
}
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
          hideConnectionWait();
          document.documentElement.hidden = false;
          // armSharedClock ran while the screen was still hidden, so its warning update was
          // cancelled by the hidden guard. Re-arm it now that the screen is visible again.
          updateSharedWarn();
          if (waitingTitle) {document.title = waitingTitle; waitingTitle = "";}
        }
      }
      const stamps = sessionStampPermission(session.stamps);
      if (hc.stamps !== stamps) {
        hc.stamps = stamps;
        syncStampControls(document);
      }
      if (typeof session.summary === "boolean") {
        hcNav.syncSummaryAvailability(pendingInstallAccess()?.has("periodic_summary.enabled") ? null : session.summary);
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
// Only an explicit “ログアウト” submits a write. A lost response offers a session check first.
function reviewSignOut(step) {
  const check = step === "check";
  const title = check ? "ログアウトできたか分かりません" : step === "retry" ? "ログアウトしていません" : "このブラウザからログアウトしますか";
  const description = check ? "接続を確かめてから、ログイン状態を確認してください。確認だけではログアウトしません。" :
    (hasEditors(document.body) ? "保存していない入力は失われます。" : "") +
    "このブラウザのほかのタブもログアウトします。ほかの端末では引き続き使えます。" +
    (hc.device ? "次回はパスキーか新しい登録コードでログインしてください。" : "再登録には新しいコードが必要です。");
  return reviewAction({title, fields: [["利用中の職員", hc.user.name], ["対象", "このブラウザのみ"]],
    description, accept: check ? "状態を確認" : "ログアウト"});
}
async function signOut(event) {
  if (isSharedPC()) return switchStaff();
  const button = event.currentTarget || event.target;
  if (button.disabled || !hc.user) return;
  const restore = button.closest(".hc-account, .viewer-account")?.querySelector("summary") || button;
  let step = "confirm";
  while (!closingSession) {
    restore.focus({preventScroll: true});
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
  const login = $("account-login");
  if (!login) return;
  login.hidden = isSharedPC();
  login.replaceChildren(icon("user"), el("span", "ログイン設定"));
  login.title = "パスキー・端末の追加・ログアウト";
  login.onclick = () => {
    const account = $("hc-account");
    if (account) account.open = false;
    return showDeviceGuide(hc.user, {personal: hc.personalViewer, manage: hc.staffAdmin, settings: true});
  };
  if (typeof updateAccountMenu === "function") updateAccountMenu();
}

const SHARED_WARN_MS = 30000;
// The countdown is for the eye only. A screen reader hears the warning twice per idle period: at 30 and at 10 seconds.
const SHARED_WARN_SPOKEN = [[10000, "あと10秒で画面をロックします。続けるには画面に触れてください。"],
  [SHARED_WARN_MS, "操作がないため、まもなく画面をロックします。続けるには画面に触れてください。"]];
let idleTimer, renewTimer, warnTimer, warnBanner = null, switchingStaff = false, idleUntil = 0, waitingTitle = "";
let warnSpoken = {until: 0, at: Infinity}, warnCount = null, warnVoice = null;
function clearSharedWarn() {
  clearTimeout(warnTimer);
  warnTimer = null;
  if (warnBanner) {
    warnBanner.hidden = true;
    warnVoice.textContent = "";
  }
}
function ensureSharedWarnBanner() {
  if (!warnBanner || !warnBanner.isConnected) {
    warnCount = el("strong", "", "shared-idle-count", {"aria-hidden": "true"});
    warnVoice = el("p", "", "sr-only", {role: "alert"});
    warnBanner = el("div", null, "shared-idle-warning", {hidden: true},
      el("p", "操作がないため、まもなく画面をロックします。続けるには画面に触れてください。"), warnCount, warnVoice);
    document.body.prepend(warnBanner);
  }
  return warnBanner;
}
function speakSharedWarn(remain) {
  if (warnSpoken.until !== idleUntil) warnSpoken = {until: idleUntil, at: Infinity};
  const due = SHARED_WARN_SPOKEN.find(([at]) => remain <= at);
  if (!due || due[0] >= warnSpoken.at) return;
  warnSpoken.at = due[0];
  warnVoice.textContent = due[1];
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
  warnCount.textContent = `あと${seconds}秒`;
  speakSharedWarn(remain);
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
  const session = hc.device.session;
  // Require a decision only if the operator would actually discard an edit.
  return leaveEditors(document.body, async () => {
    if (switchingStaff || closingSession) return;
    switchingStaff = true;
    stopSharedClock();
    hideConnectionWait();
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
  }, {locking: true, current: () => isSharedPC() && hc.device.session === session && !switchingStaff && !closingSession});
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

// While a shared PC waits for the server, the page still hides every patient element (body stays out of the
// rendering, dialogs and print included) and shows only this fixed note, placed outside body. style.css draws it;
// without the stylesheet the whole page simply stays hidden.
let connectionWait = null, connectionWaitLocked = null;
function showConnectionWait(locked = false) {
  const root = document.documentElement;
  if (!connectionWait || connectionWaitLocked !== locked) {
    connectionWait?.remove();
    connectionWait = el("div", null, "connection-wait", {role: "status"},
      el("p", locked
        ? "操作期限を過ぎたため画面をロックしました。接続が戻ったあと、もう一度ログインしてください。"
        : "サーバーとの接続を待っています。つながると自動で戻ります。"),
      el("p", "続かないときは事業所のネットワークを確認してください。"));
    connectionWaitLocked = locked;
  }
  if (connectionWait.parentNode !== root) root.append(connectionWait);
  root.classList.add("connection-waiting");
}
function hideConnectionWait() {
  document.documentElement.classList?.remove("connection-waiting");
  connectionWait?.remove();
  connectionWait = null;
  connectionWaitLocked = null;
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
    // An update restart or a dropped network is not a sign-out. A short interruption can recover, but the
    // shared-PC idle deadline is a local privacy boundary too: once it passes with no server answer, erase
    // this browser's unlock value and discard the previous member's rendered document.
    if (Date.now() >= idleUntil) {
      releaseSharedBrowser();
      clearSharedWarn();
      document.body.replaceChildren();
      if (!waitingTitle) {waitingTitle = document.title; document.title = "画面をロックしました | まちそい";}
      showConnectionWait(true);
    } else {
      if (!waitingTitle) {waitingTitle = document.title; document.title = "接続を待っています | まちそい";}
      showConnectionWait();
    }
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
if (typeof state !== "undefined") state.onCheckResidentSession = (...args) => checkResidentSession(...args);
