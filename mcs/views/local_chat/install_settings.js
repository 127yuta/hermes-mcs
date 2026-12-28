"use strict";
// Administrative settings share the regular command inbox. Nothing on this
// screen stores drafts, secrets or installation arguments on the device.
const installTopics = {
  collection: "投稿・履歴", team: "参加メンバー", stamps: "スタンプ",
  notifications: "通知", periodic: "まとめ配信", local: "AI",
  ocr: "文字読み取り", extract: "情報抽出", signals: "要確認の候補", urgent: "緊急・依頼の再確認",
  semantic: "意味解析・費用", monitoring: "状態監視・バックアップ", maintenance: "更新・復旧", dictionary: "医薬品辞書",
  device: "配信元のMac",
};
const installDictionaryTitle = "投稿の薬剤名を照合（医薬品辞書）";
const installModes = {on: "照合する", reference: "参照のみ", off: "使わない", invalid: "要確認"};
const installRefusals = new Map([
  ["settings_changed", "別の変更がありました。最新の設定を確認し、変更を選び直してください。"],
  ["settings_ocr_not_configured", "配信元のMacで文字読み取りの実行環境を設定してください。"],
  ["settings_notification_not_configured", "配信元のMacで通知の接続と送り先を確認してください。"],
  ["settings_cooldown_required", "再確認には同じ送り先への間隔が必要です。分単位で入力してください。"],
  ["settings_invalid", "この設定の組み合わせは保存できません。内容を確認し、変更を選び直してください。"],
  ["access_log_unavailable", "操作を記録できず、依頼を受け付けませんでした。配信元のMacの状況を確認してください。"],
  ["enqueue_failed", "変更の依頼を受け付けられませんでした。時間をおいてもう一度お試しください。"],
  ["screen_changed", "画面の有効期限が切れました。設定を開き直してから、変更を選び直してください。"],
  ["forbidden", "管理者の権限とログインを確認してから、設定を開き直してください。"],
  ["unknown", "理由を確認できません。配信元のMacの状況を確認してから、設定を開き直してください。"],
]);
function installRefusalCode(error) {
  return installRefusals.has(error) ? error : "unknown";
}

// The read belongs to the request. Each visiting panel checks its own
// lifetime before handling the result, including a refusal of the read.
function readInstallAccessReceipt(request) {
  if (!request.reading) {
    let denied = false;
    request.reading = readOpsReceipt(request.receipt, () => {denied = true;}).then(result => {
      if (denied) return {denied: true};
      if (result.outcome === "rejected") return {error: installRefusalCode(result.error)};
      return {applied: result.outcome === "applied"};
    }).finally(() => {request.reading = null;});
  }
  return request.reading;
}

function installMacSteps(rows) {
  const content = el("dl", null, "install-steps");
  for (const [label, command] of rows) {
    content.append(el("dt", label), el("dd", null, "", el("code", command)));
  }
  return content;
}

function installDeviceGuide() {
  return el("section", null, "install-device",
    el("h3", "配信元のMacで行う設定"),
    el("p", "配信元のMacにログインして、ターミナルで必要な手順だけを開きます。パスワードや鍵はこの画面に入力しません。", "hc-quiet"),
    installMacSteps([
      ["共有MCSアカウントの再ログイン", "mcs setup browser"],
      ["固定URL・職員の登録と端末の追加", "mcs setup guide accounts"],
      ["通知先・接続・操作できる人", "mcs setup init --sections notifications,periodic"],
      ["AIの接続先とモデル", "mcs setup init --sections local"],
      ["外部AIのキー", "mcs setup api-keys"],
      ["状態監視と遠隔支援の案内を表示する設定", "mcs setup features"],
      ["状態監視の接続状況", "mcs connection"],
      ["訪問ルートの出発時刻・出発地の設定方法", "mcs setup remote --help"],
      ["バックアップの保存先と鍵", "mcs setup guide backup"],
      ["本体の更新状況", "mcs update status"],
      ["医薬品辞書の状態", "mcs drug status"],
      ["常駐処理の変更予定だけを確認", "mcs setup services --dry-run"],
      ["導入済みの構成と復旧ツールの点検", "mcs setup check"],
    ]),
    el("p", "常駐処理を反映すると、停止中の収集なども起動することがあります。変更予定を確認してから、Macで実行してください。追加のソフトや独立復旧ツールの導入には、元の導入方法の確認が必要です。", "hc-quiet"));
}

function installFieldValue(field, value) {
  if (value == null) {
    if (field.key === "notify_max_age_h") return "制限なし";
    if (field.key === "cloud_llm.usd_jpy") return "円換算なし";
    return "未設定";
  }
  if (field.type === "bool") return value ? "オン" : "オフ";
  if (field.type === "choice") return field.choices.find(c => c.value === value)?.label || "要確認";
  return String(value);
}

