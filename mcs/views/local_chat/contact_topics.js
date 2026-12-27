"use strict";
// A telephone checklist belongs to a single patient, recipient, operator and launch scope.
function contactTopics(patient, data, {current, saved, carryoverId = null}) {
  const id = patient.patient_id, chosen = new Map();
  const button = (text, onclick, cls = "text-button") => el("button", text, cls, {type: "button", onclick});
  const note = text => el("p", text, "hc-quiet");
  const root = el("div", null, "contact-topics actor-restricted");
  const content = el("div"), result = el("div", null, "", {role: "status", tabIndex: -1});
  const options = contactChoices(data.recipients);
  for (const key of Object.keys(options)) {
    const same = Object.keys(options).filter(other => options[other] === options[key]);
    if (same.length > 1) for (const other of same) options[other] += "　窓口ID " + other.split(":")[1];
  }
  const recipient = field(["topic_recipient", "電話の相手", "select", {"": "相手を選択", ...options}], "", "call");
  const select = recipient.querySelector("select");
  let version = "", guard, pending, page = 0, opened = false;
  const label = "電話で聞く用件を選ぶ", toggle = button(label, () => {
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
    toggle.textContent = label;
    toggle.setAttribute("aria-expanded", "false");
    result.textContent = "";
    content.replaceChildren();
    root.replaceChildren(toggle);
  }
  root.refreshActorRead = root.refreshActor = reset;
  reset();
  select.onchange = () => {
    chosen.clear();
    page = 0;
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
        {patient: id, recipient_kind: person.kind, recipient_id: person.id, ...extra}, controller.signal);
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
      if (patientScopeDenied(error)) {reset(); return invalidatePatient();}
      if ([401, 403].includes(error.status) || ["forbidden", "auth_required"].includes(error.code)) {reset(); return;}
      if (error.code === "version_conflict") {
        chosen.clear();
        content.replaceChildren(readProblem("連絡の記録が変わりました。画面を更新して用件を選び直してください。", error, saved));
      } else target.replaceChildren(readProblem("用件を読み込めませんでした。個別の連絡は下の履歴から開けます。", error, retry));
    }
  }
  function load() {
    pending?.abort();
    content.replaceChildren();
    result.textContent = "";
    if (!select.value) return;
    return request({offset: page, selected: [...chosen.keys()].join(",")}, content, display, load);
  }
  function display(answer) {
    const person = answer.recipient;
    let removed = 0;
    for (const [thread, selected] of chosen) {
      if (!answer.selected.some(row => row.thread_id === thread && row.source_stamp === selected.source_stamp && row.after === selected.after)) {
        chosen.delete(thread);
        removed++;
      }
    }
    const list = el("div"), original = el("div", null, "topic-source");
    const counter = el("span", null, "", {role: "status"});
    const updateCount = () => {counter.textContent = `今回聞く用件　${chosen.size}件（10件まで）`;};
    const lines = el("div", null, "topic-columns", list, original);
    function evidence(item, trigger) {
      const retry = () => evidence(item, trigger);
      return request({thread: item.thread_id, after: item.after}, original, response => {
        if (item.source_stamp !== response.source_stamp) return load();
        const back = button("用件に戻る", () => {
          original.replaceChildren();
          trigger.focus({preventScroll: true});
          trigger.scrollIntoView({block: "nearest"});
        });
        const {contact, inquiry, notice} = response;
        original.replaceChildren(back, el("h4", item.purpose_label), contactHistory([contact], true));
        if (inquiry) original.append(kv([["照会先", inquiry.to_whom], ["対象薬", inquiry.target_drug],
          ["照会内容", inquiry.content], ["根拠", inquiry.rationale]]),
        note("照会の回答や提案の採否は、提案・照会の画面で記録してください。"));
        if (notice) original.append(kv([["お知らせ", notice.label], ["内容", notice.detail]]));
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
      const state = row.state === "undated" ? "期限未定" : row.state === "due" ? "今日までに確認" : "返事待ち";
      list.append(el("div", null, "topic-line", el("strong", row.purpose_label),
        note([state, contactDue(row), row.next_staff_name || "担当未定"].filter(Boolean).join("　")),
        row.subject ? el("p", row.subject) : null,
        el("div", null, "card-actions", el("label", null, "topic-choice", check, el("span", "今回聞く")), source)));
    }
    if (!answer.items.length && answer.state === "ok") list.append(note(page ? "このページに用件はありません。" :
      "この相手への返事待ちの連絡記録はありません。"));
    if (answer.state !== "ok") list.append(note("一部の根拠を確認できませんでした。個別の連絡記録も確認してください。"));
    list.append(el("div", null, "card-actions",
      page ? button("前の25件", () => {page -= 25; return load();}) : null,
      answer.more ? button("次の25件", () => {page += 25; return load();}) : null));
    const controls = el("div", null, "card-actions", counter, button("最新の用件を確認", load));
    updateCount();
    content.replaceChildren(note([person.name, person.phone || "電話番号未登録", person.hours].filter(Boolean).join("　")),
      controls, lines, note("訪問日時の合意は訪問前の連絡で記録します。別の相手への用件は下の連絡履歴で確認できます。"));
    if (answer.carryovers.length) content.append(el("details", null, "hc-expand",
      {open: Boolean(carryoverId)}, el("summary", `相手を指定していない申し送り（${answer.carryovers.length}件）`),
      answer.carryovers.map(item => note(item.visit_date + "　" + item.body))));
    if (removed) result.textContent = `回答や変更があった用件${removed}件の選択を解除しました。`;
  }
  if (carryoverId) toggle.onclick();
  return root;
}
