"use strict";
// Office settings editor, audit history and non-secret JSON export.
// Server checks admin/resident permissions, types, ranges and optimistic versions on every write.
const SETTING_MODULE_LABELS = {core: "共通設定", pharmacy: "薬局設定"};
const TASK_DUE_SETTING = "core.tasks.default_due_days";
const SETTING_ENUM_LABELS = {
  read_only: "閲覧のみ",
  nonclinical_write: "非臨床の記録まで",
  clinical_draft: "臨床の下書きまで",
  shift_return: "時間をずらして薬局に戻る",
  near_stop: "直前の訪問先付近で休憩する",
};

function formatSettingValue(value, meta = null) {
  if (value == null || value === "") return "未設定";
  if (typeof value === "boolean") return value ? "有効" : "無効";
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
  } else if (meta.format === "date") {
    control = el("input", null, "", {id, name: key, type: "date", value: meta.value || "", disabled});
  } else if (meta.multiline) {
    control = el("textarea", null, "", {id, name: key, rows: 3, maxLength: meta.max_length || 500, value: meta.value || "", disabled});
  } else {
    control = el("input", null, "", {id, name: key, type: "text", maxLength: meta.max_length || 500, value: meta.value || "", disabled});
  }
  control.addEventListener("input", () => control.setCustomValidity?.(""));
  return control;
}

