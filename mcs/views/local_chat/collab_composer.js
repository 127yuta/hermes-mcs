"use strict";
// A search is short-lived and belongs to the form's operator and current patient scope.
function openComposerPatients(host, currentId, choose) {
  const sameReader = careScopeGuard();
  const dialog = el("dialog", null, "action-review patient-lookup", {"aria-label": "関連患者を選ぶ"});
  const search = el("input", null, "search-input", {type: "search", placeholder: "氏名・カナ・患者ID",
    maxLength: 100, autocomplete: "off", spellcheck: false, enterKeyHint: "search", "aria-label": "氏名・フリガナ・患者IDで検索"});
  const clear = el("button", null, "search-clear", {type: "button", "aria-label": "検索語を消す", hidden: true}, icon("close"));
  const field = el("div", null, "search-entry", icon("search"), search, clear);
  const close = el("button", "閉じる", "text-button", {type: "button", onclick: () => dialog.close()});
  const list = el("div", null, "lookup-list", {role: "group", "aria-label": "患者の候補"});
  const status = el("p", "", "state-note", {role: "status"});
  dialog.append(el("div", null, "lookup-head", el("h2", "関連患者を選ぶ"), close, field, status), list);
  const reads = sectionRuntime({turn: 0}, "turn");
  let lookup = "", offset = 0, focusFirst = false;
  const ids = new Set();
  const active = () => {
    if (!dialog.open) return false;
    if (host.isConnected && sameReader()) return true;
    dialog.close();
    return false;
  };
  async function load(more = null) {
    if (!active()) return;
    const {signal, current: fresh} = reads.begin(() => active() && lookup === search.value.trim());
    const position = list.scrollTop;
    const waiting = () => more && Math.abs(list.scrollTop - position) < 2 && !readerMoved(more);
    if (more) more.disabled = true;
    else {
      lookup = search.value.trim();
      offset = 0; ids.clear(); list.replaceChildren(); list.scrollTop = 0;
    }
    status.textContent = "検索中…";
    list.setAttribute("aria-busy", "true");
    try {
      const page = await api("hc/patients", scopeParams({choices: 1, q: lookup, offset}), {signal});
      if (!fresh()) return;
      if (!Array.isArray(page?.items) || typeof page.more !== "boolean" || page.more && !page.items.length
          || !page.items.every(validComposerPatient)) throw new Error("invalid_choice");
      const follow = waiting();
      more?.remove();
      const first = ids.size;
      for (const row of page.items) {
        if (ids.has(row.patient_id)) continue;
        ids.add(row.patient_id);
        const selected = row.patient_id === currentId;
        const item = el("button", null, "lookup-row", {type: "button", "aria-pressed": String(selected)},
          el("span", null, "lookup-name", el("strong", row.name), row.kana && el("small", row.kana)),
          row.status !== "active" ? chip(PATIENT_STATUS[row.status], "muted") : null,
          el("span", "患者ID " + row.patient_id, "lookup-id", selected ? icon("check") : null));
        item.onclick = () => {
          if (!active() || lookup !== search.value.trim()) return;
          choose(row); dialog.close();
        };
        list.append(item);
      }
      offset += page.items.length;
      if (page.more) {
        const next = el("button", "さらに表示", "button", {type: "button"});
        next.onclick = () => load(next);
        list.append(next);
      }
      status.textContent = ids.size ? (page.more ? ids.size + "人を表示中" : ids.size + "人") : "該当する患者はいません。";
      if (follow) (list.children[first] || search).focus();
      else if (focusFirst && document.activeElement === search) list.firstElementChild?.focus();
    } catch (err) {
      if (!fresh() || err.name === "AbortError") return;
      const retry = more || el("button", null, "button", {type: "button", onclick: () => load()});
      retry.disabled = false; retry.textContent = "再試行";
      if (!more) list.append(retry);
      status.textContent = "患者の候補を取得できませんでした。";
      if (waiting()) retry.focus();
    } finally {
      if (fresh()) {
        focusFirst = false;
        list.removeAttribute("aria-busy");
      }
    }
  }
  search.addEventListener("input", () => {
    clear.hidden = !search.value;
    focusFirst = false;
    if (search.value.trim() === lookup) return;
    reads.cancel();
    lookup = null;
    list.replaceChildren();
    status.textContent = "検索中…";
  });
  search.addEventListener("blur", () => {focusFirst = false;});
  const run = bindDebouncedSearch(search, () => lookup, () => load());
  clear.onclick = () => {
    if (!active()) return;
    search.value = "";
    search.focus();
    search.dispatchEvent(new Event("input", {bubbles: true}));
  };
  search.onkeydown = event => {
    if (event.isComposing || event.keyCode === 229 || run.composing()) return;
    if (event.key === "Enter" || event.key === "ArrowDown") {
      event.preventDefault();
      if (lookup !== search.value.trim() || !list.firstElementChild) {
        // Enter/Down explicitly asks for the first result, even during the debounce or a slow read.
        focusFirst = true;
        run();
      } else list.firstElementChild.focus();
    }
  };
  list.onkeydown = event => {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp" && event.key !== "Home" && event.key !== "End") return;
    const index = [...list.children].indexOf(event.target);
    if (index < 0) return;
    event.preventDefault();
    const next = event.key === "Home" ? -1 : event.key === "End" ? list.children.length - 1 :
      index + (event.key === "ArrowDown" ? 1 : -1);
    (next < 0 ? search : list.children[next])?.focus();
  };
  host.append(dialog);
  dialog.showModal();
  const viewport = fitReviewViewport(dialog);
  const watch = watchReviewOwner(host, dialog, null);
  dialog.onclose = () => {
    watch?.disconnect(); viewport?.abort();
    run.cancel(); reads.cancel(); dialog.remove();
  };
  search.focus(); load();
}

function validComposerPatient(row) {
  return Number.isSafeInteger(row?.patient_id) && row.patient_id > 0 && typeof row.name === "string" && row.name.trim()
    && typeof row.kana === "string" && Object.hasOwn(PATIENT_STATUS, row.status);
}

