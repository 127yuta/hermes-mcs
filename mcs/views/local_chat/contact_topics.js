"use strict";
// A telephone checklist belongs to a single patient, recipient, operator and launch scope.
const topicActor = () => hc.actor == null ? {} : {actor: hc.actor};
function topicDenied(error) {
  return patientScopeDenied(error) || [401, 403].includes(error?.status) || ["forbidden", "auth_required", "actor_required",
    "not_qualified", "role_not_allowed", "staff_inactive"].includes(error?.code) ||
    Boolean(hc.deniedCodes?.includes(error?.code));
}
function topicStaff(row) {
  if (row.next_staff_name && !hc.staff.some(person => person.staff_id === row.next_staff_id)) {
    return row.next_staff_name + "（職員ID " + row.next_staff_id + "）";
  }
  return contactStaff(row);
}
function topicHandoffButtons(context, container = null) {
  const actions = [];
  for (const mod of hc.enabledModules()) {
    const provided = mod?.contactTopicHandoffs?.(context);
    if (Array.isArray(provided)) actions.push(...provided);
  }
  if (context.place === "list" || context.place === "form" || context.visitId) {
    actions.push({
      label: "訪問前の連絡画面を開く",
      open: () => {
        if (!context.guard()) return;
        return hc.openPatientVisits?.(context.patient.patient_id, context.visitId ?? null);
      },
    });
  }
  return actions.map(action => el("button", action.label, "text-button", {type: "button", onclick: () => {
    if (!context.guard()) return;
    const run = () => {
      if (!context.guard()) return;
      return action.open();
    };
    return container ? leaveEditors(container, run) : run();
  }}));
}
function contactTopics(patient, data, {current, saved, carryoverId = null}) {
  const id = patient.patient_id, chosen = new Map();
  const button = (text, onclick, cls = "text-button") => el("button", text, cls, {type: "button", onclick});
  const note = text => el("p", text, "hc-quiet");
  if (!hc.resident || !hc.actor) return note("用件をまとめて確認するには、職員としてサインインしてください。個別の連絡は「連絡を記録」から残せます。");
  const root = el("div", null, "contact-topics actor-restricted");
  const content = el("div"), result = el("div", null, "", {role: "status", tabIndex: -1});
  const options = contactChoices(data.recipients);
  for (const key of Object.keys(options)) {
    const same = Object.keys(options).filter(other => options[other] === options[key]);
    if (same.length > 1) for (const other of same) options[other] += "　窓口ID " + other.split(":")[1];
  }
  const recipient = field(["topic_recipient", "電話の相手", "select", {"": "相手を選択", ...options}], "", "call");
  const select = recipient.querySelector("select");
  let version = "", guard, pending, page = 0, separatePage = 0, opened = false;
  const label = "電話で聞く用件を選ぶ", toggle = button(label, () => {
    const pendingResult = content.querySelector('[data-call-pending="true"]');
    if (pendingResult) return pendingResult.focus();
    if (opened) return leaveEditors(root, () => {reset(); toggle.focus();});
    guard = contactGuard(id, current);
    opened = true;
    toggle.textContent = "用件の選択を閉じる";
    toggle.setAttribute("aria-expanded", "true");
    root.append(el("strong", patientRef(patient)[1]), recipient, result, content);
    select.focus();
  });
  function reset() {
    pending?.abort();
    chosen.clear();
    version = "";
    opened = false;
    select.value = "";
    select.disabled = false;
    toggle.textContent = label;
    toggle.setAttribute("aria-expanded", "false");
    result.textContent = "";
    content.replaceChildren();
    root.replaceChildren(toggle);
  }
  root.refreshActorRead = root.refreshActor = reset;
  // A write beside this form must not retire its unanswered request or its scoped retry.
  root.holdsCall = () => opened && guard() && canWriteNonclinical() && !!content.querySelector("form");
  reset();
  select.onchange = () => {
    chosen.clear();
    page = separatePage = 0;
    version = "";
    return load();
  };
  async function request(extra, target, render, retry) {
    pending?.abort();
    const controller = pending = new AbortController();
    const key = select.value, person = data.recipients.find(r => contactKey(r) === key);
    const valid = () => !controller.signal.aborted && opened && guard() && target.isConnected &&
      root.isConnected && hc.patient === id && select.value === key;
    if (!person || !valid()) return;
    target.replaceChildren(note("用件を確認しています…"));
    try {
      const answer = await patientApi("hc/contact-topics",
        {patient: id, recipient_kind: person.kind, recipient_id: person.id, ...topicActor(), ...extra}, controller.signal);
      if (!valid()) return;
      if ((version && answer.recipient_version !== version) || (answer.recipient && (
        contactKey(answer.recipient) !== key || person.name !== answer.recipient.name || person.phone !== answer.recipient.phone))) {
        reset();
        root.append(readProblem("連絡先が変わりました。画面を更新して相手を選び直してください。", null, saved));
        return;
      }
      version = answer.recipient_version;
      render(answer);
    } catch (error) {
      if (!valid()) return;
      if (topicDenied(error)) {reset(); return invalidatePatient();}
      if (error.code === "version_conflict") {
        if (extra.thread) return load(extra.thread);
        chosen.clear();
        content.replaceChildren(readProblem("連絡の記録が変わりました。画面を更新して用件を選び直してください。", error, saved));
      } else target.replaceChildren(readProblem("用件を読み込めませんでした。個別の連絡は下の履歴から開けます。", error, retry));
    }
  }
  function load(changed = null, pagingSeparate = false) {
    const restore = content.contains(document.activeElement);
    pending?.abort();
    content.replaceChildren();
    result.textContent = "";
    if (!select.value) return;
    const params = {offset: page, selected: [...chosen.keys()].join(",")};
    if (separatePage) params.separate_offset = separatePage;
    return request(params, content, answer => {
      separatePage = answer.separate_offset ?? 0;
      display(answer, pagingSeparate);
      if (pagingSeparate && !result.textContent) {
        content.querySelector(".topic-separate summary")?.focus();
        return;
      }
      if (Number.isInteger(changed)) {
        if (!result.textContent) result.textContent = "開こうとした用件に新しい記録があります。最新の一覧を確認してください。";
        result.focus();
      } else if (restore && document.activeElement === document.body) {
        content.querySelector(".topic-count")?.focus();
      }
    }, () => load(changed, pagingSeparate));
  }
  function display(answer, pagingSeparate) {
    const person = answer.recipient;
    let removed = 0;
    for (const [thread, selected] of chosen) {
      if (!answer.selected.some(row => row.thread_id === thread && row.source_stamp === selected.source_stamp && row.after === selected.after)) {
        chosen.delete(thread);
        removed++;
      }
    }
    const list = el("div"), original = el("div", null, "topic-source");
    const counter = el("span", null, "topic-count", {role: "status", tabIndex: -1});
    const record = button("選んだ用件を記録", () => {
      pending?.abort();
      select.disabled = true;
      const resume = () => {select.disabled = false; return load();};
      const valid = () => guard() && opened && root.isConnected && hc.patient === id && canWriteNonclinical();
      const form = topicCallForm(patient, data.choices, answer, [...chosen.values()], {valid, resume, saved, carryoverId});
      content.replaceChildren(form);
      form.querySelector("h4").focus();
    }, "button button-primary");
    const updateCount = () => {
      counter.textContent = `今回聞く用件　${chosen.size}件（10件まで）`;
      record.hidden = !chosen.size;
    };
    const lines = el("div", null, "topic-columns", list, original);
    function evidence(item, trigger) {
      const retry = () => evidence(item, trigger);
      return request({thread: item.thread_id, after: item.after}, original, response => {
        if (item.source_stamp !== response.source_stamp) return load(item.thread_id);
        const back = button("用件に戻る", () => {
          original.replaceChildren();
          trigger.focus({preventScroll: true});
          trigger.scrollIntoView({block: "nearest"});
        });
        const {contact, inquiry, notice} = response;
        original.replaceChildren(back, el("h4", item.purpose_label), contactHistory([contact], true));
        if (inquiry) {
          const handoffGuard = () => guard() && opened && root.isConnected && hc.patient === id;
          const handoffs = topicHandoffButtons({patient, recipient: person, recipientVersion: answer.recipient_version,
            inquiry, guard: handoffGuard, place: "evidence"});
          const shown = Array.isArray(inquiry.fields) ? inquiry.fields.filter(([_label, value]) => value) : [];
          original.append(shown.length ? kv(shown) : null,
          note("回答や採否の確定は専用画面で、対象と版を再照合して記録します。"),
          handoffs.length ? el("div", null, "card-actions", ...handoffs) : null);
        }
        if (notice) original.append(kv([["お知らせ", notice.label], ["内容", notice.detail]]));
        else if (item.notice_unlisted) original.append(note("現在のお知らせには表示されていません。連絡の記録では返事待ちです。"));
        back.focus();
      }, retry);
    }
    for (const row of answer.items) {
      const check = el("input", null, "", {type: "checkbox", checked: chosen.has(row.thread_id)});
      const source = button("最終連絡と根拠", () => evidence(row, source));
      const title = row.purpose_label + (row.subject ? "　" + row.subject : "");
      check.setAttribute("aria-label", "今回聞く　" + title);
      source.setAttribute("aria-label", "最終連絡と根拠　" + title);
      check.onchange = () => {
        result.textContent = "";
        if (!check.checked) chosen.delete(row.thread_id);
        else if (chosen.size < 10) chosen.set(row.thread_id, row);
        else {check.checked = false; result.textContent = "1回の通話で選べる用件は10件までです。";}
        updateCount();
      };
      const due = row.due_date, today = siteToday();
      const when = !due ? "期限未定" : due === today ? "今日が期限" + (row.due_time ? " " + row.due_time : "") :
        (due < today ? "期限経過　" : "期限　") + contactDue(row);
      const assigned = row.next_staff_id ? "次の担当　" + topicStaff(row) : "担当未定";
      list.append(el("div", null, "topic-line",
        el("div", null, "topic-heading", el("strong", row.purpose_label), note(row.result_label || "返事待ち")),
        el("div", null, "topic-timing", el("span", when, row.state === "due" ? "topic-due" : ""), el("span", assigned)),
        row.subject ? el("p", row.subject) : null,
        el("div", null, "card-actions", el("label", null, "topic-choice", check, el("span", "今回聞く")), source)));
    }
    if (!answer.items.length && answer.state === "ok") list.append(note(page ? "このページに用件はありません。" :
      "この相手への返事待ちの連絡記録はありません。"));
    if (answer.state !== "ok") list.prepend(el("p", "一部の根拠を確認できませんでした。個別の連絡記録も確認してください。",
      "state-note", {role: "status"}));
    list.append(el("div", null, "card-actions",
      page ? button("前の25件", () => {page -= 25; return load();}) : null,
      answer.more ? button("次の25件", () => {page += 25; return load();}) : null));
    const controls = el("div", null, "card-actions topic-controls", counter, record, button("最新の用件を確認", load));
    updateCount();
    const listGuard = () => guard() && opened && root.isConnected && hc.patient === id;
    const listHandoffs = topicHandoffButtons({patient, recipient: person, recipientVersion: answer.recipient_version,
      guard: listGuard, place: "list"});
    content.replaceChildren(note([person.name, person.phone || "電話番号未登録", person.hours].filter(Boolean).join("　")),
      controls, lines,
      el("div", null, "card-actions topic-handoffs",
        note("訪問日時の合意や対象外の手続きは専用画面で記録します。"), ...listHandoffs));
    if (answer.carryovers.length) content.append(el("details", null, "hc-expand",
      {open: Boolean(carryoverId)}, el("summary", `相手を指定していない申し送り（${answer.carryovers.length}件）`),
      answer.carryovers.map(item => note(item.visit_date + "　" + item.body))));
    const separate = Array.isArray(answer.separate_topics) ? answer.separate_topics : [];
    if (separate.length || separatePage) {
      const groupLabels = {family: "家族・本人向けの連絡", previsit: "訪問前の連絡（専用画面で記録）",
        other_recipient: "別の相手・未指定相手向けの連絡"};
      const range = separate.length ? `${separatePage + 1}～${separatePage + separate.length}件目` : "このページにはありません";
      const sepBox = el("details", null, "hc-expand topic-separate", {open: pagingSeparate},
        el("summary", `この患者の別枠の未解決連絡（${range}・通話候補に自動選択しません）`));
      const move = delta => {
        separatePage += delta;
        return load(null, true);
      };
      if (separatePage || answer.separate_more) {
        sepBox.append(el("div", null, "card-actions",
          separatePage ? button("別枠の前の25件", () => move(-25)) : null,
          answer.separate_more && answer.separate_offset != null ? button("別枠の次の25件", () => move(25)) : null,
          answer.separate_offset == null ? note("続きは個別の連絡履歴で確認してください。") : null));
      }
      for (const category of ["family", "previsit", "other_recipient"]) {
        const rows = separate.filter(item => item.category === category);
        if (!rows.length) continue;
        const sec = el("div", null, "topic-separate-group", el("strong", groupLabels[category]));
        for (const item of rows) {
          const line = el("p", [item.recipient_name || "相手未指定", item.purpose_label,
            item.result_label, contactDue(item) || "期限未定", item.subject].filter(Boolean).join("　"), "hc-quiet");
          sec.append(line);
          if (category === "previsit" && item.visit_id) {
            sec.append(...topicHandoffButtons({patient, recipient: person, recipientVersion: answer.recipient_version,
              visitId: item.visit_id, guard: listGuard, place: "separate"}));
          }
        }
        sepBox.append(sec);
      }
      content.append(sepBox);
    }
    if (removed) result.textContent = `回答や変更があった用件${removed}件の選択を解除しました。`;
  }
  if (carryoverId) toggle.onclick();
  return root;
}

