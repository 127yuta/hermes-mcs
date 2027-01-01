"use strict";
// Office settings editor, audit history and non-secret JSON export.
// Server checks admin/resident permissions, types, ranges and optimistic versions on every write.
const TASK_DUE_SETTING = "core.tasks.default_due_days";
const SETTING_ENUM_LABELS = {
  read_only: "閲覧のみ",
  nonclinical_write: "非臨床の記録まで",
  clinical_draft: "臨床の下書きまで",
  shift_return: "時間をずらして事業所に戻る",
  near_stop: "直前の訪問先付近で休憩する",
};

function formatSettingValue(value, meta = null) {
  if (value == null || value === "") return "未設定";
  if (typeof value === "boolean") return value ? "有効" : "無効";
  if (meta?.format === "visit_kinds") return value.split(",").map(kindLabel).join("・");
  if (meta?.type === "enum" && Object.hasOwn(SETTING_ENUM_LABELS, value)) return SETTING_ENUM_LABELS[value];
  return String(value);
}

function settingControl(key, meta, disabled) {
  const id = `hc-setting-${++recordControlId}`;
  let control;
  if (meta.invalid && meta.type === "bool") {
    control = pickList([["", "選択してください"], ["true", "有効"], ["false", "無効"]]);
    control.id = id; control.name = key; control.value = ""; control.disabled = disabled;
  } else if (meta.type === "bool") {
    control = el("input", null, "", {id, name: key, type: "checkbox", checked: Boolean(meta.value), disabled});
  } else if (meta.type === "enum") {
    const choices = (meta.enum || []).map(v => [v, SETTING_ENUM_LABELS[v] || String(v)]);
    if (meta.invalid) choices.unshift(["", "選択してください"]);
    control = pickList(choices);
    control.id = id; control.name = key; control.value = meta.invalid ? "" : meta.value ?? meta.default ?? "";
    control.disabled = disabled;
  } else if (meta.type === "int" || meta.type === "number") {
    const attrs = {
      id, name: key, type: "number",
      step: meta.type === "int" ? "1" : "any",
      inputMode: meta.type === "int" ? "numeric" : "decimal",
      value: meta.value == null ? "" : String(meta.value),
      disabled,
    };
    if (meta.min != null) attrs.min = String(meta.min);
    if (meta.max != null) attrs.max = String(meta.max);
    if (meta.invalid) attrs.placeholder = "要確認";
    else if (meta.nullable) attrs.placeholder = "未設定";
    else attrs.required = true;
    control = el("input", null, "", attrs);
  } else if (meta.format === "visit_kinds") {
    // An errand (集金 and the like) never asks for a contact, so there is nothing to choose.
    const held = (meta.value || "").split(","), kinds = Object.fromEntries(Object.entries(plannedVisitKinds()).filter(([kind]) => !kind.includes(".task.")));
    control = el("fieldset", null, "hc-field hc-checks", {id, name: key, disabled, "aria-label": meta.label},
      Object.entries(kinds).map(([kind, label]) => el("label", null, "",
        el("input", null, "", {type: "checkbox", value: kind, checked: held.includes(kind)}), el("span", label))));
  } else if (meta.format === "date") {
    control = el("input", null, "", {id, name: key, type: "date", value: meta.value || "", disabled});
  } else if (meta.multiline) {
    control = el("textarea", null, "", {id, name: key, rows: 3, maxLength: meta.max_length || 500, value: meta.value || "", disabled});
  } else {
    control = el("input", null, "", {id, name: key, type: "text", maxLength: meta.max_length || 500, value: meta.value || "", disabled});
  }
  control.addEventListener("input", () => {
    control.setCustomValidity?.("");
    // Clearing a validation message also shrinks the summary above the field.
    if (control.getAttribute("aria-invalid")) globalThis.requestAnimationFrame?.(() => {
      if (control === document.activeElement) control.scrollIntoView({block: "center", inline: "nearest"});
    });
  });
  return control;
}

function readSettingControl(control, meta) {
  if (control.validity?.badInput) return {ok: false, message: meta.format === "date" ? "日付を最後まで入力してください。" : "数値を最後まで入力してください。"};
  if (meta.invalid && control.value === "") return {ok: true, unchanged: true};
  if (meta.format === "visit_kinds") {
    const chosen = [...control.querySelectorAll("input")].filter(box => box.checked).map(box => box.value).join(",");
    return meta.invalid && !chosen ? {ok: true, unchanged: true} : {ok: true, value: chosen};
  }
  if (meta.type === "bool") return {ok: true, value: meta.invalid ? control.value === "true" : Boolean(control.checked)};
  if (meta.type === "int" || meta.type === "number") {
    const raw = control.value.trim();
    if (raw === "") {
      if (meta.nullable) return {ok: true, value: null};
      return {ok: false, message: "数値を入力してください。"};
    }
    const parsed = Number(raw);
    if (!Number.isFinite(parsed) || (meta.type === "int" && !Number.isInteger(parsed))) {
      return {ok: false, message: meta.type === "int" ? "整数で入力してください。" : "数値で入力してください。"};
    }
    if (meta.min != null && parsed < meta.min) return {ok: false, message: `${meta.min}以上で入力してください。`};
    if (meta.max != null && parsed > meta.max) return {ok: false, message: `${meta.max}以下で入力してください。`};
    return {ok: true, value: parsed};
  }
  if (meta.type === "enum") {
    return (meta.enum || []).includes(control.value) ? {ok: true, value: control.value} : {ok: false, message: "選択肢から選んでください。"};
  }
  const text = control.value;
  if (meta.format === "date" && text !== "" && !/^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/.test(text)) {
    return {ok: false, message: "YYYY-MM-DD の形式で入力してください。"};
  }
  if (meta.max_length != null && text.length > meta.max_length) {
    return {ok: false, message: `${meta.max_length}文字以内で入力してください。`};
  }
  return {ok: true, value: text};
}