// A suggested patient was not the reader's choice, so one that cannot be read is taken out instead of blocking the send.
function composerPatient(value, changed, {suggested = false, onVerified} = {}) {
  const actor = hc.actor, scope = hc.scope;
  let id = value ? Number(value) : null, verified = !id, request = 0, restoring = null, takenOut = false;
  const label = el("span", "関連患者"), text = el("span");
  const pick = el("button", null, "button compose-pick", {type: "button", "aria-haspopup": "dialog"}, icon("search"), text);
  const clear = el("button", null, "text-button", {type: "button", "aria-label": "関連患者を外す"}, icon("close"));
  const node = el("div", null, "review-reason compose-patient", {role: "group", "aria-label": "関連患者"},
    label, el("div", null, "compose-selection", pick, clear));
  const active = () => node.isConnected && actor === hc.actor && scope === hc.scope;
  function display(row) {
    id = row?.patient_id || null;
    verified = true; clear.hidden = !id;
    text.textContent = row ? ledgerIdentity(row.name, id) + (row.status === "active" ? "" : "・" + PATIENT_STATUS[row.status]) : "患者を選ぶ";
  }
  function update(row) {
    if (!active()) return;
    takenOut = false; ++request; display(row); changed(id); pick.focus();
  }
  pick.onclick = () => openComposerPatients(node, id, update);
  clear.onclick = () => update(null);
  function restore() {
    if (!id || verified) return;
    return restoring ||= verify().finally(() => {restoring = null;});
  }
  async function verify() {
    const number = ++request;
    const current = () => active() && number === request;
    try {
      const page = await api("hc/patients", scopeParams({choices: 1, id}));
      if (!current()) return;
      const row = page?.items?.[0];
      if (validComposerPatient(row) && row.patient_id === id) {display(row); onVerified?.(); return;}
    } catch {if (!current()) return;}
    if (suggested) {
      takenOut = true; display(null); text.textContent = "患者を選ぶ（候補を確認できませんでした）"; changed(null, true);
      return;
    }
    text.textContent = "患者ID " + id + " を確認できません。選び直す";
  }
  if (id) text.textContent = "患者ID " + id + " を確認中…";
  else display(null);
  // True once after a suggestion was taken out, so the reader hears of it before anything is sent.
  const unannounced = () => {const was = takenOut; takenOut = false; return was;};
  return {node, pick, restore, suggested, unannounced, reset() {takenOut = false; ++request; display(null);},
    get value() {return id;}, get ready() {return verified && (!id || active());},
    require(required) {
      const heading = required ? "関連患者（必須）" : "関連患者";
      if (label.textContent !== heading) label.textContent = heading;
      node.classList.toggle("is-emphasized-field", required);
    }};
}

// Both entry points use these fields. A dialog launched from a patient or a post keeps that context fixed.
function composerMenu(templates, apply) {
  const menu = el("select", null, "compose-templates", {"aria-label": "定型文を挿入", "data-no-draft": "true"},
    new Option("定型文", ""), templates.map((item, i) => new Option(item.label, String(i))));
  menu.onchange = () => {
    if (menu.value === "") return;
    const template = templates[Number(menu.value)];
    menu.value = "";
    apply(template);
  };
  return menu;
}

function composeOptions(items) {
  return Object.entries(items).map(([key, text]) => new Option(text, key));
}

// Mirrors the limit on explicit selections in homecare_messages._clean_mentions.
const MESSAGE_SELECTION_LIMIT = 50;

// Keep every checkbox in the form. Filtering the roster must not change the draft or the delivery list.
function recipientFilter(recipients, choices, checks) {
  if (checks.length <= 6) return null;
  const search = el("input", null, "search-input", {type: "search", placeholder: "氏名・カナ・ID",
    maxLength: 100, autocomplete: "off", spellcheck: false, enterKeyHint: "search", "aria-label": "氏名・カナ・職員IDで職員を絞り込む"});
  const clear = el("button", null, "search-clear", {type: "button", "aria-label": "職員の検索語を消す", hidden: true}, icon("close"));
  const field = el("div", null, "search-entry", icon("search"), search, clear);
  const count = el("span", "", "recipient-count", {role: "status"});
  const review = el("button", "", "button recipient-review", {type: "button"});
  recipients.append(el("div", null, "recipient-filter", field, count, review));
  let reviewing = false, visible = [];
  function update(resetScroll = false) {
    const key = directoryKey(search.value);
    const id = key.match(/^(?:職員id|id)?([0-9]+)$/)?.[1];
    let picked = 0;
    visible = [];
    for (const {input, row, qualifier, terms} of checks) {
      if (input.checked) picked++;
      const match = reviewing ? input.checked : id ? input.value === id : terms.some(t => t.includes(key));
      row.hidden = !match;
      if (!match) continue;
      if (qualifier) qualifier.hidden = !reviewing && !id;
      visible.push(input);
    }
    field.hidden = reviewing;
    clear.hidden = !search.value;
    review.hidden = !reviewing && !picked;
    review.textContent = reviewing ? "一覧に戻る" : picked + "人を確認";
    review.setAttribute("aria-label", reviewing ? "職員の一覧に戻る" : "選択した" + picked + "人を確認");
    count.className = !reviewing && (!visible.length || picked > MESSAGE_SELECTION_LIMIT) ? "recipient-note"
      : reviewing || !picked ? "recipient-count" : "sr-only";
    count.textContent = picked > MESSAGE_SELECTION_LIMIT ? "選択は" + MESSAGE_SELECTION_LIMIT + "人までです（現在" + picked + "人）。"
      : reviewing ? "選択した職員 " + picked + "人"
      : visible.length ? "候補 " + visible.length + "人" : "該当する職員がいません。";
    if (resetScroll) choices.scrollTop = 0;
  }
  function setReview(next) {
    reviewing = next;
    update(true);
  }
  function reset() {
    search.value = "";
    setReview(false);
  }
  clear.onclick = () => {reset(); search.focus();};
  review.onclick = () => {
    setReview(!reviewing);
    if (!reviewing) search.focus();
  };
  const composing = bindDirectorySearch(search, () => update(true));
  recipients.onkeydown = event => {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 || composing()) return;
    if (event.key === "Enter" && event.target === search) {
      event.preventDefault();
      visible[0]?.focus();
    } else if (event.key === "Escape" && (reviewing || search.value)) {
      event.preventDefault();
      event.stopPropagation();
      if (reviewing) setReview(false);
      else reset();
      search.focus();
    }
  };
  bindDirectoryArrows(recipients, (target, down) => {
    if (composing()) return;
    const control = reviewing ? review : search;
    if (target === control) return down ? visible[0] : null;
    const i = visible.indexOf(target);
    if (i >= 0) return down ? visible[i + 1] : visible[i - 1] || control;
  });
  function checked(input) {
    const previous = visible.indexOf(input);
    update();
    if (reviewing && !input.checked && previous >= 0) (visible[previous] || visible.at(-1) || review).focus();
  }
  return {reset, checked, review: () => setReview(true), choose() {setReview(false); return search;}};
}