function readSettingControl(control, meta) {
  if (control.validity?.badInput) return {ok: false, message: meta.format === "date" ? "日付を最後まで入力してください。" : "数値を最後まで入力してください。"};
  if (meta.invalid && control.value === "") return {ok: true, unchanged: true};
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

async function showOfficeSettings(savedKey = null) {
  const current = hcScreen(); closeDetail(); markPatient(null);
  shell.heading("事業所の設定", "事業所全体で使う設定の確認・変更と変更履歴");
  officeLoading("settings");
  let data;
  try {
    data = await api("hc/settings");
    if (!current()) return;
    if (!data?.settings || typeof data.settings !== "object" || Array.isArray(data.settings)) throw new Error();
  } catch {
    if (current()) officeReadProblem("settings");
    return;
  }
  const isAdmin = hc.resident ? hc.staffAdmin === true : staffCanManage();
  const history = isAdmin ? null : {admin_required: true};
  const settings = data.settings;
  let written = null;
  const reload = () => leaveEditors(form, () => showOfficeSettings(written));
  const actions = recordActions("事業所の設定", reload);
  const form = el("form", null, "settings-form", actions.box, {noValidate: true});
  const jump = el("button", null, "text-button form-problem-jump", {type: "button", hidden: true});
  const problems = formProblems(form, jump);
  const controls = new Map();

  const intro = el("div", null, "settings-intro");
  if (!hc.actor) {
    intro.append(el("p", "閲覧専用で表示しています。設定を変更するには、管理者の操作者を選んでください。", "state-note"), operatorPrompt());
  } else if (!isAdmin) {
    intro.append(el("p", "閲覧専用で表示しています。設定を変更できるのは管理者のみです。", "state-note"));
  }
  const exportBtn = el("button", "設定をJSONで書き出す", "button", {
    type: "button",
    onclick: () => exportSettingsJson(settings),
  });
  intro.append(el("div", null, "settings-tools", exportBtn));

  const status = el("div", null, "", {role: "status"});
  intro.append(status);
  api("hc/inference-purposes", {details: "1", ...(isAdmin && hc.actor ? {actor: hc.actor} : {})}).then(result => {
    if (current() && result?.purposes?.length) status.append(inferenceStatus(result.purposes));
  }).catch(() => {if (current()) status.textContent = "下書きの利用状況を確認できません。"});
  const byModule = new Map();
  for (const [key, meta] of Object.entries(settings)) {
    const mod = meta.module || "core";
    if (!byModule.has(mod)) byModule.set(mod, []);
    byModule.get(mod).push([key, meta]);
  }

  const cards = [];
  for (const [mod, entries] of byModule) {
    const list = el("div", null, "settings-list");
    for (const [key, entry] of entries) {
      // The schema returns 7 even before the office has ever selected a lead time.
      // Keep the original metadata for export. A blank here means no change, never a null write.
      const meta = key === TASK_DUE_SETTING && entry.version === 0 ? {...entry, value: null, nullable: true} : entry;
      const residentBlocked = Boolean(meta.resident_required && !hc.resident);
      const editable = isAdmin && !residentBlocked;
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
    cards.push(card(SETTING_MODULE_LABELS[mod] || mod, [list], {wide: true}));
  }

  const saveBtn = el("button", "変更を確認して保存", "button button-primary", {type: "submit", disabled: true});
  const resetBtn = el("button", "入力を元に戻す", "button", {type: "button", disabled: true});
  const feedback = el("p", null, "state-note", {role: "status", tabIndex: -1});
  const formBar = el("div", null, "hc-actions settings-actions", feedback, jump, saveBtn, resetBtn);
  actions.controls.append(intro, problems.summary, ...cards, ...(isAdmin ? [formBar] : []));

  const resetGuard = guardForm(form, "事業所の設定", dirty => {
    feedback.textContent = "";
    saveBtn.disabled = !dirty;
    resetBtn.disabled = !dirty;
  });

  resetBtn.onclick = () => {
    const first = changedField.get(form);
    problems.clear();
    for (const {control, meta, unset} of controls.values()) {
      if (unset) unset.checked = false;
      if (meta.invalid) control.value = "";
      else if (meta.type === "bool") control.checked = Boolean(meta.value);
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
    if (!isAdmin || actions.controls.disabled) return;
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

  const sections = [form, settingsHistoryCard(history, settings, current)];
  if (byModule.has("pharmacy")) sections.push(reportChecklistSettings(current));
  if (byModule.has("pharmacy") && hc.officeWide && settings["pharmacy.read.enabled"]?.value === true) sections.push(rxReadMappings(current));
  if (localAIAllowed()) {
    const models = el("button", "LLM稼働状況を開く", "text-button");
    models.type = "button";
    models.onclick = () => setScreen("office", {section: "local-ai"});
    sections.unshift(card("LLM稼働状況", [el("p", "ローカルAI・クラウドLLMの稼働状況、患者の処理状況、モデル切替と比較", "hc-quiet"), models]));
  }
  if (canManageStampOperators()) sections.unshift(stampOperatorSettings(current));
  const mapSettings = isAdmin && hc.actor && hc.officeWide && hc.visitMap && !hc.readOnly &&
    controls.has("core.office.lat") && controls.has("core.office.lon") ? mapDownloadSettings(current, controls) : null;
  if (mapSettings) sections.unshift(mapSettings.box);
  hcMain(officePage("settings", ...sections));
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
    notice.tabIndex = -1;
    if (document.activeElement === document.body) notice.focus();
  }
  return reload;
}

// A reopened settings screen must read after the previous write settles.
let pendingStampSave = null;
function stampOperatorSettings(current) {
  const user = hc.user;
  const valid = () => current() && user === hc.user && canManageStampOperators();
  const status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  const list = el("div");
  const panel = el("details", null, "stamp-operators",
    el("summary", "スタンプ送信者の設定"),
    el("p", "職員ごとにスタンプの送信を許可します。MCSの共有アカウント自体は変更しません。", "hc-quiet"),
    status, list);
  let busy = false;
  const limit = "送信者の登録数が上限に達しました。追加するには、外部チャットを含む登録済みの送信者を確認し、不要な登録を解除してください。";
  async function load(note = "") {
    if (!valid() || busy) return;
    busy = true;
    list.replaceChildren();
    status.textContent = note + "職員を読み込んでいます。";
    try {
      if (pendingStampSave) {
        await pendingStampSave.catch(() => {});
        if (!valid()) return;
      }
      const data = await api("hc/stamp-operators");
      if (!valid()) return;
      if (typeof data.version !== "string" || !data.version || !Array.isArray(data.operators)) throw new Error();
      const staff = data.operators.filter(person => person.active === true || person.allowed === true);
      if (staff.some(p => typeof p.active !== "boolean" || !Number.isSafeInteger(p.staff_id) || typeof p.allowed !== "boolean" || !p.name)) throw new Error();
      const configured = data.account_configured === true;
      const stopped = data.enabled === false ? "送信は停止中です。送信者を登録しても再開しません。" : "";
      const setup = configured ? "" : "送信者を変更するには、導入先のMacで初期設定を開き、薬局共有のMCSアカウントを確認・登録してください。";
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
          if (!valid() || busy || button.disabled || !list.contains(button)) return;
          busy = true;
          let message = "", restore, from;
          try {
            const reason = await reviewAction({
              title: "スタンプ送信者を" + action,
              fields: [["職員", title], ["送信権限", person.allowed ? "登録済み → 未登録" : "未登録 → 登録済み"]],
              description: stopped || "MCSの共有アカウント自体は変更しません。",
              reason: {label: "変更の理由（必須）", limit: 200}, accept: action + "する",
            });
            if (!valid() || typeof reason !== "string" || !reason.trim()) return;
            const command_id = newRequestKey();
            if (!command_id) {status.textContent = "操作番号を作成できないため変更できません。"; return;}
            restore = holdFocus(list); from = document.activeElement;
            list.replaceChildren();
            status.textContent = "変更を保存しています。";
            try {
              pendingStampSave = opsPost("api/hc/stamp-operators", {
                staff_id: person.staff_id, allowed: !person.allowed, version: data.version,
                command_id, reason: reason.trim(), confirm_human: true,
              });
              const result = await pendingStampSave;
              if (result.outcome !== "applied" || result.command_id !== command_id) throw new Error();
              message = title + "を" + action + "しました。";
            } catch (error) {
              const reasons = new Map([
                ["settings_changed", "別の変更がありました。最新の一覧を確認してください。"],
                ["stamp_operator_limit", limit],
                ["settings_invalid", "設定に不備があるため保存できません。導入先のMacで設定を確認してください。"],
                ["busy", "ほかの処理が実行中です。少し待ってからもう一度操作してください。"],
                ["forbidden", "変更できません。管理者としてログインしているか確認してください。"],
              ]);
              message = reasons.get(error?.message) || "保存結果を確認できません。最新の一覧を確認してください。";
            } finally {pendingStampSave = null;}
            if (user !== hc.user || !canManageStampOperators()) return;
            if (person.staff_id === user.staff_id) {
              hc.stamps = null;
              syncStampControls(document);
            }
            if (!await checkResidentSession({fresh: true})) message += "送信権限を再確認できません。画面を読み直してください。";
          } finally {busy = false;}
          await load(message);
          if (!valid() || ![from, document.body, null].includes(document.activeElement)) return;
          restore([...list.querySelectorAll("button")].find(b => b.dataset.staff === button.dataset.staff && !b.disabled) || status);
        };
        row.append(button);
      }
    } catch {
      if (!valid()) return;
      status.textContent = note + "職員一覧を取得できません。";
      list.replaceChildren(el("button", "再読み込み", "button", {type: "button", onclick: () => load(note)}));
    } finally {busy = false;}
  }
  panel.ontoggle = () => {if (panel.open) load();};
  return panel;
}

// 点検表は事業所の設定の一括保存に含めず、表示した版を1行ずつ確認する。
function reportChecklistSettings(current) {
  const list = el("div", null, "settings-list");
  const status = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  const open = el("button", "点検表を開く", "button", {type: "button"});
  const actor = hc.actor;
  const canDecide = () => hc.resident && hc.staffAdmin && !hc.readOnly && actor && actor === hc.actor &&
    actor === hc.user?.staff_id && hc.staff.some(s => s.staff_id === actor && s.active &&
      s.qualifications?.includes("pharmacy.pharmacist"));
  let busy = false;
  function entry(row) {
    const active = row.state === "approved";
    const state = active ? "承認済み" : row.state === "stopped" ? "停止" : "案";
    const title = row.code + "　" + row.item;
    const details = el("details", null, "", el("summary", title + "（" + state + "）", "button"));
    const target = [row.insurances.map(k => k === "medical" ? "医療保険" : "介護保険").join("・") || "保険の別を問わない",
      ...row.visit_kinds.map(k => hc.meta.visit_kinds[k] || k), row.care_levels.join("・")].filter(Boolean).join("　");
    const fields = [["対象", target], ["適用開始日", row.effective_from || row.effective_from_notice]];
    if (active) fields.push(["適用終了日", row.decision.effective_until || "指定なし"]);
    for (const source of [row.source, ...row.additional_sources]) {
      fields.push([source.origin, source.title + "　" + source.section], ["原文", source.quotation],
        ["確認日", source.checked_on || "未確認"]);
    }
    for (const [label, value] of fields) details.append(el("p", label + "　" + value));
    if (!canDecide() || !(active || row.can_approve)) return details;
    const action = active ? "この行を停止" : "この行を承認";
    const button = el("button", action, "button", {type: "button"});
    details.append(button);
    button.onclick = async () => {
      if (busy || !current() || !canDecide() || !list.contains(button)) return;
      const until = active ? null : el("input", null, "", {type: "date", min: row.effective_from});
      const accepted = await reviewAction({title: action, fields: [["事項", title], ...fields], accept: action,
        controls: until ? [reviewField("適用終了日（任意）", until, "開始日以降の日付を選びます。空欄なら期限はありません。")] : [],
        description: active ? "過去の訪問も点検の対象から外れます。" : "この行だけを適用開始日から使います。"});
      if (!accepted || busy || !current() || !canDecide() || !list.contains(button)) return;
      busy = true;
      open.disabled = button.disabled = true;
      const values = {code: row.code, edition: row.edition, expected_decision_id: row.decision_id,
        row_digest: row.row_digest, state: active ? "stopped" : "approved"};
      if (!active) {
        values.effective_from = row.effective_from;
        values.effective_until = until.value;
      }
      let message;
      try {
        await hcPost("pharmacy/checklist.decide", {values}, {quiet: true, verify: data =>
          data.record?.row_code === row.code && data.record.state === values.state});
        message = row.code + (active ? " を停止しました。" : " を承認しました。");
      } catch (error) {
        message = error.message + " 点検表の状態を確かめてください。";
      }
      busy = false;
      if (current()) await load(message);
    };
    return details;
  }
  async function load(message = "") {
    if (busy || !current()) return;
    busy = open.disabled = true;
    status.textContent = "点検表を読み込んでいます。";
    list.replaceChildren();
    try {
      const data = await api("hc/pharmacy/checklist");
      if (!current()) return;
      list.replaceChildren(...data.items.map(entry));
      open.textContent = "点検表を読み直す";
      status.textContent = message || (canDecide() ? "行を開いて根拠と適用開始日を確認してください。" :
        "閲覧専用です。承認と停止には管理者権限を持つ薬剤師のサインインが必要です。");
    } catch {
      if (!current()) return;
      status.textContent = message + " 点検表を読み込めませんでした。";
      open.textContent = "点検表を再読み込み";
    } finally {
      busy = open.disabled = false;
      if (current()) status.focus();
    }
  }
  open.onclick = () => load();
  return card("報告の点検表", [open, status, list], {wide: true});
}