function installControl(field) {
  const id = "install-setting-" + ++recordControlId;
  const decimal = field.type === "number", numeric = decimal || field.type === "int";
  const control = field.type === "choice" ? pickList(field.choices.map(c => [c.value, c.label])) :
    field.type === "bool" ? el("input", null, "", {type: "checkbox"}) :
    el("input", null, "", {type: "number", step: decimal ? "any" : "1",
      required: !field.nullable, inputMode: decimal ? "decimal" : "numeric",
      min: String(field.min), max: String(field.max)});
  control.id = id;
  control.name = field.key;
  control.autocomplete = "off";
  if (field.type === "bool") control.checked = field.value;
  else control.value = field.value == null ? "" : String(field.value);
  if (numeric) {
    if (field.nullable) control.placeholder = installFieldValue(field, null);
    control.addEventListener("input", () => control.setCustomValidity?.(""));
  }
  const value = () => field.type === "bool" ? control.checked :
    numeric ? (control.value === "" ? null : Number(control.value)) : control.value;
  const label = el("label", field.label, "settings-label", {htmlFor: id});
  const hint = el("p", field.help || "", "hc-quiet", {id: id + "-help"});
  const stored = el("span", (field.specified ? "現在 " : "既定 ") + installFieldValue(field, field.value),
    "install-stored", {id: id + "-stored"});
  control.setAttribute("aria-describedby", stored.id + " " + hint.id);
  const box = el("div", null, "settings-input", control);
  if (field.type === "bool") {
    const choice = el("span", "", "install-checkbox-value", {"aria-hidden": "true"});
    const sync = () => {choice.textContent = control.checked ? "オン" : "オフ";};
    control.addEventListener("change", sync);
    control.addEventListener("input", sync);
    sync();
    box.replaceChildren(el("label", null, "install-check", control, choice));
  }
  return {field, value, control, row: el("div", null, "settings-row",
    el("div", null, "settings-head", label, stored), box, hint)};
}

function installFields(section) {
  const controls = section.fields.map(installControl);
  const node = el("div", null, "settings-list", ...controls.map(item => item.row));
  const read = () => {
    const changes = {}, diff = [];
    for (const {field, value, control} of controls) {
      const next = value();
      if (field.type === "int" || field.type === "number") {
        const valid = next === null ? field.nullable && !control.validity?.badInput :
          (field.type === "int" ? Number.isSafeInteger(next) : Number.isFinite(next)) &&
          (field.minExclusive ? next > field.min : next >= field.min) && next <= field.max;
        const range = field.minExclusive ? field.min + "より大きく" : field.min + "以上";
        const unit = field.type === "int" ? "整数" : "数値";
        control.setCustomValidity?.(valid ? "" : range + field.max + "以下の" + unit + "を入力してください。");
        if (!valid) {control.reportValidity?.(); control.focus(); return null;}
      }
      if (control.checkValidity?.() === false) {
        control.reportValidity?.();
        control.focus();
        return null;
      }
      if (field.value === next) continue;
      changes[field.key] = next;
      diff.push([field.label, installFieldValue(field, field.value) + " → " + installFieldValue(field, next)]);
    }
    if (section.id === "urgent") {
      const mode = controls.find(item => item.field.key === "urgency_escalation.mode");
      const interval = controls.find(item => item.field.key === "urgency_escalation.room_cooldown_min");
      if (mode && mode.value() !== "off" && interval?.value() === null) {
        interval.control.setCustomValidity?.("再確認には同じ送り先への間隔が必要です。");
        interval.control.reportValidity?.();
        interval.control.focus();
        return null;
      }
    }
    return {changes, diff};
  };
  return {node, read, editable: controls.length > 0};
}

function installDictionaryFields(data) {
  const node = el("div", null, "install-dictionary",
    el("p", "MCSの投稿に書かれた薬名から候補を探します。処方や記録は変わりません。成分や治療上の同等性は判定しません。"),
    el("p", "現在　" + installModes[data.mode] + (data.current_edition ? "（" + data.current_edition + "版）" : "") +
      (data.review_on ? "　見直し日 " + data.review_on : ""), "install-stored"));
  const unavailable = !data.can_build || data.mode === "invalid";
  if (unavailable) node.append(el("p", data.mode === "invalid" ?
    "現在の辞書を確認できません。配信元のMacで設定を点検してください。" :
    "手動で登録した辞書や利用できない原本は、この画面では置き換えません。", "state-note"),
    installMacSteps([["辞書と同梱版を確認", "mcs drug status"]]));
  if (unavailable && !["reference", "on"].includes(data.mode)) return {node, editable: false};
  const modes = unavailable ? [data.mode, "off"] : ["on", "reference", "off"];
  const mode = pickList(modes.map(id => [id, installModes[id]]));
  mode.name = "mode";
  mode.value = data.mode;
  const terms = el("input", null, "", {type: "checkbox", name: "terms_confirmed"});
  const policy = el("input", null, "", {type: "checkbox", name: "policy_confirmed"});
  const link = (text, url) => el("a", text, "", {href: url, target: "_blank", rel: "noopener noreferrer"});
  const confirmations = el("div", null, "install-consent");
  if (!unavailable) confirmations.append(
    el("p", null, "", link("厚生労働省の医薬品マスター", data.source_url),
      "（" + data.edition + "版・" + data.rows.toLocaleString("ja-JP") + "行）を配信元のMacで加工します。 ",
      link("利用条件を開く", data.terms_url)),
    el("label", null, "install-check", terms, el("span", "利用条件を確認しました")),
    el("label", null, "install-check", policy,
      el("span", "変更区分 0・3・5 の有効な行を使い、抹消 1・廃止 9 と適用日前の行を除く方針を確認しました")));
  const hint = el("p", "", "hc-quiet");
  function sync() {
    const building = !unavailable && mode.value !== "off" && !(data.current && mode.value === data.mode);
    confirmations.hidden = !building;
    terms.required = policy.required = building;
    terms.disabled = policy.disabled = !building;
    terms.checked = policy.checked = false;
    if (mode.value === "off") {
      hint.textContent = data.mode === "off" ? "投稿の薬名を照合せず、辞書を使った検索もしません。" :
        "設定を解除します。辞書ファイルはMacに残ります。";
    } else {
      const action = mode.value === "reference" ? "辞書を参照できます。投稿の薬名は照合しません。" :
        "MCSの投稿に含まれる薬名を照合します。";
      const note = mode.value === data.mode && building ? "同梱版から辞書を作り直すには、次の2点を確認してください。" : "";
      hint.textContent = action + note + (building && mode.value === "on" ? "操作した職員を承認者として記録します。" : "");
    }
  }
  mode.onchange = sync;
  sync();
  node.append(el("label", null, "install-mode", el("span", "辞書の使い方"), mode), hint, confirmations);
  function read() {
    if (mode.value === data.mode && (unavailable || data.current || mode.value === "off")) return {changes: {}, diff: []};
    if (mode.value !== "off") {
      for (const check of [terms, policy]) if (!check.checked) {
        check.reportValidity?.(); check.focus(); return null;
      }
    }
    const label = data.mode === mode.value ? "同梱版で辞書を作り直す" : installModes[data.mode] + " → " + installModes[mode.value];
    return {changes: {mode: mode.value, revision: data.revision, terms_confirmed: terms.checked,
      policy_confirmed: policy.checked}, diff: [["辞書の使い方", label],
        ...(mode.value === "off" ? [] : [["出典", "厚生労働省 医薬品マスター " + data.edition + "版"]])]};
  }
  return {node, read, editable: true};
}