// Only the complete acknowledgement establishes that every reviewed result was stored.
function verifiedTopicCall(record, body) {
  if (record?.patient_id !== body.patient || !Array.isArray(record.items) ||
      record.items.length !== body.topics.length || record.group_id !== record.items[0]?.contact_id) return false;
  const ids = new Set();
  return record.items.every((row, i) => {
    const sent = body.topics[i];
    if (!Number.isSafeInteger(row?.contact_id) || row.contact_id <= sent.after || ids.has(row.contact_id)) return false;
    ids.add(row.contact_id);
    return row.thread_id === sent.thread_id && row.result === sent.result &&
      row.next_staff_id === (sent.next_staff_id ?? null) && row.due_date === (sent.due_date ?? "") &&
      row.due_time === (sent.due_time ?? "");
  });
}

// The common fields describe the call. Each result is chosen for one thread, never applied to the others.
function topicCallForm(patient, choices, page, topics, {valid, resume, saved, carryoverId}) {
  const person = page.recipient, id = patient.patient_id;
  const labels = {replied: "返事があった", reached: "伝えた", callback: "折返し待ち", waiting: "返事待ち",
    hearsay: "伝聞（確認を続ける）", partial: "一部回答（確認を続ける）", absent: "不在", voicemail: "留守電"};
  const shared = [["contacted_at", "連絡した日時（必須）", "datetime-local"],
    ["direction", "向き", "select", choices.directions], ["channel", "手段", "select", choices.channels]];
  const initial = {contacted_at: siteDateTime(), direction: "out", channel: "phone"};
  const fields = el("div", null, "work-fields", shared.map(item => field(item, initial[item[0]], "call")));
  fields.querySelector('[name="contacted_at"]').setAttribute("data-draft-clock", "true");
  const submit = el("button", "記録する内容を確認", "button button-primary", {type: "submit"});
  const back = el("button", "用件を選び直す", "text-button", {type: "button", onclick: () => leaveEditors(form, resume)});
  const actions = recordActions("用件別の連絡結果", reconcile);
  const form = el("form", null, "contact-form", {autocomplete: "off"},
    el("h4", person.name + "への連絡", "", {tabIndex: -1}),
    el("p", "回答は用件ごとに選びます。専用画面では患者と相手を確認し、必要な日時や手段を入力し直してください。", "hc-quiet"),
    actions.box);
  const formHandoffs = topicHandoffButtons({patient, recipient: person, recipientVersion: page.recipient_version,
    guard: () => valid() && form.isConnected, place: "form"}, form);
  if (formHandoffs.length) actions.box.before(el("div", null, "card-actions topic-handoffs", ...formHandoffs));
  const carryovers = new Map(page.carryovers.map(c => [c.carryover_id, c]));
  const carryChoices = Object.fromEntries(page.carryovers.map(c => [c.carryover_id, c.visit_date + "　" + c.body]));
  const items = topics.map(row => {
    const spec = [["result", "結果（必須）", "select", {"": "選択してください", ...labels, skip: "聞かなかった（保存しない）"}],
      ["memo", "回答・メモ（200文字まで）", "textarea"],
      ["next_staff_id", "次の担当", "staff"], ["due_date", "期限の日", "date"], ["due_time", "期限の時刻", "time"]];
    if (carryovers.size) spec.push(["carryover_id", "関連する申し送り", "select", {"": "指定しない", ...carryChoices}]);
    const subject = el("p", row.subject || "", "", {hidden: !row.subject});
    const group = el("fieldset", null, "hc-details topic-outcome", el("legend", row.purpose_label),
      subject, spec.map(item =>
        field(item, ["next_staff_id", "due_date", "due_time"].includes(item[0]) ? row[item[0]] : "", "call-item")));
    const input = key => group.querySelector(`[name="${key}"]`);
    input("result").value = "";
    input("memo").maxLength = 200;
    input("result").required = true;
    input("result").setAttribute("data-draft-change", "true");
    const update = () => {
      const result = input("result").value;
      const waiting = choices.open_results.includes(result) || ["partial", "hearsay"].includes(result);
      for (const key of ["next_staff_id", "due_date", "due_time"]) input(key).closest(".hc-field").hidden = !waiting;
      input("memo").required = ["partial", "hearsay", "replied"].includes(result);
      for (const key of ["memo", "carryover_id"]) if (input(key)) input(key).closest(".hc-field").hidden = result === "skip";
    };
    input("result").addEventListener("change", update);
    update();
    const change = el("div", null, "state-note topic-conflict", {hidden: true, tabIndex: -1});
    group.prepend(change);
    return {row, group, input, change, subject, values: () => formValues(group, spec)};
  });
  const controls = el("div", null, "card-actions", submit, back);
  actions.controls.append(fields);
  if (carryovers.has(carryoverId)) actions.controls.append(
    el("p", "訪問から開いた申し送り　" + carryovers.get(carryoverId).body + "。該当する用件で選んでください。"));
  actions.controls.append(...items.map(item => item.group), controls);
  const reset = guardForm(form, "用件別の連絡結果");
  const bind = () => bindEditorDraft(form, ["contactTopics", id, patient.version, page.recipient_version,
    items.map(({row}) => [row.thread_id, row.after, row.source_stamp]), page.carryovers.map(c => [c.carryover_id, c.source_version])], valid);
  bind();
  let sent = null, uncertain = false, historyOnly = false;
  const reload = () => patientApi("hc/contact-topics", {patient: id, recipient_kind: person.kind, recipient_id: person.id,
    ...topicActor(), selected: items.map(item => item.row.thread_id).join(",")});
  function denied(error) {
    if (!topicDenied(error)) return false;
    sent = null;
    actions.controls.disabled = true;
    trackEditor(form, false);
    form.replaceChildren();
    invalidatePatient();
    return true;
  }
  function retryButton() {
    return el("button", "同じ内容で再送して確認", "button", {type: "button", onclick: () => {
      if (!valid() || !form.isConnected || !uncertain || historyOnly || !sent) return;
      actions.controls.disabled = false;
      return send(sent).finally(() => {if (uncertain) actions.controls.disabled = true;});
    }});
  }
  async function history() {
    if (!valid() || !form.isConnected) return;
    actions.message.textContent = "連絡履歴を確認しています…";
    let latest, changed;
    try {
      // Operator access is checked before the recipient. A retired recipient still has a recorded history.
      try {changed = (await reload()).recipient_version !== page.recipient_version;}
      catch (error) {
        if (topicDenied(error) || error.code !== "version_conflict") throw error;
        changed = true;
      }
      if (!valid() || !form.isConnected) return;
      latest = await readContacts(id);
    } catch (error) {
      if (!valid() || !form.isConnected) return;
      if (denied(error)) return;
      actions.message.replaceChildren(readProblem("履歴を確認できませんでした。入力と受付番号を残しています。", error, history));
      if (!historyOnly) actions.message.append(retryButton());
      actions.message.focus();
      return;
    }
    if (!valid() || !form.isConnected) return;
    delete actions.message.dataset.callPending;
    actions.message.replaceChildren(el("p", "入力した日時と結果を履歴と照らし合わせてください。履歴を開くだけでは再送されません。"));
    if (changed) actions.message.append(el("p", "連絡先が変わりました。連絡した当時の相手と用件の履歴を表示します。"));
    for (const topic of sent.body.topics) {
      const found = latest.items.find(item => item.thread_id === topic.thread_id);
      const rows = found?.rows?.filter(row => row.thread_id === topic.thread_id && row.patient_id === id &&
        row.recipient_kind === person.kind && row.recipient_id === person.id) || [];
      actions.message.append(el("strong", items.find(item => item.row.thread_id === topic.thread_id).row.purpose_label),
        rows.length ? contactHistory(rows, true) : el("p", "この用件の履歴を確認できませんでした。"));
    }
    if (!historyOnly) actions.message.append(retryButton());
    actions.message.append(el("button", "連絡の記録に戻る", "text-button", {type: "button", onclick: () => {
      if (valid() && form.isConnected) return leaveEditors(form, saved);
    }}));
    actions.message.focus();
  }
  async function reconcile() {
    if (!valid() || !form.isConnected) return;
    if (historyOnly) return history();
    if (uncertain) {
      // Do not auto-resubmit. The same frozen payload and receipt are offered only in this session.
      actions.message.replaceChildren(el("p", "保存結果が不明です。内容を変えず、同じ受付番号で確認できます。"),
        retryButton(), el("button", "連絡履歴を確認", "text-button", {type: "button", onclick: history}));
      actions.message.focus();
      return;
    }
    let latest;
    try {latest = await reload();}
    catch (error) {
      if (!valid() || !form.isConnected || denied(error)) return "";
      if (error.code === "version_conflict") {submit.disabled = true; return "連絡先が変わりました。画面を更新して相手を選び直してください。";}
      return "用件を確認できませんでした。入力を残しています。画面を更新して確認してください。";
    }
    if (!valid() || !form.isConnected) return "";
    if (latest.recipient_version !== page.recipient_version) {
      submit.disabled = true;
      return "連絡先が変わりました。画面を更新して相手を選び直してください。";
    }
    for (const item of items) {
      const current = latest.selected.find(row => row.thread_id === item.row.thread_id);
      const carry = Number(item.values().carryover_id);
      const stale = carry && !latest.carryovers.some(c => c.carryover_id === carry &&
        c.source_version === carryovers.get(carry)?.source_version);
      if (!stale && current && current.source_stamp === item.row.source_stamp && current.after === item.row.after) continue;
      item.change.hidden = false;
      item.change.dataset.source = stale ? "carryover" : "thread";
      const exclude = el("button", "この用件を今回は外す", "text-button", {type: "button", onclick: () => {
        item.input("result").value = "skip";
        item.input("result").dispatchEvent(new Event("change", {bubbles: true}));
      }});
      item.change.replaceChildren(el("p", stale ? "申し送りが変わりました。関連付けを選び直してください。" :
        "別の記録があります。今回の入力は保存していません。"));
      if (!stale && current) item.change.append(el("p", [contactWhen(current), current.result_label, current.subject].filter(Boolean).join("　")),
        kv([["最新の担当", topicStaff(current)], ["最新の期限", contactDue(current) || "期限未定"]]),
        el("p", "続けると、変更していない担当・日付・時刻は最新の記録に合わせます。"),
        el("button", "最新の連絡に続けて記録", "button", {type: "button", onclick: async () => {
          if (!valid() || !await retireEditorDraft(form) || !valid() || !form.isConnected) return;
          for (const key of ["next_staff_id", "due_date", "due_time"]) {
            const control = item.input(key), value = String(current[key] ?? "");
            if (control.value !== String(item.row[key] ?? "")) continue;
            if (key === "next_staff_id" && value && ![...control.querySelectorAll("option")].some(o => o.value === value)) {
              control.append(el("option", topicStaff(current), "", {value}));
            }
            control.value = value;
          }
          item.subject.textContent = current.subject || "";
          item.subject.hidden = !current.subject;
          item.row = current;
          item.change.hidden = true;
          bind();
          item.input("result").focus();
        }}));
      item.change.append(exclude);
    }
    return "変更があったため全件未保存です。該当する用件だけ確認してください。";
  }
  function send(request) {
    return actions.submit({op: "contact.topics", body: request.body, review: request.review,
      verify: data => verifiedTopicCall(data?.record, request.body),
      onDenied: denied,
      onReviewChanged: uncertain ? null : () => {sent = null; return reconcile();},
      // Refusing a retry cannot establish what happened to the first write.
      hold: () => {historyOnly = uncertain;},
      isStale: error => {
        if (error.fields?.includes("request_key")) {
          uncertain = historyOnly = true;
          actions.message.dataset.callPending = "true";
        }
        return historyOnly && error.code !== "outcome_unknown";
      },
      staleNotice: "保存結果を確認できません。入力を残しています。再度記録する前に連絡履歴を確認してください。",
      staleAction: "連絡履歴を確認",
      failure: error => {
        historyOnly = false;
        uncertain = error.code === "outcome_unknown";
        if (uncertain) actions.message.dataset.callPending = "true";
        else sent = null;
        return uncertain ? "保存結果が不明です。画面を更新して同じ受付番号で確認してください。" :
          "用件を保存できませんでした。各用件の日時、担当と回答を確認してください。";
      },
      onResult: async ({record}) => {
        uncertain = false;
        delete actions.message.dataset.callPending;
        reset();
        const due = record.items.filter(row => choices.open_results.includes(row.result));
        const remaining = due.map(row => [items.find(i => i.row.thread_id === row.thread_id).row.purpose_label,
          contactDue(row) || "期限未定", contactStaff(row)].join("　")).join("、");
        showNotice(`${record.items.length}件を記録しました。` + (due.length ? `${person.name}への確認待ち　${remaining}` : ""), "done");
        await saved();
      }}, {guard: () => valid() && form.isConnected});
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!valid() || event.isComposing || uncertain) return;
    const alert = (text, input) => {actions.message.textContent = text; input.focus();};
    const common = {...formValues(fields, shared), recipient_kind: person.kind, recipient_id: person.id,
      recipient_version: page.recipient_version};
    if (!common.contacted_at || common.contacted_at > siteDateTime()) return alert("連絡した日時を確認してください。", fields.querySelector("input"));
    const rows = [], keys = new Set();
    const review = [patientRef(patient), ["相手", person.name], ["日時", contactWhen(common)],
      ["手段", choices.channels[common.channel]], ["向き", choices.directions[common.direction]]];
    for (const {row, input, change, values} of items) {
      const {result, memo, carryover_id, ...next} = values();
      if (result === "skip") continue;
      if (!change.hidden && (change.dataset.source !== "carryover" || carryover_id)) {
        return alert("変更のあった用件を確認してください。", change.querySelector("button"));
      }
      if (!result || (common.direction === "missed" && (result !== "callback" || common.channel !== "phone"))) return alert("用件ごとの結果を選んでください。", input("result"));
      if (common.contacted_at < row.contacted_at) return alert("最終連絡より後の日時を指定してください。", fields.querySelector("input"));
      const kind = result === "replied" ? "direct" : ["hearsay", "partial"].includes(result) ? result : "none";
      if (kind !== "none" && !memo.trim()) return alert("返事の内容をメモに入力してください。", input("memo"));
      const entry = {thread_id: row.thread_id, after: row.after, source_stamp: row.source_stamp,
        result: ["hearsay", "partial"].includes(kind) ? "waiting" : result, memo, answer_kind: kind};
      if (choices.open_results.includes(entry.result)) {
        if (next.due_time && !next.due_date) return alert("期限の日を入力してください。", input("due_date"));
        Object.assign(entry, next);
      }
      const carry = carryovers.get(Number(carryover_id));
      if (carry) {
        if (keys.has(carry.carryover_id)) return alert("同じ申し送りを複数の用件には選べません。", input("carryover_id"));
        keys.add(carry.carryover_id);
        Object.assign(entry, {carryover_id: carry.carryover_id, source_version: carry.source_version});
      }
      rows.push(entry);
      review.push([row.purpose_label, [row.subject, labels[result], memo, entry.next_staff_id && staffLabel(entry.next_staff_id),
        contactDue(entry), carry?.body].filter(Boolean).join("　")]);
    }
    if (!rows.length) return alert("記録する用件を1件以上選んでください。", items[0].input("result"));
    const key = newRequestKey();
    if (!key) return alert("受付番号を作れませんでした。個別の連絡で記録してください。", back);
    sent = {body: {patient: id, common, topics: rows, request_key: Date.now() + "-" + key},
      review: {title: `選んだ${rows.length}件の連絡を記録しますか`, fields: review, accept: "記録する"}};
    return send(sent).then(() => {
      if (document.activeElement !== actions.message || uncertain || !valid()) return;
      const changed = items.find(item => !item.change.hidden && item.input("result").value !== "skip");
      changed?.change.focus();
    });
  };
  return form;
}

