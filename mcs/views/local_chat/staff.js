"use strict";
// Staff directory, first registration and administrator actions. The server checks permissions again on every write.
const STAFF_FORM = [
  ["name", "氏名（必須）"], ["kana", "フリガナ"], ["qualifications", "資格", "qualifications"],
  ["tailscale_login", "Tailscale のログイン名"], ["admin", "管理者（職員の登録・変更ができる）", "checkbox", false],
  ["active", "在籍（外すと退職扱い）", "checkbox", true]];

async function loadStaff() {
  installStaff((await api("hc/staff")).items);
}

function installStaff(rows) {
  hc.staff = rows;
  const select = $("hc-actor"); select.replaceChildren(el("option", "操作者を選択"));
  select.firstChild.value = "";
  for (const person of hc.staff.filter(s => s.active)) {const option = el("option", staffOptionLabel(person)); option.value = String(person.staff_id); select.append(option);}
  if (hc.actor && hc.staff.some(s => s.staff_id === hc.actor && s.active)) select.value = String(hc.actor); else hc.actor = null;
  if (hc.resident) {
    // On the tailnet the signed-in staff member is verified by the server; the choice is shown, not made.
    hc.actor = hc.user?.staff_id ?? null; select.value = hc.actor == null ? "" : String(hc.actor); select.disabled = true;
  }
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
  const review = async (values, before) => {
    const fields = before ? [staffRef(before)] : [];
    const changes = [];
    const login = values.tailscale_login.trim().toLowerCase();
    const previous = before?.tailscale_login || "";
    fields.push([before ? "保存後の氏名" : "氏名", values.name], ["フリガナ", values.kana || "未登録"],
      ["資格", staffQualifications(values.qualifications)], ["権限", values.admin ? "管理者" : "一般職員"],
      ["在籍", values.active ? "在籍中" : "退職扱い"], ["Tailscale", login || "未登録"]);
    if (first) changes.push("登録後は、この職員が操作者になります。");
    if (!first && Boolean(before?.admin) !== values.admin) changes.push(values.admin ?
      "職員の登録・変更と外部ID・当番の管理ができるようになります。" : "管理権限を外します。");
    if (before && previous !== login) fields.push(["変更前のログイン名", previous || "未登録"]);
    if (before && before.active && !values.active) changes.push("退職扱いになり、操作者の一覧から外れます。");
    if (before && !before.active && values.active) changes.push("在籍に戻り、この職員に結び付いた外部IDと当番が再び有効になります。");
    if (before && (!values.active || previous !== login)) changes.push("この職員の全端末がサインアウトされ、パスキーと未使用の登録コードも無効になります。");
    return reviewAction({title: first ? "最初の管理者を確認" : before ? "職員情報の変更を確認" : "登録する職員を確認",
      fields, description: changes.join(""), accept: first ? "管理者として登録" : before ? "職員情報を保存" : "職員を登録"});
  };
  const form = recordForm("staff", spec, person, async saved => {
    if (first && hc.resident && !hc.user) {location.reload(); return;}
    if (first && !hc.actor) hc.actor = saved.staff_id;
    await refresh(saved);
  }, {fixed, review, createLabel: first ? "登録内容を確認" : "職員の登録を確認"});
  const input = key => form.querySelector(`[name="${key}"]`);
  input("name").maxLength = 60; input("kana").maxLength = 60;
  input("name").required = true;
  const login = input("tailscale_login");
  login.maxLength = 254; login.minLength = 3; login.autocapitalize = "none"; login.spellcheck = false;
  if (self) {
    input("admin").disabled = input("active").disabled = true;
    login.readOnly = Boolean(person.tailscale_login);
  }
  if (fixed.tailscale_login) {login.value = fixed.tailscale_login; login.readOnly = true;}
  if (!login.readOnly) login.closest(".hc-field").append(el("small", "ケアボードで職員を識別するログイン名です。後から登録できます。"));
  box.append(form);
  return box;
}

function showStaff() {
  const current = hcScreen(); closeDetail(); markPatient(null);
  const first = !hc.staff.length;
  shell.heading(first ? "職員の初回登録" : "職員", first ? "事業所の管理者を登録します" : "職員の資格・権限・当番");
  const root = el("section", null, "staff-directory");
  const refresh = async (id, task = "profile") => {
    const reload = () => refresh(id, task);
    if (!current() || preserveEditors(hc.page, reload, "職員の一覧")) return;
    let rows;
    try {rows = (await api("hc/staff")).items;}
    catch (error) {
      if (current() && !preserveEditors(hc.page, reload, "職員の一覧")) {
        const problem = readProblem("最新の職員一覧を取得できませんでした。もう一度読み込んでから操作してください。", error, reload);
        problem.tabIndex = -1; root.replaceChildren(problem); problem.focus();
      }
      return;
    }
    if (!current() || preserveEditors(hc.page, reload, "職員の一覧")) return;
    installStaff(rows);
    hc.openStaffId = id;
    if (first) return showStaff();
    renderStaffDirectory(root, task, refresh);
  };
  if (first) root.append(staffForm(null, saved => refresh(saved.staff_id), true));
  else renderStaffDirectory(root, "profile", refresh);
  hcMain(officePage("staff", root));
}