function messageEditor(draft, patient, changed) {
  const channels = {general: "事業所全体", patient: "患者連絡（全体）", direct: "個別連絡"};
  const channel = el("select", null, "", {name: "channel", "data-no-draft": "true"}, composeOptions(channels));
  const audience = el("span", "", "chip chip-info compose-channel", {role: "status"});
  const priority = el("select", null, "", {name: "priority", "data-draft-change": "true"}, composeOptions(MSG_PRIORITIES));
  const title = el("input", null, "", {name: "title", type: "text", maxLength: 120, autocomplete: "off"});
  const body = el("textarea", null, "", {name: "body", rows: 3, maxLength: 2000, required: true, placeholder: "申し送りや相談内容"});
  const counter = attachCharCounter(body);
  const needs = el("input", null, "", {type: "checkbox", name: "needs_resolution"});
  const pinned = el("input", null, "", {type: "checkbox", name: "pinned"});
  const choices = el("div", null, "collab-mention-picks", {role: "group", "aria-label": "職員の候補"});
  const selected = el("span", "", "compose-selected");
  const legend = el("strong");
  const recipients = el("details", null, "compose-recipients", el("summary", null, "", legend, selected));
  const people = collabStaff(), matcher = buildMentionMatcher(people);
  const staff = people.filter(s => s.id !== hc.actor);
  const missing = draft.mentions.filter(id => !staff.some(s => s.id === id));
  for (const id of missing) staff.push({id, label: "在籍未確認（職員ID " + id + "）"});
  const checks = staff.map(({id, label, name = "在籍未確認", kana}) => {
    const input = el("input", null, "", {type: "checkbox", name: "mentions", value: String(id)});
    const tag = el("span", "（職員ID " + id + "）", "compose-staff-id", {hidden: label === name});
    const row = el("label", null, "collab-mention-chip", input, el("span", name, "", tag));
    choices.append(row);
    return {input, id, label, row, qualifier: tag.hidden ? tag : null, terms: [name, kana].map(directoryKey)};
  });
  const filter = recipientFilter(recipients, choices, checks);
  // Enter after moving from search selects the focused person, never the form's send button.
  choices.onkeydown = event => {
    if (event.key !== "Enter" || event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.target.type !== "checkbox") return;
    event.preventDefault();
    if (!event.repeat && !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) event.target.click();
  };
  recipients.append(choices);
  if (!checks.length) choices.append(el("span", "選べる職員がいません。", "hc-quiet"));
  const tokens = el("div", null, "compose-tokens");
  for (const name of ["@当番", "@全員"]) {
    tokens.append(el("button", name, "chip chip-info", {type: "button", onclick: () => insertAtCursor(body, name)}));
  }
  const warning = el("p", "", "compose-audience", {role: "status"});
  const menu = composerMenu(MESSAGE_TEMPLATES, tpl => {
    if (!title.value.trim()) title.value = tpl.title;
    body.value = (body.value ? body.value + "\n" : "") + tpl.body;
    priority.value = tpl.priority;
    needs.checked = tpl.needsResolution;
    counter.update(); changed(); body.focus();
  });
  const actions = el("div", null, "compose-flags",
    el("label", null, "notif-pref-row", needs, icon("chat"), el("span", "要返答")),
    el("label", null, "notif-pref-row", pinned, icon("pin"), el("span", "ピン留め")),
    actionHelp("要返答とピン留め", "要返答にすると解決まで追跡できます。ピン留めした連絡は一覧の上部に表示されます。"));
  const bodyLabel = reviewField("本文（必須）", attachMentionAutocomplete(body));
  bodyLabel.firstChild.append(counter.node, el("small", "MCSには送信しません", "compose-scope"));
  const fields = el("div", null, "compose-fields compose-message",
    el("div", null, "compose-address", reviewField("共有先", channel), reviewField("重要度", priority), patient?.node),
    el("div", null, "compose-title", reviewField("件名", title), menu),
    bodyLabel, warning,
    el("div", null, "compose-tools", recipients, tokens, actions));
  let priorChannel;
  function hints() {
    const direct = channel.value === "direct";
    if (channel.value !== priorChannel) recipients.open = direct || checks.some(entry => entry.input.checked);
    priorChannel = channel.value;
    const heading = direct ? "宛先（必須）" : "職員に通知";
    if (legend.textContent !== heading) legend.textContent = heading;
    const picked = checks.filter(entry => entry.input.checked);
    const addresses = picked.length > 2 ? picked.length + "人を選択" : picked.map(entry => entry.label).join("、");
    if (selected.textContent !== addresses) selected.textContent = addresses;
    patient?.require(channel.value === "patient");
    tokens.hidden = direct;
    const addressesInBody = body.value.split(/\r?\n/).flatMap(line => textMentions(line, matcher));
    const all = direct && addressesInBody.some(t => t.all), duty = direct && addressesInBody.some(t => t.duty);
    const label = channels[channel.value] + (all ? "・@全員" : duty ? "・@当番" : "");
    if (audience.textContent !== label) audience.textContent = label;
    const feedback = addressesInBody.some(t => t.ambiguous) ? HC_ERRORS.mention_target
      : !direct ? (picked.length || addressesInBody.length ? "この連絡は事業所全体に表示されます。" : "")
      : all ? "本文の @全員 で在籍職員全員が宛先に含まれます。"
      : duty ? "本文の @当番 で現在の当番職員も宛先に含まれます。"
      : addressesInBody.length ? "本文のメンションも個別連絡の宛先になります。" : "";
    if (warning.textContent !== feedback) warning.textContent = feedback;
  }
  function fill(raw) {
    channel.value = raw.channel; priority.value = raw.priority;
    title.value = raw.title; body.value = raw.body;
    needs.checked = raw.needsResolution; pinned.checked = raw.pinned;
    for (const entry of checks) entry.input.checked = raw.mentions.includes(entry.id);
    filter?.reset();
    priorChannel = null;
    counter.update(); hints();
  }
  function read() {
    return {channel: channel.value, priority: priority.value, title: title.value, body: body.value,
      needsResolution: needs.checked, pinned: pinned.checked, mentions: checks.filter(e => e.input.checked).map(e => e.id)};
  }
  function problem(raw) {
    if (!raw.body.trim()) return [body, "本文を入力してください。"];
    if (raw.body.length > 2000) return [body, "本文は2,000文字までです。"];
    const stale = checks.find(entry => entry.input.checked && missing.includes(entry.id));
    if (stale) {
      recipients.open = true;
      filter?.review();
      return [stale.input, "在籍を確認できない宛先を外してください。"];
    }
    if (raw.mentions.length > MESSAGE_SELECTION_LIMIT) {
      recipients.open = true;
      filter?.review();
      return [recipients.firstChild, "宛先の選択は" + MESSAGE_SELECTION_LIMIT + "人までです。"];
    }
    if (raw.channel === "direct" && !raw.mentions.length && !/[@＠]\S+/.test(raw.body)) {
      recipients.open = true;
      return [filter?.choose() || checks[0]?.input || recipients.firstChild, "宛先を選ぶか、本文に @氏名 を入力してください。"];
    }
    if (patient && raw.channel === "patient" && !patient.value) return [patient.pick, "関連患者を選んでください。"];
  }
  function values(raw) {
    return {channel: raw.channel, priority: raw.priority, title: raw.title.trim(), body: raw.body.trim(),
      needs_resolution: raw.needsResolution, pinned: raw.pinned, mentions: raw.mentions};
  }
  fill(draft);
  for (const control of [channel, priority, needs, pinned]) control.onchange = changed;
  for (const {input} of checks) input.onchange = () => {filter?.checked(input); changed();};
  for (const control of [title, body]) control.addEventListener("input", changed);
  return {fields, fill, read, hints, audience, problem, values, first: body, shortcuts: [body], text: ["title", "body"],
    assign(id) {if (id && channel.value === "general") channel.value = "patient";}};
}

