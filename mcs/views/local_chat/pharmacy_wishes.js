"use strict";
// The words stay in the selected statement. A new use can only narrow that statement's permissions.
const WISH_RESPONSE = {stated: "希望あり", deferred: "回答を保留", unspecified: "希望の明示なし", unasked: "未聴取", withdrawn: "撤回"};
const WISH_PURPOSES = {record: "訪問記録", plan: "計画案", carryover: "申し送り", dispensing: "調剤",
  schedule: "訪問予定", organize: "情報の整理", doctor: "医師向け", care_manager: "ケアマネ向け"};
const WISH_SHARING = {unknown: "外部共有は未確認", internal: "事業所内のみ", selected: "指定した宛先に共有可能"};
const wishWho = (role, name) => [{patient: "本人", family: "家族", staff: "職員", other: "その他", unknown: "不明"}[role],
  name].filter(Boolean).join("・");
const wishLabel = item => wishWho(item.subject, item.subject_name);
const wishMethod = item => ({direct: "直接", reported: "伝聞"}[item.certainty] || "聴取方法不明");
const wishSpeaker = item => [wishWho(item.speaker, item.speaker_name), wishMethod(item)].filter(Boolean).join("・");
const wishOriginLabel = item => wishWho(item.speaker, item.speaker_name) === wishLabel(item) ?
  wishMethod(item) : wishSpeaker(item);
const wishAccess = () => hc.resident && rxProfession() && !hc.readOnly;

function clinicalReferenceForm(patient, {op, label, spec, defaults = {}, prepare, verify, reload, valid, draftKey}) {
  const actions = recordActions(label, reload);
  const form = el("form", null, "problem-edit", {autocomplete: "off"}, actions.box);
  const submit = el("button", label, "button button-primary", {type: "submit"});
  const fields = spec.map(entry => field(entry, defaults[entry[0]], "clinical-reference"));
  actions.controls.append(...fields, el("div", null, "card-actions", submit));
  for (const input of form.querySelectorAll('[aria-required="true"]')) input.required = true;
  const reset = guardForm(form, label);
  if (draftKey) {
    const editable = () => valid() && wishAccess();
    // A collapsed panel keeps a dirty form. Its owner may still receive a
    // draft receipt or confirm a discard, but cannot start a new edit.
    const panel = reload.readBackRoot;
    const owner = panel && reload.ownsPanel ?
      () => reload.ownsPanel() && panel.contains(form) && form.isConnected && wishAccess() : editable;
    bindEditorDraft(form, ["clinicalReference", op, patient, ...draftKey], owner, editable);
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!valid() || !wishAccess()) return;
    const choice = prepare(formValues(form, spec));
    if (typeof choice === "string") {actions.message.textContent = choice; actions.message.focus(); return;}
    const {body, review} = choice;
    return actions.submit({op: "pharmacy/" + op, body: {patient, ...body},
      review: {title: label, fields: [rxPatient(patient), ...review], accept: label},
      onDenied: reload.onDenied, readBackRoot: reload.readBackRoot,
      verify: ({record}) => record?.patient_id === patient && record.actor === hc.actor && verify(record),
      onResult: ({record}) => {reset(); actions.controls.disabled = true; return reload(record);}},
    {guard: () => valid() && wishAccess() && form.isConnected});
  };
  return form;
}

function wishOrigin(item, previewed = false) {
  const source = {memo: "メモ", record: "訪問記録", contact: "連絡", observation: "現物の確認"}[item.source_kind];
  const attribution = previewed ? [] : [["対象", wishLabel(item)], ["発言者", wishSpeaker(item)], ["発言日", item.observed_on || "不明"]];
  return el("div", null, "rx-content", previewed ? null : el("p", item.quote, "post-body"),
    kv([...attribution,
      ["適用期間", [item.starts_on || "開始未定", item.ends_on || "終了未定"].join(" ～ ")],
      ["原記録", source + " " + item.source_id + "・第" + item.source_version + "版　訪問" + item.visit_id],
      ["本人への確認", item.subject === "patient" ?
        item.speaker === "patient" && item.certainty === "direct" ? "本人から直接聴取" : "本人に再確認が必要" : ""]]));
}