function renderStaffDirectory(root, task, refresh) {
  const manage = staffCanManage();
  const search = el("input", null, "", {type: "search", autocomplete: "off", placeholder: "氏名・フリガナ・職員ID",
    "aria-label": "職員を探す"});
  const status = pickList([["all", "全員"], ["active", "在籍中"], ["admin", "在籍中の管理者"], ["ended", "退職"]]);
  status.value = "all"; status.setAttribute("aria-label", "職員の絞り込み");
  const tools = el("div", null, "staff-tools", search, status);
  root.replaceChildren(tools);
  if (manage) {
    const add = adder("＋ 職員を追加", () => staffForm(null, saved => refresh(saved.staff_id)));
    tools.append(add.button); root.append(add.area);
  } else {
    root.append(el("p", hc.actor ? "職員・外部ID・当番の変更は管理者が行えます。" :
      "職員を登録・変更するには、画面上部で操作者を選んでください。管理者だけが操作できます。", "hc-quiet"));
  }
  if (hc.resident && hc.user) {
    tools.append(deviceGuideButton(hc.user, manage),
      el("button", "サインアウト", "text-button", {type: "button", "aria-haspopup": "dialog", onclick: signOut}));
  }
  const count = el("p", null, "hc-quiet", {role: "status"});
  const list = el("div", null, "staff-rows");
  const rows = hc.staff.map(person => {
    const opened = hc.openStaffId === person.staff_id;
    const card = staffEntry(person, manage, refresh, opened ? task : "");
    list.append(card);
    return {card, person, key: directoryKey(`${person.name} ${person.kana || ""} ${person.staff_id}`)};
  });
  root.append(count, list);
  const filter = () => {
    const key = directoryKey(search.value);
    let shown = 0, retained = 0;
    for (const row of rows) {
      const {person, card} = row;
      const statusOK = status.value === "all" || (status.value === "active" && person.active) ||
        (status.value === "admin" && person.active && person.admin) || (status.value === "ended" && !person.active);
      const match = statusOK && row.key.includes(key);
      card.hidden = !match && !hasEditors(card);
      if (!card.hidden) {shown++; if (!match) retained++;}
    }
    count.textContent = !shown ? "該当する職員はいません。氏名や絞り込みを確認してください。" :
      `${shown} / ${rows.length}人を表示` + (retained ? `（編集中の${retained}人を含む）` : "");
  };
  search.oninput = status.onchange = filter;
  filter();
  if (root.isConnected) {
    const heading = list.querySelector("details[open] > summary");
    heading?.focus({preventScroll: true}); heading?.scrollIntoView({block: "nearest"});
  }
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
    ]);
    if (hc.resident && hc.user && manage && person.active && (person.tailscale_login || hc.device)) {
      panels.set("sessions", ["端末", reload => staffSessions(person, reload)]);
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
  const profile = el("div", null, "staff-profile", el("p", `Tailscale のログイン名　${person.tailscale_login || "未登録"}`));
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
  const copy = el("button", "固定URLをコピー", "button", {type: "button"});
  const message = el("p", "", "hc-quiet", {role: "status"});
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(address);
      message.textContent = "固定URLをコピーしました。";
    } catch {
      message.textContent = "コピーできませんでした。上の固定URLを選んでコピーしてください。";
    }
    message.scrollIntoView({block: "nearest"});
  };
  return el("section", null, "device-bookmark", el("h3", "この事業所の固定URL"), value, copy, message);
}

function deviceCommand(command) {
  // Keep each flag together without inserting non-breaking spaces into a command someone will paste.
  return el("code", null, "device-command", command.split(" ").flatMap((word, i) => [i ? " " : "", el("span", word)]));
}