// One form per purpose keeps the approval local to the changes shown.
// The version is bound to this login and the full saved config by the server.
function installSettingsPanel(current, shortcuts) {
  const {user, actor, csrf, login} = hc;
  const box = el("section", null, "install-settings", {hidden: true, "aria-label": "導入・運用"});
  const notice = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const waiting = el("p", "", "state-note", {role: "status"});
  const navigation = el("nav", null, "install-nav", {"aria-label": "運用設定の項目"});
  const select = pickList([]);
  select.setAttribute("aria-label", "運用設定の項目");
  const pages = el("div", null, "install-pages");
  const editors = new Map(), buttons = new Map();
  let active = "collection", snapshot = null, loading = null, pending = null, dictionaryRead = null, revoked = false;
  let rosterRevision = 0, shownRevision = 0;
  const frame = el("div", null, "install-layout", navigation, select, pages);
  const fixed = el("div", null, "install-identity",
    el("span", "テナント種別　薬局"), el("span", "操作する管理者　" + user.name),
    el("span", "このMacの事業所・種別・共有MCSアカウントは登録後に変更できません。", "hc-quiet"));
  box.append(fixed, notice, waiting, frame);
  const sameOperator = () => user === hc.user && login === hc.login && actor === hc.actor &&
    actor === user.staff_id && officeAdminOpsAvailable();
  const sameLogin = () => !revoked && sameOperator() && csrf === hc.csrf;
  const allowed = () => current() && sameLogin();
  const affectsAccess = changes => Object.hasOwn(changes, "stamps.enabled") || Object.hasOwn(changes, "periodic_summary.enabled");
  const finder = shortcuts.finder("導入・運用の設定を検索", () => {
    if (!snapshot || !allowed() || box.hidden) return [];
    return [
      ...snapshot.sections.flatMap(({id, fields}) => [
        [installTopics[id], {id}],
        ...fields.map(({key, label}) => [label, {id, key}, installTopics[id]]),
      ]),
      [installDictionaryTitle, {id: "dictionary"}], [installTopics.device, {id: "device"}],
    ];
  }, async ({id, key}) => {
    if (!valid() || box.hidden) return;
    await activate(id);
    if (!valid() || box.hidden || active !== id) return;
    const editor = editors.get(id);
    if (!editor) return;
    const control = key && [...editor.form.querySelectorAll("input, select")].find(input => input.name === key);
    const target = control && !editor.inputs?.disabled ? control : editor.form.querySelector("h3");
    if (target) {
      if (!control || target !== control) target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "center", inline: "nearest"});
    }
  });
  const toolbar = el("div", null, "settings-index", {hidden: true}, finder.search);
  box.prepend(finder.found);
  function denied(reason) {
    if (revoked) return;
    revoked = true;
    if (!current()) return;
    for (const {form} of editors.values()) trackEditor(form, false);
    editors.clear(); buttons.clear(); snapshot = null;
    toolbar.hidden = true;
    shortcuts.dirty(false);
    const text = reason === "screen_changed" ? installRefusals.get(reason) :
      "管理者の権限を確認できません。ログインと表示範囲を確認してください。";
    box.replaceChildren(el("p", text, "state-note", {role: "alert"}));
  }
  function valid() {
    if (!current()) return false;
    if (sameLogin()) return true;
    denied();
    return false;
  }
  function failure(error) {
    return [401, 403].includes(error?.status) || ["forbidden", "error_401", "error_403"].includes(error?.message);
  }
  async function recheckAction(button, action, editor = null) {
    const finish = document.activeElement === button && watchActionFocus(button, {reading: true});
    try {return await action();}
    finally {
      if (finish && finish() && allowed() && !box.hidden && (!editor || active === editor.id)) {
        const target = editor && editors.get(editor.id) === editor ? editor.feedback : notice;
        if ((target.firstChild || target.textContent) && target.querySelector("button") !== button) {
          target.focus({preventScroll: true});
          target.scrollIntoView({block: "nearest", inline: "nearest"});
        }
      }
    }
  }
  function message(text, action, name = "設定を更新") {
    notice.replaceChildren(...(text ? [text] : []));
    if (!action) return;
    const button = el("button", name, "text-button", {type: "button"});
    button.onclick = async () => {
      if (notice.querySelector("button") !== button || !valid()) return;
      return recheckAction(button, action);
    };
    notice.append(button);
  }
  function mark(id, dirty) {
    const button = buttons.get(id);
    if (!button) return;
    button.textContent = installTopics[id] + (dirty ? "　未保存" : "");
    const option = [...select.querySelectorAll("option")].find(item => item.value === id);
    if (option) option.textContent = button.textContent;
    shortcuts.dirty([...editors.values()].some(e => e.id === id ? dirty : e.form.dataset.unsaved));
  }
  function activate(id) {
    if (!valid() || !buttons.has(id)) return;
    active = id;
    select.value = id;
    for (const [key, button] of buttons) {
      if (key === id) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
    for (const editor of editors.values()) editor.form.hidden = editor.id !== id;
    if (editors.has(id)) return;
    if (id === "dictionary") return openDictionary();
    if (id === "device") {
      const form = installDeviceGuide();
      pages.append(form);
      editors.set(id, {form, id});
      return;
    }
    const section = snapshot.sections.find(s => s.id === id);
    if (section) display(section, snapshot.version);
  }
  select.onchange = () => activate(select.value);
  function retire(editor) {
    trackEditor(editor.form, false);
    editor.form.remove();
    editors.delete(editor.id);
    mark(editor.id, false);
  }
  async function update(data, saved = null, dictionary = null) {
    const id = active, editor = editors.get(id), field = document.activeElement;
    if (!editor || editor === saved || !field?.name || box.hidden || !editor.form.contains(field)) {
      return rebuild(data, saved, dictionary);
    }
    // The dictionary has its own asynchronous read. A replaced field can
    // recover focus only if the user has not moved on during that read.
    const revision = rosterRevision;
    const finish = watchActionFocus(field, {reading: true, owner: box});
    let stayed;
    try {await rebuild(data, saved, dictionary);}
    finally {stayed = finish();}
    if (!stayed || !allowed() || box.hidden || id !== active || revision !== rosterRevision) return;
    const replacement = editors.get(id);
    if (!replacement || replacement === editor) return;
    const input = [...replacement.form.querySelectorAll("input, select")].find(node => node.name === field.name);
    const target = input && !input.disabled && !replacement.inputs?.disabled && !input.closest("[hidden]") ?
      input : replacement.form.querySelector("h3");
    if (target) {
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "nearest", inline: "nearest"});
    }
  }
  function rebuild(data, saved, dictionary) {
    if (!valid()) return;
    if (!data?.version || !Array.isArray(data.sections) || !data.sections.length ||
        data.sections.some(s => !Object.hasOwn(installTopics, s.id) || !Array.isArray(s.fields))) throw new Error();
    // Never replace a different section's draft behind the operator's back.
    for (const editor of [...editors.values()]) {
      if (editor === saved || editor.access?.published) {
        retire(editor);
        continue;
      }
      const dirty = editor.form.dataset.unsaved;
      const focused = active === editor.id && !box.hidden && editor.form.contains(document.activeElement);
      if (!dirty && !focused) {retire(editor); continue;}
      if (dirty && (editor.version === data.version || editor.inputs?.disabled)) continue;
      const newer = data.sections.find(s => s.id === editor.id);
      // Keep the focused field, including its caret, when a different
      // section finished saving. Never reuse controls with changed options.
      if (newer && !editor.inputs?.disabled && JSON.stringify(newer) === JSON.stringify(editor.section)) {
        editor.version = data.version;
      } else if (dirty) editor.stale();
      else retire(editor);
    }
    if (!snapshot) {
      for (const id of [...data.sections.map(s => s.id), "dictionary", "device"]) {
        const button = el("button", installTopics[id], "text-button", {type: "button", onclick: () => activate(id)});
        button.setAttribute("data-section", id);
        buttons.set(id, button);
        navigation.append(button);
        select.append(el("option", installTopics[id], "", {value: id}));
      }
      if (!buttons.has(active)) active = data.sections[0].id;
    }
    if (snapshot && snapshot.version !== data.version) shortcuts.settingsChanged?.();
    snapshot = data;
    toolbar.hidden = box.hidden;
    if (!box.hidden) finder.refresh();
    if (dictionary && active === "dictionary") showDictionary(dictionary, data.version);
    return activate(active);
  }
  async function readBack(data, {editor, changes}) {
    if (editor.id === "dictionary") {
      const result = await api("hc/install-settings", {section: "dictionary"}, {signal: current.signal});
      if (!valid() || !result?.dictionary?.revision || data.version !== result.version) throw new Error();
      const dictionary = result.dictionary;
      const matches = dictionary.mode === changes.mode && (changes.mode === "off" ||
        (dictionary.current && dictionary.current_edition === editor.section.dictionary.edition &&
         dictionary.revision !== changes.revision));
      return {matches, dictionary};
    }
    return {matches: published(data, editor.id, changes)};
  }
  function published(data, id, changes) {
    const fields = data.sections.find(s => s.id === id)?.fields;
    return Object.entries(changes).every(([key, value]) =>
      fields?.some(field => field.key === key && field.value === value));
  }
  function awaitingPublication(after, text, label = "保存状態を確認") {
    const {editor} = after;
    if (editors.get(editor.id) !== editor) return;
    editor.feedback.textContent = text;
    const retry = el("button", label, "button", {type: "button", onclick: () => {
      if (pending || loading || editors.get(editor.id) !== editor) return;
      return recheckAction(retry, () => load(after), editor);
    }});
    editor.feedback.append(retry);
    if (active !== editor.id) message(editor.section.title + "の保存を確認してください。", () => activate(editor.id), "入力に戻る");
  }
  function suspendAccess(changes) {
    if (Object.hasOwn(changes, "stamps.enabled")) {
      hc.stamps = null;
      syncStampControls(document);
    }
    if (Object.hasOwn(changes, "periodic_summary.enabled")) hcNav.syncSummaryAvailability(null);
  }
  function held(id) {
    return [...(pendingInstallAccess()?.values() || [])].some(request => request.id === id);
  }
  function awaitAccess(id, changes) {
    const state = installAccessState() || {login, switches: new Map(), failures: new Map()};
    const key = Object.hasOwn(changes, "stamps.enabled") ? "stamps.enabled" : "periodic_summary.enabled";
    const request = {id, key, changes, checking: true};
    state.switches.set(key, request);
    installAccessChanges.set(user, state);
    suspendAccess(changes);
    return request;
  }
  function rejectEditor(editor, error) {
    editor.inputs.disabled = false;
    editor.form.removeAttribute("aria-busy");
    if (error === "settings_changed") return editor.stale();
    editor.feedback.textContent = installRefusals.get(installRefusalCode(error));
  }
  function finishAccess(resolved) {
    if (!resolved.length || !sameOperator()) return;
    // A negative acknowledgement belongs to the original request even
    // when the same login has already received a fresh token.
    if (!sameLogin() && resolved.some(request => !request.refusal)) return;
    const state = installAccessState();
    const requests = resolved.filter(request => state?.switches.get(request.key) === request);
    if (!requests.length) return;
    for (const request of requests) {
      request.published = !request.refusal;
      if (request.refusal) state.failures.set(request.id, request.refusal);
      state.switches.delete(request.key);
    }
    // Supersede every pre-publication session read in the same turn as
    // releasing the holds, before any other receipt, render or navigation.
    const session = checkResidentSession({fresh: true});
    if (!state.switches.size && !state.failures.size) installAccessChanges.delete(user);
    if (allowed()) for (const request of requests) {
      const editor = editors.get(request.id);
      if (request.refusal && editor?.access === request) rejectEditor(editor, request.refusal);
    }
    return {keys: new Set(requests.map(request => request.key)), session};
  }
  async function showAccessResult(access, fallback = "") {
    if (!allowed() || box.hidden) return access?.session;
    const started = rosterRevision;
    const state = installAccessState();
    const failures = [...(state?.failures || [])];
    const note = failures.map(([id, error]) =>
      installTopics[id] + "の変更は拒否されました。" + installRefusals.get(error)).join(" ") || fallback;
    if (!note) return access?.session;
    // The previous view may already have consumed the refusal but lost
    // the session response. Rebuild its retry without issuing another GET.
    const keys = new Set(access?.keys);
    for (const [id] of failures) {
      const key = id === "stamps" ? "stamps.enabled" : "periodic_summary.enabled";
      if (!state.switches.has(key)) keys.add(key);
    }
    const shown = await savedMessage(note, keys.size ? {
      keys, session: access?.session || checkingSession,
    } : null);
    // Do not acknowledge an intermediate message that a pending refresh
    // will immediately replace, or an outcome received by a different view.
    if (!failures.length || !allowed() || box.hidden || started !== rosterRevision || shownRevision !== started ||
        state !== installAccessState() || !shown || shown !== notice.firstChild) return;
    for (const [id, error] of failures) {
      if (state.failures.get(id) === error) state.failures.delete(id);
    }
    if (!state.switches.size && !state.failures.size) installAccessChanges.delete(user);
  }
  // A returning panel has no original form or inline retry. Keep this
  // action independent of the latest save message in another section.
  function showWaiting() {
    const outstanding = [...(pendingInstallAccess()?.values() || [])]
      .filter(request => editors.get(request.id)?.access !== request);
    if (!outstanding.length) return waiting.replaceChildren();
    const topics = outstanding.map(request => installTopics[request.id]).join("、");
    const text = topics + "の変更結果はまだ確認できません。再送せず、時間をおいて再確認してください。";
    if (waiting.firstChild) {
      waiting.firstChild.textContent = text;
      return;
    }
    const button = el("button", "保存状態を確認", "text-button", {type: "button"});
    button.onclick = () => {
      if (!valid() || pending || loading || waiting.querySelector("button") !== button) return;
      return recheckAction(button, () => load());
    };
    waiting.append(text, button);
  }
  async function resumeAccess(data) {
    const resolved = [];
    for (const request of [...(pendingInstallAccess()?.values() || [])]) {
      if (!valid() || request.checking) continue;
      const {id, receipt, changes, key} = request;
      if (receipt && !request.applied && !request.refusal) {
        const result = await readInstallAccessReceipt(request);
        if (!sameLogin() || request.checking || pendingInstallAccess()?.get(key) !== request) continue;
        if (result.denied) {denied(); break;}
        if (result.error) request.refusal = result.error;
        else if (result.applied) request.applied = true;
        else continue;
      }
      if (request.refusal || published(data, id, changes)) resolved.push(request);
    }
    return resolved;
  }
  async function savedMessage(note, access) {
    if (!allowed()) return access?.session;
    if (!access) {message(note); return notice.firstChild;}
    // A matching settings file confirms the write, not this login's privileges.
    const stamps = access.keys.has("stamps.enabled");
    const summaries = access.keys.has("periodic_summary.enabled");
    const saved = snapshot;
    const check = async session => {
      if (!allowed() || saved !== snapshot) return;
      message(note + " この画面で使える機能を確認しています。");
      // null reuses the current session state on return. Only the button
      // (no argument) asks for another read.
      const checked = session === null || await (session || checkResidentSession({fresh: true}));
      if (!valid() || saved !== snapshot) return;
      if (checked && (!summaries || typeof hc.summary === "boolean") && (!stamps || hc.stamps != null)) {
        message(note);
      } else {
        message(note + " この画面で使える機能を確認できません。", check, "利用可否を確認");
      }
      return notice.firstChild;
    };
    return check(access.session);
  }
  function load(after = null) {
    // The reader may leave this page after confirming a change. Finish only
    // the access check for that same login, never a write or a stale render.
    const reconcile = after && affectsAccess(after.changes);
    const readable = () => valid() || (reconcile && sameLogin());
    if (!readable()) return;
    if (loading) return after ? loading.then(() => load(after)) : loading;
    const started = rosterRevision;
    // A queued refresh can start after the operator has already moved to
    // another field. Let update() reconcile it without hiding its ancestor.
    if (!snapshot || (!after && shownRevision !== started && !frame.contains(document.activeElement))) {
      frame.hidden = toolbar.hidden = true;
    }
    if (current()) message("配信元の設定を確認しています…");
    loading = api("hc/install-settings", {}, {signal: reconcile ? undefined : current.signal}).then(async data => {
      if (!readable()) return;
      if (!after && started !== rosterRevision) return;
      if (current()) {
        frame.hidden = false;
        message("");
      }
      if (!after) {
        const resumed = pendingInstallAccess() ? await resumeAccess(data) : [];
        // Returning to this tab may have requested a newer view while a
        // receipt was in flight. Reuse the outcome, not this stale snapshot.
        if (!valid() || started !== rosterRevision) return;
        const access = finishAccess(resumed);
        await update(data);
        if (!valid() || started !== rosterRevision) return;
        shownRevision = started;
        const wasWaiting = Boolean(waiting.firstChild);
        showWaiting();
        const confirmed = access || (wasWaiting && !waiting.firstChild);
        await showAccessResult(access, confirmed ? "現在の設定を確認しました。" : "");
        return;
      }
      const {editor, applied} = after;
      const {matches, dictionary} = await readBack(data, after);
      const access = reconcile && matches && finishAccess([editor.access]);
      if (reconcile && matches && !access) return;
      if (!current()) return access?.session;
      if (!valid() || editors.get(editor.id) !== editor) return;
      // The receipt commits before the configuration file. Neither a receipt nor
      // a lost response is evidence that the submitted values are visible yet.
      if (!matches) return awaitingPublication(after, applied ?
        "受付記録がありますが、現在の設定と一致しません。再送せず、時間をおいて再確認してください。" :
        "依頼した内容を確認できません。再送せず、時間をおいて再確認してください。");
      await update(data, editor, dictionary);
      shownRevision = started;
      if (!readable()) return;
      const note = applied ? "今回の変更は保存しました。" + editor.section.impact + (data.restart_notice || "") :
        "現在の設定は依頼した内容と一致します。誰の操作で保存されたかは確認できません。";
      await savedMessage(note, access);
    }).catch(error => {
      if (!valid()) return;
      if (failure(error)) {denied(); return;}
      if (after) return awaitingPublication(after, "保存後の設定を取得できません。再送せず、設定を確認してください。", "もう一度読み込む");
      message("運用設定を確認できません。接続を確認してください。", () => load(), "もう一度読み込む");
    }).finally(() => {
      loading = null;
      if (started !== rosterRevision) refreshOperators();
    });
    return loading;
  }
  function showDictionary(dictionary, version) {
    if (!dictionary?.revision || !Object.hasOwn(installModes, dictionary.mode)) throw new Error();
    display({id: "dictionary", title: installDictionaryTitle, dictionary,
      impact: "新しい照合設定は次の定期処理から使います。"}, version);
  }
  function openDictionary() {
    if (dictionaryRead?.start === snapshot) return dictionaryRead.promise;
    const start = snapshot;
    const status = el("p", "辞書と同梱版を確認しています…", "state-note", {role: "status"});
    pages.append(status);
    const promise = api("hc/install-settings", {section: "dictionary"}, {signal: current.signal}).then(data => {
      if (!valid() || active !== "dictionary" || snapshot !== start) return;
      if (data?.version !== start.version) {
        message("設定が変更されました。最新の設定を確認してください。", () => load());
        return;
      }
      showDictionary(data.dictionary, data.version);
    }).catch(error => {
      if (!valid()) return;
      if (failure(error)) {denied(); return;}
      if (active === "dictionary" && start === snapshot) message("辞書の情報を確認できません。", () => activate("dictionary"), "もう一度読み込む");
    }).finally(() => {status.remove(); if (dictionaryRead?.start === start) dictionaryRead = null;});
    dictionaryRead = {start, promise};
    return promise;
  }
  function display(section, version) {
    const {id, title, impact} = section;
    const form = el("form", null, "install-section", {noValidate: true, autocomplete: "off", "data-no-draft": ""});
    const inputs = el("fieldset", null, "record-actions", {"aria-label": title});
    const heading = el("h3", title, "", {tabIndex: -1});
    const feedback = el("p", null, "state-note", {role: "status", tabIndex: -1});
    const save = el("button", "変更を確認", "button button-primary", {type: "submit", disabled: true});
    const reset = el("button", "入力を元に戻す", "button", {type: "button", disabled: true});
    const editor = {id, section, version, form, inputs, feedback, stale: () => {
      save.disabled = true;
      editor.conflict = true;
      feedback.textContent = "別の変更があります。入力は残っています。最新の設定を確認し、変更を選び直してください。";
      const check = el("button", "最新の設定を確認", "text-button", {type: "button", onclick: async () => {
        if (!valid() || loading || pending || editors.get(id) !== editor) return;
        await leaveEditors(form, () => {retire(editor); return load();}, {current: allowed, reloading: true});
      }});
      feedback.append(check);
    }};
    editors.set(id, editor);
    inputs.disabled = held(id);
    if (inputs.disabled) {
      feedback.textContent = "変更の結果を確認中です。上の「保存状態を確認」で最新の設定を表示できます。";
    }
    const fields = id === "dictionary" ? installDictionaryFields(section.dictionary) : installFields(section);
    const body = [fields.node];
    const handoff = {
      local: ["AIの接続先・モデル", "local"], ocr: ["文字読み取りの実行環境", "ocr"],
      stamps: ["スタンプの表示と送信", "stamps"], signals: ["所属・職種・依頼の宛名・除外する薬名", "signals"],
      urgent: ["通知カードの送り先とスレッド", "notifications"],
      notifications: ["通知先と操作できる人", "notifications,periodic"],
      periodic: ["まとめ配信の送り先", "notifications,periodic"],
      semantic: ["意味解析の対象と外部Jevへの依頼上限", "semantic"],
      maintenance: ["本体の更新・復旧の詳細", "maintenance"],
    }[id];
    if (handoff) {
      const extra = el("details", null, "install-handoff", el("summary", "配信元のMacで行う設定"),
        installMacSteps([[handoff[0], "mcs setup init --sections " + handoff[1]]]));
      if (!fields.editable) extra.open = true;
      body.push(extra);
    }
    if (id === "local" && localAIAllowed()) body.push(el("button", "LLM稼働状況を開く", "button",
      {type: "button", onclick: () => setScreen("office", {section: "local-ai"})}));
    if (id === "stamps" && shortcuts.stamps) body.push(el("button", "スタンプ送信者の設定を開く", "button",
      {type: "button", onclick: shortcuts.stamps}));
    if (id === "team" && !hc.readOnly) body.push(el("button", "他職種一覧で取得状況を確認", "button",
      {type: "button", onclick: () => setScreen("office", {section: "professionals"})}));
    if (id === "notifications" && !hc.readOnly) body.push(el("button", "自分の通知設定を開く", "button",
      {type: "button", onclick: () => setScreen("collab", {
        section: "notifications", focusTab: true, openPreferences: true})}));
    if (id === "monitoring") {
      if (!section.fields.some(field => field.key.startsWith("backup."))) {
        body.push(el("p", "バックアップを使う設定が配信元のMacで整うと、検証と復元訓練の期限もここで変更できます。", "hc-quiet"));
      }
      body.push(el("button", "稼働状況とバックアップを確認", "button",
        {type: "button", onclick: () => setScreen("office", {section: "system"})}));
    }
    inputs.append(...body);
    if (fields.editable) inputs.append(el("div", null, "hc-actions settings-actions", save, reset));
    form.append(heading, el("p", impact, "hc-quiet"), inputs, feedback);
    form.revealField = () => {shortcuts.open(); activate(id);};
    pages.append(form);
    if (!fields.editable) return;
    guardForm(form, title, dirty => {
      save.disabled = !dirty || Boolean(editor.conflict);
      reset.disabled = !dirty;
      if (!editor.conflict) feedback.textContent = "";
      mark(id, dirty);
    });
    reset.onclick = () => {
      if (!valid() || pending || inputs.disabled || editors.get(id) !== editor) return;
      const stale = editor.conflict;
      retire(editor);
      if (stale) return load();
      display(section, editor.version);
      editors.get(id).form.querySelector("input, select")?.focus();
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (!valid() || save.disabled || inputs.disabled || held(id) || id !== active || box.hidden) return;
      if (pending || loading) {
        feedback.textContent = "先の設定を確認しています。確認が終わってから操作してください。";
        return;
      }
      const selection = fields.read();
      if (!selection) return;
      if (!selection.diff.length) {feedback.textContent = "変更された設定はありません。"; return;}
      const original = editor.version;
      const key = newRequestKey();
      if (!key) {feedback.textContent = "操作番号を作成できません。設定を更新してください。"; return;}
      pending = editor;
      try {
        const reason = await reviewAction({
          title: title + "を変更",
          fields: [["対象", "配信元のMac・事業所全体"], ["管理者", user.name], ...selection.diff],
          description: impact + (snapshot.restart_notice || ""),
          reason: {label: "変更の理由（必須）", limit: 200}, accept: "変更を依頼",
        });
        if (!valid() || typeof reason !== "string" || !reason.trim() || box.hidden ||
            id !== active || held(id) || editors.get(id) !== editor || original !== editor.version || editor.conflict) return;
        if (JSON.stringify(fields.read()?.changes) !== JSON.stringify(selection.changes)) {
          feedback.textContent = "入力が変わりました。変更内容をもう一度確認してください。";
          return;
        }
        await submit(editor, selection.changes, key, reason.trim());
      } finally {pending = null; refreshOperators();}
    };
  }

  async function submit(editor, changes, key, reason) {
    const {id, form, feedback, inputs} = editor;
    const access = affectsAccess(changes) ? awaitAccess(id, changes) : null;
    editor.access = access;
    const mayFollow = access ? sameLogin : allowed;
    const body = {section: id, version: editor.version, changes, command_id: key, reason, confirm_human: true};
    const checking = () => {
      inputs.disabled = true;
      form.setAttribute("aria-busy", "true");
    };
    function reject(error, forbidden = false) {
      if (access) access.refusal = installRefusalCode(error);
      const checked = access && finishAccess([access]);
      if (forbidden) {denied(error); return checked?.session;}
      if (!access) return rejectEditor(editor, error);
      if (checked) return showAccessResult(checked);
    }
    function recheck(receipt) {
      form.removeAttribute("aria-busy");
      const retry = el("button", "保存状態を確認", "button", {type: "button"});
      feedback.textContent = "保存結果を確認できません。再送せず、保存状態を確認してください。";
      feedback.append(retry);
      retry.onclick = () => recheckAction(retry, async () => {
        if (!valid() || pending || loading || editors.get(id) !== editor) return;
        if (!receipt) return load({editor, changes, applied: false});
        pending = editor;
        try {
          if (access) access.checking = true;
          checking();
          feedback.textContent = "保存結果を確認しています…";
          await settle(await readOpsReceipt(receipt, denied), receipt);
        } finally {
          if (access) access.checking = false;
          pending = null; refreshOperators();
        }
      }, editor);
    }
    async function settle(result, receipt) {
      if (!mayFollow()) {denied(); return;}
      if (result.outcome === "rejected") return reject(result.error);
      if (result.outcome !== "applied") {
        if (current()) recheck(receipt);
        return;
      }
      if (access) access.applied = true;
      if (current()) {
        form.removeAttribute("aria-busy");
        feedback.textContent = "受付記録を確認しました。保存した設定を確認しています…";
      }
      await load({editor, changes, applied: true});
    }
    checking();
    feedback.textContent = "変更を依頼しています…";
    let receipt;
    try {
      const result = await opsPost("api/hc/install-settings", body);
      if (result?.command_id !== key || !["queued", "unknown"].includes(result.outcome) ||
          !/^[a-f0-9]{64}$/.test(result.payload_hash)) {
        if (!mayFollow()) {denied(); return;}
        if (current()) recheck(null);
        return;
      }
      receipt = {command_id: key, payload_hash: result.payload_hash};
      if (access) access.receipt = receipt;
      if (!mayFollow()) {denied(); return;}
      if (current()) feedback.textContent = "依頼を受け付けました。保存結果を確認しています…";
      const final = await awaitOpsReceipt(receipt, request =>
        mayFollow() ? readOpsReceipt(request, denied) : Promise.resolve({outcome: "rejected"}));
      await settle(final, receipt);
    } catch (error) {
      // A definite refusal of the POST precedes acceptance. A later 403
      // only denies the receipt read and must leave the request on hold.
      if (!receipt && !error?.unknown && (failure(error) || error?.message === "screen_changed")) {
        return reject(error?.message === "screen_changed" ? "screen_changed" : "forbidden", true);
      }
      if (!mayFollow()) {
        if (access && !receipt && !error?.unknown && installRefusals.has(error?.message)) return reject(error.message, true);
        denied();
        return;
      }
      if (failure(error)) {denied(); return;}
      if (receipt || error?.unknown) {
        if (current()) recheck(receipt);
      } else await reject(error?.message);
    } finally {
      if (access) access.checking = false;
    }
  }
  // Stamp registration determines whether the send switch exists. Use the
  // normal read/merge path so an edit in another section survives the change.
  function refreshOperators() {
    if (shownRevision !== rosterRevision && !box.hidden && !loading && !pending) return load();
  }
  function operatorsChanged() {
    rosterRevision++;
    return refreshOperators();
  }
  function open() {
    const returning = box.hidden;
    box.hidden = false;
    if (!valid()) return;
    if (returning && (shortcuts.stampPending?.() || pendingInstallAccess() || waiting.firstChild)) rosterRevision++;
    if (!snapshot) return load();
    if (shownRevision !== rosterRevision) return refreshOperators();
    toolbar.hidden = false;
    finder.refresh();
    // A refusal already resolved in a hidden tab needs only its message.
    if (returning && !loading && installAccessState()?.failures.size) return showAccessResult();
  }
  return {box, open, toolbar, operatorsChanged};
}
