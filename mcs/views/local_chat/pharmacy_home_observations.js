"use strict";
// An observation carries only the explicitly selected targets. Never seed a new visit with the previous result.
const HOME_SOURCE = {direct: "職員が現認", self: "本人の申告", family: "家族の申告", facility: "施設の報告", unknown: "確認できず"};
const HOME_RESULT = {set: "セットあり", empty: "空", unclear: "区別できず"};
const HOME_PLACE = {calendar: "カレンダー", bag: "袋", box: "薬箱", other: "その他"};
const homeTiming = key => RX_TIMINGS[key] || (key === "prn" ? "頓用" : "時点不明");
const homeTargetEdition = t => t.item_key ? "残薬 " + t.item_key + " ・ 第" + t.item_version + "版" :
  "処方 " + t.prescription_id + " ・ 第" + t.prescription_version + "版 ・ " + t.position + "行目";
function homeTargetText(t) {
  return [t.drug_name, t.drug_code && "薬品コード " + t.drug_code, rxDose(t), t.usage, t.institution, t.issued_on, t.storage,
    homeTargetEdition(t), t.stale && "変更前の記録"].filter(Boolean).join(" ・ ");
}
// A packet belongs to the original prescription and instruction editions, even in the cancelled history.
function homePacketMember({prescription_id, prescription_version, position, instruction_version}) {
  return {prescription_id, prescription_version, position, instruction_version};
}
function sameHomeMember(a, b) {
  return a.prescription_id === b.prescription_id && a.prescription_version === b.prescription_version &&
    a.position === b.position && a.instruction_version === b.instruction_version;
}
function homePacketText(packet, targets) {
  const names = packet.members.map(member => {
    const line = targets.find(t => sameHomeMember(t, member));
    return (line?.drug_name || "薬名を確認できず") + "（処方 " + member.prescription_id + "・" + member.position + "行目）";
  });
  const dates = packet.starts_on === packet.ends_on ? packet.starts_on : packet.starts_on + " 〜 " + packet.ends_on;
  return [names.join("、"), packet.packets_per_dose == null ? "包数不明" : packet.packets_per_dose + "包／回", dates].join(" ・ ");
}
function homePacketMatches(actual, sent) {
  if (sent === undefined) return actual == null;
  if (sent === null) return actual === null;
  return actual?.starts_on === sent.starts_on && actual.ends_on === sent.ends_on &&
    actual.packets_per_dose === sent.packets_per_dose && Array.isArray(actual.members) && actual.members.length === sent.members.length &&
    sent.members.every(member => actual.members.some(t => sameHomeMember(t, member)));
}
function homeObservationText(row, range = row, withinPlace = false) {
  const period = range.starts_on ? (range.starts_on === range.ends_on ? range.starts_on :
    range.starts_on + " 〜 " + range.ends_on) : "対象日不明";
  return [row.cancelled ? "取消" : !row.current ? "訂正前" : row.stale ? "変更前の記録" : "",
    !withinPlace && row.place, !withinPlace && HOME_PLACE[row.place_kind], period, homeTiming(row.timing),
    row.targets?.length === 0 && "薬を特定できず", HOME_SOURCE[row.source], HOME_RESULT[row.result]].filter(Boolean).join(" ・ ");
}
function homeObservationSummary(row, range, count) {
  const period = range.starts_on && range.starts_on !== range.ends_on ?
    range.starts_on + " 〜 " + range.ends_on : range.starts_on || "不明";
  const when = count > 1 ? count + "件の確認日時は詳細に表示" : "確認 " + (row.observed_at?.replace("T", " ") || "日時不明");
  const reasons = [];
  if (row.visit_cancelled) reasons.push("訪問取消");
  else if (row.visit_date !== row.recorded_visit_date) reasons.push(row.recorded_visit_date ? "訪問日変更" : "記録時の訪問日不明");
  if (row.targets.some(t => t.stale)) reasons.push("対象の薬の記録が変更済み");
  const status = row.cancelled ? "取消" : !row.current ? "訂正前" : row.stale ? "変更前の記録" : "";
  const place = status && [row.place, HOME_PLACE[row.place_kind]].join(" ・ ");
  const edition = count === 1 && row.supersedes ? (row.current ? "訂正後・" : "") + "第" + row.version + "版" : "";
  const source = row.source === "direct" && row.current && !row.stale && !row.witnessed ? "現物の範囲未確認" : "";
  return el("summary", null, "", el("span", null, "state-lines",
    el("span", [status, edition, place, HOME_RESULT[row.result], HOME_SOURCE[row.source]].filter(Boolean).join(" ・ ")),
    el("span", "対象 " + period + " ・ " + homeTiming(row.timing), "hc-quiet"),
    row.packet ? el("span", "同じ包　" + homePacketText(row.packet, row.targets)) : null,
    el("span", when, "hc-quiet"),
    !row.targets.length ? el("span", "薬を特定できず", "state-note") : null,
    source ? el("span", source, "state-note") : null,
    reasons.length ? el("span", reasons.join("・"), "state-note") : null));
}
function homeObservationBasis(r, withPacket = false) {
  return kv([["対象", r.targets.map(homeTargetText).join(" ／ ") || "薬を特定できず"],
    ["同じ包", withPacket && r.source === "direct" && r.result === "set" &&
      (r.packet ? homePacketText(r.packet, r.targets) : r.packet === null && "内訳の記録なし")],
    ["確認日時", r.observed_at?.replace("T", " ") || "不明"],
    ["記録時の訪問日", (r.recorded_visit_date || "不明") + " ・ 訪問 " + r.visit_id + " ・ 第" + r.visit_version + "版"],
    ["現在の訪問日", r.visit_date !== r.recorded_visit_date && r.visit_date],
    ["記録者", r.actor_name + " ・ " + fmt(r.created_at)], ["補足", r.note],
    ["記録", "観察 " + r.observation_id + " ・ 第" + r.version + "版"], ["訂正・取消理由", r.reason]].filter(([, value]) => value));
}
// Editions share an identifier, but neither row numbers nor drug names establish a match across edits.
function homeEditionHistory(rows, title) {
  if (!rows.length) return null;
  const history = el("details", null, "hc-details", el("summary", title));
  for (const row of rows) {
    const detail = el("details", null, "hc-details", homeObservationSummary(row, row, 1));
    detail.ontoggle = () => {
      if (detail.open && detail.childElementCount === 1) detail.append(homeObservationBasis(row, true));
    };
    history.append(detail);
  }
  return history;
}
function homeLinkedPrescription(target) {
  const linked = target?.prescription_target;
  return linked && Number.isSafeInteger(linked.prescription_id) && linked.prescription_id > 0 &&
    Number.isSafeInteger(linked.version) && linked.version > 0 &&
    Number.isSafeInteger(linked.position) && linked.position > 0 ? linked : null;
}
function homePreviousEditions(items, target) {
  const sections = [];
  const visible = new Set(items.filter(row => row.targets.some(t => homeReferenceMatches(t, target))).map(row => row.observation_id));
  const earlier = rows => rows.filter(row => !visible.has(row.observation_id));
  if (target.item_key) {
    const rows = earlier(items.filter(row => row.targets.some(t => t.item_key === target.item_key && t.item_version < target.version)));
    sections.push(homeEditionHistory(rows, "この残薬の以前の版"));
    const linked = homeLinkedPrescription(target);
    if (linked) {
      const shown = new Set(rows.map(row => row.observation_id));
      const older = earlier(items.filter(row => !shown.has(row.observation_id) && row.targets.some(t =>
        t.prescription_id === linked.prescription_id && t.prescription_version < linked.version)));
      sections.push(homeEditionHistory(older, "参照した処方の以前の版（現在の行との対応は未確認）"));
    }
  } else {
    const rows = earlier(items.filter(row => row.targets.some(t =>
      t.prescription_id === target.prescription_id && t.prescription_version < target.version)));
    sections.push(homeEditionHistory(rows, "この処方の以前の版（現在の行との対応は未確認）"));
  }
  const nodes = sections.filter(Boolean);
  if (!nodes.length) return null;
  return nodes.length === 1 ? nodes[0] : el("div", null, "", ...nodes);
}
function homeReference(target) {
  const {prescription_id, prescription_version, position, item_key, item_version, digest} = target;
  return {prescription_id, prescription_version, position, item_key, item_version, digest};
}
function homeMatches(t, target) {
  if (!target) return true;
  if (target.item_key) return t.item_key === target.item_key && t.item_version === target.version;
  return t.prescription_id === target.prescription_id && t.prescription_version === target.version &&
    (!target.position || t.position === target.position);
}
// A counted residual may reference the one exact prescription line it was counted from.
// The reference widens history lookup only; it never selects that line for a new direct observation.
function homeReferenceMatches(t, target) {
  if (homeMatches(t, target)) return true;
  const linked = homeLinkedPrescription(target);
  return Boolean(linked && homeMatches(t, linked));
}
function homePacketScope({visit, place_kind, place, timing, starts_on, ends_on, day, time}) {
  if (!visit) return "訪問を選んでください。";
  if (!place_kind || !place.trim() ||
      /^(不明|未確認|未観察|観察なし|記録なし|unknown|unclear|不詳|場所不明|確認できず|[?？])$/i.test(place.trim()))
    return "確認した置き場所を入力してください。";
  if (!Object.hasOwn(RX_TIMINGS, timing)) return "朝・昼・夕・眠前・起床時のいずれかを選んでください。";
  if (!starts_on || !ends_on || starts_on > ends_on) return "対象の開始日と終了日を入力してください。";
  if (!day || (time ? day + "T" + time : day) > siteDateTime()) return "現物を確認した日付・時刻を確かめてください。";
  return "";
}
function homePacketEditor(form, selected, unknown, read, old, visit) {
  // Older servers omit instruction_version entirely. A present null is a valid edition.
  const lines = selected.filter(({t}) => t.prescription_id && !t.item_key && !t.stale &&
    (t.instruction_version === null || Number.isSafeInteger(t.instruction_version) && t.instruction_version > 0));
  const previous = old?.packet;
  if (!lines.length && !previous) return null;
  const initial = previous && !old.stale && old.visit_id === visit.visit_id && old.visit_version === visit.version &&
    previous.members.every(m => lines.some(({t, input}) => input.checked && sameHomeMember(m, t))) ? previous : null;
  const choices = el("fieldset", null, "hc-field hc-checks", el("legend", "同じ包で確認した薬（1つ以上）"));
  const all = el("button", "", "text-button", {type: "button"});
  choices.append(all);
  const members = lines.map(({t, input}) => {
    const box = el("input", null, "", {name: "packet_member", type: "checkbox", value: JSON.stringify(homePacketMember(t)),
      checked: Boolean(initial?.members.some(m => sameHomeMember(m, t))), "data-draft-choice": "true"});
    const label = el("label", null, "", box, el("span", [t.drug_name, rxDose(t), "処方 " + t.prescription_id + "・" + t.position + "行目"].filter(Boolean).join(" ・ ")));
    choices.append(label);
    return {t, input, box, label};
  });
  const first = rxPaperField(["packet_start", "同じ中身の初日（必須）", "date"], initial?.starts_on);
  const last = rxPaperField(["packet_end", "最終日（1日分なら空欄）", "date"], initial?.ends_on);
  const amount = rxPaperField(["packets_per_dose", "対象の包数（包／回・任意）", "tel"], String(initial?.packets_per_dose ?? ""));
  const start = first.querySelector("input"), end = last.querySelector("input"), count = amount.querySelector("input");
  count.inputMode = "numeric";
  const scope = el("strong", "", "", {id: count.id + "-context"});
  count.setAttribute("aria-describedby", scope.id);
  const summary = el("span", "", "hc-quiet"), notice = el("p", "", "state-note", {role: "status"});
  const explanation = actionHelp("同じ包の中身", "同じ包に入っていた処方薬だけを選びます。夕の2包のうち、選んだ薬が一緒に入っていたのが1包なら「1」と入力します。中身が違う包は分けて記録してください。");
  const detail = el("details", null, "hc-details", el("summary", null, "", el("span", null, "state-lines",
    el("span", "同じ包の中身を確認した（任意）"), summary)),
    el("div", null, "work-checks", el("span", "中身が違う包は別に記録します。"), explanation),
    choices, el("div", null, "work-checks", first, last), el("div", null, "work-link", scope, amount));
  // Escape dismisses the explanation before the surrounding editor.
  if (explanation.matches("details")) bindDisclosureEscape(explanation);
  else explanation.addEventListener("keydown", event => {
    if (event.key === "Escape" && explanation.querySelector(":popover-open")) event.stopPropagation();
  });
  bindDisclosureEscape(detail);
  const remove = el("input", null, "", {type: "checkbox", name: "remove_packet", "data-draft-choice": "true"});
  const root = el("div", null, "previsit-lines", notice, detail,
    previous ? el("div", null, "hc-field hc-checks", el("label", null, "", remove, el("span", "同じ包の記録を解除して訂正する"))) : null);
  const problems = formProblems(form);
  root.append(problems.summary);
  const chosen = () => members.filter(m => m.box.checked && m.input.checked).map(m => m.t);
  const entered = () => start.value || end.value || count.value || members.some(m => m.box.checked);
  const clear = () => {
    for (const {box} of members) box.checked = false;
    start.value = end.value = count.value = "";
    detail.open = false;
  };
  const context = ({note, reason, ...fields}) => {
    return JSON.stringify([fields, selected.filter(m => m.input.checked).map(m => m.t.digest), unknown.checked]);
  };
  let bound = context(read()), cleared = "";
  function sync(event) {
    const fields = read(), key = context(fields);
    const restored = event?.draftRestored;
    if (!restored && key !== bound && entered()) {
      clear();
      cleared = "確認の範囲が変わったため、包の入力を消しました。";
    }
    bound = key;
    if (remove.checked) clear();
    let available = 0;
    for (const {input, box, label} of members) {
      label.hidden = !input.checked;
      if (label.hidden) box.checked = false;
      else ++available;
    }
    all.hidden = available < 2;
    all.textContent = "表示中の" + available + "剤をすべて選ぶ";
    const direct = fields.source === "direct" && fields.result === "set" && !unknown.checked && available;
    const missing = direct && homePacketScope(fields);
    detail.hidden = !direct || Boolean(missing) || remove.checked;
    if (detail.hidden) clear();
    if (restored && entered()) detail.open = true;
    const drugs = chosen().map(t => t.drug_name).join("、");
    scope.textContent = [fields.place, homeTiming(fields.timing), drugs].filter(Boolean).join(" ・ ");
    summary.textContent = entered() ? [drugs || "薬を選択", start.value || "初日を入力", end.value && end.value !== start.value && "〜 " + end.value,
      count.value ? count.value + "包／回" : "包数不明"].filter(Boolean).join(" ・ ") : "未入力";
    if (start.value || remove.checked || restored) cleared = "";
    const message = previous && !entered() && !remove.checked ? "同じ包の中身を指定し直すか、解除を選んでください。" :
      cleared || (missing ? "同じ包を記録する場合は、" + missing : "");
    if (notice.textContent !== message) notice.textContent = message;
    notice.hidden = !message;
    root.hidden = detail.hidden && notice.hidden && !previous;
  }
  all.onclick = () => {
    if (members.every(m => !m.input.checked || m.box.checked)) return;
    for (const {input, box} of members) box.checked = input.checked;
    all.dispatchEvent(new Event("input", {bubbles: true}));
  };
  function update(event) {
    if (!event.draftRestored && (event.target === all || event.target.name === "packet_member") &&
        (start.value || end.value || count.value)) {
      start.value = end.value = count.value = "";
      cleared = "同じ包の薬を変えたため、期間と包数を消しました。";
    }
    problems.clear();
    sync(event);
  }
  form.addEventListener("input", update);
  form.addEventListener("change", update);
  sync();
  detail.open = Boolean(initial);
  const quantity = () => halfWidthNumber(count.value.trim());
  function value() {
    if (previous && remove.checked) return null;
    if (!entered()) return;
    const number = quantity();
    return {members: chosen().map(homePacketMember), packets_per_dose: number ? Number(number) : null,
      starts_on: start.value, ends_on: end.value || start.value};
  }
  function validate(values, review) {
    const invalid = (input, text) => {
      if (detail.contains(input)) detail.open = true;
      problems.show([{input, text}], {focus: false});
      input.focus();
      return false;
    };
    const changed = bound !== context(read()) && entered();
    sync();
    if (changed || values.packet && detail.hidden) {
      return invalid(previous ? remove : form.querySelector('[name="source"]'), "確認の範囲が変わりました。包の入力を確かめてください。");
    }
    if (values.packet === null) {
      review.push(["同じ包", "記録を解除"]);
    } else if (values.packet) {
      const drugs = chosen();
      if (!drugs.length) return invalid(members.find(m => m.input.checked).box, "同じ包で確認した薬を選んでください。");
      if (!start.value || start.value < values.starts_on || start.value > values.ends_on)
        return invalid(start, "対象期間内で、同じ中身を確認した初日を選んでください。");
      if (end.value && (end.value < start.value || end.value > values.ends_on))
        return invalid(end, "初日から対象の終了日までの範囲で選んでください。");
      const number = quantity();
      if (number && !/^(?:[1-9]|1[0-9]|20)$/.test(number)) return invalid(count, "包数は1〜20の整数で入力し、不明なら空欄にしてください。");
      review.push(["同じ包", homePacketText(values.packet, drugs)]);
    } else if (previous) return invalid(remove, "元の記録に包の内訳があります。中身を指定し直すか、解除を選んでください。");
    return true;
  }
  return {root, value, validate};
}
// Another tab can submit the very first draft. Keep its dated UUID fixed in
// both the originating and restoring tabs. Two 128-bit fingerprints (original
// and current) fit the 120-character receipt without storing previous edits.
function homeRequestKeys() {
  let original, expired = new Set();
  const fingerprint = async (key, body) => (await draftDigest(JSON.stringify([key, body]))).slice(0, 32);
  // A draft can disappear between two tabs' history checks. Advance from
  // the rejected key, never from the wall clock or the new draft revision.
  // One step per refusal: an intervening key can still have a stored answer.
  // homecare_write_requests.once stops accepting unused keys at 24h minus
  // 5min. Start the next key there, without changing either server deadline.
  const lifetime = (24 * 60 - 5) * 60000;
  const successor = key => (Number(key.slice(0, 13)) + lifetime) + key.slice(13);
  const valid = key => typeof key === "string" && /^[0-9]{13}-[a-zA-Z0-9_-]{16,106}$/.test(key);
  function accepts(stamp) {
    return valid(stamp?.request_key) && (stamp.expired_keys === undefined ||
      Array.isArray(stamp.expired_keys) && stamp.expired_keys.every(valid));
  }
  function restore(body, {request_key, expired_keys = []}) {
    expired = new Set(expired_keys);
    // Keep the first dated UUID as the seed for *every* other payload.
    const receipt = expired_keys.find(k => k.slice(13) === request_key.slice(13)) || request_key;
    const parts = /^(\d{13}-[\w-]{16,40})_([a-f0-9]{32})_[a-f0-9]{32}$/.exec(receipt);
    original = {signature: JSON.stringify(body), receipt, key: parts?.[1] || receipt, digest: parts?.[2]};
  }
  function initial(body) {
    const signature = JSON.stringify(body);
    if (original?.signature === signature) return original.receipt;
    // Without SubtleCrypto there is no draft binding. A new or revised
    // submission can still use a random UUID, and retry it without hashing.
    if (!original || !globalThis.crypto?.subtle) {
      const key = newRequestKey();
      if (!key) return;
      restore(body, {request_key: Date.now() + "-" + key});
      return original.receipt;
    }
    const {key, digest} = original;
    if (key.length + 2 * (1 + 32) > 120) return; // Never truncate an unrecognized long key.
    return Promise.all([digest || fingerprint(key, original.signature), fingerprint(key, signature)])
      .then(([first, current]) => current === first ? key : key + "_" + first + "_" + current);
  }
  async function snapshot(body) {
    let key = await initial(body);
    if (!key) return;
    while (expired.has(key)) key = successor(key);
    return {request_key: key, expired_keys: expired.size ? [...expired] : undefined};
  }
  function restart(key) {
    return {request_key: successor(key), expired_keys: [...expired, key]};
  }
  return {accepts, restore, snapshot, restart};
}
// History is checked without the panel's medicine filter. A previous save
// can be outside that filter, already corrected, or followed by a cancellation.
function homeRestartReview(owner, fields, rows) {
  const history = el("div", null, "previsit-lines", el("h3", "この訪問の観察履歴"));
  if (!rows.length) history.append(el("p", "この訪問の観察記録は見つかりませんでした。"));
  for (const row of rows) {
    history.append(el("details", null, "hc-details", el("summary", homeObservationText(row)), homeObservationBasis(row, true)));
  }
  return reviewAction({owner, title: "同じ観察がないか確認", fields, controls: [history],
    description: "同じ観察がある場合や、登録済みか分からない場合は「戻る」を選んでください。ここでは登録しません。",
    accept: "未登録を確認して再開"});
}
function homeEditor(data, valid, refresh, {visit, target}, old = null, cancel = false) {
  const patient = data.patient_id;
  const visitId = visit?.visit_id, visitVersion = visit?.version;
  const title = cancel ? "観察を取り消す" : old ? "この観察を訂正" : "新しい観察を記録";
  return rxPaperAction(title, () => {
    const guard = patientWriteGuard(patient);
    // A collapsed panel can retain this form and its pending draft. Only an
    // open panel permits a new submission or a restore.
    const owner = () => valid.ownsWrite() && guard() && canWriteNonclinical() && form.isConnected &&
      visit?.visit_id === visitId && visit?.version === visitVersion;
    const live = () => valid() && owner();
    const visits = data.visits.filter(v => v.staff_id === hc.actor &&
      (old ? v.visit_id === old.visit_id : !visit || v.visit_id === visitId) &&
      (v.visit_id !== visitId || !visitVersion || visitVersion === v.version));
    if (!visits.length) return el("p", "担当する訪問を確認できません。画面を更新して確認してください。", "state-note");
    const choices = {"": "訪問を選択"};
    for (const v of visits) choices[v.visit_id] = [v.visit_date, v.start_time, "訪問 " + v.visit_id].filter(Boolean).join(" ・ ");
    const spec = [["visit", "訪問（必須）", "select", choices]];
    const defaults = {visit: old?.visit_id || visit?.visit_id || "", source: "", result: "unclear", timing: "unknown", place_kind: ""};
    if (!cancel) {
      spec.push(["place_kind", "置き場所の種類（必須）", "select", {"": "選択", ...HOME_PLACE}],
        ["place", "置き場所の名前（必須）"], ["starts_on", "対象の開始日（不明なら両方空欄）", "date"],
        ["ends_on", "対象の終了日（1日分なら開始日と同じ）", "date"], ["timing", "服用時点", "select", {unknown: "時点不明", ...RX_TIMINGS, prn: "頓用"}],
        ["source", "確認方法・情報源（必須）", "select", {"": "選択", ...HOME_SOURCE}],
        ["result", "確認結果", "select", HOME_RESULT], ["day", "確認日（不明なら空欄）", "date"],
        ["time", "確認時刻（不明なら空欄）", "time"], ["note", "補足"]);
      if (old) Object.assign(defaults, old, {day: old.observed_at.slice(0, 10), time: old.observed_at.slice(11), reason: ""});
    }
    if (old) spec.push(["reason", cancel ? "取消理由（必須）" : "訂正理由（必須）"]);
    const form = el("form", null, "visit-task-form"), actions = recordActions(title, () =>
      leaveEditors(form, () => refresh(), {reloading: true, current: live}));
    const grid = el("div", null, "work-fields", spec.map(s => rxPaperField(s, defaults[s[0]])));
    grid.firstChild.style.gridColumn = "1 / -1";
    grid.style.alignItems = "end";
    // Use the server's stripped text for packet scope, review and replay.
    const read = () => {
      const values = formValues(grid, spec);
      for (const key of ["place", "note", "reason"]) if (values[key]) values[key] = values[key].trim();
      return values;
    };
    const selected = [], medicines = el("fieldset", null, "hc-field hc-checks", el("legend", "対象の薬（複数選択可）"));
    let packet;
    if (!cancel) {
      for (const t of data.targets) {
        const checked = old ? old.targets.some(prev => !prev.stale && prev.digest === t.digest) :
          Boolean((target?.item_key || target?.position) && homeMatches(t, target));
        const input = el("input", null, "", {type: "checkbox", name: "target", value: t.digest, checked, "data-draft-choice": "true"});
        selected.push({t, input});
        medicines.append(el("label", null, "", input, el("span", homeTargetText(t))));
      }
      const unknown = el("input", null, "", {type: "checkbox", name: "unidentified", checked: old?.targets.length === 0,
        "data-draft-choice": "true"});
      medicines.append(el("label", null, "", unknown, el("span", "薬を特定できず")));
      grid.insertBefore(medicines, grid.children[1]);
      packet = homePacketEditor(form, selected, unknown, read, old, visits[0]);
    }
    const submit = el("button", title, "button button-primary", {type: "submit"});
    actions.controls.append(grid);
    if (packet) actions.controls.append(packet.root);
    actions.controls.append(submit);
    form.append(actions.box);
    let revision = 0, rejected;
    const reset = guardForm(form, title, () => {
      ++revision;
      // A refusal covers only the submitted payload. Another visit or an
      // earlier edit may have a receipt even if its issue date is just as old.
      if (rejected && rejected.signature !== JSON.stringify(readRequest().body)) {
        rejected = undefined;
        submit.textContent = title;
        actions.message.textContent = "";
      }
    });
    form.retainDraftRemoval = pending => {
      if (!form.dataset.unsaved) trackEditor(form, pending, title + "の下書き");
    };
    // Use the same payload for draft identity and submission, including packet
    // normalization. Reading a draft never runs validation or opens a review.
    function readRequest() {
      const {visit: id, day, time, reason, ...details} = read();
      const v = visits.find(r => r.visit_id === Number(id));
      const values = {patient_id: patient, visit_id: v?.visit_id, visit_version: v?.version};
      const chosen = selected.filter(r => r.input.checked).map(r => r.t);
      if (!cancel) {
        Object.assign(values, details, {targets: chosen.map(homeReference), observed_at: time ? day + "T" + time : day,
          precision: time ? "minute" : day ? "day" : "unknown"});
        const content = packet?.value();
        if (content !== undefined) values.packet = content;
      }
      const body = {values, supersedes: old?.observation_id || null, expected_version: old?.version || 0, reason: reason || "", cancelled: cancel};
      return {id, day, time, v, chosen, body};
    }
    const receipt = {...homeRequestKeys(), read: () => readRequest().body, locked: () => actions.controls.disabled};
    form.draftRestoredNote = "下書きを復元しました。登録する前に、同じ観察が履歴にないか確認してください。";
    const prepareReceipt = bindEditorDraft(form, ["homeObservation", patient, visits.map(v => [v.visit_id, v.version]),
      target || null, old?.observation_id || null, old?.version || 0, cancel], owner, live, receipt);
    form.onsubmit = event => {
      event.preventDefault();
      if (actions.controls.disabled) return;
      const {id, day, time, v, chosen, body} = readRequest();
      const {values, reason} = body;
      const warn = message => {actions.message.textContent = message; actions.message.focus();};
      if (!v) return warn("今回の訪問を選んでください。");
      if (old && !reason) return warn("訂正または取消の理由を入力してください。");
      const review = [rxPatient(patient), ["訪問", choices[id]]];
      if (!cancel) {
        if (Boolean(chosen.length) === medicines.querySelector('[name="unidentified"]').checked)
          return warn("対象の薬を選ぶか、「薬を特定できず」を選んでください。");
        if (!values.place_kind || !values.place || !values.source) return warn("置き場所、名前、誰が確かめたかを入力してください。");
        if (values.source === "unknown" && values.result !== "unclear") return warn("確認できなかった場合は結果を「区別できず」にしてください。");
        if (!!values.starts_on !== !!values.ends_on || values.starts_on > values.ends_on)
          return warn("対象の開始日と終了日を日付順に入力してください。不明なら両方を空欄にします。");
        if (!day && time) return warn("確認時刻を入力する場合は確認日も選んでください。");
        review.push(["対象", chosen.map(homeTargetText).join(" ／ ") || "薬を特定できず"],
          ["確認した範囲", homeObservationText({...values, current: true})], ["確認日時", values.observed_at || "不明"], ["補足", values.note]);
        if (packet && !packet.validate(values, review)) return;
      }
      if (old) {
        review.push(["元の観察", homeObservationText(old)]);
        if (old.packet) review.push(["元の包の中身", homePacketText(old.packet, old.targets)]);
        review.push(["理由", reason]);
      }
      const reviewed = revision;
      let sent = false;
      function blocked() {
        if (!live()) return WRITE_GUARD_MOVED;
        if (reviewed !== revision || v.version !== values.visit_version || read().visit !== id)
          return "確認中に入力や訪問が変わりました。保存する内容をもう一度確認してください。";
      }
      const noKey = "受付番号を作れません。画面を更新してからお試しください。";
      // A rejected receipt may already have been used in another tab. Neither
      // editing nor rereading history grants permission to submit a new one.
      if (rejected && rejected.signature === JSON.stringify(body)) return actions.submit(async () => {
        const conflict = "下書きの状態を確認できません。入力は残っています。別の画面で下書きや記録が更新されていないか確認してください。";
        const save = await prepareReceipt?.();
        if (prepareReceipt && !save) return {notice: conflict};
        const latest = await refresh();
        const changed = blocked();
        if (changed) return {notice: changed};
        if (!latest) return {notice: "観察履歴を確認できませんでした。入力を残しています。もう一度お試しください。"};
        const rows = latest.items.filter(row => row.visit_id === v.visit_id);
        if (!latest.visits.some(row => row.visit_id === v.visit_id && row.version === v.version && row.staff_id === hc.actor) ||
            old && !rows.some(row => row.observation_id === old.observation_id && row.current && row.version === old.version))
          return {notice: "訪問または観察が変わりました。入力を残しています。最新の記録を確認してください。"};
        if (!await homeRestartReview(actions.box, review, rows))
          return {notice: "入力を残しています。登録済みの観察はもう一度登録しないでください。"};
        const moved = blocked();
        if (moved) return {notice: moved};
        const next = receipt.restart(rejected.key);
        if (save && !await save(next)) return {notice: conflict};
        receipt.restore(body, next);
        rejected = undefined;
        submit.textContent = title;
        return {notice: "入力を残して再開しました。内容を確かめて「" + title + "」を押してください。"};
      }, {guard: live});
      let key;
      const decision = {
        op: "pharmacy/home-observation.save",
        review: {title: "手元の薬の確認", fields: review, accept: title},
        hold: () => {sent = true;},
        blocked,
        isStale: error => error.code === "stale_client",
        failure: error => {
          if (error.code === "invalid_fields" && error.fields.includes("request_key")) {
            // Always try the original key first. Stored answers can still be
            // replayed after the server stops accepting unused keys of this age.
            if (Date.now() - Number(key.slice(0, 13)) < RESEND_WINDOW_MS)
              return "受付番号を確認できません。端末の日時と観察履歴を確認してください。";
            rejected = {key, signature: JSON.stringify(body)};
            submit.textContent = "履歴を確認して再開";
            return "以前の受付番号は使えません。画面を閉じずに、同じ観察が登録済みか履歴で確認してください。";
          }
          return error.fields?.includes("packet") ? "包の内訳を保存できませんでした。対象の薬・場所・期間・包数を確認してください。" : error.message;
        },
        verify: ({record}) => record?.patient_id === patient && Number.isSafeInteger(record.observation_id) &&
          record.observation_id > 0 && record.version === (old?.version || 0) + 1,
        onResult: async ({record}) => {
          actions.controls.disabled = true;
          actions.message.textContent = "保存後の記録を確認しています…";
          const retired = reviewed === revision && await retireEditorDraft(form);
          if (!owner()) return;
          if (reviewed === revision) reset();
          else actions.controls.disabled = false;
          actions.message.textContent = "";
          return refresh({record, targets: cancel ? old.targets : chosen, packet: cancel ? old.packet : values.packet,
            visitId: values.visit_id, visitVersion: values.visit_version, retired});
        }};
      return actions.submit(async () => {
        key = (await receipt.snapshot(body))?.request_key;
        if (!key) return {notice: noKey};
        return {...decision, body: {...body, request_key: key}};
      }, {guard: () => sent ? owner() : live()});
    };
    return form;
  });
}
function pharmacyHomeObservations(patient, current, options = {}) {
  const visit = typeof options.visit === "number" ? {visit_id: options.visit} : options.visit;
  const {target, observation} = options;
  // A second editor may keep this panel mounted. Each receipt still needs its
  // own read-back, including when a later save overtakes the first read.
  const receipts = new Map();
  return pharmacyReadPanel(patient, "手元を確認", async (reload, valid, summary, original) => {
    reload.onAccessLost = () => receipts.clear();
    const status = el("div", null, "previsit-lines", {role: "status", tabIndex: -1, hidden: true});
    const result = el("div", null, "previsit-lines home-observations", status);
    const list = el("div", null, "previsit-lines");
    // A successful POST confirms the ID and edition only. Use the submitted
    // targets until that exact edition and packet can be checked in history.
    function showReceipts(byId, problem = null) {
      const notices = [];
      const identifyPacket = receipts.size > 1 || hasEditors(list);
      for (const [id, {record, targets, packet, visitId, visitVersion, retired}] of receipts) {
        const found = byId?.get(id);
        const reference = t => JSON.stringify(homeReference(t));
        const sent = new Set(targets.map(reference));
        const matches = found?.version === record.version && found.visit_id === visitId && found.visit_version === visitVersion &&
          homePacketMatches(found.packet, packet) && found.targets?.length === targets.length &&
          found.targets.every(t => sent.delete(reference(t)));
        const outside = matches && target && !found.targets.some(t => homeReferenceMatches(t, target));
        const label = "観察 " + id + " ・ 第" + record.version + "版";
        const heading = byId && !matches ? "保存後の記録を確認できません（" + label + "）。画面を更新してください。" :
          "保存しました。 " + label;
        const notice = el("div", null, "previsit-lines", el("strong", heading));
        if (problem && !notices.length) notice.append(problem);
        if (matches) {
          if (outside) notice.append(el("span", "保存した対象は絞り込みの範囲外です。", "state-note"));
          notice.append(el("span", homeObservationText(found), "hc-quiet"));
          receipts.delete(id);
        }
        if (!matches || outside || identifyPacket) {
          const drugs = matches ? found.targets : targets;
          const names = drugs.map(t => (t.drug_name || "薬名を確認できず") + "（" + homeTargetEdition(t) + "）").join("、");
          notice.append(el("span", (matches ? "対象　" : "送信した対象　") + (names || "薬を特定できず"), "hc-quiet"));
          if (packet) notice.append(el("span", (matches ? "同じ包　" : "送信した内訳　") + homePacketText(packet, drugs)));
        }
        if (!retired) notice.append(el("span", "下書きの削除を確認できません。再登録する前に履歴を確認してください。", "state-note"));
        notices.push(notice);
      }
      if (problem && !notices.length) notices.push(problem);
      status.hidden = !notices.length;
      status.replaceChildren(...notices);
    }
    let turn = 0;
    // Both a fresh panel and a retained editor verify the same receipts. A
    // retry only reads history; it must never run the submitted action again.
    async function read(retry, now) {
      try {
        const data = await original("hc/pharmacy/home-observations", {});
        if (data?.patient_id !== patient || !Array.isArray(data.items) || data.items.some(r => r.patient_id !== patient))
          throw new Error("対象の患者の観察履歴を確認できませんでした。");
        return data;
      } catch (error) {
        if (now !== turn) return;
        if (!valid()) {reload.deferRead(retry); return;}
        if (!receipts.size && !list.parentNode) throw error;
        const reason = receipts.size ? "保存後の記録を確認できません。" : "観察履歴を読み込めませんでした。";
        showReceipts(null, readProblem(reason, error, retry));
      }
    }
    for (const [id, receipt] of receipts) if (!receipt.same()) receipts.delete(id);
    const data = await read(reload, turn);
    if (!data) return result;
    const refresh = async receipt => {
      if (!valid.ownsWrite()) return;
      if (receipt) receipts.set(receipt.record.observation_id, {...receipt, same: patientWriteGuard(patient)});
      const now = ++turn;
      if (!valid()) {reload.deferRead(() => refresh()); return;}
      if (!hasEditors(result)) {
        if (result.contains(document.activeElement) || document.activeElement === document.body) summary.focus();
        return reload();
      }
      // Keep feedback by the history, below a long new-entry form. Leave
      // focus alone if the operator has already moved on to another editor.
      list.before(status);
      status.hidden = false;
      status.textContent = "最新の記録を確認しています…";
      const updated = await read(() => refresh(), now);
      if (updated && valid() && now === turn) render(updated);
      if (!valid() || now !== turn) return;
      if (!status.hidden && document.activeElement === document.body) status.focus();
      return updated;
    };
    const shown = target ? data.targets.filter(t => homeMatches(t, target)) : [];
    const linked = homeLinkedPrescription(target);
    const referenced = linked ? data.targets.filter(t => homeMatches(t, linked)) : [];
    if (target) {
      result.append(el("p", shown.length ? "絞り込み　" + shown.map(homeTargetText).join(" ／ ") :
        "表示後に対象の版が変わりました。画面を更新してください。", "state-note"));
      if (referenced.length) result.append(el("p", "参照　" + referenced.map(homeTargetText).join(" ／ ") + " の現物確認も表示", "state-note"));
    }
    const editable = hc.actor && canWriteNonclinical();
    if (editable && !observation && (!target || shown.length)) result.append(homeEditor(data, valid, refresh, {visit, target}));
    result.append(list);
    function render(data) {
      const byId = new Map(data.items.map(r => [r.observation_id, r]));
      // A correction or cancellation has a new ID. Follow only explicit
      // predecessor links, even when another observation has identical targets.
      const editions = new Set();
      if (observation && byId.has(observation)) {
        const next = new Map(data.items.map(r => [r.supersedes, r.observation_id]));
        for (let id = observation; byId.has(id) && !editions.has(id); id = byId.get(id).supersedes) editions.add(id);
        for (let id = next.get(observation); byId.has(id) && !editions.has(id); id = next.get(id)) editions.add(id);
      }
      showReceipts(byId);
      if (preserveEditors(list, () => refresh(), "観察履歴")) return;
      list.replaceChildren();
      const history = el("details", null, "hc-details", el("summary", "変更前と取消の記録"));
      const sections = new Map();
      let recheck = 0;
      const latest = data.visits.find(v => data.items.some(r => r.current && r.visit_id === v.visit_id));
      const compared = visit || latest;
      const compare = Boolean(visit || latest && data.items.some(r => r.current && r.visit_id !== latest.visit_id));
      for (const group of data.groups) {
        const rows = group.ids.map(id => byId.get(id)).filter(r => r && (!observation || editions.has(r.observation_id)) &&
          (!target || r.targets.some(t => homeReferenceMatches(t, target))));
        if (!rows.length) continue;
        const first = rows[0], label = first.place + " ・ " + HOME_PLACE[first.place_kind];
        const detail = el("details", null, "hc-details", homeObservationSummary(first, observation ? first : group, rows.length));
        for (const r of rows) {
          detail.append(homeObservationBasis(r, true));
          if (editable && r.current && !r.visit_cancelled && data.visits.some(v => v.visit_id === r.visit_id && v.staff_id === hc.actor)) {
            detail.append(homeEditor(data, valid, refresh, {visit}, r), homeEditor(data, valid, refresh, {visit}, r, true));
          }
        }
        if (observation) detail.open = true;
        if (!first.current || first.stale) {
          if (first.current && first.stale && !first.visit_cancelled) recheck++;
          if (observation) history.open = true;
          history.append(detail);
          continue;
        }
        if (!sections.has(label)) sections.set(label, [[], []]);
        sections.get(label)[compare && compared.visit_id !== first.visit_id ? 0 : 1].push(detail);
      }
      for (const [label, [earlier, now]] of sections) {
        const group = el("div", null, "period-fields");
        if (compare) group.append(el("div", null, "previsit-lines", el("strong", "ほかの訪問"), earlier.length ? earlier : el("p", "確認記録なし")));
        group.append(el("div", null, "previsit-lines", compare ? el("strong", visit ? "今回の訪問" : "直近の訪問 " + latest.visit_date) : null, now.length ? now : el("p", "確認記録なし")));
        list.append(el("div", null, "hc-section-body", el("h4", label), group));
      }
      if (!sections.size) list.append(el("p", target ? "絞り込んだ薬に該当する現在の記録はありません。" : "現時点の確認記録はありません。", "hc-quiet"));
      if (history.children.length > 1) {
        if (recheck) history.firstChild.append(el("span", "再確認 " + recheck + "件", "state-note"));
        list.append(history);
      }
      if (shown.length && !observation) {
        const previous = homePreviousEditions(data.items, target);
        if (previous) list.append(previous);
      }
    }
    render(data);
    if (visit && editable) {
      const active = data.visits.find(v => v.visit_id === visit.visit_id && v.staff_id === hc.actor);
      if (active) result.append(rxPaperAction("未確認の範囲を申し送る", () => {
        const feedback = el("p", "", "state-note", {role: "status"});
        return el("div", null, "", nextCarryoverForm({...active, patient_id: patient}, () => {
          feedback.textContent = "次回への申し送りを追加しました。";
        }), feedback);
      }));
    }
    return result;
  }, {current, className: "hc-details", cancelReads: true});
}