function wishEditor(patient, revision, old, reload, valid, withdrawal, choicesForPatient) {
  const label = withdrawal ? "希望を撤回" : old ? "希望を変更" : "希望を記録";
  const request = {expected_version: revision, supersedes: old?.wish_id ?? null};
  const verify = record => Number.isSafeInteger(record.wish_id) && record.version === (old?.version || 0) + 1;
  const config = {op: "wish.record", label, valid, verify, reload,
    draftKey: [revision, old?.wish_id ?? 0, old?.fact_version ?? 0, withdrawal]};
  const reason = ["reason", "変更・撤回の理由（必須）", "textarea"];
  if (withdrawal) return clinicalReferenceForm(patient, {...config, spec: [reason], prepare: values => ({
    body: {...request, values: {...values, response: "withdrawn"}},
    review: [["対象", wishLabel(old)], ["記録", old.quote || WISH_RESPONSE[old.response]], ["理由", values.reason]]})});
  const facts = choicesForPatient.slice();
  if (old?.quote && !old.stale) facts.unshift({...old, version: old.fact_version, purposes: old.available_purposes});
  const choices = Object.fromEntries(facts.map(f => [f.fact_id, [wishLabel(f), wishOriginLabel(f), f.observed_on, f.quote].join("　")]));
  const spec = [["response", "聞き取りの結果（必須）", "select", {"": "選択してください", stated: "希望あり",
    deferred: "回答を保留", unspecified: "希望の明示なし", unasked: "未聴取"}],
  ["fact", "聞き取りの原文", "select", {"": "発言者と対象を選ぶ", ...choices}],
  ["subject", "対象", "select", {"": "選択してください", patient: "本人", family: "家族"}],
  ["subject_name", "どの家族か"], ["summary", "薬剤師の要約", "textarea"],
  ["sharing", "共有できる範囲", "select", WISH_SHARING],
  ...Object.entries(WISH_PURPOSES).map(([key, name]) => [key, name, "checkbox"])];
  if (old) spec.push(reason);
  const defaults = old?.stale ? {response: old.response, sharing: "unknown"} : old ? {...old, fact: old.fact_id,
    reason: "", ...Object.fromEntries(old.purposes.map(k => [k, true]))} : {};
  const prepare = values => {
    const {response, reason, subject, subject_name, summary, sharing} = values;
    const fact = facts.find(f => f.fact_id === Number(values.fact));
    if (!response) return "聞き取りの結果を選んでください。";
    if (response !== "unasked" && !fact) return "訪問の聞き取りで、患者情報に使える発言を選んでください。";
    if (response === "unasked" && (!subject || subject === "family" && !subject_name.trim())) return "対象を確認してください。";
    const purposes = response === "stated" ? Object.keys(WISH_PURPOSES).filter(k => values[k]) : [];
    const source = response === "unasked" ? {subject, subject_name: subject === "family" ? subject_name : ""} :
      {fact_id: fact.fact_id, fact_version: fact.version, summary};
    const use = response === "stated" ? sharing : "unknown";
    return {body: {...request, values: {...source, response, reason, sharing: use, purposes}},
      review: [["対象", wishLabel(response === "unasked" ? source : fact)], ["聞き取り", WISH_RESPONSE[response]],
        ["発言者", fact && wishSpeaker(fact)], ["原文", fact?.quote], ["要約", source.summary],
        ["共有範囲", WISH_SHARING[use]], ["用途", ["患者情報", ...purposes.map(k => WISH_PURPOSES[k])].join("・")], ["理由", reason]]};
  };
  const form = clinicalReferenceForm(patient, {...config, spec, defaults, prepare});
  const input = key => form.querySelector('[name="' + key + '"]');
  // Remember removals of existing permissions. A draft cannot grant a new use.
  for (const key of Object.keys(WISH_PURPOSES)) {
    const choice = input(key);
    if (!choice.checked) continue;
    choice.dataset.draftChoice = "true";
    choice.draftAccept = checked => checked === false;
  }
  const origin = el("div", null, "", {role: "status"});
  input("fact").parentNode.after(origin);
  const sync = event => {
    const unasked = input("response").value === "unasked", stated = input("response").value === "stated";
    if (unasked) input("fact").value = "";
    const fact = facts.find(f => f.fact_id === Number(input("fact").value));
    if (event && (event.target === input("fact") || event.target === input("response"))) {
      // Older drafts may contain only a changed source. Never inherit the first speaker's permissions or words.
      if (!event.draftRestored || input("sharing").value === "selected") input("sharing").value = "unknown";
      if (unasked || event.target === input("fact") &&
          (!event.draftRestored || input("summary").value === old?.summary)) input("summary").value = "";
      for (const k of Object.keys(WISH_PURPOSES)) input(k).checked = false;
    }
    input("fact").parentNode.hidden = input("summary").parentNode.hidden = unasked;
    input("subject").parentNode.hidden = !unasked;
    input("subject_name").parentNode.hidden = !unasked || input("subject").value !== "family";
    input("sharing").parentNode.hidden = !stated;
    for (const k of Object.keys(WISH_PURPOSES)) {
      const show = stated && fact?.purposes.includes(k) && (!["doctor", "care_manager"].includes(k) || input("sharing").value === "selected");
      input(k).parentNode.hidden = !show;
      if (!show) input(k).checked = false;
    }
    origin.replaceChildren();
    if (fact) origin.append(wishOrigin(fact));
    else if (!unasked && !facts.length) origin.append(el("p", "訪問の聞き取りで患者情報に使える発言を記録してください。", "hc-quiet"));
  };
  // Reset dependent fields on the control before the form-level draft and leave guards capture them.
  for (const key of ["fact", "response", "subject", "sharing"]) {
    input(key).dataset.draftChange = "true";
    input(key).addEventListener("input", sync);
    input(key).addEventListener("change", sync);
  }
  sync();
  return form;
}