function freshTaskDraft() {
  return {open: false, priority: "normal", patientId: null, title: "", detail: "", checklist: "",
    assignee: "", dueDate: siteToday(), dueTime: "", dueState: ""};
}

// A version-zero entry means today. Missing or unreadable settings require a decision before sending.
async function taskDueDays() {
  try {
    const data = await api("hc/settings", {module: "core"});
    const entry = data?.settings?.[TASK_DUE_SETTING];
    if (entry?.version === 0) return 0;
    const days = entry?.value;
    if (Number.isInteger(entry?.version) && entry.version > 0
        && Number.isInteger(days) && days >= 1 && days <= 90) return days;
  } catch { /* Leave the displayed date available for manual selection. */ }
  return null;
}

function taskEditor(draft, patient, changed, {visitOrigin = false} = {}) {
  const title = el("input", null, "", {name: "title", type: "text", maxLength: 160, required: true, autocomplete: "off"});
  const assignee = el("select", null, "", {name: "assignee", "data-no-draft": "true"}, new Option("未割当", ""),
    collabStaff().map(({id, label}) => new Option(label + (id === hc.actor ? "（自分）" : ""), String(id))));
  const missing = draft.assignee && ![...assignee.options].some(o => o.value === draft.assignee) ? draft.assignee : null;
  if (missing) assignee.append(new Option("在籍未確認（職員ID " + missing + "）", missing));
  const priority = el("select", null, "", {name: "priority", "data-draft-change": "true"}, composeOptions(TASK_PRIORITIES));
  const date = el("input", null, "", {name: "due_date", type: "date"});
  const dueHint = el("p", "", "hc-quiet", {role: "status", hidden: true});
  const time = el("input", null, "", {name: "due_time", type: "time"});
  date.addEventListener("input", () => {date.dataset.userEdited = "1";});
  time.addEventListener("input", () => {time.dataset.userEdited = "1";});
  const steps = el("textarea", null, "", {name: "checklist", rows: 2, maxLength: 1500, placeholder: "1行に1項目"});
  const detail = el("textarea", null, "", {name: "detail", rows: 2, maxLength: 2000, placeholder: "背景・申し送りメモ"});
  // #2043 訪問起点の作成に限り「返答を確認」を1項目だけ加える。期限は事業所の翌暦日で日付だけを示し、
  // 既定で入った訪問開始時刻は引き継がず空にする（当日の訪問時刻のままでは期限を過ぎているため）。
  // 翌営業日ではなく暦日で、休日の自動繰越はしない。
  const templates = visitOrigin ?
    [...TASK_TEMPLATES, {label: `返答を確認（期限は翌日 ${shiftDay(siteToday(), 1)}）`, title: "返答を確認",
      checklist: "", dueTomorrow: true, clearTime: true}] :
    TASK_TEMPLATES;
  const menu = composerMenu(templates, tpl => {
    if (!title.value.trim()) title.value = tpl.title;
    steps.value = (steps.value.trim() ? steps.value.trimEnd() + "\n" : "") + tpl.checklist;
    // 人が変更した値は上書きしない。既定で入った訪問日・訪問開始時刻だけを入れ替える。
    if (tpl.dueTomorrow && !date.dataset.userEdited) date.value = shiftDay(siteToday(), 1);
    if (tpl.clearTime && !time.dataset.userEdited) time.value = "";
    changed(); title.focus();
  });
  const fields = el("div", null, "compose-fields compose-task",
    el("div", null, "compose-title", reviewField("タスク名（必須）", title), menu),
    el("div", null, "compose-address", reviewField("担当者", assignee), reviewField("優先度", priority), patient?.node),
    el("div", null, "collab-due-row", reviewField("期限日", date), reviewField("時刻", time)), dueHint,
    el("div", null, "compose-notes", reviewField("チェックリスト", steps), reviewField("詳細", attachMentionAutocomplete(detail))));
  function fill(raw) {
    title.value = raw.title; priority.value = raw.priority; assignee.value = raw.assignee;
    steps.value = raw.checklist; detail.value = raw.detail;
    date.value = raw.dueDate; time.value = raw.dueTime;
  }
  function read() {
    return {title: title.value, priority: priority.value, assignee: assignee.value, checklist: steps.value, detail: detail.value,
      dueDate: date.value, dueTime: time.value};
  }
  const split = raw => raw.checklist.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  function problem(raw) {
    if (!raw.title.trim()) return [title, "タスク名を入力してください。"];
    if (raw.assignee === missing) return [assignee, "担当者の在籍を確認できません。選び直してください。"];
    if (raw.dueTime && !raw.dueDate) return [date, "時刻を指定する場合は期限日も入力してください。"];
    const lines = split(raw);
    if (lines.length > 30 || steps.value.length > 1500 || lines.some(line => line.length > 160))
      return [steps, "チェックリストは30項目、各160文字、全体で1,500文字までです。"];
  }
  function values(raw) {
    return {title: raw.title.trim(), priority: raw.priority, assignee_staff_id: raw.assignee ? Number(raw.assignee) : null,
      checklist: split(raw), detail: raw.detail.trim(), due_date: raw.dueDate || null, due_time: raw.dueTime};
  }
  fill(draft);
  for (const input of [title, steps, detail, time]) input.addEventListener("input", changed);
  for (const input of [assignee, priority, time]) input.onchange = changed;
  return {fields, fill, read, problem, values, date, dueHint, first: title, shortcuts: [steps, detail], text: ["title", "checklist", "detail"]};
}

