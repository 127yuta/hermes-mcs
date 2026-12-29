"use strict";
// Staff directory, first registration and administrator actions. The server checks permissions again on every write.
const STAFF_FORM = [
  ["name", "氏名（必須）"], ["kana", "フリガナ"], ["qualifications", "資格", "qualifications"],
  ["tailscale_login", "Tailscale のログイン名"], ["admin", "管理者（職員の登録・変更ができる）", "checkbox", false],
  ["active", "在籍（外すと退職扱い）", "checkbox", true]];

// Native selects can truncate the end of a long option even after the menu is opened.
function operatorLabel(person) {
  return hasSameStaffName(person) ? `職員ID ${person.staff_id}　${person.name}` : person.name;
}
function installStaff(rows) {
  hc.staff = rows;
  const select = $("hc-actor"); select.replaceChildren(el("option", "操作者を選択"));
  select.firstChild.value = "";
  for (const person of hc.staff.filter(s => s.active)) {
    select.append(el("option", operatorLabel(person), "", {value: String(person.staff_id)}));
  }
  if (hc.actor && hc.staff.some(s => s.staff_id === hc.actor && s.active)) select.value = String(hc.actor); else hc.actor = null;
  if (hc.resident) {
    // On the tailnet the signed-in staff member is verified by the server; the choice is shown, not made.
    hc.actor = hc.user?.staff_id ?? null; select.value = hc.actor == null ? "" : String(hc.actor); select.disabled = true;
  }
  // A signed-in operator can lose membership without changing their staff ID.
  for (const control of document.body.querySelectorAll(".actor-restricted")) control.refreshStaff?.();
  if (typeof updateAccountMenu === "function") updateAccountMenu();
}
const IDENTITY_KINDS = {slack_user: "Slack", discord_user: "Discord", lineworks_user: "LINE WORKS", mcs_sender: "MCS"};

const staffRef = person => ["職員", `${person.name}（職員ID ${person.staff_id}）`];
const staffQualifications = (codes, missing = "未登録") => (codes || []).map(qualificationLabel).join("・") || missing;
const staffCanManage = () => hc.staff.some(person => person.staff_id === hc.actor && person.active && person.admin);

function staffForm(person, refresh, first = false) {
  const self = person && person.staff_id === hc.actor;
  const spec = first ? STAFF_FORM.filter(([key]) => !["active", "admin"].includes(key)) : STAFF_FORM;
  const box = el("div", null, "staff-form");
  const fixed = first ? {admin: true, active: true} : {};
  if (first) {
    box.append(el("h2", "自分を職員として登録"), el("p", "最初の職員は在籍中の管理者になり、ほかの職員の登録や変更ができます。", "staff-explanation"));
    if (hc.resident && hc.login) fixed.tailscale_login = hc.login;
  } else if (self) {
    box.append(el("p", "自分の管理権限や在籍状態、登録済みのログイン名を変更するには、別の管理者に依頼してください。", "hc-quiet"));
  }
  const review = async (values, before, form) => {
    const invalid = ["name", "kana", "tailscale_login"].filter(key => input(key).checkValidity?.() === false ||
      key === "name" && !values.name.trim() || key === "tailscale_login" && staffLoginIssue(values.tailscale_login));
    if (invalid.length) throw Object.assign(new Error(HC_ERRORS.invalid_fields), {code: "invalid_fields", fields: invalid});
    const fields = before ? [staffRef(before)] : [];
    const changes = [];
    const controls = [];
    const login = values.tailscale_login.trim().toLowerCase();
    const previous = before?.tailscale_login || "";
    fields.push([before ? "保存後の氏名" : "氏名", values.name.trim()], ["フリガナ", values.kana.trim() || "未登録"],
      ["資格", staffQualifications(values.qualifications)], ["権限", values.admin ? "管理者" : "一般職員"],
      ["在籍", values.active ? "在籍中" : "退職扱い"], ["Tailscale", login || "未登録"]);
    if (first) changes.push("登録後は、この職員が操作者になります。");
    if (!first && Boolean(before?.admin) !== values.admin) changes.push(values.admin ?
      "職員の登録・変更と外部ID・当番の管理ができるようになります。" : "管理権限を外します。");
    if (before && previous !== login) fields.push(["変更前のログイン名", previous || "未登録"]);
    let endDutiesBox = null, endIdentitiesBox = null;
    if (before && before.active && !values.active) {
      changes.push("退職扱いになり、操作者の一覧から外れます。");
      const actor = hc.actor;
      const summary = await api("hc/staff-offboarding", {actor, staff_id: before.staff_id}).catch(() => null);
      if (hc.actor !== actor || !form.isConnected) return false;
      if (!summary) throw new Error("退職前の残存状況を取得できませんでした。もう一度「保存」を押して確認してください。");
      values.expected_offboarding = summary;
      const warns = [];
      if (summary.upcoming_visits > 0) warns.push(`今後の予定訪問 ${summary.upcoming_visits}件`);
      if (summary.open_tasks > 0) warns.push(`未完了タスク ${summary.open_tasks}件`);
      for (const work of summary.module_work_items || []) {
        if (work.open > 0) warns.push(`${work.label}の未完了作業 ${work.open}件`);
        if (work.unavailable > 0) warns.push(`${work.label}の担当変更ができない作業 ${work.unavailable}件（訪問の中止・種別変更）`);
        if (work.open || work.unavailable) changes.push(`${work.label}の作業は退職後も担当が変わりません。`);
      }
      if (summary.active_care_team > 0) warns.push(`担当中の患者 ${summary.active_care_team}件（先に引き継ぎが必要）`);
      if (summary.active_duties > 0) warns.push(`有効な当番 ${summary.active_duties}件`);
      if (summary.active_identities > 0) warns.push(`有効な外部ID ${summary.active_identities}件`);
      fields.push(["退職前の残存状況", warns.length ? warns.join(" ／ ") : "残存する予定・タスク・当番・外部IDはありません"]);
      if (warns.length) changes.push("残存する予定やタスクを確認してから退職処理を行ってください。");
      if (summary.active_duties > 0) {
        endDutiesBox = el("input", null, "", {type: "checkbox", checked: true});
        controls.push(el("label", null, "hc-check", endDutiesBox, el("span", `有効な当番（${summary.active_duties}件）を同時に終了する`)));
      }
      if (summary.active_identities > 0) {
        endIdentitiesBox = el("input", null, "", {type: "checkbox", checked: true});
        controls.push(el("label", null, "hc-check", endIdentitiesBox, el("span", `有効な外部ID（${summary.active_identities}件）を同時に終了する`)));
      }
    }
    if (before && !before.active && values.active) changes.push("在籍に戻ります。終了していない外部IDと当番は再び有効になります。終了済みのものは無効のままなので、必要なら改めて登録してください。");
    if (before && (!values.active || previous !== login)) changes.push("この職員の全端末がログアウトし、パスキーと未使用の登録コードも無効になります。");
    const ok = await reviewAction({title: first ? "最初の管理者を確認" : before ? "職員情報の変更を確認" : "登録する職員を確認",
      fields, controls, description: changes.join(""), accept: first ? "管理者として登録" : before ? "職員情報を保存" : "職員を登録"});
    if (!ok) return false;
    if (endDutiesBox) values.end_duties = Boolean(endDutiesBox.checked);
    if (endIdentitiesBox) values.end_identities = Boolean(endIdentitiesBox.checked);
    return true;
  };
  const form = recordForm("staff", spec, person, async saved => {
    if (first && hc.resident && !hc.user) {location.reload(); return;}
    if (first && !hc.actor) hc.actor = saved.staff_id;
    await refresh(saved);
  }, {fixed, review, createLabel: first ? "登録内容を確認" : "職員の登録を確認"});
  form.noValidate = true;
  const input = key => form.querySelector(`[name="${key}"]`);
  if (!person) box.focusEntry = () => input("name").focus();
  input("name").maxLength = 60; input("kana").maxLength = 60;
  input("name").required = true;
  const login = input("tailscale_login");
  for (const field of [login, input("admin"), input("active")]) field?.setAttribute("data-no-draft", "");
  login.maxLength = 254; login.minLength = 3; login.autocapitalize = "none"; login.spellcheck = false;
  if (self) {
    input("admin").disabled = input("active").disabled = true;
    login.readOnly = Boolean(person.tailscale_login);
  }
  if (fixed.tailscale_login) {login.value = fixed.tailscale_login; login.readOnly = true;}
  if (!login.readOnly) {
    const hint = el("small", "職員を識別するログイン名です。後から登録できます。入力する場合は空白を入れずに3〜254文字にしてください。",
      "", {id: `${login.id}-hint`});
    login.setAttribute("aria-describedby", hint.id);
    login.closest(".hc-field").append(hint);
  }
  box.append(form);
  return box;
}