function wishSummary(item, previewed = false) {
  if (item.stale) return el("p", item.response === "withdrawn" ? "撤回済みです。原記録が変わったため発言は表示できません。" :
    "原記録が変わりました。発言者と共有範囲を確認してください。", "state-note");
  return el("div", null, "", item.quote ? wishOrigin(item, previewed) : null,
    kv([["聞き取り", previewed ? null : WISH_RESPONSE[item.response]], ["薬剤師の要約", item.summary], ["共有範囲", WISH_SHARING[item.sharing]],
      ["用途", item.purposes.map(k => WISH_PURPOSES[k] || "患者情報").join("・")],
      ["記録", [item.author, postTime(item.created_at), "第" + item.version + "版"].join(" ・ ")], ["変更理由", item.reason]]));
}

function wishEntry(item) {
  const quoted = !item.stale && item.response !== "withdrawn" && !!item.quote;
  const speaker = wishWho(item.speaker, item.speaker_name) || "不明";
  const directOther = quoted && item.certainty === "direct" && speaker !== wishLabel(item);
  const state = item.stale && item.response !== "withdrawn" ? "要再確認" : WISH_RESPONSE[item.response];
  const subject = el("span", null, "wish-subject", el("strong", wishLabel(item)),
    quoted && !directOther ? el("strong", wishMethod(item), item.certainty === "direct" ? "" : "wish-indirect") : null,
    directOther && item.subject === "patient" && item.speaker !== "patient" ? el("strong", "本人に再確認が必要", "wish-indirect") : null,
    el("span", state), quoted && item.response === "stated" && !item.active ? el("span", "適用期間外") : null);
  const voice = quoted ? el("span", null, "wish-voice",
    item.observed_on ? el("time", null, "", {dateTime: item.observed_on}, el("span", "発言日 ", "sr-only"), item.observed_on) :
      el("span", "発言日不明"),
    item.certainty === "direct" && !directOther ? null : el("span", "発言者　" + (directOther ? wishSpeaker(item) : speaker))) : null;
  return el("details", null, "rx-record", el("summary", null, "wish-heading",
    el("span", null, "wish-brief", subject, voice, quoted ? el("span", item.quote, "hc-note") : null), icon("chevron")),
    wishSummary(item, quoted));
}