function composeContext(preset) {
  const parts = [];
  if (preset.patientId) parts.push(ledgerIdentity(preset.patientName, preset.patientId));
  else if (preset.patientName) parts.push(preset.patientName);
  if (preset.projectId) parts.push("MCS ID " + preset.projectId);
  if (preset.mcsMessageId) parts.push("投稿 #" + preset.mcsMessageId);
  if (preset.sourceMessageId) parts.push("元のメッセージ #" + preset.sourceMessageId);
  if (preset.contextNote) parts.push(preset.contextNote);
  return parts.join(" · ");
}

function composeDraft(task, actor) {
  if (!task) return getActorMessageDraft(actor);
  const drafts = collabState.taskDraftsByActor;
  if (!drafts.has(actor)) drafts.set(actor, freshTaskDraft());
  return drafts.get(actor);
}

// A send belongs to the operator's draft even if they visit another tab before it settles.
function buildComposer(kind, {onCreated, preset = null}) {
  const actor = hc.actor, task = kind === "task", quick = preset !== null;
  const initial = task ? freshTaskDraft() : freshMessageDraft();
  const caption = task ? "タスク追加" : "事業所内で連絡";
  const related = preset?.patientId || preset?.projectId;
  if (quick) {
    initial.title = preset.defaultTitle || "";
    // A suggestion stays in the field to be changed or cleared; preset.patientId is fixed context instead.
    initial.patientId = preset.suggestedPatientId || null;
    if (task) {
      initial.detail = preset.defaultDetail || "";
      initial.dueDate = preset.dueDate || siteToday();
      initial.dueTime = preset.dueTime || "";
    } else {
      initial.needsResolution = Boolean(preset.needsResolution);
      initial.channel = preset.channel || (related ? "patient" : "general");
    }
  }
  const draft = quick ? {...initial} : composeDraft(task, actor);
  if (task && !quick && !pageDrafts.has(draft) && !draft.pending) {
    draft.dueDate = initial.dueDate;
    draft.dueState = "";
  } else if (task && ["default", "unavailable"].includes(draft.dueState)) {
    // A tab switch rebuilds the form, but the retained draft already resolved its default.
    initial.dueDate = draft.dueDate;
  }
  const owner = quick ? el("dialog", null, "action-review compose-dialog", {"aria-label": caption})
    : el("details", null, "card collab-composer", {open: Boolean(draft.open)});
  const form = el("form", null, quick ? "" : "collab-form", {autocomplete: "off"});
  const submit = el("button", null, "button button-primary", {type: "submit"},
    icon(task ? "task" : "chat"), el("span", task ? "タスクを作成" : "送信"));
  const status = el("p", "", "state-note", {role: "alert", tabIndex: -1});
  const resend = el("button", "同じ内容で再送", "button", {type: "button", hidden: true});
  const badge = chip("下書きあり", "info");
  const discard = el("button", quick ? "キャンセル" : "下書きを破棄", quick ? "button" : "text-button", {type: "button"});
  let edits = 0;
  const patient = preset?.patientId ? null : composerPatient(draft.patientId, (id, dropped = false) => {
    if (dropped) initial.patientId = null;
    editor.assign?.(id);
    if (dropped) remember();
    else changed();
  }, {suggested: Boolean(initial.patientId), onVerified: bindComposer});
  const editor = (task ? taskEditor : messageEditor)(draft, patient, changed, {visitOrigin: Boolean(preset?.visitId)});
  let dueRead = null, reviewingDue = false;
  const raw = () => ({...editor.read(), patientId: patient?.value || null});
  // A restored message never picks its audience. Select the same patient and recipients first.
  const audience = collabDraftAudience();
  let boundTarget;
  function bindComposer() {
    if (draft.pending || draft.uncertain || draft.expired || (patient?.value && !patient.ready)) return;
    const target = [task ? "taskNew" : "messageNew", quick, preset?.patientId || patient?.value || null,
      preset?.projectId, preset?.mcsMessageId, preset?.visitId, preset?.sourceMessageId,
      task ? draft.assignee : draft.channel, draft.mentions];
    const key = JSON.stringify(target);
    if (key === boundTarget) return;
    boundTarget = key;
    audience.bind(form, target);
  }
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const dirty = () => Boolean(draft.expired) || draft.dueState === "manual" ||
    Object.entries(raw()).some(([key, v]) => !same(v, initial[key]));
  const active = () => owner.isConnected && hc.actor === actor && (!quick || owner.open);
  const notice = task ? "タスクを登録しました。" : "事業所内に連絡しました。";
  const sending = task ? "作成中…" : "送信中…";
  const help = actionHelp(task ? "タスクの作成" : "事業所内への連絡", task
    ? "手順は1行ずつ入力します。詳細の @ で職員を指定できます。Ctrl または ⌘ と Enter で作成します。"
    : "本文の @ で職員を指定できます。個別連絡は宛先とメンション先に届きます。Ctrl または ⌘ と Enter で送信します。");
  function payload(fields) {
    const values = editor.values(fields);
    if (fields.patientId || preset?.patientId) values.patient_id = fields.patientId || preset.patientId;
    if (preset?.projectId) values.project_id = preset.projectId;
    if (preset?.mcsMessageId) values.mcs_message_id = preset.mcsMessageId;
    if (task && preset?.visitId) values.visit_id = preset.visitId;
    if (task && preset?.sourceMessageId) values.source_message_id = preset.sourceMessageId;
    return values;
  }
  function refresh() {
    bindComposer();
    const modified = dirty();
    if (quick) trackEditor(form, modified, caption);
    else trackPageDraft(draft, modified || draft.pending, caption);
    badge.hidden = owner.open || !modified;
    if (!quick) discard.hidden = !modified;
    editor.hints?.();
    if (task) {
      const hint = draft.dueState === "unavailable" ? "事業所の期限設定を取得できませんでした。期限日を確認してください。"
        : dueRead && !draft.dueState ? "事業所の期限設定を確認しています…" : "";
      editor.dueHint.hidden = !hint;
      if (editor.dueHint.textContent !== hint) editor.dueHint.textContent = hint;
    }
    if (status.textContent !== (draft.error || "")) status.textContent = draft.error || "";
    // A keyed uncertain send owns the composer until the same key resolves it: a different
    // post would drop the only handle that can confirm or deduplicate the first one. The
    // resend stays visible regardless of the current input because it resends that original.
    const keyed = Boolean(draft.uncertain && draft.uncertainKey);
    // A retry always uses the original payload, even if the open draft has since changed.
    if (editor.audience) editor.audience.hidden = keyed;
    submit.disabled = Boolean(draft.pending || reviewingDue || keyed || draft.expired);
    resend.hidden = !(keyed && !draft.pending);
  }
  function changed() {
    ++edits;
    remember();
  }
  function remember() {
    if (!active()) return;
    Object.assign(draft, raw());
    if (!quick) draft.open = owner.open;
    if (!draft.uncertain && !draft.expired) draft.error = "";
    refresh();
  }
  async function discardChanges() {
    if (!active() || draft.pending) return;
    const at = edits, original = raw(), level = hc.meta?.write_level, {mode, csrf} = hc;
    const automaticDate = task && draft.dueState !== "manual" && original.dueDate === initial.dueDate;
    const suggested = patient?.suggested && original.patientId === initial.patientId;
    // A confirmation covers one editing session, even when a user changes a field back to its original value.
    const check = collabDraftAudience().checkTarget(() => {
      if (!active() || draft.pending || edits !== at || hc.meta?.write_level !== level ||
          hc.mode !== mode || hc.csrf !== csrf) return false;
      if (automaticDate && ["default", "unavailable"].includes(draft.dueState)) original.dueDate = initial.dueDate;
      if (suggested && !initial.patientId) original.patientId = null;
      return same(original, raw());
    }, "破棄");
    if (dirty() && !await reviewAction({
      title: "入力中の下書きを破棄しますか？", fields: [], accept: "破棄する",
    })) return;
    if (check(true)) return;
    // Closing the quick dialog leaves any unselected previous draft untouched.
    const clearing = clearEditorDraft(form, {discard: true, leaving: quick});
    if (clearing && check(await clearing)) return;
    if (quick) {owner.close(); return;}
    // A discarded draft may belong to a previous directory. Start the next input with a fresh read.
    boundTarget = null;
    Object.assign(initial, task ? freshTaskDraft() : freshMessageDraft());
    Object.assign(draft, initial, {open: owner.open, error: "", uncertain: null, uncertainKey: null, uncertainAt: null});
    draft.expired = false;
    editor.fill(draft); patient?.reset(); loadDueDate(); refresh(); editor.first.focus();
  }
  discard.onclick = discardChanges;

  async function send(current, values, reuseKey = null) {
    // Only the original request key can settle a lost response. Retire its recoverable copy before posting.
    let stamp = reuseKey ? draft.uncertainDirectory : null;
    if (!reuseKey && form.dataset.draftBound) {
      const check = audience.checkTarget(() => active() && notifEnabled() && same(current, raw()));
      let retired;
      [retired, stamp] = await Promise.all([retireEditorDraft(form).catch(() => false), audience.stamp()]);
      if (retired) boundTarget = null;
      const problem = check(retired && stamp);
      if (problem) {
        draft.pending = null;
        draft.error = problem;
        return {saved: false};
      }
    }
    const startedAt = Date.now();
    const op = kind + ".create";
    const key = reuseKey || (hc.meta?.request_key_ops?.includes?.(op) ? newRequestKey() : null);
    const body = key ? {values, request_key: key} : {values};
    if (stamp) body.draft_directory = stamp;
    try {
      const data = await hcPost(op, body, {quiet: true,
        verify: result => Number.isSafeInteger(result?.record?.[kind + "_id"]) && result.record[kind + "_id"] > 0});
      if (active()) Object.assign(draft, raw());
      // A retry sends the original payload, not the fields present when retry was pressed.
      // Keep the new draft intact when it differs from the message or task just confirmed.
      const edited = reuseKey ? !same(payload(draft), values)
        : Object.keys(current).some(key => !same(draft[key], current[key]));
      if (edited && !reuseKey) {
        for (const key of editor.text) if (draft[key] === current[key]) draft[key] = "";
      } else if (!edited) {
        Object.assign(initial, task ? freshTaskDraft() : freshMessageDraft());
        Object.assign(draft, initial);
        dueRead = null;
      }
      if (!quick) trackPageDraft(draft, edited, caption);
      draft.uncertain = null; draft.uncertainKey = null; draft.uncertainAt = null; draft.error = "";
      return {saved: true, record: data?.record, edited};
    } catch (err) {
      offerMentionDirectory(err, form, editor.shortcuts.at(-1));
      if (err.code === "outcome_unknown" || (reuseKey && !err.requestKeyUnused)) {
        draft.uncertainDirectory = stamp;
        draft.uncertain = values;
        draft.uncertainKey = key && !err.requestKeyUnused ? key : null;
        draft.uncertainAt = draft.uncertainKey ? (draft.uncertainAt ?? startedAt) : null;
        draft.error = draft.uncertainKey
          ? (task ? "作成結果を確認できません。「同じ内容で再送」を押すと二重登録せず安全に再送できます。"
            : "送信結果を確認できません。「同じ内容で再送」を押すと二重送信せず安全に再送できます。")
          : (task ? "作成結果を確認できません。タスク一覧を更新し、登録状況を確認してください。"
            : "送信結果を確認できません。「連絡・タスク」の「事業所内連絡」を更新して、送信状況を確認してください。");
      } else if (err.fields?.includes("mentions")) {
        draft.uncertain = null; draft.uncertainKey = null; draft.uncertainAt = null;
        draft.error = "宛先を確認してください。個別連絡にはほかの在籍職員を指定します。";
      } else {
        if (err.requestKeyUnused) {draft.uncertain = null; draft.uncertainKey = null; draft.uncertainAt = null;}
        draft.error = err.message || "保存できませんでした。";
      }
      return {saved: false};
    } finally {
      draft.pending = null;
    }
  }

  async function observe(pending) {
    const controls = quick ? setFormControlsLocked(form, true) : null;
    setButtonBusy(submit, true, sending);
    discard.disabled = true;
    resend.disabled = true;
    const result = await pending;
    if (!active()) return;
    if (quick) setFormControlsLocked(form, false, controls);
    setButtonBusy(submit, false);
    discard.disabled = false;
    resend.disabled = false;
    if (!result.saved) {refresh(); status.focus(); return;}
    editor.fill(draft);
    if (!draft.patientId) patient?.reset();
    if (result.edited) editor.first.dispatchEvent(new Event("input", {bubbles: true}));
    if (!result.edited) {
      if (quick) owner.close();
      else {owner.open = false; owner.firstChild.focus({preventScroll: true});}
    }
    refresh();
    if (quick && task && result.record?.assignee_staff_id === null) {
      const id = result.record.task_id, actor = hc.actor;
      showActionToast("未割当で作成しました", "担当を決める", () => leaveNotificationPrefs($("notif-drawer"), () => {
        if (actor !== hc.actor) return false;
        if (notifState.open) dismissNotifDrawer(true);
        return setScreen("collab", {section: "tasks", id});
      }), {expires: 0});
    } else if (quick) showNotice(notice, "info");
    notifState.pollEtag = "";
    broadcastNotifSync();
    pollNotifications({force: true});
    if (quick && hc.mode === "collab" && !preset.onCreated) refreshActiveCollabTab({background: true});
    onCreated?.(result.record || null);
  }

  resend.onclick = () => {
    if (!active() || draft.pending || !draft.uncertain || !draft.uncertainKey || !notifEnabled()) return;
    if (draft.uncertainAt && Date.now() - draft.uncertainAt > RESEND_WINDOW_MS) {
      // Past the server's retention the key is gone, so a resend would store a second copy.
      draft.uncertain = null; draft.uncertainKey = null; draft.uncertainAt = null;
      draft.expired = true;
      draft.error = "最初の送信から時間がたったため、送り直していません。二重に登録しないよう、画面を更新して記録を確かめてください。";
      refresh();
      return;
    }
    const current = raw();
    draft.error = ""; status.textContent = "";
    draft.pending = send(current, draft.uncertain, draft.uncertainKey);
    return observe(draft.pending);
  };

  // A second press while the suggestion is being checked would otherwise send before its notice is read.
  let checkingPatient = false;
  form.onsubmit = async event => {
    event.preventDefault();
    if (!active() || draft.pending || submit.disabled || !notifEnabled() || checkingPatient) return;
    if (patient?.suggested) {
      if (!patient.ready) {
        status.textContent = "関連患者を確認しています…";
        checkingPatient = true;
        try {await patient.restore();} finally {checkingPatient = false;}
        if (!active()) return;
      }
      if (patient.unannounced()) {
        status.textContent = "関連患者の候補を確認できなかったため、外しました。" +
          (raw().channel === "patient" ? "関連患者を選び直すか、共有先を変えてください。" : "患者を付けずに進めるには、もう一度押してください。");
        status.focus(); return;
      }
    }
    const displayed = raw();
    if (task && !dueRead && !draft.dueState) loadDueDate();
    const waiting = !draft.dueState && dueRead;
    if (waiting) await waiting;
    if (!active() || draft.pending || submit.disabled || !notifEnabled() || (waiting && waiting !== dueRead)) return;
    const current = raw();
    if (waiting && !same({...displayed, dueDate: current.dueDate}, current)) return;
    const problem = patient && !patient.ready ? [patient.pick, "関連患者を確認してください。"] : editor.problem(current);
    if (problem) {
      status.textContent = problem[1]; problem[0].focus(); return;
    }
    const values = payload(current);
    if (draft.uncertain && same(draft.uncertain, values)) return;
    if (task && (draft.dueState === "unavailable" || displayed.dueDate !== current.dueDate)) {
      reviewingDue = true;
      refresh();
      let accepted;
      try {
        accepted = await reviewAction({
          title: "期限日を確認してください",
          fields: [["タスク名", current.title], ["期限", [current.dueDate, current.dueTime].filter(Boolean).join(" ") || "期限なし"]],
          description: draft.dueState === "unavailable" ? "事業所の期限設定を取得できませんでした。" : "事業所の設定を確認中に期限日が変わりました。",
          accept: "この期限で作成",
        });
      } finally {
        reviewingDue = false;
        if (active()) refresh();
      }
      if (!accepted || !active() || draft.pending || submit.disabled || !notifEnabled() || !same(current, raw())) return;
    }
    Object.assign(draft, current);
    draft.error = ""; status.textContent = "";
    draft.pending = send(current, values);
    return observe(draft.pending);
  };
  for (const box of editor.shortcuts) bindCtrlEnterSubmit(box, form);

  // Each new task reads the current setting, including after discard. Only the latest read
  // owns the initial date. A visit or an operator's explicit date (even today) wins.
  function loadDueDate() {
    if (!task || preset?.dueDate || draft.pending || draft.dueState) return;
    const baseline = draft.dueDate;
    const read = taskDueDays().then(days => {
      if (dueRead !== read || !active()) return;
      if (draft.dueDate !== baseline || editor.date.value !== baseline) return;
      draft.dueState = days === null ? "unavailable" : "default";
      editor.date.value = draft.dueDate = initial.dueDate = shiftDay(siteToday(), days || 0);
      refresh();
    });
    dueRead = read;
  }
  if (task) {
    // Focus may precede or follow the settings read. Only a preset date identifies the source.
    if (!preset?.dueDate) editor.date.setAttribute("data-draft-clock", "");
    // An asynchronously supplied default is not an edit. Explicitly choosing even today's date is.
    editor.date.draftChanged = () => draft.dueState === "manual" || editor.date.value !== initial.dueDate;
    editor.date.onchange = () => {
      if (!active()) return;
      dueRead = null;
      draft.dueState = "manual";
      changed();
    };
    editor.date.addEventListener("input", editor.date.onchange);
  }

  if (quick) {
    const context = composeContext(preset);
    const head = el("div", null, "review-header", el("h2", caption), editor.audience,
      context ? el("p", context, "review-subject") : null,
      preset.fromDirect ? el("p", "このタスクは事業所内で共有されます。", "compose-audience") : null);
    const content = el("div", null, "review-content", preset.source?.(), editor.fields);
    const details = el("div", null, "review-details", {role: "region", "aria-label": caption}, head, content);
    form.append(details, el("div", null, "review-actions", status, resend, help, discard, submit));
    owner.oncancel = event => {event.preventDefault(); discardChanges();};
    owner.append(form); document.body.append(owner);
    bindComposer();
    owner.showModal();
    const viewport = fitReviewViewport(owner);
    const layout = globalThis.ResizeObserver && fitReview(details, head, content);
    owner.onclose = () => {
      layout?.disconnect(); viewport?.abort();
      trackEditor(form, false); owner.remove();
      // The mobile trigger can disappear when the window widens while editing.
      if (preset.opener && document.activeElement === document.body && hc.actor === actor && notifEnabled()) {
        preset.opener.focus({preventScroll: true});
        if (document.activeElement === document.body) $("notif-bell").focus({preventScroll: true});
      }
    };
    editor.first.focus();
    patient?.restore();
  } else {
    const summary = el("summary", null, "collab-composer-summary", icon("plus"), el("span", caption), editor.audience, badge);
    form.append(editor.fields, el("div", null, "collab-form-actions", submit, resend, help, discard, status));
    owner.append(summary, form);
    let open = owner.open;
    owner.addEventListener("toggle", () => {
      if (!active()) return;
      if (owner.open && !open) {
        if (task && !draft.pending && !dirty()) {
          draft.dueDate = initial.dueDate = siteToday();
          draft.dueState = "";
          editor.fill(draft);
        }
        loadDueDate();
        patient?.restore();
      }
      draft.open = open = owner.open;
      refresh();
    });
    if (open) patient?.restore();
  }
  if (owner.open) loadDueDate();
  refresh();
  if (draft.pending) observe(draft.pending);
  return owner;
}