function deviceSteps(person, {personal = false, manage = false}) {
  const steps = el("ol");
  if (hc.device && !personal) {
    steps.append(el("li", "同じ事業所のTailscaleに接続します。管理者が配信元のMacで端末を承認します。"));
    if (manage && Number.isSafeInteger(person.staff_id) && person.staff_id > 0) {
      steps.append(el("li", "「端末名」をTailscaleの端末名に置き換え、用途に合う方だけを実行します。", "",
        el("strong", "共用PC"), deviceCommand("mcs setup remote-device --shared 端末名"),
        el("strong", "職員の個人端末（本人のTailscaleログイン名が必要）"), deviceCommand("mcs setup remote-device --personal 端末名")));
      steps.append(el("li", "本人がパスキーを初めて登録する場合は、指定端末の登録コードを発行し、本人だけに渡します。", "",
        deviceCommand(`mcs setup remote-enroll --staff-id ${person.staff_id} --device 端末名`)));
    } else {
      steps.append(el("li", "管理者に職員IDと端末名を伝え、必要に応じて初回登録コードを受け取ります。"));
    }
    steps.append(el("li", "固定URLを開きます。共用PCではご自身のスマホかセキュリティキーで本人確認をしてください。"));
    return steps;
  }
  steps.append(el("li", personal ? "追加する端末で、配信元のMacと同じTailscaleアカウントに接続します。"
    : "追加する端末で、本人のTailscaleアカウントに接続します。"));
  if (personal) {
    steps.append(el("li", hc.device ? "初めて使う端末には、配信元のMacで登録コードを発行します。"
      : "配信元のMacのターミナルで、ブラウザごとにコードを発行します。", "",
      el("strong", "iPhoneでQRコードを読み取る"), deviceCommand("mcs setup remote-enroll --me --qr"),
      el("strong", "別のMacで登録リンクを開く"), deviceCommand("mcs setup remote-enroll --me")));
  } else if (manage && Number.isSafeInteger(person.staff_id) && person.staff_id > 0) {
    steps.append(el("li", "管理者が配信元のMacで登録リンクを発行し、本人だけに渡します。", "",
      deviceCommand(`mcs setup remote-enroll --staff-id ${person.staff_id}`)));
  } else {
    steps.append(el("li", "管理者に上の職員IDを伝え、追加するブラウザ用の登録リンクを受け取ります。"));
  }
  steps.append(el("li", "追加する端末で登録リンクを開きます。氏名は空欄のまま「登録して開く」を押してください。"));
  return steps;
}

function loginSettings(close) {
  const registered = hc.device.has_passkey;
  const passkey = el("button", registered ? "パスキーを追加" : "パスキーを登録", "button primary", {type: "button"});
  const exit = el("button", "サインアウト", "button", {type: "button", "aria-haspopup": "dialog"});
  passkey.onclick = () => {
    close();
    leaveEditors(document.body, () => location.assign("./enroll#passkey"));
  };
  exit.onclick = () => {
    close();
    signOut({currentTarget: $("staff-session")});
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
    admin.append(el("p", "承認を解除するには、配信元のMacで端末IDを確認し、そのIDを指定します。", "",
      deviceCommand("mcs setup remote-device --list"), deviceCommand("mcs setup remote-device --revoke 端末ID")));
    instructions.append(admin);
  }
  const details = el("div", null, "review-details", {role: "region", "aria-label": "登録方法と固定URL"}, head, instructions);
  const dialog = el("dialog", null, "action-review device-guide", {"aria-labelledby": title.id}, details);
  close.onclick = () => dialog.close();
  dialog.onkeydown = event => {if (event.key === "Escape") event.stopPropagation();};
  document.body.append(dialog);
  dialog.showModal();
  const observer = fitReview(details, head, instructions);
  dialog.onclose = () => {observer.disconnect(); dialog.remove();};
}

function staffSessions(person, reload) {
  const end = recordActions("端末の管理", reload);
  const self = person.staff_id === hc.user.staff_id;
  const revoke = el("button", "全端末のサインアウトを確認", "button", {type: "button"});
  if (self || !hc.personalViewer || hc.device) end.controls.append(deviceGuideButton(person, true));
  end.controls.append(
    el("p", "この職員の全端末をサインアウトし、パスキーと未使用の登録コードを無効にします。端末を紛失したときなどに使います。"), revoke);
  revoke.onclick = () => end.submit({op: "session.revoke_staff", body: {staff_id: person.staff_id, expected_version: person.version},
    progress: "この職員のログインを終了しています…",
    verify: data => Number.isSafeInteger(data.revoked) && data.revoked >= 0,
    failure: error => error.code === "outcome_unknown" ? "全端末のサインアウトを確認できませんでした。最新の状態を確認してください。" : error.message,
    review: {title: "この職員の全端末をサインアウトしますか", fields: [staffRef(person), ["Tailscale", person.tailscale_login || "個人のログイン名なし"],
      ["対象", self ? "このブラウザを含む全端末" : "この職員の全端末"]],
      description: "パスキーと未使用の登録コードも無効になります。再登録には新しいコードが必要です。", accept: "全端末をサインアウト"},
    onResult: data => {
      end.controls.disabled = true;
      if (self) {closeResidentScreen("signed-out"); return;}
      end.message.textContent = `${person.name}のセッションを${data.revoked}件終了しました。`;
      end.message.focus();
    }});
  return end.box;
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