// Only one action can use a wish's source at a time. A pending read has no dirty editor yet.
function wishAction(label, entry, build) {
  let turn = 0;
  const action = rxPaperAction(label, () => {
    const request = ++turn;
    if (entry && hasEditors(entry)) {
      return el("p", "この希望に未保存の入力があります。保存するか、入力を取り消してください。", "state-note", {role: "status"});
    }
    for (const other of entry?.querySelectorAll(".hc-adder") || []) {
      if (other !== own) other.close();
    }
    return build(() => request === turn && action.isConnected && Boolean(own.firstChild));
  });
  const own = action.querySelector(".hc-adder"), button = action.querySelector("button");
  const toggle = button.onclick;
  button.onclick = () => {
    // A pristine editor must check the hearing again next time. A dirty one stays resumable.
    if (!own.hidden && !hasEditors(own)) own.close();
    else toggle();
  };
  return action;
}

function pharmacyWishes(patient, current) {
  const panel = pharmacyReadPanel(patient, "希望と聞き取りの履歴を開く", async (reload, valid, summary, original) => {
    if (!wishAccess()) return el("p", "ログインした薬剤師が確認できます。", "hc-quiet");
    const load = async params => {
      const data = await original("hc/pharmacy/wishes", params);
      if (!valid() || !wishAccess() || data.patient_id !== patient || data.items.some(w => w.patient_id !== patient)) throw new Error();
      return data;
    };
    const data = await load({});
    const box = el("div", null, "care-reviews wish-history");
    const action = (label, old, entry, withdrawal = false) => wishAction(label, entry, async open => {
      const query = old ? {id: old.wish_id, revision: data.revision} : {};
      const answer = await load(withdrawal ? query : {...query, select: "1"});
      const current = old && (withdrawal ? answer.items[0] : answer.current);
      if (!valid() || answer.revision !== data.revision || old && (!entry.isConnected ||
          current?.patient_id !== patient || current.wish_id !== old.wish_id || current.version !== old.version ||
          current.fact_id !== old.fact_id || current.fact_version !== old.fact_version)) {
        throw new Error("画面を更新して、希望を選び直してください。");
      }
      if (old && Boolean(current.stale) !== Boolean(old.stale)) {
        if (hasEditors(entry)) {
          reload.hold("原記録が変わりました。入力を確認してから画面を更新してください。");
        } else {
          const next = render({...current, author: old.author}), follow = entry.contains(document.activeElement);
          entry.before(next);
          entry.remove();
          next.open = entry.open;
          if (follow) next.querySelector("summary").focus();
        }
        throw new Error("原記録が変わりました。希望を選び直してください。");
      }
      if (!open()) throw new Error("画面を更新して、希望を選び直してください。");
      return wishEditor(patient, data.revision, current, reload, valid, withdrawal, answer.items);
    });
    box.append(action("希望を記録"));
    if (!data.items.length) box.append(el("p", "本人・家族の希望の記録はありません。", "hc-quiet"));
    const render = item => {
      const entry = wishEntry(item);
      if (item.response !== "withdrawn") entry.append(el("div", null, "card-actions", action("希望を変更", item, entry),
        action("希望を撤回", item, entry, true)));
      if (item.supersedes) entry.append(pharmacyReadPanel(patient, "変更前の記録", async (again, same) => {
        const readHistory = offset => load({id: item.wish_id, revision: data.revision, offset});
        const page = await readHistory(0), rows = el("div");
        return el("div", null, "", rows, historyPages(rows, page, row => row.wish_id === item.wish_id ? el("div") :
          el("div", null, "", el("h5", wishLabel(row)), wishSummary(row)), readHistory, "さらに表示", same, again));
      }, {current: valid}));
      return entry;
    };
    const list = el("div");
    box.append(list, historyPages(list, data, render, offset => load({offset, revision: data.revision}), "さらに表示", valid, reload));
    return box;
  }, {current, className: "care-history"});
  const section = card("本人と家族の希望", [panel], {wide: true});
  section.dataset.registerSection = "wishes";
  return section;
}