function openQuickMessageDialog(preset = {}) {
  if (notifEnabled()) buildComposer("message", {preset, onCreated: preset.onCreated});
}

function openQuickTaskDialog(preset = {}) {
  if (notifEnabled()) buildComposer("task", {preset, onCreated: preset.onCreated});
}

// Use the same blank drafts as the notification drawer. On a local screen the
// first operator choice must go through the account menu and its normal guards.
function installQuickCreate() {
  const controls = $("hc-create"), account = $("hc-account"), actor = $("hc-actor");
  if (controls.dataset.bound) return;
  controls.dataset.bound = "1";
  let afterChoice = null;
  const opener = controls.querySelector("summary");
  function begin(compose) {
    if (controls.hidden || hc.readOnly) return;
    controls.open = false;
    const start = () => {
      opener.focus({preventScroll: true});
      compose({opener});
    };
    if (notifEnabled()) return start();
    if (hc.actor || hc.resident) return;
    afterChoice = () => {
      account.open = false;
      start();
    };
    chooseOperator();
  }
  account.addEventListener("toggle", () => {if (!account.open) afterChoice = null;});
  actor.addEventListener("change", () => {
    const start = afterChoice;
    afterChoice = null;
    if (account.open && notifEnabled() && String(hc.actor) === actor.value) start?.();
  });
  $("create-message").onclick = () => begin(openQuickMessageDialog);
  $("create-task").onclick = () => begin(openQuickTaskDialog);
}