function showStaff(initialView = "staff", revealId = null) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  const first = !hc.staff.length;
  shell.heading(first ? "職員の初回登録" : "職員", first ? "事業所の管理者を登録します" : "職員の資格・権限・当番・関係機関");
  const root = el("section", null, "staff-directory");
  const directory = {query: "", status: "all", view: "staff", organizations: {}};
  if (initialView === "organizations") directory.organizations.revealId = revealId;
  else if (revealId) hc.openStaffId = directory.revealId = revealId;
  let request = 0;
  const refresh = async (id, task = "profile") => {
    const turn = ++request;
    const reload = () => refresh(id, task);
    if (!current() || preserveEditors(hc.page, reload, "職員の一覧")) return;
    let rows;
    try {
      rows = (await api("hc/staff"))?.items;
      if (!Array.isArray(rows)) throw new Error("職員一覧の応答を読み取れませんでした。");
    } catch (error) {
      if (current() && turn === request && directory.view === "staff" && !preserveEditors(hc.page, reload, "職員の一覧")) {
        const problem = readProblem("最新の職員一覧を取得できませんでした。もう一度読み込んでから操作してください。", error, reload);
        problem.tabIndex = -1; root.replaceChildren(problem); problem.focus();
      }
      return;
    }
    if (!current() || turn !== request) return;
    // Keep the next visit to the directory fresh without taking over another tab.
    if (directory.view === "staff" && preserveEditors(hc.page, reload, "職員の一覧")) return;
    installStaff(rows);
    if (directory.view !== "staff") return;
    const searching = root.querySelector(".staff-tools")?.querySelector("input") === document.activeElement;
    const restore = document.activeElement === document.body || root.contains(document.activeElement);
    hc.openStaffId = id;
    directory.revealId = id;
    if (first) showStaff();
    else renderStaffWorkspace(root, "staff", task, refresh, current, directory);
    if (searching) hc.page.querySelector(".staff-tools input")?.focus({preventScroll: true});
    else if (restore) {
      const heading = hc.page.querySelector(".staff-entry[open] > summary");
      heading?.focus({preventScroll: true}); heading?.scrollIntoView({block: "nearest"});
    }
  };
  if (first) root.append(staffForm(null, saved => refresh(saved.staff_id), true));
  else renderStaffWorkspace(root, initialView, "profile", refresh, current, directory);
  hcMain(officePage("staff", root));
  if (revealId && initialView === "staff") {
    const heading = root.querySelector(".staff-entry[open] > summary");
    heading?.focus({preventScroll: true});
    heading?.scrollIntoView({block: "center"});
  }
}

function renderStaffWorkspace(root, view, task, refresh, current, directory) {
  const manage = staffCanManage();
  const choices = [["staff", "職員一覧"], ["organizations", "関係機関"]];
  if (manage) choices.push(["audit", "監査ログ"]);
  const activeView = choices.some(([k]) => k === view) ? view : "staff";
  directory.view = activeView;
  const content = el("div", null, "staff-workspace-body", {id: "staff-workspace-body", role: "tabpanel"});
  const strip = tabs(choices, activeView, next => {
    if (next === activeView) return;
    leaveEditors(content, () => renderStaffWorkspace(root, next, "profile", refresh, current, directory));
  }, {label: "テナント管理の切替", controls: content.id});
  const restoreTabs = captureTabStripFocus(root);
  root.replaceChildren(strip, content);
  restoreTabs(strip);
  if (activeView === "organizations") {
    const reveal = directory.organizations.revealId;
    delete directory.organizations.revealId;
    renderOrganizationDirectory(content, current, directory.organizations, reveal, Boolean(reveal));
  } else if (activeView === "audit") {
    renderAuditLog(content, current);
  } else {
    renderStaffDirectory(content, task, refresh, directory);
  }
}

function renderStaffDirectory(root, task, refresh, directory) {
  const manage = staffCanManage();
  const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "氏名・フリガナ・職員ID",
    "aria-label": "職員を探す"});
  const status = pickList([["all", "全員"], ["active", "在籍中"], ["admin", "在籍中の管理者"], ["ended", "退職"]]);
  search.value = directory.query;
  status.value = directory.status; status.setAttribute("aria-label", "職員の絞り込み");
  const filters = boardTools("絞り込み", status);
  const tools = el("div", null, "staff-tools", search);
  root.replaceChildren(tools);
  if (manage) {
    const add = adder("＋ 職員を追加", () => staffForm(null, saved => refresh(saved.staff_id)));
    tools.append(add.button); root.append(add.area);
  } else {
    root.append(el("p", hc.actor ? "職員・外部ID・当番の変更は管理者が行えます。" :
      "職員を登録・変更するには、画面上部で操作者を選んでください。管理者だけが操作できます。", "hc-quiet"));
  }
  tools.append(filters);
  if (hc.resident && hc.user) {
    tools.append(deviceGuideButton(hc.user, manage),
      el("button", "ログアウト", "text-button", {type: "button", "aria-haspopup": "dialog", onclick: signOut}));
  }
  const list = el("div", null, "staff-rows");
  let reveal;
  const rows = hc.staff.map(person => {
    const opened = hc.openStaffId === person.staff_id;
    const card = staffEntry(person, manage, refresh, opened ? task : "");
    list.append(card);
    if (directory.revealId === person.staff_id) reveal = card;
    const matches = () => status.value === "all" || (status.value === "active" && person.active) ||
      (status.value === "admin" && person.active && person.admin) || (status.value === "ended" && !person.active);
    return {card, matches, key: directoryKey(`${person.name} ${person.kana || ""} ${person.staff_id}`)};
  });
  directory.revealId = null;
  const results = directoryResults(search, [[status, "all"]], rows, {label: "職員", unit: "人", reveal, sync() {
    directory.query = search.value;
    directory.status = status.value;
    setBoardToolsActive(filters, status.value !== "all");
  }});
  root.append(results, list);
}

function staffEntry(person, manage, refresh, initial) {
  const card = el("details", null, "card staff-entry");
  const name = el("span", null, "staff-name", el("strong", person.name), el("span", `職員ID ${person.staff_id}`, "hc-quiet"));
  if (person.kana) name.append(el("span", person.kana, "staff-kana"));
  const badges = el("span", null, "chips");
  if (hc.actor === person.staff_id) badges.append(chip("操作者", "info"));
  if (person.admin) badges.append(chip("管理者", "warn"));
  badges.append(person.active ? chip("在籍", "done") : chip("退職", "muted"));
  const summary = el("summary", null, "staff-heading", name, el("span", staffQualifications(person.qualifications, "資格未登録"), "staff-roles"), badges);
  const inner = el("div", null, "staff-inner");
  card.append(summary, inner);
  const mount = () => {
    if (inner.firstChild) return;
    const panels = new Map([
      ["profile", ["職員情報", reload => staffProfile(person, manage, reload)]],
      ["accounts", ["外部ID", reload => staffAssignments(person, manage, "identity", reload)]],
      ["duties", ["当番", reload => staffAssignments(person, manage, "duty", reload)]],
      ["availability", ["稼働予定", reload => staffAvailability(person, manage, reload)]],
    ]);
    if (manage || (hc.actor && person.staff_id === hc.actor)) {
      panels.set("sessions", ["ログイン・端末", reload => staffSessions(person, reload)]);
    }
    recordTasks(inner, staffRef(person)[1], "staff", panels, initial, key => refresh(person.staff_id, key));
  };
  card.ontoggle = () => {
    if (card.open) {hc.openStaffId = person.staff_id; mount();}
    else if (hc.openStaffId === person.staff_id) hc.openStaffId = null;
  };
  if (initial) {card.open = true; mount();}
  return card;
}

function staffProfile(person, manage, reload) {
  const profile = el("div", null, "staff-profile");
  if (person.tailscale_login === undefined) {
    profile.append(el("p", "ログイン名は本人と管理者だけが確認できます。", "hc-quiet"));
  } else {
    profile.append(el("p", `Tailscale のログイン名　${person.tailscale_login || "未登録"}`));
  }
  if (manage) {
    const edit = adder("職員情報を編集", () => staffForm(person, reload));
    profile.append(edit.button, edit.area);
  }
  return profile;
}

function deviceGuideButton(person, manage) {
  const label = person.staff_id === hc.user.staff_id ? "自分の端末を追加" : "この職員の端末を追加";
  return el("button", label, "button", {type: "button", "aria-haspopup": "dialog",
    onclick: () => showDeviceGuide(person, {manage, personal: hc.personalViewer === true && person.staff_id === hc.user.staff_id})});
}

// The bookmark has no patient fragment or enrollment token. Credentials are only issued on the host Mac.
function deviceBookmark() {
  if (location.protocol !== "https:") return null;
  const address = location.origin + "/";
  const value = el("code", address, "", {dir: "ltr"});
  const copy = el("button", "アドレスをコピー", "button", {type: "button"});
  const message = el("p", "", "hc-quiet", {role: "status"});
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(address);
      message.textContent = "アドレスをコピーしました。";
    } catch {
      message.textContent = "コピーできませんでした。上のアドレスを選んでコピーしてください。";
    }
    message.scrollIntoView({block: "nearest"});
  };
  return el("section", null, "device-bookmark", el("h3", "この事業所のいつも開くアドレス"), value, copy, message);
}

function deviceCommand(command) {
  // Keep each flag together without inserting non-breaking spaces into a command someone will paste.
  return el("code", null, "device-command", command.split(" ").flatMap((word, i) => [i ? " " : "", el("span", word)]));
}

function deviceSteps(person, {personal = false, manage = false}) {
  const steps = el("ol");
  if (hc.device && !personal) {
    steps.append(el("li", "同じ事業所のTailscaleに接続します。管理者が事業所のMacで端末を承認します。"));
    if (manage && Number.isSafeInteger(person.staff_id) && person.staff_id > 0) {
      steps.append(el("li", "「端末名」をTailscaleの端末名に置き換え、用途に合う方だけを実行します。", "",
        el("strong", "共用PC"), deviceCommand("mcs setup remote-device --shared 端末名"),
        el("strong", "職員の個人端末（本人のTailscaleログイン名が必要）"), deviceCommand("mcs setup remote-device --personal 端末名")));
      steps.append(el("li", "本人がパスキーを初めて登録する場合は、指定端末の登録コードを発行し、本人だけに渡します。", "",
        deviceCommand(`mcs setup remote-enroll --staff-id ${person.staff_id} --device 端末名`)));
    } else {
      steps.append(el("li", "管理者に職員IDと端末名を伝え、必要に応じて初回登録コードを受け取ります。"));
    }
    steps.append(el("li", "いつも開くアドレスを開きます。共用PCではご自身のスマホかセキュリティキーで本人確認をしてください。"));
    return steps;
  }
  steps.append(el("li", personal ? "追加する端末で、事業所のMacと同じTailscaleアカウントに接続します。"
    : "追加する端末で、本人のTailscaleアカウントに接続します。"));
  if (personal) {
    steps.append(el("li", hc.device ? "初めて使う端末には、事業所のMacで登録コードを発行します。"
      : "事業所のMacのターミナルで、ブラウザごとにコードを発行します。", "",
      el("strong", "iPhoneでQRコードを読み取る"), deviceCommand("mcs setup remote-enroll --me --qr"),
      el("strong", "別のMacで登録リンクを開く"), deviceCommand("mcs setup remote-enroll --me")));
  } else if (manage && Number.isSafeInteger(person.staff_id) && person.staff_id > 0) {
    steps.append(el("li", "管理者が事業所のMacで登録リンクを発行し、本人だけに渡します。", "",
      deviceCommand(`mcs setup remote-enroll --staff-id ${person.staff_id}`)));
  } else {
    steps.append(el("li", "管理者に上の職員IDを伝え、追加するブラウザ用の登録リンクを受け取ります。"));
  }
  steps.append(el("li", "追加する端末で登録リンクを開きます。氏名は空欄のまま「登録して開く」を押してください。"));
  return steps;
}

