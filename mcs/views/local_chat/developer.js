"use strict";
const byId = id => document.getElementById(id);
const PROBLEMS = {
  developer_not_registered: "このTailscaleアカウントは開発者として登録されていません。ケアボードを動かしているMacで登録してください。",
  enrollment_invalid: "この登録コードは使えません。Macの端末で新しいコードを発行してください。",
  enrollment_expired: "登録コードの期限（30分）が過ぎました。Macの端末で新しいコードを発行してください。",
  enrollment_login_mismatch: "別のTailscaleアカウント用の登録コードです。接続中のアカウントを確認してください。",
  device_not_approved: "この端末は共用か、承認を取り消した端末です。ご自分の端末で開いてください。",
};
let csrf = "";

function problem(text) {
  byId("problem").textContent = text;
  byId("problem").hidden = !text;
  if (text) byId("problem").focus();
}

async function call(path, body) {
  const options = {method: body ? "POST" : "GET", mode: "cors", redirect: "error", credentials: "same-origin",
    cache: "no-store", referrerPolicy: "no-referrer", signal: AbortSignal.timeout(30000)};
  if (body) {
    options.headers = {"Content-Type": "application/json", ...(csrf ? {"X-MCS-CSRF": csrf} : {})};
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(Error("refused"), {code: data.error});
  return data;
}

const explain = error => PROBLEMS[error.code] || "確認できませんでした。Tailscaleの接続を確かめて、画面を開き直してください。";

function show(session) {
  csrf = session.csrf || "";
  byId("notice").hidden = true;
  byId("enroll").hidden = session.signed_in || session.staff;
  byId("work").hidden = !session.signed_in;
  if (session.signed_in) {
    byId("version").textContent = session.version || "版の名前を確認できません";
    byId("who").textContent = `ログイン中: ${session.login}`;
    byId("signout").hidden = session.staff;
  } else if (session.staff) {
    problem("職員として登録済みです。先にケアボードへログインしてから、この画面を開き直してください。");
  } else {
    byId("token").focus();
  }
}

const load = async () => show(await call("api/developer/session"));

async function act(button, work) {
  button.disabled = true;
  problem("");
  try {
    await work();
  } catch (error) {
    byId("notice").hidden = true;
    problem(explain(error));
  } finally {
    button.disabled = false;
  }
}

byId("form").addEventListener("submit", event => {
  event.preventDefault();
  act(byId("submit"), async () => {
    const value = byId("token").value.trim();
    await call("api/developer/enroll", {token: /#t=([A-Za-z0-9_-]+)$/.exec(value)?.[1] || value});
    byId("token").value = "";
    await load();
  });
});
byId("signout").addEventListener("click", () => act(byId("signout"), async () => {
  await call("api/developer/signout", {});
  await load();
}));

const linked = /^#t=([A-Za-z0-9_-]+)$/.exec(location.hash)?.[1];
if (location.hash) history.replaceState(null, "", location.pathname);
if (linked) byId("token").value = linked;
act(byId("submit"), load);