function exportSettingsJson(settings) {
  const payload = {
    exported_at: new Date().toISOString(),
    settings: Object.fromEntries(Object.entries(settings).map(([key, meta]) => [key, {
      module: meta.module, label: meta.label, value: meta.value, default: meta.default,
      version: meta.version, implemented: meta.implemented !== false, ...(meta.invalid ? {invalid: true} : {}),
    }])),
  };
  const json = JSON.stringify(payload, null, 2);
  if (typeof Blob === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") return json;
  const blob = new Blob([json], {type: "application/json;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const link = el("a", "", "", {href: url, download: `homecare-settings-${siteToday()}.json`});
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL?.(url), 1000);
  return json;
}

async function readSettingsHistory(offset = 0) {
  const page = await api("hc/settings-history", {actor: hc.actor, limit: 50, offset: String(offset)});
  if (!Array.isArray(page?.items) || typeof page.more !== "boolean") throw new Error("設定の変更履歴を読み取れませんでした。");
  return page;
}

function settingsHistoryCard(initial, settings, current) {
  const box = el("div", null, "settings-history");
  const headers = ["日時", "操作者", "項目", "変更前", "変更後", "理由"];
  const {table, body} = rowTable(headers, {label: "設定の変更履歴", className: "output-table"});
  const status = el("p", "", "hc-quiet", {role: "status"});
  const moreBox = el("div", null, "settings-history-more");
  const appendItems = items => {
    for (const row of items) {
      const meta = settings[row.key] || null;
      const entry = plainRow([
        Number.isFinite(row.at) ? postTime(row.at) : "時刻未取得",
        row.actor || "仕組み",
        row.label || row.key,
        row.before_invalid ? "無効な設定" : row.key === TASK_DUE_SETTING && row.before_version === 0 ? "未設定（当日）" : formatSettingValue(row.before, meta),
        formatSettingValue(row.after, meta),
        row.reason || "—",
      ]);
      headers.forEach((name, index) => {entry.children[index].dataset.label = name;});
      body.append(entry);
    }
  };
  async function loadFirst() {
    if (!current()) return;
    if (box.contains(document.activeElement)) {
      const heading = box.closest(".card")?.querySelector("h3");
      if (heading) {heading.tabIndex = -1; heading.focus({preventScroll: true});}
    }
    box.replaceChildren(el("p", "履歴を読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    try {
      const first = await readSettingsHistory();
      if (current()) show(first);
    } catch {
      if (current()) show({error: true});
    }
  }
  const setupMore = (hasMore, offset) => {
    moreBox.replaceChildren();
    if (!hasMore) return;
    const btn = el("button", "さらに前の履歴を表示", "button", {type: "button"});
    bindReadButton(btn, async () => {
      status.classList.add("is-loading");
      status.textContent = "履歴を読み込んでいます…";
      try {
        const next = await readSettingsHistory(offset);
        if (!current()) return;
        const start = body.children.length, focused = document.activeElement === btn;
        appendItems(next.items);
        status.textContent = "";
        setupMore(Boolean(next.more), next.offset || offset + 50);
        if (focused) {
          const row = body.children[start] || moreBox.firstElementChild || table;
          row.tabIndex = -1; row.focus();
        }
      } catch (error) {
        if (!current()) return;
        status.textContent = error.message || "履歴を読み込めませんでした。";
      } finally {
        status.classList.remove("is-loading");
      }
    }, current);
    moreBox.append(btn);
  };
  function show(page) {
    if (page.admin_required) {
      box.replaceChildren(el("p", "設定の変更履歴は管理者のみ確認できます。", "hc-quiet"));
    } else if (page.error) {
      box.replaceChildren(readProblem("設定の変更履歴を読み込めませんでした。", null, loadFirst));
    } else if (!page.items.length) {
      box.replaceChildren(el("p", "設定の変更履歴はまだありません。", "hc-quiet"));
    } else {
      appendItems(page.items);
      setupMore(Boolean(page.more), page.offset || page.items.length);
      box.replaceChildren(table, status, moreBox);
    }
  }
  if (initial) show(initial);
  else void loadFirst();
  return card("設定の変更履歴", [box], {wide: true});
}

function inferenceStatus(rows) {
  const states = {ready: "利用できます", off: "設定が無効です", no_report: "評価報告がありません",
    expired: "評価の期限が切れました", model_changed: "モデルが変わりました。再評価が必要です",
    contract_changed: "指示文や入力項目が変わりました。再評価が必要です",
    corpus_changed: "評価資料が変わりました。再評価が必要です", below_level: "合格基準を確認してください",
    report_invalid: "評価報告または承認記録を確認できません"};
  const section = el("section", null, "hc-group", el("h3", "下書きと文字起こしの利用状況"));
  for (const {label, state, evaluation, decisions} of rows) {
    section.append(el("p", label + "　" + (states[state] || "利用状況を確認できません")));
    if (evaluation) {
      const pct = key => (evaluation[key] * 100).toFixed(1) + "%";
      section.append(el("p", "合成評価 " + evaluation.cases + "件　誤り " + pct("error") + "　保留 " + pct("held") +
        "　破棄 " + pct("dropped") + "　根拠位置の誤り " + pct("bad_refs"), "hc-quiet"));
    }
    if (decisions) section.append(el("p", "保存時の欄の累計　採用 " + (decisions.accepted || 0) +
      "　修正して採用 " + (decisions.edited || 0) + "　不採用 " + (decisions.rejected || 0), "hc-quiet"));
  }
  return section;
}

// Rebuild matches from visible labels only, including when a read or an IME
// conversion finishes. The input and its results stay in the same workspace.
function settingFinder(label, entries, go) {
  const search = el("input", null, "settings-find", {type: "search", autocomplete: "off",
    placeholder: "設定名で探す", "aria-label": label});
  const found = el("div", null, "settings-matches", {hidden: true});
  const normalize = value => String(value).normalize("NFKC").trim().toLocaleLowerCase("ja");
  let composing = false;
  function refresh() {
    if (composing) return;
    const phrase = normalize(search.value);
    found.hidden = !phrase;
    found.replaceChildren();
    if (!phrase) return;
    const hits = entries().filter(([name]) => normalize(name).includes(phrase));
    found.append(el("span", hits.length ? hits.length + "件" : "該当する設定はありません。", "hc-quiet", {role: "status"}));
    for (const [name, target, topic] of hits) {
      found.append(el("button", topic ? topic + "　" + name : name, "text-button", {type: "button", onclick: () => {
        search.value = "";
        refresh();
        return go(target);
      }}));
    }
  }
  search.addEventListener("compositionstart", () => {composing = true; found.hidden = true;});
  function preview() {
    refresh();
    if (document.activeElement !== search || found.hidden) return;
    const first = found.querySelector("button") || found;
    first.scrollIntoView({block: "nearest", inline: "nearest"});
    search.scrollIntoView({block: "nearest", inline: "nearest"});
  }
  search.addEventListener("compositionend", () => {composing = false; preview();});
  search.oninput = event => {if (!event?.isComposing) preview();};
  search.onkeydown = event => {
    if (event.key === "Enter" && !composing && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault(); found.querySelector("button")?.click();
    }
  };
  return {search, found, refresh};
}

// On short screens keep the original buttons beside the last edit, inside
// their fieldset. Moving on focus can steal a tap. Listen once per workspace
// because individual admin forms may be retired after a successful save.
function placeSettingActions(host, signal) {
  const sticky = globalThis.matchMedia?.("(min-height: 531px), (min-width: 620px) and (height > 380px)");
  if (!sticky) return;
  const forms = ".settings-form, .install-section";
  function place(form, field) {
    const bar = form.querySelector(".settings-actions");
    if (!bar) return;
    const input = field?.closest(".settings-input");
    const focused = document.activeElement;
    if (!sticky.matches && input && form.dataset.unsaved) {
      if (input.nextElementSibling === bar) return;
      input.after(bar);
      if (field === focused) {
        bar.scrollIntoView({block: "nearest", inline: "nearest"});
        field.scrollIntoView({block: "nearest", inline: "nearest"});
      }
    } else {
      const controls = form.querySelector(".record-actions");
      if (bar.parentNode !== controls) controls.append(bar);
    }
    if (bar.contains(focused) && focused !== document.activeElement) focused.focus();
  }
  host.addEventListener("input", event => {
    const form = event.target.closest(forms);
    if (form) place(form, event.target);
  });
  sticky.addEventListener("change", () => {
    const active = document.activeElement;
    for (const form of host.querySelectorAll(forms)) {
      place(form, form.contains(active) && active.closest(".settings-input") ? active : changedField.get(form));
    }
  }, {signal});
}

// The index points at existing fields. It never copies current values into a
// second form, and finding a setting cannot become a saved office setting.
function officeSettingsWorkspace(current, daily, links, controls, stamp, navRef = null) {
  const host = el("div", null, "settings-workspace");
  placeSettingActions(host, current.signal);
  const bar = el("div", null, "settings-bar");
  const choices = links.filter(([label, node]) => label && node);
  const jump = pickList([["", "項目へ移動"]]);
  jump.setAttribute("aria-label", "設定の項目へ移動");
  const groups = el("div", null, "settings-choices", {role: "group", "aria-label": "設定の種類"});
  const available = node => !node.hidden && !node.closest("[hidden]");
  function go(node) {
    if (!current() || !node?.isConnected || daily.hidden || !available(node)) return;
    const summary = node.tagName.toLowerCase() === "details";
    if (summary) node.open = true;
    const target = summary ? node.querySelector("summary") : node;
    const focus = target.disabled ? target.closest(".settings-row") : target;
    if (!focus) return;
    if (!focus.matches?.("input, textarea, select, button, summary")) focus.tabIndex = -1;
    focus.focus({preventScroll: true});
    focus.scrollIntoView({block: "center", inline: "nearest"});
  }
  if (navRef) navRef.go = go;
  jump.onchange = () => {
    if (!jump.value) return;
    const target = choices[Number(jump.value)]?.[1];
    jump.value = "";
    go(target);
  };
  const names = [...controls.values()].map(({control, meta}) => [meta.label, control, meta.topic]);
  const results = [...names, ...choices];
  const {search, found, refresh} = settingFinder("業務設定を検索", () =>
    results.filter(([, target]) => available(target)), go);
  const dailyTools = el("div", null, "settings-index", search, jump);
  // Some cards appear only when their own read completes. They must be
  // reachable then, but never offer a jump to an unavailable section.
  function refreshIndex() {
    if (daily.hidden) return;
    const options = choices.flatMap(([label, target], i) =>
      available(target) ? [el("option", label, "", {value: String(i)})] : []);
    jump.replaceChildren(el("option", "項目へ移動", "", {value: ""}), ...options);
    jump.value = "";
    refresh();
  }
  refreshIndex();
  if (typeof MutationObserver !== "undefined") {
    const visibility = new MutationObserver(refreshIndex);
    for (const [, node] of choices) visibility.observe(node, {attributes: true, attributeFilter: ["hidden"]});
    current.signal?.addEventListener("abort", () => visibility.disconnect(), {once: true});
  }
  bar.append(groups, dailyTools);
  host.append(bar, found, daily);
  if (officeAdminOpsAvailable() && hc.actor === hc.user.staff_id) {
    const work = el("button", "業務設定", "button", {type: "button", "aria-pressed": "true"});
    const setup = el("button", "導入・運用", "button settings-install-open", {type: "button", "aria-pressed": "false"});
    const showDaily = () => {
      daily.hidden = dailyTools.hidden = false;
      stamp?.refreshIfOpen();
      refreshIndex();
      admin.box.hidden = admin.toolbar.hidden = true;
      work.textContent = "業務設定";
      work.setAttribute("aria-pressed", "true");
      setup.setAttribute("aria-pressed", "false");
    };
    const open = () => {
      if (!current()) return;
      daily.hidden = dailyTools.hidden = found.hidden = true;
      work.textContent = daily.querySelector("[data-unsaved]") ? "業務設定　未保存" : "業務設定";
      work.setAttribute("aria-pressed", "false");
      setup.setAttribute("aria-pressed", "true");
      return admin.open();
    };
    const admin = installSettingsPanel(current, {
      open, finder: settingFinder, stamps: stamp && (() => {showDaily(); go(stamp);}),
      stampPending: () => stampOperatorChanges.has(hc.user),
      settingsChanged: () => stamp?.invalidate(),
      dirty: dirty => {setup.textContent = dirty ? "導入・運用　未保存" : "導入・運用";},
    });
    if (stamp) stamp.onOperatorChange = admin.operatorsChanged;
    work.onclick = showDaily;
    daily.revealField = showDaily;
    setup.onclick = open;
    groups.append(work, setup);
    bar.append(admin.toolbar);
    host.append(admin.box);
  } else groups.hidden = true;
  return host;
}

async function showOfficeSettings(entry = null) {
  const options = entry && typeof entry === "object" ? entry : {};
  const savedKey = typeof entry === "string" ? entry : options.savedKey || null;
  const focusSetting = typeof options.focusSetting === "string" && options.focusSetting ? options.focusSetting : null;
  const returnTo = options.returnTo && typeof options.returnTo.open === "function" ? options.returnTo : null;
  const deniedLocalAI = options.section === "local-ai" || options.deniedSection === "local-ai";
  const deniedPanel = typeof options.panel === "string" ? options.panel : null;
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("事業所の設定", "事業所全体で使う設定の確認・変更と変更履歴");
  officeLoading("settings");
  const finishFocus = focusSetting && watchActionFocus(document.activeElement, {reading: true});
  let data, canLand;
  try {
    data = await api("hc/settings");
    if (!current()) return;
    if (!data?.settings || typeof data.settings !== "object" || Array.isArray(data.settings)) throw new Error();
  } catch {
    if (current()) officeReadProblem("settings", entry, current);
    return;
  } finally {
    canLand = finishFocus?.();
  }
  const isAdmin = hc.resident ? hc.staffAdmin === true : staffCanManage();
  const canEdit = isAdmin && canWriteNonclinical();
  const history = isAdmin ? null : {admin_required: true};
  const settings = data.settings;
  hc.meta.visit_default = data.visit_default;
  let written = null;
  const reload = () => leaveEditors(workspace, () => showOfficeSettings({savedKey: written, returnTo}), {current});
  const actions = recordActions("事業所の設定", reload);
  const form = el("form", null, "settings-form", actions.box, {noValidate: true});
  const jump = el("button", null, "text-button form-problem-jump", {type: "button", hidden: true});
  const problems = formProblems(form, jump);
  const controls = new Map();

  const intro = el("div", null, "settings-intro");
  if (deniedLocalAI) {
    const panelNames = {
      "audio-ops": "訪問録音の稼働状況・比較・切替",
      models: "ローカルAI・モデルの比較と切替",
      cloud: "クラウドLLMの送信先と上限",
    };
    const subject = panelNames[deniedPanel] || "LLM稼働状況";
    intro.append(el("p", `${subject}を表示できません。管理者の権限とローカルAIの有効設定を確認してください。`,
      "hc-caution", {role: "alert", tabIndex: -1}));
  }
  const returnAction = (label = returnTo?.label || "元の画面に戻る") => {
    const btn = el("button", label, "button", {type: "button"});
    const statusNote = el("p", "", "hc-caution", {role: "status", hidden: true});
    btn.onclick = () => {
      if (!current()) return;
      if (typeof returnTo.current === "function" && !returnTo.current()) {
        btn.disabled = true;
        statusNote.textContent = "操作者または表示範囲が変わったため、元の作業へ戻れません。一覧から選び直してください。";
        statusNote.hidden = false;
        return;
      }
      return leaveEditors(workspace, () => returnTo.open(), {
        current: () => current() && (typeof returnTo.current !== "function" || returnTo.current()),
      });
    };
    return {btn, statusNote};
  };
  if (returnTo && (typeof returnTo.current !== "function" || returnTo.current())) {
    const {btn, statusNote} = returnAction();
    const text = returnTo.summary ? `${returnTo.summary}から移動しました。` : "元の作業から移動しました。";
    intro.append(el("div", null, "state-note settings-return",
      el("p", `${text}設定を確認・保存したあと、元の画面へ戻れます。`), btn, statusNote));
  }
  if (!hc.actor) {
    intro.append(el("p", "閲覧専用で表示しています。設定を変更するには、管理者の操作者を選んでください。", "state-note"), operatorPrompt());
  } else if (!isAdmin) {
    intro.append(el("p", "閲覧専用で表示しています。設定を変更できるのは管理者のみです。", "state-note"));
  } else if (!canEdit) {
    intro.append(el("p", "閲覧専用で表示しています。設定の変更は、書き込みができる画面から行ってください。", "state-note"));
  }
  const exportBtn = el("button", "設定をJSONで書き出す", "button", {
    type: "button",
    onclick: () => exportSettingsJson(settings),
  });
  const tools = el("div", null, "settings-tools", exportBtn);

  const status = el("div", null, "", {role: "status"});
  api("hc/inference-purposes", {details: "1", ...(isAdmin && hc.actor ? {actor: hc.actor} : {})}).then(result => {
    if (current() && result?.purposes?.length) status.append(inferenceStatus(result.purposes));
  }).catch(() => {if (current()) status.textContent = "下書きの利用状況を確認できません。"});
  const byModule = new Map();
  for (const [key, meta] of Object.entries(settings)) {
    const mod = meta.module || "core";
    if (!byModule.has(mod)) byModule.set(mod, new Map());
    const topics = byModule.get(mod), topic = meta.topic || "";
    if (!topics.has(topic)) topics.set(topic, []);
    topics.get(topic).push([key, meta]);
  }

  const cards = [];
  const links = [];
  // Keep the controls map in display order: the draft identity must list
  // exactly the editable keys in the same order as their form fields.
  for (const [mod, topics] of byModule) for (const [topic, entries] of topics) {
    const list = el("div", null, "settings-list");
    for (const [key, entry] of entries) {
      // The schema returns 7 even before the office has ever selected a lead time.
      // Keep the original metadata for export. A blank here means no change, never a null write.
      const meta = key === TASK_DUE_SETTING && entry.version === 0 ? {...entry, value: null, nullable: true} : entry;
      const residentBlocked = Boolean(meta.resident_required && !hc.resident);
      const editable = canEdit && !residentBlocked;
      const control = settingControl(key, meta, !editable);
      const input = el("div", null, "settings-input", control);
      let unset = null;
      if (editable && meta.invalid && (meta.type === "str" || meta.nullable)) {
        // An untouched blank must never repair a different setting as a side effect.
        unset = el("input", null, "setting-unset", {type: "checkbox", checked: false, "aria-label": meta.label + "を未設定に戻す"});
        unset.oninput = () => {
          if (unset.checked) {
            control.value = "";
            problems.unmark(control);
            control.setCustomValidity?.("");
          }
        };
        control.oninput = () => {unset.checked = false;};
        input.append(el("label", null, "hc-field hc-check", unset, el("span", "未設定に戻す")));
      }
      if (!editable || meta.security_sensitive) input.setAttribute("data-no-draft", "");
      else for (const field of input.querySelectorAll('input[type="checkbox"]')) field.setAttribute("data-draft-choice", "");
      controls.set(key, {control, meta, editable, unset});
      const badges = el("span", null, "chips");
      if (meta.invalid) {
        badges.append(chip("要再設定", "warn"));
        control.setAttribute("aria-label", meta.label + "（要再設定）");
      }
      if (meta.implemented === false) badges.append(chip("保存可・今後の版で動作連携予定", "muted"));
      if (meta.security_sensitive) badges.append(chip("安全設定", "warn"));
      if (residentBlocked) badges.append(chip("この画面では変更不可", "muted"));
      if (meta.clinical) badges.append(chip("薬学設定", "info"));

      const label = el("label", meta.label, "settings-label", {htmlFor: control.id});
      const row = el("div", null, "settings-row",
        el("div", null, "settings-head", label, badges),
        input);
      const notes = [];
      if (meta.description) notes.push(meta.description);
      if (residentBlocked && isAdmin) notes.push(HC_ERRORS.resident_required);
      notes.push(key === TASK_DUE_SETTING ? "未設定の場合は作成日が期限です。" : `既定値: ${formatSettingValue(meta.default, meta)}`);
      const hint = el("p", notes.join(" / "), "hc-quiet", {id: `${control.id}-hint`});
      control.setAttribute("aria-describedby", hint.id);
      row.append(hint);
      list.append(row);
    }
    const label = hc.meta.modules?.find(({name}) => name === mod)?.label || "その他の";
    const title = topic || label + "設定";
    const group = card(title, [list], {wide: true, actions: topic ? [chip(label + "設定", "muted")] : []});
    cards.push(group);
    links.push([title, group.querySelector("h3")]);
  }

  const saveBtn = el("button", "変更を確認して保存", "button button-primary", {type: "submit", disabled: true});
  const resetBtn = el("button", "入力を元に戻す", "button", {type: "button", disabled: true});
  const feedback = el("p", null, "state-note", {role: "status", tabIndex: -1});
  const barReturn = returnTo && (typeof returnTo.current !== "function" || returnTo.current()) ? (() => {
    const {btn} = returnAction();
    btn.className = "text-button";
    return btn;
  })() : null;
  const formBar = el("div", null, "hc-actions settings-actions", feedback, jump, saveBtn, resetBtn, ...(barReturn ? [barReturn] : []));
  actions.controls.append(intro, problems.summary, ...cards, ...(canEdit ? [formBar] : []));

  const resetGuard = guardForm(form, "事業所の設定", dirty => {
    feedback.textContent = "";
    saveBtn.disabled = !dirty;
    resetBtn.disabled = !dirty;
    if (!dirty && canEdit && formBar.parentNode !== actions.controls) actions.controls.append(formBar);
  });
  if (canEdit) bindEditorDraft(form, ["officeSettings", [...controls]
    .filter(([, item]) => item.editable && !item.meta.security_sensitive).map(([key, item]) => [key, item.meta.version])]);

  resetBtn.onclick = () => {
    const first = changedField.get(form);
    problems.clear();
    for (const {control, meta, unset} of controls.values()) {
      if (unset) unset.checked = false;
      if (meta.invalid) control.value = "";
      else if (meta.type === "bool") control.checked = Boolean(meta.value);
      else if (meta.format === "visit_kinds") {
        for (const box of control.querySelectorAll("input")) box.checked = (meta.value || "").split(",").includes(box.value);
      }
      else control.value = meta.value == null ? "" : String(meta.value);
      control.setCustomValidity?.("");
    }
    resetGuard.compare();
    mapSettings?.sync();
    actions.message.textContent = "";
    if (first?.isConnected) {
      first.focus({preventScroll: true});
      first.scrollIntoView({block: "center", inline: "nearest"});
    }
  };

  form.onsubmit = async event => {
    event.preventDefault();
    if (!canEdit || !canWriteNonclinical() || actions.controls.disabled) return;
    feedback.textContent = "";
    const changes = [];
    const diffFields = [];
    const errors = [];
    for (const [key, {control, meta, editable, unset}] of controls) {
      if (!editable) continue;
      control.setCustomValidity?.("");
      const clearing = unset?.checked && control.value === "";
      const parsed = clearing ? {ok: true, value: meta.nullable ? null : ""} : readSettingControl(control, meta);
      if (!parsed.ok || control.checkValidity?.() === false) {
        if (!parsed.ok) control.setCustomValidity?.(parsed.message);
        errors.push({input: control, prefix: meta.label + "\n", text: parsed.message || control.validationMessage || "入力を確認してください。"});
        continue;
      }
      if (clearing || (!parsed.unchanged && parsed.value !== meta.value)) {
        changes.push({key, value: parsed.value, expected_version: meta.version});
        diffFields.push([meta.label, `${meta.invalid ? "無効な設定" : formatSettingValue(meta.value, meta)} → ${formatSettingValue(parsed.value, meta)}`]);
      }
    }
    if (problems.show(errors)) return;
    if (!changes.length) {
      feedback.textContent = "変更された設定はありません。";
      feedback.focus();
      return;
    }
    await actions.submit({
      op: "settings.update",
      body: reason => ({changes, reason}),
      verify: result => Array.isArray(result?.updated) && result.updated.length === changes.length &&
        changes.every(({key, expected_version}) =>
          result.updated.some(item => item?.key === key && item.version === expected_version + 1)),
      review: {
        title: "事業所の設定を変更",
        fields: diffFields,
        description: "変更は事業所全体に反映され、変更履歴に記録されます。",
        reason: {label: "変更の理由（必須）", limit: 200},
        accept: `${changes.length}件の設定を保存`,
      },
      saved: `${changes.length}件の事業所設定を保存しました。`,
      // Keep recoverable errors by the editing controls. An unknown outcome uses the locked read-back action.
      failure: error => {
        if (error.code === "outcome_unknown") return error.message;
        feedback.textContent = error.message;
        return "";
      },
      clearDraft: () => {written = changes[0].key; resetGuard();},
    });
    if (current() && feedback.textContent && document.activeElement === document.body) feedback.focus();
  };

  const calendar = officeCalendarCard(current, isAdmin);
  const sections = [form, calendar, officeTagCard(current, isAdmin), documentAdaptationsCard(current, isAdmin)];
  // An occupation's own cards of this page, for the modules whose settings the office has.
  for (const name of byModule.keys()) sections.push(...hc.modules[name]?.officeSettings?.(settings, current) || []);
  if (localAIAllowed()) {
    const models = el("button", "LLM稼働状況を開く", "text-button");
    models.type = "button";
    models.onclick = () => setScreen("office", {section: "local-ai"});
    tools.append(models);
    if (typeof buildAudioOpsPanel === "function") {
      tools.append(el("button", "訪問録音の稼働状況・比較・切替を開く", "text-button", {
        type: "button",
        onclick: () => setScreen("office", {section: "local-ai", panel: "audio-ops"}),
      }));
    }
  }
  const stamp = canManageStampOperators() ? stampOperatorSettings(current) : null;
  const mapSettings = isAdmin && hc.actor && hc.officeWide && hc.visitMap && !hc.readOnly &&
    controls.has("core.office.lat") && controls.has("core.office.lon") ? mapDownloadSettings(current, controls) : null;
  if (mapSettings) sections.push(mapSettings.box);
  if (stamp) sections.push(stamp);
  const usage = el("details", null, "settings-usage", el("summary", "下書きと文字起こしの利用状況"), status);
  sections.push(usage, settingsHistoryCard(history, settings, current), tools);
  for (const node of sections.slice(1)) {
    const title = node.querySelector("h3, h2, summary")?.textContent;
    if (title) links.push([title, node]);
  }
  links.push([localAIAllowed() ? "書き出し・稼働状況" : "設定の書き出し", tools]);
  const daily = el("div", null, "settings-daily", ...sections);
  const navRef = {};
  const workspace = officeSettingsWorkspace(current, daily, links, controls, stamp, navRef);
  hcMain(officePage("settings", workspace));
  const notice = savedKey && hc.page?.querySelector(".hc-notice");
  if (notice && hc.notice?.tone === "done") {
    const item = controls.get(savedKey);
    if (item?.editable) {
      const back = el("button", "保存した項目へ", "text-button", {type: "button",
        "aria-label": `保存した項目へ　${item.meta.label}`, onclick: () => {
          item.control.focus({preventScroll: true});
          item.control.scrollIntoView({block: "center", inline: "nearest"});
        }});
      notice.classList.add("settings-saved");
      notice.querySelector("button").before(back);
    }
    if (returnTo && (typeof returnTo.current !== "function" || returnTo.current())) {
      const {btn} = returnAction();
      btn.className = "text-button";
      notice.querySelector("button").before(btn);
    }
    notice.tabIndex = -1;
    if (document.activeElement === document.body) notice.focus();
  } else if (focusSetting) {
    const target = controls.get(focusSetting);
    if (target) {
      if (canLand) navRef.go?.(target.control);
    } else {
      const missing = el("p", "指定された設定項目が見つかりませんでした。一覧から確認してください。", "hc-caution", {role: "status", tabIndex: -1});
      intro.prepend(missing);
      if (canLand) missing.focus({preventScroll: true});
    }
  } else if (deniedLocalAI && document.activeElement === document.body) {
    intro.querySelector(".hc-caution")?.focus({preventScroll: true});
  }
  return reload;
}

function stampAssignmentVisible(data, change) {
  if (data.version === change.version || data.account_configured !== true) return false;
  const rows = data.operators.filter(p => p.staff_id === change.staff_id);
  if (rows.length === 1) return rows[0].allowed === change.allowed;
  // Inactive staff disappear from the list on removal, but only a complete
  // projection can distinguish this case from a missing staff row.
  return !rows.length && !change.active && !change.allowed && data.all_local_operators_listed === true;
}
function stampOperatorSettings(current) {
  const user = hc.user;
  const sameLogin = () => user === hc.user && canManageStampOperators();
  const valid = () => current() && sameLogin();
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const list = el("div");
  const panel = el("details", null, "stamp-operators",
    el("summary", "スタンプ送信者の設定"),
    el("p", "職員ごとにスタンプの送信を許可します。MCSの共有アカウント自体は変更しません。", "hc-quiet"),
    status, list);
  let busy = false, rosterVersion = null, stale = false;
  panel.refreshIfOpen = () => {
    if (stale && valid() && panel.open && !panel.closest(".settings-daily")?.hidden) return load();
  };
  panel.invalidate = () => {
    if (!valid()) return;
    // A change to any setting also changes the roster's approval version.
    rosterVersion = null;
    stale = true;
    list.replaceChildren();
    status.textContent = "設定が変わりました。職員一覧を更新します。";
    return panel.refreshIfOpen();
  };
  const limit = "送信者の登録数が上限に達しました。追加するには、外部チャットを含む登録済みの送信者を確認し、不要な登録を解除してください。";
  function retryButton(label, note = "") {
    const retry = el("button", label, "button", {type: "button"});
    retry.onclick = async () => {
      if (!valid() || busy || !list.contains(retry)) return;
      const finish = document.activeElement === retry && watchActionFocus(retry, {reading: true});
      try {await load(note);}
      finally {
        if (finish && finish() && valid() && panel.open) status.focus({preventScroll: true});
      }
    };
    return retry;
  }
  function recheck(reason) {
    status.textContent = reason + "再送せず、時間をおいて送信権限を確認してください。";
    list.replaceChildren(retryButton("送信権限を確認"));
  }
  function rejection(error) {
    return new Map([
      ["settings_changed", "別の変更がありました。最新の一覧を確認してください。"],
      ["stamp_operator_limit", limit],
      ["settings_invalid", "設定に不備があるため保存できません。導入先のMacで設定を確認してください。"],
      ["enqueue_failed", "変更の依頼を受け付けられませんでした。時間をおいてもう一度お試しください。"],
      ["forbidden", "変更できません。管理者としてログインしているか確認してください。"],
    ]).get(error) || "変更は受け付けられませんでした。最新の一覧を確認してください。";
  }
  async function requestChange(change, body) {
    let result;
    try {
      result = await opsPost("api/hc/stamp-operators", body);
    } catch (error) {
      if (error?.unknown) return "";
      stampOperatorChanges.delete(user);
      return rejection(error?.message);
    }
    if (!sameLogin() || !["queued", "unknown"].includes(result?.outcome) ||
        result.command_id !== body.command_id || typeof result.payload_hash !== "string" || !result.payload_hash) return "";
    change.receipt = {command_id: body.command_id, payload_hash: result.payload_hash};
    if (valid()) status.textContent = "受理されました。保存結果を確認しています。";
    const final = await awaitOpsReceipt(change.receipt, receipt =>
      sameLogin() ? readOpsReceipt(receipt) : {outcome: "rejected"});
    if (final.outcome === "rejected") {
      stampOperatorChanges.delete(user);
      return rejection(final.error);
    }
    change.applied = final.outcome === "applied";
    return "";
  }
  async function load(note = "", justWaited = false) {
    // A change to one's own permissions can outlive this panel. Only
    // reconcile that login, without rendering on the replacement screen.
    const checkingSelf = () => justWaited && sameLogin() && stampOperatorChanges.get(user)?.staff_id === user.staff_id;
    if (busy || (!valid() && !checkingSelf())) return;
    busy = true;
    stale = false;
    list.replaceChildren();
    status.textContent = note + "職員を読み込んでいます。";
    try {
      const outstanding = stampOperatorChanges.get(user);
      if (outstanding?.waiting) {
        note = await outstanding.waiting;
        if (!valid()) return;
      }
      let expected = stampOperatorChanges.get(user);
      if (expected?.receipt && !expected.applied) {
        if (justWaited) return valid() && recheck("変更の受付結果を確認できません。");
        const receipt = await readOpsReceipt(expected.receipt);
        if (!valid() || stampOperatorChanges.get(user) !== expected) return;
        if (receipt.outcome === "rejected") {
          stampOperatorChanges.delete(user);
          expected = null;
          note = rejection(receipt.error);
        } else if (receipt.outcome === "applied") expected.applied = true;
        else return recheck("変更の受付結果を確認できません。");
      }
      const data = await api("hc/stamp-operators");
      if (stale || (!valid() && !checkingSelf())) return;
      if (typeof data.version !== "string" || !data.version || !Array.isArray(data.operators)) throw new Error();
      if (data.operators.some(p => typeof p.active !== "boolean" || !Number.isSafeInteger(p.staff_id) || typeof p.allowed !== "boolean" || !p.name)) throw new Error();
      const staff = data.operators.filter(person => person.active || person.allowed);
      if (valid() && (rosterVersion !== null ? rosterVersion !== data.version : Boolean(expected))) panel.onOperatorChange?.();
      rosterVersion = data.version;
      if (expected) {
        if (!stampAssignmentVisible(data, expected)) return valid() && recheck(expected.applied ?
          "受付記録がありますが、現在の権限と一致しません。" : "依頼した内容を確認できません。");
        expected.sessionCheck ??= checkResidentSession({fresh: true});
        if (!await expected.sessionCheck) {
          expected.sessionCheck = null;
          if (valid()) recheck("現在のログイン情報を確認できません。");
          return;
        }
        if (!sameLogin()) return;
        if (stampOperatorChanges.get(user) === expected) stampOperatorChanges.delete(user);
        if (!valid() || stale) return;
        const target = staff.find(p => p.staff_id === expected.staff_id);
        const name = (target?.name || "") + "（職員ID " + expected.staff_id + "）";
        note = expected.applied ? name + "を" + (expected.allowed ? "登録" : "解除") + "しました。" :
          name + "の現在の権限は依頼と一致します。誰の操作で変更されたかは確認できません。";
      }
      const configured = data.account_configured === true;
      const stopped = data.enabled === false ? "送信は停止中です。送信者を登録しても再開しません。" : "";
      const setup = configured ? "" : "送信者を変更するには、導入先のMacで初期設定を開き、" + hc.officeLabel() + "共有のMCSアカウントを確認・登録してください。";
      const full = data.registration_full === true;
      status.textContent = note + setup + stopped + (configured && full && note !== limit ? limit : "") +
        (staff.length ? "" : "対象の職員はいません。");
      for (const person of staff) {
        const identifier = "（職員ID " + person.staff_id + "）";
        const title = person.name + identifier + (person.active ? "" : " 無効");
        const label = el("span", person.name, "", el("span", identifier, "stamp-operator-detail"));
        if (!person.active) label.append(el("span", " 無効", "stamp-operator-detail"));
        const row = el("div", null, "stamp-operator-row", label,
          el("span", person.allowed ? "登録済み" : "未登録", "hc-quiet"));
        list.append(row);
        if (!configured) continue;
        const action = person.allowed ? "解除" : "登録";
        const button = el("button", action, "button", {type: "button"});
        button.disabled = full && !person.allowed;
        button.dataset.staff = String(person.staff_id);
        button.setAttribute("aria-label", title + "のスタンプ送信を" + action);
        button.onclick = async () => {
          if (!valid() || busy || stampOperatorChanges.has(user) || button.disabled || !list.contains(button)) return;
          busy = true;
          let message = "", restore, from;
          try {
            const reason = await reviewAction({
              title: "スタンプ送信者を" + action,
              fields: [["職員", title], ["送信権限", person.allowed ? "登録済み → 未登録" : "未登録 → 登録済み"]],
              description: stopped || "MCSの共有アカウント自体は変更しません。",
              reason: {label: "変更の理由（必須）", limit: 200}, accept: action + "する",
            });
            if (!valid() || !list.contains(button) || stampOperatorChanges.has(user) || typeof reason !== "string" || !reason.trim()) return;
            const command_id = newRequestKey();
            if (!command_id) {status.textContent = "操作番号を作成できないため変更できません。"; return;}
            restore = holdFocus(list); from = document.activeElement;
            list.replaceChildren();
            status.textContent = "変更を保存しています。";
            const intent = {staff_id: person.staff_id, allowed: !person.allowed, version: data.version};
            const change = {...intent, active: person.active};
            stampOperatorChanges.set(user, change);
            change.waiting = requestChange(change, {...intent, command_id, reason: reason.trim(), confirm_human: true});
            try {message = await change.waiting;}
            finally {change.waiting = null;}
            if (!sameLogin()) return;
            if (person.staff_id === user.staff_id) {
              hc.stamps = null;
              syncStampControls(document);
            }
            if (!stampOperatorChanges.has(user) && !await checkResidentSession({fresh: true})) {
              message += "送信権限を再確認できません。画面を更新してください。";
            }
          } finally {busy = false; panel.refreshIfOpen();}
          await load(message, true);
          if (!valid() || ![from, document.body, null].includes(document.activeElement)) return;
          restore([...list.querySelectorAll("button")].find(b => b.dataset.staff === button.dataset.staff && !b.disabled) || status);
        };
        row.append(button);
      }
    } catch {
      if (!valid()) return;
      if (stampOperatorChanges.has(user)) {
        panel.onOperatorChange?.();
        return recheck("変更後の職員一覧を取得できません。");
      }
      status.textContent = note + "職員一覧を取得できません。";
      list.replaceChildren(retryButton("再読み込み", note));
    } finally {busy = false; panel.refreshIfOpen();}
  }
  panel.ontoggle = () => {if (panel.open) load();};
  return panel;
}
officeScreens.register("settings", {label: "設定", order: 80, show: options => showOfficeSettings(options)});