function taskVisitLabel(visit, compact = false) {
  const parts = [visit.visit_id && `訪問番号 ${visit.visit_id}`, VISIT_STATUS[visit.status]];
  if (!compact && visit.visit_date) parts.push([longDay(visit.visit_date), visit.start_time].filter(Boolean).join(" "));
  return parts.filter(Boolean).join(" ・ ");
}

// Quick task creation from a planned or recorded visit: patient, due date and visit context
// are prefilled, and the rest of the dialog behaves exactly like every other quick task.
function openVisitTaskDialog(visit, {onCreated = null} = {}) {
  const date = typeof visit.visit_date === "string" ? visit.visit_date : "";
  const context = [taskVisitLabel(visit), visit.kind ? kindLabel(visit.kind) : ""].filter(Boolean).join(" ・ ");
  // A past visit keeps the usual initial due date (today); the visit day is still named in the context line.
  const upcoming = date && date >= siteToday();
  openQuickTaskDialog({
    patientId: visit.patient_id,
    patientName: visit.patient_name,
    visitId: visit.visit_id,
    dueDate: upcoming ? date : "",
    dueTime: upcoming ? (visit.start_time || "") : "",
    contextNote: context,
    onCreated,
  });
}

function visitQuickTaskButton(visit, {onCreated = null} = {}) {
  const label = visitActionLabel("タスク作成", visit);
  return el("button", null, "button visit-task-open", {
    type: "button",
    title: label,
    "aria-label": label,
    onclick: () => openVisitTaskDialog(visit, {onCreated}),
  }, icon("task"), el("span", "タスク作成"));
}
hcNav.installQuickCreate = (...args) => installQuickCreate(...args);