function loginSettings(close) {
  const registered = hc.device.has_passkey;
  const passkey = el("button", registered ? "パスキーを追加" : "パスキーを登録", "button button-primary", {type: "button"});
  const exit = el("button", "ログアウト", "button", {type: "button", "aria-haspopup": "dialog"});
  passkey.onclick = () => {
    close();
    // The registration page brings this screen back afterwards (same member only).
    leaveEditors(document.body, () => location.assign(enrollAddress("passkey")));
  };
  exit.onclick = () => {
    close();
    signOut({currentTarget: $("account-logout")});
  };
  passkey.hidden = !hc.device.can_register;
  const advice = registered
    ? "パスキーは登録済みです。" + (hc.device.can_register ? "別の端末やセキュリティキーにも追加できます。" : "追加するには再ログインしてください。")
    : hc.device.can_register ? "パスキーを登録すると、次回から顔認証や指紋認証などでログインできます。"
    : "パスキーの初回登録には新しい登録コードが必要です。ログイン後30分以内にこの画面を開いてください。";
  return [el("p", advice), el("div", null, "session-actions", passkey, exit)];
}

function showDeviceGuide(person, options) {
  if (!hc.resident || !hc.user || !person) return;
  const settings = options.settings && hc.device?.mode === "personal" && person.staff_id === hc.user.staff_id;
  const title = el("h2", settings ? "ログイン設定" : "端末を追加する手順", "", {id: "device-guide-title", tabIndex: -1, autofocus: true});
  const close = el("button", "閉じる", "button", {type: "button"});
  const identity = el("p", staffRef(person)[1], "device-owner");
  const steps = deviceSteps(person, options);
  const head = el("div", null, "review-header device-head", title, close);
  const help = [steps, el("p", "登録コードは30分以内に1回だけ使えます。本人以外に渡さないでください。", "hc-quiet")];
  const instructions = el("div", null, "device-body", identity,
    settings ? loginSettings(() => dialog.close()) : null,
    settings ? el("details", null, "", el("summary", "別の端末を追加"), help) : help, deviceBookmark());
  if (hc.device && options.manage) {
    const admin = el("details", null, "", el("summary", "管理者向けの端末操作"));
    if (options.personal) admin.append(deviceSteps(person, {manage: true}));
    admin.append(el("p", "承認を解除するには、事業所のMacで端末IDを確認し、そのIDを指定します。下の「承認済み端末」にも端末IDを表示しています。", "",
      deviceCommand("mcs setup remote-device --list"), deviceCommand("mcs setup remote-device --revoke 端末ID")));
    instructions.append(admin);
  }
  const details = el("div", null, "review-details", {role: "region", "aria-label": "登録方法といつも開くアドレス"}, head, instructions);
  const dialog = el("dialog", null, "action-review device-guide", {"aria-labelledby": title.id}, details);
  close.onclick = () => dialog.close();
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  document.body.append(dialog);
  dialog.showModal();
  const observer = fitReview(details, head, instructions);
  dialog.onclose = () => {observer.disconnect(); dialog.remove();};
}