// The patient's page: every matter with its records, the ones without a reply first.
function patientContactsCard(patient, sheetCurrent) {
  const id = patient.patient_id, body = el("div"), current = () => sheetCurrent() && hc.patient === id;
  const controls = el("div"), history = el("div");
  body.append(controls, history);
  let turn = 0;
  async function load() {
    const seq = ++turn;
    if (!history.childElementCount) history.append(el("p", "連絡の記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    let data = null, problem = null;
    try {data = await readContacts(id);} catch (error) {problem = error;}
    if (seq !== turn || !current()) return;
    if (topicDenied(problem)) return invalidatePatient();
    const previous = controls.querySelector(".contact-topics");
    const keep = previous?.holdsCall();
    const restore = !keep && controls.contains(document.activeElement);
    if (!keep) {
      controls.replaceChildren();
      if (!problem && canWriteNonclinical()) {
        const add = contactAdder("連絡を記録", patient, {current, saved: load});
        const topics = contactTopics(patient, data, {current, saved: () => {
          topics.refreshActorRead();
          return load();
        }});
        controls.append(add.button, add.area, topics);
      }
    }
    const nodes = problem ? [readProblem("連絡の記録を読み込めませんでした。", problem, load)] : data.items.map(entry);
    if (data && !data.items.length) nodes.push(el("p", "連絡の記録はありません。", "hc-quiet"));
    if (data?.omitted) nodes.push(el("p", `以前の用件がほかに${data.omitted}件あります。`, "hc-quiet"));
    redrawContacts(history, ".ledger-entry", nodes, () => body.querySelector("button"));
    if (restore) body.querySelector("button")?.focus({preventScroll: true});
  }
  function entry(item) {
    const last = item.rows.find(row => row.contact_id === item.last_id), shown = last || item.rows[0];
    const node = el("article", null, "ledger-entry", el("h4", null, "", el("span", contactMatter(shown)),
      item.open ? chip("返事の記録なし", "warn") : null, last ? null : chip("取消し")));
    if (last) {
      node.append(kv([["相手", last.recipient_name], ["結果", `${last.result_label}　${contactWhen(last)}`], ["決まったこと", last.decision_label],
        ["次の担当", item.open || last.next_staff_id ? contactStaff(last) : ""], ["期限", contactDue(last)], ["メモ", last.memo]]));
      if (item.settled) node.append(el("p", last.inquiry_id && !last.notice_key ? "提案・照会を取り下げたため、終わりました。" :
        "元のお知らせが台帳の変更で消えたため、終わりました。", "hc-quiet"));
      if (item.visit_over) node.append(el("p", "訪問の予定が終わりました。", "hc-quiet"));
      if (canWriteNonclinical()) {
        const add = item.of_visit && !item.visit_over ?
          visitContactAdder({visit: {visit_id: last.visit_id, patient_id: id, patient_name: patient.name, status: "planned"}}, {label: "続きを記録", current, saved: load}) :
          contactAdder("続きを記録", patient, {threadId: item.thread_id, current, saved: load});
        // The pressed button is off while it saves, so focus waits on the result until the matter is drawn again.
        // A reader who has moved on is left alone.
        const actions = recordActions(`${shown.purpose_label}の操作`, () => {
          if (document.activeElement === document.body || actions.box.contains(document.activeElement)) actions.message.focus({preventScroll: true});
          return load();
        });
        actions.controls.append(add.button, el("button", "最後の記録を取り消す", "text-button", {type: "button", onclick: () => actions.submit({
          op: "contact.reverse", body: reason => ({id: last.contact_id, reason}),
          review: {title: "最後の記録を取り消しますか", accept: "取り消す", ...(last.about ? {description:
            `${last.about.call_size > 1 ? `同じ連絡の${last.about.call_size}人分をまとめて取り消します。` : ""}連絡済みの印も直します。動かした日時や中止した予定は元に戻りません。`} : {}), reason: {label: "理由（必須・200文字まで）", limit: 200},
            fields: [patientRef(patient), ["用件", last.purpose_label], ["相手", last.recipient_name], ["結果", `${last.result_label}　${contactWhen(last)}`]]},
          verify: ({record}) => record?.reverses_id === last.contact_id && record.patient_id === id,
          saved: "記録を取り消しました。"}, {guard: contactGuard(id, current)})}));
        node.append(actions.box, add.area);
        Object.assign(node, {threadId: item.thread_id, resume: add.button});
      }
    }
    node.append(contactHistory(item.rows));
    return node;
  }
  void load();
  return card("連絡の記録", [body]);
}