function staffSessions(person, reload) {
  const manage = staffCanManage() || (Boolean(hc.user) && !hc.staff.length);
  const wrap = el("div", null, "staff-sessions-panel");
  const end = recordActions("端末の管理", reload);
  const self = hc.user && person.staff_id === hc.user.staff_id;
  if (hc.user && manage && person.active !== false && (person.tailscale_login || hc.device || !hc.staff.length)) {
    const revoke = el("button", "全端末のログアウトを確認", "button", {type: "button"});
    if (self || !hc.personalViewer || hc.device) end.controls.append(deviceGuideButton(person, true));
    end.controls.append(
      el("p", "この職員の全端末をログアウトし、パスキーと未使用の登録コードを無効にします。端末を紛失したときなどに使います。"), revoke);
    revoke.onclick = () => end.submit({op: "session.revoke_staff", body: {staff_id: person.staff_id, expected_version: person.version},
      progress: "この職員の全端末をログアウトしています…",
      verify: data => Number.isSafeInteger(data.revoked) && data.revoked >= 0,
      failure: error => error.code === "outcome_unknown" ? "全端末をログアウトできたか確認できませんでした。最新の状態を確認してください。" : error.message,
      review: {title: "この職員の全端末をログアウトしますか", fields: [staffRef(person), ["Tailscale", person.tailscale_login || "個人のログイン名なし"],
        ["対象", self ? "このブラウザを含む全端末" : "この職員の全端末"]],
        description: "パスキーと未使用の登録コードも無効になります。再登録には新しいコードが必要です。" +
          (self ? "この操作で、いま使っている画面もログアウトします。" : ""), accept: "全端末をログアウト"},
      onResult: async data => {
        end.controls.disabled = true;
        if (self) {closeResidentScreen("signed-out"); return;}
        // session.revoke_staff ends every login of the member and disables passkeys and unused codes in one go.
        end.message.textContent = `${person.name}のログイン${data.revoked}件を終了し、パスキーと未使用の登録コードを無効にしました。`;
        end.message.focus();
        await loadSecurity();
      }});
    wrap.append(end.box);
  }
  const details = el("div", null, "staff-security-details", el("p", "端末・パスキー・ログイン中の端末を読み込んでいます…", "hc-quiet", {role: "status"}));
  wrap.append(details);
  async function loadSecurity() {
    const actorId = hc.actor || hc.user?.staff_id;
    if (!actorId) {
      details.replaceChildren(el("p", "操作者を選ぶと端末・パスキー・ログイン中の端末を確認できます。", "hc-quiet"));
      return;
    }
    const data = await api("hc/staff-security", {actor: actorId, staff_id: person.staff_id}).catch(() => null);
    if (!details.isConnected) return;
    if (!data || !Array.isArray(data.devices) || !Array.isArray(data.passkeys) || !Array.isArray(data.sessions)) {
      details.replaceChildren(readProblem("端末・パスキー・ログイン中の端末を読み込めませんでした。", null, loadSecurity));
      return;
    }
    const deviceBlock = el("section", null, "staff-security-section", el("h4", `承認済み端末（${data.devices.length}台）`));
    if (!data.devices.length) {
      deviceBlock.append(el("p", "承認済みの端末はありません。", "hc-quiet"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      // Devices unused the longest come first: they are the ones to review. Their ID is what
      // `mcs setup remote-device --revoke` takes on the office Mac.
      const unused = dev => dev.last_used_at ?? -Infinity;
      for (const dev of [...data.devices].sort((a, b) => unused(a) - unused(b))) {
        const modeLabel = dev.mode === "shared" ? "共用PC" : "個人端末";
        const lastUsed = dev.last_used_at ? fmt(dev.last_used_at) : "利用記録なし";
        const deviceId = String(dev.device_key || "").slice(0, 16);
        list.append(el("li", null, "",
          el("strong", dev.label || deviceId),
          chip(modeLabel, dev.mode === "shared" ? "warn" : "done"),
          el("span", `最終利用: ${lastUsed}`, "hc-quiet"),
          manage && deviceId ? el("span", null, "hc-quiet", "端末ID: ", el("code", deviceId, "", {dir: "ltr"})) : null));
      }
      deviceBlock.append(list);
    }

    const passkeyLimit = data.passkey_limit || 10;
    const passkeyBlock = el("section", null, "staff-security-section",
      el("h4", `登録済みパスキー（${data.passkeys.length} / ${passkeyLimit}件）`));
    if (!data.passkeys.length) {
      passkeyBlock.append(el("p", "登録済みのパスキーはありません。", "hc-quiet"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const pk of data.passkeys) {
        const name = pk.label || `パスキー #${pk.passkey_id}`;
        const item = el("li", null, "",
          el("strong", name),
          el("span", `登録: ${fmt(pk.created_at)} ／ 最終利用: ${pk.last_used_at ? fmt(pk.last_used_at) : "未使用"}`, "hc-quiet"));
        const act = recordActions("パスキーの失効", loadSecurity);
        const btn = el("button", "失効", "text-button", {type: "button", "aria-label": `${name}を失効`});
        btn.onclick = () => act.submit({
          op: "passkey.revoke",
          body: reason => ({id: pk.passkey_id, reason}),
          verify: res => res.revoked === true,
          review: {
            title: "このパスキーを失効しますか",
            fields: [staffRef(person), ["パスキー", name], ["登録日時", fmt(pk.created_at)],
              ["最終利用", pk.last_used_at ? fmt(pk.last_used_at) : "未使用"]],
            reason: {label: "失効の理由（必須）", limit: 200},
            description: "このパスキーが無効になり、このパスキーでログインしている端末もログアウトします。",
            accept: "パスキーを失効",
          },
          saved: `${name}を失効しました。`,
        });
        act.controls.append(btn);
        item.append(act.box);
        list.append(item);
      }
      passkeyBlock.append(list);
    }

    const sessionBlock = el("section", null, "staff-security-section",
      el("h4", `ログイン中の端末（${data.sessions.length}件）`));
    if (!data.sessions.length) {
      sessionBlock.append(el("p", "ログイン中の端末はありません。", "hc-quiet"));
    } else {
      const list = el("ul", null, "staff-assignments-list");
      for (const s of data.sessions) {
        const kindLabel = s.shared ? "共用PC" : "個人";
        const devName = s.device_label || s.tailscale_login || "端末名なし";
        // The server marks the login of the screen that asked; ending it closes this screen too.
        const here = s.current === true;
        const item = el("li", null, "",
          el("strong", `${devName}（${kindLabel}）${here ? "（この端末）" : ""}`),
          el("span", `ログイン: ${fmt(s.created_at)} ／ 最終利用: ${s.last_used_at ? fmt(s.last_used_at) : "記録なし"}`, "hc-quiet"));
        const act = recordActions("端末のログアウト", loadSecurity);
        const btn = el("button", "ログアウト", "text-button", {type: "button", "aria-label": `${devName}${here ? "（この端末）" : ""}をログアウト`});
        btn.onclick = () => act.submit({
          op: "session.revoke",
          body: reason => ({id: s.session_id, reason}),
          verify: res => res.revoked === true,
          review: {
            title: here ? "この端末をログアウトしますか" : "この端末のログインを終了しますか",
            fields: [staffRef(person), ["端末", here ? `${devName}（この端末）` : devName], ["種別", kindLabel], ["ログイン日時", fmt(s.created_at)]],
            reason: {label: "ログアウトの理由（必須）", limit: 200},
            description: "この端末のログインだけを終了します。パスキーは残ります。" +
              (here ? "この操作で、いま使っている画面もログアウトします。" : ""),
            accept: "ログアウト",
          },
          ...(here ? {onResult: () => closeResidentScreen("signed-out")} : {saved: "端末をログアウトしました。"}),
        });
        act.controls.append(btn);
        item.append(act.box);
        list.append(item);
      }
      sessionBlock.append(list);
    }

    details.replaceChildren(deviceBlock, passkeyBlock, sessionBlock);
  }
  loadSecurity();
  return wrap;
}

function dutyTime(minutes) {
  return [Math.floor(minutes / 60), minutes % 60].map(n => String(n).padStart(2, "0")).join(":");
}

function assignmentText(type, row) {
  if (type === "identity") return `${IDENTITY_KINDS[row.kind] || row.kind}　${row.external_id}`;
  return `毎日 ${dutyTime(row.start_min)}〜${row.start_min > row.end_min ? "翌日 " : ""}${dutyTime(row.end_min)}`;
}

function staffAssignments(person, manage, type, reload) {
  const identity = type === "identity";
  const name = identity ? "外部ID" : "当番";
  const active = ((identity ? person.identities : person.duties) || []).filter(row => !row.ended_at);
  const panel = el("section", null, "staff-assignments", el("p", identity ?
    "通知の操作やMCSの投稿と職員を結び付けます。本人のIDを確認してから登録してください。" :
    "毎日繰り返す当番の時間です。当番への通知は事業所の通知設定に従います。"));
  if (!person.active) panel.append(el("p", "退職扱いのため、この職員の外部IDと当番は無効です。", "state-note"));
  if (!active.length) panel.append(el("p", `登録されている${name}はありません。`, "state-note"));
  const list = el("ul", null, "staff-assignments-list");
  for (const row of active) {
    const text = assignmentText(type, row);
    const item = el("li", null, "", el("strong", text));
    if (manage) {
      const end = recordActions(`${name}の終了`, reload);
      const stop = el("button", `${name}を終了`, "text-button", {type: "button", "aria-label": `${name}を終了　${text}`});
      stop.onclick = () => end.submit({
        op: `${type}.end`, body: {id: identity ? row.identity_id : row.duty_id, expected_version: person.version},
        review: {title: `この${name}を終了しますか`, fields: [staffRef(person), [name, text]],
          description: identity ? "このIDと職員の対応を解除します。再び使うには、もう一度登録が必要です。" :
            "この時間帯の当番を今後すべて終了します。", accept: `${name}を終了`}, saved: `${name}を終了しました。`});
      end.controls.append(stop); item.append(end.box);
    }
    list.append(item);
  }
  if (active.length) panel.append(list);
  if (manage && person.active) {
    const add = adder(`＋ ${name}を追加`, () => staffAssignmentForm(person, type, reload));
    panel.append(add.button, add.area);
  }
  return panel;
}

function staffAssignmentForm(person, type, reload) {
  const identity = type === "identity";
  const name = identity ? "外部ID" : "当番";
  const form = el("form", null, "staff-assignment-form");
  const clearDraft = guardForm(form, name);
  if (!identity) bindEditorDraft(form, ["staffDuty", person.staff_id, person.version, "new"]);
  const problems = formProblems(form);
  const save = recordActions(`${name}の登録`, () => leaveEditors(form, reload));
  const valuesFor = identity ? identityFields(save.controls) : dutyFields(save.controls);
  // Changing either time, the service or the source can resolve the single cross-field error.
  form.addEventListener("change", problems.clear);
  save.controls.append(el("button", `${name}の登録を確認`, "button button-primary", {type: "submit"}));
  form.append(problems.summary, save.box);
  clearDraft();
  form.onsubmit = event => {
    event.preventDefault();
    problems.clear();
    const {values, problem} = valuesFor();
    if (problem) {problems.show([problem]); return;}
    save.submit({op: `${type}.create`, body: {values: {...values, staff_id: person.staff_id}, expected_version: person.version},
      review: {title: `登録する${name}を確認`, fields: [staffRef(person), [name, assignmentText(type, values)]],
        description: identity ? "この職員本人が使うIDであることを確認してください。" : "この時間帯を終了するまで、毎日繰り返します。",
        accept: `${name}を登録`}, clearDraft, saved: `${name}を登録しました。`});
  };
  return form;
}

function identityFields(controls) {
  const kind = pickList([["", "サービスを選択"], ...Object.entries(IDENTITY_KINDS)]);
  kind.required = true;
  const picker = pickList([["", "候補を読み込んでいます…"]]);
  picker.disabled = true;
  const notice = el("div", null, "staff-candidates", {role: "status"});
  const external = el("input", null, "", {required: true, type: "text", maxLength: 200, autocomplete: "off",
    spellcheck: false, autocapitalize: "off", disabled: true});
  const hint = el("small", "サービスを選んでください。");
  controls.append(el("label", "サービス（必須）", "hc-field", kind),
    el("label", "候補から選ぶ", "hc-field", picker), notice,
    el("label", "外部ID（必須）", "hc-field", external, hint));
  let candidates = null, previousKind = "";
  const drafts = new Map();
  const fill = () => {
    const linked = new Set(hc.staff.flatMap(person => (person.identities || [])
      .filter(row => row.kind === kind.value && !row.ended_at).map(row => row.external_id)));
    const rows = (candidates || []).filter(row => row.kind === kind.value && !linked.has(row.external_id));
    const empty = !candidates ? "候補を読み込めません" : kind.value ? "未登録の候補はありません" : "サービスを選択";
    picker.replaceChildren(el("option", rows.length ? "候補を選択" : empty, "", {value: ""}));
    for (const row of rows) {
      const source = row.sources?.includes("mcs_roster") ? "MCS名簿" : "通知操作";
      const text = [row.label, row.external_id, `（${source}）`].filter(Boolean).join("　");
      picker.append(el("option", text, "", {value: row.external_id}));
    }
    picker.disabled = !rows.length;
  };
  kind.onchange = () => {
    drafts.set(previousKind, external.value); previousKind = kind.value;
    external.value = drafts.get(kind.value) || "";
    external.disabled = !kind.value;
    hint.textContent = ({slack_user: "チームID:ユーザーID", discord_user: "ユーザーID", lineworks_user: "チームID:ユーザーID",
      mcs_sender: "送信者ID"})[kind.value] || "サービスを選んでください。";
    if (candidates) fill();
  };
  picker.onchange = () => {external.value = picker.value;};
  external.oninput = () => {picker.value = "";};
  const read = async () => {
    notice.replaceChildren();
    picker.disabled = true;
    picker.replaceChildren(el("option", "候補を読み込んでいます…", "", {value: ""}));
    try {
      const data = await api("hc/identity-candidates");
      if (!Array.isArray(data.items)) throw new Error();
      candidates = data.items; fill();
    } catch (error) {
      fill();
      notice.replaceChildren(readProblem("候補を取得できませんでした。本人のIDが分かる場合は手入力できます。", error, read));
    }
  };
  read();
  return () => {
    const externalID = external.value.trim();
    const scoped = ["slack_user", "lineworks_user"].includes(kind.value);
    if (!externalID || /[\u0000-\u001f]/.test(externalID) || (scoped && !/^[^:]+:[^:]+$/.test(externalID))) {
      return {problem: {input: external, text: `${hint.textContent} の形式で外部IDを入力してください。`}};
    }
    return {values: {kind: kind.value, external_id: externalID}};
  };
}

function dutyFields(controls) {
  const start = el("input", null, "", {type: "time", required: true});
  const end = el("input", null, "", {type: "time", required: true});
  const preview = el("p", null, "hc-quiet", {role: "status"});
  controls.append(el("div", null, "staff-duty", el("label", "開始（必須）", "hc-field", start),
    el("label", "終了（必須）", "hc-field", end)), preview);
  const minutes = input => {
    const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(input.value);
    return match ? Number(match[1]) * 60 + Number(match[2]) : null;
  };
  const collect = () => {
    const start_min = minutes(start), end_min = minutes(end);
    if (start_min == null || end_min == null) return {problem: {input: start_min == null ? start : end,
      text: "開始と終了を時刻で入力してください。"}};
    if (start_min === end_min) return {problem: {input: end, text: "終了は開始と違う時刻にしてください。"}};
    return {values: {start_min, end_min}};
  };
  start.oninput = end.oninput = () => {
    const {values, problem} = collect();
    preview.textContent = values ? assignmentText("duty", values) : problem.text;
  };
  preview.textContent = "終了が開始より早いときは、翌日までの当番になります。";
  return collect;
}

const AVAILABILITY_WEEKDAYS = [
  ["0", "月"], ["1", "火"], ["2", "水"], ["3", "木"], ["4", "金"], ["5", "土"], ["6", "日"],
];

function staffAvailability(person, manage, reload) {
  const panel = el("section", null, "staff-availability",
    el("p", "予定の確かめに使う稼働曜日・時間帯・1日の目安件数です（勤怠管理ではありません）。", "hc-quiet"));
  const body = el("div", null, "staff-availability-body", el("p", "稼働予定を読み込んでいます…", "hc-quiet", {role: "status"}));
  panel.append(body);
  const canEdit = Boolean(hc.actor && (manage || person.staff_id === hc.actor));

  async function load() {
    const data = await api("hc/availability").catch(() => null);
    if (!body.isConnected) return;
    if (!data || !data.items || typeof data.items !== "object") {
      body.replaceChildren(readProblem("稼働予定を読み込めませんでした。", null, load));
      return;
    }
    const stored = data.items[person.staff_id] || data.items[String(person.staff_id)] || {
      weekdays: "0,1,2,3,4", start_time: "09:00", end_time: "18:00", daily_target: 8, version: 0,
    };
    const activeDays = new Set(String(stored.weekdays || "").split(",").filter(Boolean));
    const form = el("form", null, "hc-form staff-availability-form");
    const clearDraft = guardForm(form, "稼働予定");
    if (canEdit) bindEditorDraft(form, ["staffAvailability", person.staff_id, person.version, stored.version ?? 0]);
    const problems = formProblems(form);
    const save = recordActions("稼働予定の保存", () => leaveEditors(form, reload));

    const daysBox = el("fieldset", null, "hc-group", el("legend", "稼働曜日（1日以上選択）"));
    const dayChecks = AVAILABILITY_WEEKDAYS.map(([code, label]) => {
      const box = el("input", null, "", {type: "checkbox", value: code, checked: activeDays.has(code), disabled: !canEdit});
      box.setAttribute("data-draft-choice", "");
      daysBox.append(el("label", null, "hc-check", box, el("span", label)));
      return {code, label, box};
    });
    const startInput = el("input", null, "", {type: "time", required: true, value: stored.start_time || "09:00", disabled: !canEdit});
    const endInput = el("input", null, "", {type: "time", required: true, value: stored.end_time || "18:00", disabled: !canEdit});
    const targetInput = el("input", null, "", {type: "number", required: true, min: 1, max: 40, step: 1,
      value: String(stored.daily_target ?? 8), disabled: !canEdit});

    save.controls.append(
      daysBox,
      el("div", null, "staff-duty",
        el("label", "開始時刻（必須）", "hc-field", startInput),
        el("label", "終了時刻（必須）", "hc-field", endInput)),
      el("label", "1日の目安件数（1〜40）", "hc-field", targetInput),
    );
    if (canEdit) {
      save.controls.append(el("button", "稼働予定の保存を確認", "button button-primary", {type: "submit"}));
    } else {
      save.controls.append(el("p", "稼働予定の変更は本人または管理者が行えます。", "hc-quiet"));
    }
    form.append(problems.summary, save.box);
    form.addEventListener("change", problems.clear);
    body.replaceChildren(form);
    clearDraft();

    form.onsubmit = event => {
      event.preventDefault();
      if (!canEdit) return;
      problems.clear();
      const chosen = dayChecks.filter(d => d.box.checked);
      if (!chosen.length) {
        problems.show([{input: dayChecks[0].box, text: "稼働曜日を1日以上選んでください。"}]);
        return;
      }
      const startTime = startInput.value, endTime = endInput.value;
      if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(startTime) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(endTime) || endTime <= startTime) {
        problems.show([{input: endInput, text: "終了時刻は開始時刻より後にしてください。"}]);
        return;
      }
      const dailyTarget = Number(targetInput.value);
      if (!Number.isInteger(dailyTarget) || dailyTarget < 1 || dailyTarget > 40) {
        problems.show([{input: targetInput, text: "1日の目安件数は1〜40の整数で入力してください。"}]);
        return;
      }
      const weekdays = chosen.map(d => d.code).join(",");
      const dayLabels = chosen.map(d => d.label).join("・");
      save.submit({
        op: "availability.update",
        body: {
          staff_id: person.staff_id,
          expected_version: stored.version ?? 0,
          values: {weekdays, start_time: startTime, end_time: endTime, daily_target: dailyTarget},
        },
        review: {
          title: "稼働予定の変更を確認",
          fields: [
            staffRef(person),
            ["稼働曜日", dayLabels],
            ["時間帯", `${startTime} 〜 ${endTime}`],
            ["1日の目安件数", `${dailyTarget}件`],
          ],
          description: "予定チェックの警告基準に反映されます。",
          accept: "稼働予定を保存",
        },
        clearDraft,
        saved: "稼働予定を保存しました。",
      });
    };
  }
  load();
  return panel;
}

function deviceModeLabel(mode) {
  return mode === "shared" ? "共用PC" : mode === "personal" ? "個人端末" : mode === "revoked" ? "承認解除" : "その他";
}

function csvSafeCell(value) {
  const raw = String(value ?? "");
  const safe = /^[=+\-@\t\r]/.test(raw) ? "'" + raw : raw;
  return '"' + safe.replaceAll('"', '""') + '"';
}

// What the device and output tabs record, in the words of the screen; an unknown value is not shown raw.
const AUDIT_SOURCES = {local: "事業所のMacで操作", enroll: "登録コードで登録", upgrade: "以前の方式から引継ぎ"};
const AUDIT_FIELDSETS = {standard: "基本", address: "住所あり", contact: "連絡先あり", document: "書面",
  patient: "患者向け", message: "連絡文", facility: "施設向け", organization: "関係機関向け"};
const AUDIT_FORMATS = {print: "印刷", csv: "CSV"};
const AUDIT_REPORTS = {"daily-visits": "その日の訪問の一覧",
  "schedule-patient": "訪問予定表", "schedule-facility": "訪問予定表",
  "schedule-organization": "訪問予定表", document: "文書", "contact-text": "相手に伝える文面"};
// A text to copy is recorded as print before the clipboard is used.
const AUDIT_COPIES = {"contact-text": rows => `文面: ${rows}行`};
function auditOutput(row) {
  const copy = AUDIT_COPIES[row.report] || hcAuditOutputs.copies[row.report];
  const contributed = hc.meta?.known_reports?.[row.report];
  // A report a module contributed is named by its declaration, and its items by their column names, even while disabled.
  return {title: AUDIT_REPORTS[row.report] || hcAuditOutputs.reports[row.report] || contributed?.label,
    format: copy ? "コピー用テキスト" : auditWord(AUDIT_FORMATS, row.format),
    fields: AUDIT_FIELDSETS[row.fieldset] || hcAuditOutputs.fieldsets[row.fieldset] || contributed?.fieldsets[row.fieldset]?.join("・") || "その他",
    count: copy ? copy(row.row_count) : `件数: ${row.row_count}件`};
}
const AUDIT_TABS = {audit: "監査イベント", output: "出力履歴", device: "端末イベント"};
const auditWord = (words, value) => words[value] || "その他";

function renderAuditLog(root, current) {
  if (!staffCanManage()) {
    root.replaceChildren(el("p", "監査ログは管理者だけが見られます。", "state-note"));
    return;
  }
  let activeTab = hc.officeWide ? "audit" : "device";
  let offset = 0, lastItems = [], lastKindOptions = [], loadSeq = 0, pinThrough = null, lastQuery = null;
  const limit = 50;
  const tabBar = el("div", null, "audit-tab-bar");
  const kindSelect = pickList([["", "すべての種別"]]);
  kindSelect.setAttribute("aria-label", "イベント種別");
  kindSelect.hidden = activeTab !== "audit";
  const staffSelect = pickList([["", "すべての操作者"], ...hc.staff.map(s => [String(s.staff_id), `${s.name}（ID ${s.staff_id}）`])]);
  staffSelect.setAttribute("aria-label", "操作者で絞り込み");
  const fromInput = el("input", null, "", {type: "date", id: "audit-from"});
  const toInput = el("input", null, "", {type: "date", id: "audit-to"});
  const dateProblem = el("p", "", "state-note", {id: "audit-range-problem", role: "alert", hidden: true});
  const applyBtn = el("button", "絞り込み", "button button-primary", {type: "submit"});
  const csvLabel = "表示中の記録をCSV出力";
  const csvBtn = el("button", csvLabel, "button", {type: "button", disabled: true});
  const filterForm = el("form", null, "staff-tools audit-filters", kindSelect, staffSelect,
    el("label", null, "", {htmlFor: fromInput.id}, "期間（開始）", fromInput),
    el("label", null, "", {htmlFor: toInput.id}, "期間（終了）", toInput), applyBtn, csvBtn, dateProblem);
  const status = el("p", "", "hc-quiet audit-results", {id: "audit-results", role: "status", tabIndex: -1});
  csvBtn.setAttribute("aria-describedby", status.id);
  const restoreBtn = el("button", "表示中の条件に戻す", "text-button", {type: "button", hidden: true});
  const tableWrap = el("div", null, "audit-log-list");
  const prevBtn = el("button", "前へ", "button", {type: "button", disabled: true});
  const nextBtn = el("button", "次へ", "button", {type: "button", disabled: true});
  const pager = el("div", null, "staff-tools", prevBtn, nextBtn);
  root.replaceChildren(tabBar, filterForm, status, restoreBtn, tableWrap, pager);

  function renderTabs() {
    if (!hc.officeWide) {
      tabBar.replaceChildren(el("h3", AUDIT_TABS.device),
        el("p", "監査イベントと出力履歴は、全患者を対象に起動したときに確認できます。", "hc-quiet"));
      return;
    }
    const strip = tabs(
      Object.entries(AUDIT_TABS),
      activeTab,
      next => {
        if (next === activeTab) return;
        activeTab = next;
        pinThrough = null;
        offset = 0;
        kindSelect.hidden = activeTab !== "audit";
        renderTabs();
        load();
      },
      {label: "監査ログの種類"},
    );
    const restoreTabs = captureTabStripFocus(tabBar);
    tabBar.replaceChildren(strip);
    restoreTabs(strip);
  }

  // Both the screen and CSV describe the applied query, even while the form is being edited.
  function appliedConditions({tab, kind, staff, staffLabel, from, to}) {
    const period = `${from || "最初"}〜${to || "最新"}`;
    return [tab === "audit" ? `種別: ${kind || "すべて"}` : "", `操作者: ${staff ? staffLabel : "すべて"}`,
      `期間: ${period}`].filter(Boolean).join(" ／ ");
  }
  function exportCsv() {
    if (!lastItems.length || !lastQuery) return;
    const {tab, kind, staff, from, to, first} = lastQuery;
    let headers, rows;
    if (tab === "audit") {
      headers = ["日時", "種別", "種別コード", "操作者", "対象ID", "内容"];
      rows = lastItems.map(r => [fmt(r.at), r.kind_label, r.kind, r.actor, r.entity_id ?? "", r.summary || ""]);
    } else if (tab === "output") {
      headers = ["日時", "操作者", "帳票", "形式", "項目", "件数", "範囲"];
      rows = lastItems.map(r => {
        const item = auditOutput(r);
        // Unlike the screen, the file keeps the recorded name of a report that has no word above.
        return [fmt(r.at), r.actor, item.title || r.report, item.format, item.fields, r.row_count, r.scope_json];
      });
    } else {
      headers = ["日時", "端末名", "端末ID", "種別", "職員", "経路"];
      rows = lastItems.map(r => [fmt(r.at), r.device_label || "", String(r.device_key || "").slice(0, 16),
        deviceModeLabel(r.mode), r.staff_name || "", auditWord(AUDIT_SOURCES, r.source)]);
    }
    const head = [`${AUDIT_TABS[tab]}（表示中の${first}〜${first + lastItems.length - 1}件目） ／ ${appliedConditions(lastQuery)}`];
    const csv = "\uFEFF" + [head, headers, ...rows].map(row => row.map(csvSafeCell).join(",")).join("\r\n");
    const name = ["audit", tab, kind && kind.replace(/[^a-z0-9_.-]/gi, ""), staff && `staff${staff}`,
      `${from || "start"}_${to || siteToday()}`, `${first}-${first + lastItems.length - 1}`].filter(Boolean).join("-");
    downloadBlob(new Blob([csv], {type: "text/csv;charset=utf-8"}), `${name}.csv`);
  }
  csvBtn.onclick = exportCsv;

  // A page offset and its through boundary belong to the applied filters only.
  function filterChanges(query) {
    const fields = [[staffSelect, query.staff], [fromInput, query.from], [toInput, query.to]];
    if (activeTab === "audit") fields.unshift([kindSelect, query.kind]);
    return fields.filter(([input, value]) => input.value !== value || input.validity?.badInput);
  }
  function updatePager() {
    if (!lastQuery) return;
    const changed = filterChanges(lastQuery).length > 0;
    prevBtn.disabled = changed || offset <= 0;
    nextBtn.disabled = changed || !lastQuery.more;
    restoreBtn.hidden = !changed;
    if (lastItems.length) csvBtn.textContent = `${changed ? "変更前" : "表示中"}の${lastItems.length}件をCSV出力`;
    status.dataset.pending = String(changed);
    const filtered = lastQuery.kind || lastQuery.staff || lastQuery.from || lastQuery.to;
    const conditions = changed || filtered ? `\n${appliedConditions(lastQuery)}` : "";
    const prompt = changed ? "条件を変更しました。「絞り込み」で反映します。\n" : "";
    status.textContent = prompt + lastQuery.status + conditions;
  }

  // A browser can report an incomplete date as an empty value, including when switching tabs.
  function periodProblem() {
    const partial = [fromInput, toInput].find(input => input.validity?.badInput);
    const reversed = fromInput.value && toInput.value && fromInput.value > toInput.value;
    dateProblem.hidden = !partial && !reversed;
    dateProblem.textContent = partial ? "日付は年月日をすべて入力するか、欄を空にしてください。" :
      reversed ? "期間（開始）が期間（終了）より後の日付です。日付を確かめてください。" : "";
    for (const input of [fromInput, toInput]) {
      if (reversed || input.validity?.badInput) {input.setAttribute("aria-invalid", "true"); input.setAttribute("aria-describedby", dateProblem.id);}
      else {input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby");}
    }
    return partial || (reversed && fromInput);
  }
  filterForm.oninput = filterForm.onchange = () => {
    if (!dateProblem.hidden && !periodProblem()) status.textContent = "「絞り込み」で一覧を更新してください。";
    updatePager();
  };
  restoreBtn.onclick = () => {
    if (!lastQuery) return;
    const changes = filterChanges(lastQuery);
    for (const [input, value] of changes) input.value = value;
    updatePager();
    changes[0]?.[0].focus();
  };

  async function load(focusResults = false) {
    // Retire the previous page even when the next tab or filter cannot start a read.
    const request = ++loadSeq;
    lastItems = [];
    lastQuery = null;
    tableWrap.replaceChildren();
    status.textContent = "";
    delete status.dataset.pending;
    restoreBtn.hidden = true;
    csvBtn.textContent = csvLabel;
    csvBtn.disabled = prevBtn.disabled = nextBtn.disabled = true;
    const problem = periodProblem();
    if (problem) {problem.focus(); return;}
    status.textContent = "監査ログを読み込んでいます…";
    if (focusResults) status.focus({preventScroll: true});
    const params = {};
    if (hc.actor) params.actor = hc.actor;
    if (activeTab !== "audit") params.tab = activeTab;
    // The choice is the staff-facing name: every kind shown under it is read, and no internal code leaves the server.
    if (activeTab === "audit" && kindSelect.value) params.kind_label = kindSelect.value;
    if (staffSelect.value) params.staff = staffSelect.value;
    if (fromInput.value || toInput.value) params.range = `${fromInput.value || ""}..${toInput.value || ""}`;
    if (offset > 0) params.offset = offset;
    // The first page is still pinned when returning from page two. Only a new search or tab starts over.
    if (pinThrough) params.through = pinThrough;

    const query = {tab: activeTab, kind: params.kind_label || "",
      staff: params.staff || "", staffLabel: staffSelect.selectedOptions?.[0]?.textContent || params.staff || "",
      from: fromInput.value, to: toInput.value, first: offset + 1};
    const data = await api("hc/audit-log", params).catch(() => null);
    if (request !== loadSeq || !current() || !root.isConnected) return;
    if (!data || !Array.isArray(data.items)) {
      status.textContent = "";
      tableWrap.replaceChildren(readProblem("監査ログを読み込めませんでした。", null, () => {
        if (filterChanges(query).length) {offset = 0; pinThrough = null;}
        return load(true);
      }));
      if (document.activeElement === status) focusReadingStart(tableWrap.querySelector("button"), tableWrap);
      return;
    }
    if (offset === 0) pinThrough = data.through || null;
    if (activeTab === "audit" && Array.isArray(data.kinds) && (data.kinds.length !== lastKindOptions.length ||
        data.kinds.some((kind, i) => kind.label !== lastKindOptions[i].label))) {
      const prev = kindSelect.value;
      lastKindOptions = data.kinds;
      kindSelect.replaceChildren(new Option("すべての種別", ""),
        ...data.kinds.map(k => new Option(k.label, k.label)));
      kindSelect.value = prev;
    }
    lastItems = data.items;
    csvBtn.disabled = !lastItems.length;
    const message = lastItems.length
      ? `${offset + 1}〜${offset + lastItems.length}件を表示` + (data.more ? "（続きあり）" : "")
      : "該当する記録はありません。";
    lastQuery = {...query, more: data.more, status: message};
    updatePager();
    if (!lastItems.length) {
      if (document.activeElement === status) focusReadingStart(status, filterForm);
      return;
    }
    const list = el("ul", null, "staff-assignments-list audit-log-rows");
    for (const row of lastItems) {
      if (activeTab === "audit") {
        list.append(el("li", null, "audit-log-row",
          el("strong", `${fmt(row.at)}　${row.kind_label}`),
          el("span", `操作者: ${row.actor}` + (row.entity_id != null ? ` ／ 対象ID: ${row.entity_id}` : ""), "hc-quiet"),
          row.summary ? el("p", row.summary, "hc-quiet") : null));
      } else if (activeTab === "output") {
        const item = auditOutput(row);
        list.append(el("li", null, "audit-log-row",
          el("strong", `${fmt(row.at)}　${item.title || "帳票"}（${item.format}）`),
          el("span", `操作者: ${row.actor} ／ ${item.count} ／ 項目: ${item.fields}`, "hc-quiet")));
      } else {
        list.append(el("li", null, "audit-log-row",
          el("strong", `${fmt(row.at)}　${row.device_label || String(row.device_key || "").slice(0, 16)}（${deviceModeLabel(row.mode)}）`),
          el("span", `職員: ${row.staff_name || "なし"} ／ 経路: ${auditWord(AUDIT_SOURCES, row.source)}`, "hc-quiet")));
      }
    }
    tableWrap.replaceChildren(list);
    if (document.activeElement === status) focusReadingStart(status);
  }

  filterForm.onsubmit = event => {
    event.preventDefault();
    offset = 0;
    pinThrough = null;
    load(true);
  };
  prevBtn.onclick = () => {offset = Math.max(0, offset - limit); load(true);};
  nextBtn.onclick = () => {offset += limit; load(true);};
  renderTabs();
  load();
}
function localAIAllowed() {
  if (!hc.enabled || hc.readOnly || hc.localAI !== true) return false;
  // The resident bar is the verified session's administrator flag; the local workspace has no
  // session, so it applies the same bar to the acting staff member, exactly like staff management.
  return hc.resident ? hc.tenantAdmin === true : staffCanManage();
}
officeScreens.register("staff", {label: "職員", order: 10, show: ({organization, staff} = {}) =>
  organization || staff ? showStaff(organization ? "organizations" : "staff", organization || staff) : showStaff()});

function professionalDirectoryRows(rows, roster = false) {
  return rows.map(row => ({
    row, keys: [row.organization, row.name, row.profession].map(directoryKey),
    jobs: roster ? [row.profession] : row.profession.split(", ").filter(Boolean)
  }));
}

function professionalPage(matches, list, more, render, update) {
  list.replaceChildren();
  let shown = 0;
  function next() {
    const page = matches.slice(shown, shown + 40);
    let first;
    for (const {row} of page) {
      const item = render(row);
      first ||= item;
    }
    if (shown && first) {first.tabIndex = -1; first.focus();}
    shown += page.length;
    more.hidden = shown >= matches.length;
    update(shown);
  }
  more.onclick = next;
  next();
}

function renderProfessionalPosts(matches, entries, repeatedIds, list, more, count) {
  const people = new Set(matches.map(({row}) => row.sender_type + ":" + row.sender_id));
  const groups = new Map();
  professionalPage(matches, list, more, row => {
    if (!groups.has(row.organization)) {
      const rows = el("ul", null, "professional-list", {"aria-label": row.organization});
      groups.set(row.organization, rows);
      list.append(card(row.organization, [rows]));
    }
    const when = row.observed_at == null ? "投稿日時未取得" : "投稿 " + postTime(row.observed_at);
    const title = el("div", null, "professional-name", el("strong", row.name), chip(row.profession || "職種未取得"));
    const kind = repeatedIds.has(row.sender_id) ? "（種別 " + row.sender_type + "）" : "";
    const details = el("span", when + " ・ MCS送信者ID " + row.sender_id + kind, "hc-quiet");
    const item = el("li", null, "professional-entry", title, details);
    groups.get(row.organization).append(item);
    return item;
  }, shown => {
    count.textContent = matches.length ? `投稿者 ${people.size}人 ・ 所属 ${shown} / ${matches.length}件を表示` :
      entries.length ? "条件に一致するスタッフはいません。" : "この範囲の投稿で所属を確認できたスタッフはいません。";
  });
}

function renderMemberRoles(panel, data, matches) {
  const {complete, empty, unknown, stale, failed} = data.rooms;
  const summary = [];
  if (complete) summary.push(`取得済み ${complete}室`);
  if (empty) summary.push(`参加者0人 ${empty}室`);
  if (unknown) summary.push(`未取得 ${unknown}室`);
  if (stale) summary.push(`期限切れ ${stale}室`);
  if (failed) summary.push(`取得失敗 ${failed}室`);
  if (data.latest_date) summary.push("最終取得 " + data.latest_date);
  const list = el("ul", null, "professional-list", {"aria-label": "参加メンバーの事業所と職種"});
  const more = el("button", "職種の続きを表示", "text-button", {type: "button"});
  const count = el("p", null, "hc-quiet", {role: "status"});
  const status = el("p", summary.join(" ・ ") || "この範囲に対象の部屋はありません。", "hc-quiet");
  professionalPage(matches, list, more, row => {
    const item = el("li", null, "professional-entry professional-name",
      el("strong", row.organization || "事業所名未取得"), chip(row.profession || "職種未取得"));
    list.append(item);
    return item;
  }, shown => {
    count.textContent = matches.length ? `事業所と職種の組み合わせ ${shown} / ${matches.length}件` :
      data.items.length ? "条件に一致する事業所・職種はありません。" :
      complete ? "表示できる事業所・職種はありません。" :
      unknown ? "日次取得の設定と、前回の取得状況を確認してください。" : "";
  });
  panel.replaceChildren(card("参加メンバーの事業所・職種", [status, count, list, more]));
}

function teamOldestRoom(room) {
  if (!Number.isSafeInteger(room?.patient_id) || room.patient_id <= 0 || !scopeAllowsPatient(room.patient_id) ||
      !Number.isSafeInteger(room.project_id) || room.project_id <= 0 || !scopeAllowsProject(room.project_id)) return null;
  const identity = ledgerIdentity(room.patient_name, room.patient_id) + " ・ MCS ID " + room.project_id;
  if (room.last_complete_at === null) return ["未取得の部屋から1件", identity];
  if (!Number.isFinite(room.last_complete_at)) return null;
  return ["最終取得が最も古い部屋", identity + " ・ 最終取得 " + postTime(room.last_complete_at)];
}

function teamCoverage(metrics) {
  const rate = value => metrics.rooms ? `${(value * 100 / metrics.rooms).toFixed(1)}%（${value} / ${metrics.rooms}室）` : "対象なし";
  const seconds = n => !Number.isFinite(n) ? "記録なし" : n > 0 && n < 1 ? "1秒未満" : batchDuration(n * 1000, false);
  const roomCount = key => metrics[key] == null ?
    `確認分 ${metrics[key + "_known"]}室 ・ 判定できず ${metrics[key + "_unknown"]}室` : `${metrics[key]}室`;
  const box = el("details", null, "hc-details", el("summary", "名簿の取得状況（閲覧範囲全体）"),
    el("p", "取得率は名簿の全ページを取得できた部屋の割合です。比較を保留した部屋も含みます。失敗率は対象室のうち、直近の取得に失敗した部屋の割合です。", "hc-quiet"),
    kv([["紐付け済み", `${metrics.patients}人 ・ ${metrics.rooms}室`],
      ["24時間未満の取得率", rate(metrics.complete_24h)], ["48時間未満の取得率", rate(metrics.complete_48h)],
      ["直近の取得失敗率", rate(metrics.failed)],
      ["取得待ち", `${roomCount("waiting")}（前回の試行から24時間以上・未試行）`],
      teamOldestRoom(metrics.oldest) || ["取得を待つ部屋", metrics.rooms ? "特定できません" : "対象なし"],
      ["前回の全室一巡", metrics.sweep_seconds == null ? "時間を確認できません" : seconds(metrics.sweep_seconds)],
      ["直近の巡回から繰越", roomCount("carryover")],
      ["最新試行の時間差", seconds(metrics.attempt_span_seconds)],
      ["未取得・期限切れ", `未取得 ${metrics.unknown}室 ・ 期限切れ ${metrics.stale}室`],
      ["比較の状況", `比較済み ${metrics.compared}室 ・ 初回 ${metrics.baseline}室 ・ 保留 ${metrics.held}室`]]));
  bindDisclosureEscape(box);
  return box;
}

function teamDirectoryStatus(item) {
  if (item.historical) return "過去の記録";
  if (item.kind === "registered") return "登録済み";
  if (item.kind === "source") return "照合待ち";
  if (item.kind === "linked_source") return "照合済み";
  if (item.professional_id == null) return "未登録";
  if (item.review?.action === "hold") return "チームで保留";
  if (["keep", "add", "spelling"].includes(item.review?.action)) return "確認済み";
  return "未確認";
}

function teamDirectoryEntry(item, valid) {
  const person = ledgerIdentity(item.patient_name, item.patient_id);
  const status = teamDirectoryStatus(item);
  const title = el("div", null, "professional-name", el("strong", person), chip(status, item.pending ? "warn" : ""),
    item.deferred ? chip("後で確認") : null, el("span", "次回訪問 " + (item.next_visit ? longDay(item.next_visit) : "予定未確認")));
  const info = el("div", null, "professional-person", title);
  if (item.registered) info.append(el("div", "登録　" + professionalIdentity(item.registered)));
  if (item.historical) {
    if (!item.registered) info.append(el("div", "以前の名簿　" + professionalIdentity(item.after || item.before)));
    const when = item.observed_at == null ? "日時未取得" : postTime(item.observed_at);
    info.append(el("div", `名簿の最終取得 ${when} ・ 現在の情報は確認できません。`));
  } else if (item.kind !== "registered") {
    const source = item.source === "post" ? "投稿" : "名簿";
    const when = item.observed_at == null ? "日時未取得" : postTime(item.observed_at);
    info.append(el("div", `${professionalChangeTitle(item)}（${source} ${when} ・ MCS ID ${item.project_id}）`));
    if (item.source === "roster" && item.before) {
      const previous = item.kind === "missing" ? item.last_seen_at || item.previous_at : item.previous_at;
      info.append(el("div", (previous ? "前回 " + postTime(previous) : "前回") + "　" + professionalIdentity(item.before)));
    }
    if (item.after) info.append(el("div", source + "　" + professionalIdentity(item.after)));
    if (item.gap) info.append(el("div", "取得できなかった期間があります。", "hc-quiet"));
  }
  const itemNode = el("li", null, "professional-entry professional-tools", info);
  itemNode.append(el("button", "関係機関を開く", "text-button", {type: "button", "aria-label": person + "の関係機関を開く",
    onclick: () => {
      if (!itemNode.isConnected || !valid() || !scopeAllowsPatient(item.patient_id) || !scopeAllowsProject(item.project_id)) return;
      return openPatient(item.patient_id, {tab: "edit", section: "organizations"});
    }}));
  return itemNode;
}

// Open only on demand. Keep the server's cross-patient priority and discard the previous page on every read.
function teamDirectory(current, active) {
  const panel = el("div", null, "", {id: "team-directory", hidden: true});
  const toggle = el("button", "事業所別の連携先", "button",
    {type: "button", "aria-controls": panel.id, "aria-expanded": "false"});
  let timer, turn = 0;
  current.signal?.addEventListener("abort", () => clearTimeout(timer), {once: true});
  toggle.onclick = () => {
    if (!active()) return;
    panel.hidden = !panel.hidden;
    toggle.setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) return load("", 0);
    clearTimeout(timer);
    turn++;
    panel.replaceChildren();
  };
  async function load(organization, offset, previousRevision = null) {
    if (!active() || panel.hidden) return;
    const stamp = ++turn, start = Date.now(), limit = 100;
    const here = () => active() && stamp === turn && !panel.hidden;
    const restore = panel.contains(document.activeElement);
    clearTimeout(timer);
    panel.replaceChildren(el("p", "連携先を読み込んでいます…", "state-note is-loading", {role: "status"}));
    const params = scopeParams({organization, offset, limit});
    if (hc.actor != null) params.actor = hc.actor;
    const data = await api("hc/team", params, {signal: current.signal}).catch(() => null);
    if (!here()) return;
    const problem = (label, retry = () => load(organization, offset, previousRevision)) => {
      const focus = panel.contains(document.activeElement) || (restore && document.activeElement === document.body);
      panel.replaceChildren(readProblem(label, null, () => here() && retry()));
      if (focus) panel.querySelector("button")?.focus();
    };
    if (!Array.isArray(data?.items) || !Array.isArray(data.organizations) || data.offset !== offset ||
        data.limit !== limit || !Number.isSafeInteger(data.total) || data.total < 0 || data.more !== (offset + limit < data.total) ||
        data.items.length !== Math.min(limit, Math.max(0, data.total - offset)) ||
        !data.items.every(row => Number.isSafeInteger(row?.patient_id) && row.patient_id > 0 && scopeAllowsPatient(row.patient_id) &&
          Number.isSafeInteger(row.project_id) && row.project_id > 0 && scopeAllowsProject(row.project_id))) {
      return problem("連携先を取得できませんでした。");
    }
    const revision = data.page_revision;
    if ((offset || data.more) && (typeof revision !== "string" || !revision)) {
      return problem("一覧の更新状況を確認できません。先頭から更新してください。", () => load(organization, 0));
    }
    if (offset && revision !== previousRevision) {
      return problem("連携先の一覧が変わりました。先頭から更新してください。", () => load(organization, 0));
    }
    const until = Math.min(data.valid_until * 1000, start + data.valid_for_seconds * 1000);
    const expire = () => problem("連携先の表示期限が切れました。");
    const valid = () => {
      if (!here()) return false;
      if (Date.now() < until) return true;
      expire();
      return false;
    };
    if (!Number.isFinite(until) || until <= Date.now()) return expire();
    timer = setTimeout(() => {if (here()) expire();}, Math.ceil(until - Date.now()));
    const choices = new Set(data.organizations);
    if (organization) choices.add(organization);
    const select = pickList([["", "すべての事業所"], ...[...choices].map(name => [name, name])]);
    select.setAttribute("aria-label", "連携先の事業所で絞り込む");
    select.value = organization;
    select.onchange = () => valid() && load(select.value, 0);
    const metrics = (hc.resident ? hc.tenantAdmin === true : staffCanManage()) && data.metrics;
    const pending = metrics ? ` ・ 未確認 ${metrics.pending}件` : "";
    const count = data.items.length ? `${offset + 1}〜${offset + data.items.length} / ${data.total}件${pending}` :
      offset ? "このページには記録がありません。" : "この範囲に表示できる連携先の記録はありません。";
    const tools = el("div", null, "staff-tools", select);
    const page = (label, to) => el("button", label, "text-button", {type: "button", onclick: () => valid() && load(organization, to, revision)});
    if (offset) tools.append(page("前のページ", offset - limit));
    if (data.more) tools.append(page("次のページ", offset + limit));
    const list = el("ul", null, "professional-list", {"aria-label": "患者別の連携先"});
    for (const item of data.items) list.append(teamDirectoryEntry(item, valid));
    const nodes = [tools];
    if (data.items.length) nodes.push(el("p", "未確認を優先し、次回訪問日・登録した関係の順に表示。担当の変更は名簿だけでは分かりません。", "hc-quiet"));
    if (metrics) nodes.push(teamCoverage(metrics));
    panel.replaceChildren(card("患者別の連携先", [...nodes, list], {
      actions: [el("span", count, "hc-quiet", {role: "status"})],
    }));
    if (restore && document.activeElement === document.body) select.focus();
  }
  return {toggle, panel};
}

function displayProfessionalDirectory(root, data, current, active, retry) {
  const search = el("input", null, "", {type: "search", autocomplete: "off",
    placeholder: "事業所名・氏名・職種", "aria-label": "他職種を絞り込む"});
  const jobs = pickList([["", "すべての職種"]]);
  jobs.setAttribute("aria-label", "職種で絞り込む");
  const count = el("span", null, "hc-quiet", {role: "status"});
  const list = el("div", null, "staff-rows");
  const more = el("button", "続きを表示", "text-button", {type: "button"});
  const panel = el("div", null, "member-roles", {id: "member-roles", hidden: true});
  const toggle = el("button", "参加メンバーの職種", "button",
    {type: "button", "aria-controls": panel.id, "aria-expanded": "false"});
  const warning = el("p", "自事業所の職員と同じIDで、区別できない人は表示していません。", "hc-quiet");
  const entries = professionalDirectoryRows(data.items);
  const types = new Map(), repeatedIds = new Set();
  for (const {row} of entries) {
    if (types.has(row.sender_id) && types.get(row.sender_id) !== row.sender_type) repeatedIds.add(row.sender_id);
    types.set(row.sender_id, row.sender_type);
  }
  let roster = null, members = [], query = "", expires = Infinity, timer;
  current.signal?.addEventListener("abort", () => clearTimeout(timer), {once: true});
  const options = () => {
    const chosen = jobs.value;
    const titles = new Set([...entries, ...members].flatMap(item => item.jobs).filter(Boolean));
    const pairs = [...titles].sort((a, b) => a.localeCompare(b, "ja")).map(value => [value, value]);
    jobs.replaceChildren(...pickList([["", "すべての職種"], ...pairs]).children);
    jobs.value = titles.has(chosen) ? chosen : "";
    warning.hidden = !data.identity_uncertain && !roster?.identity_uncertain;
  };
  function expire() {
    if (!roster || Date.now() < expires) return false;
    clearTimeout(timer);
    roster = null;
    members = [];
    options();
    const moveFocus = !panel.hidden && panel.contains(document.activeElement);
    panel.replaceChildren(readProblem("表示の有効期限が切れました。", null, () => toggle.click()));
    if (moveFocus) panel.querySelector("button")?.focus();
    return true;
  }
  let postKey, postJob;
  const filter = () => {
    expire();
    const key = directoryKey(query);
    const matches = item => (!jobs.value || item.jobs.includes(jobs.value)) &&
      (!key || item.keys.some(value => value.includes(key)));
    if (postKey !== key || postJob !== jobs.value) {
      renderProfessionalPosts(entries.filter(matches), entries, repeatedIds, list, more, count);
      postKey = key;
      postJob = jobs.value;
    }
    if (roster && !panel.hidden) renderMemberRoles(panel, roster, members.filter(matches));
  };
  async function loadRoles() {
    if (!active()) return;
    panel.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    panel.replaceChildren(el("p", "保存済みの職種を読み込んでいます…", "hc-quiet", {role: "status"}));
    const started = Date.now();
    const result = await api("hc/professional-roles", scopeParams(), {signal: current.signal}).catch(() => null);
    if (!active()) return;
    if (!Array.isArray(result?.items) || !result.rooms) {
      panel.replaceChildren(readProblem("参加メンバーの職種を取得できませんでした。", null, () => toggle.click()));
      return;
    }
    const ttl = result.valid_for_seconds;
    expires = Number.isFinite(ttl) ? started + Math.max(0, ttl * 1000) : started;
    if (!result.rooms.complete && !result.rooms.empty) expires = Infinity;
    if (Number.isFinite(expires)) {
      const remaining = expires - Date.now();
      timer = setTimeout(() => {
        if (active() && roster === result) {expires = 0; filter();}
      }, Math.max(0, Math.ceil(remaining)));
    }
    roster = result;
    members = professionalDirectoryRows(result.items, true);
    options();
    filter();
  }
  bindReadButton(toggle, async () => {
    if (expire()) filter();
    if (!roster) return loadRoles();
    panel.hidden = !panel.hidden;
    toggle.setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) filter();
  }, active);
  bindDebouncedSearch(search, () => query, value => {query = value; filter();}, {delay: 0, enabled: active});
  jobs.onchange = filter;
  options();
  filter();
  const team = teamDirectory(current, active);
  root.replaceChildren(el("div", null, "staff-tools", search, jobs, toggle, team.toggle), team.panel, warning, panel,
    el("div", null, "professional-tools", el("h3", "投稿で確認したスタッフ"), count),
    el("p", "選択範囲の個人の部屋で、所属が分かる直近の投稿を表示します。自事業所と判別できた職員は除きます。", "hc-quiet"),
    list, more);
  if (retry && document.activeElement === document.body) search.focus();
}

async function showProfessionalDirectory() {
  const current = hcScreen(), inScope = careScopeGuard();
  closeDetail(); markPatient(null);
  shell.heading("他職種一覧", "MCSの事業所・スタッフ・職種を探す");
  const root = el("div", null, "professional-directory");
  hcMain(officePage("professionals", root));
  const active = () => current() && inScope() && root.isConnected;
  async function load(retry = false) {
    if (!active()) return;
    root.replaceChildren(el("p", "他職種一覧を読み込んでいます…", "state-note is-loading", {role: "status"}));
    const data = await api("hc/professional-directory", scopeParams(), {signal: current.signal}).catch(() => null);
    if (!active()) return;
    if (!Array.isArray(data?.items)) {
      root.replaceChildren(readProblem("他職種一覧を取得できませんでした。", null, () => load(true)));
      if (retry && document.activeElement === document.body) root.querySelector("button")?.focus();
      return;
    }
    displayProfessionalDirectory(root, data, current, active, retry);
  }
  await load();
}
officeScreens.register("professionals", {label: "他職種一覧", order: 15, show: showProfessionalDirectory,
  available: () => Boolean(hc.enabled && !hc.readOnly)});
hcNav.installStaff = (...args) => installStaff(...args);
hcNav.localAIAllowed = (...args) => localAIAllowed(...args);
hcNav.operatorLabel = (...args) => operatorLabel(...args);
hcNav.showDeviceGuide = (...args) => showDeviceGuide(...args);
