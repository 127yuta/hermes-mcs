"use strict";
// The server owns identity, comparison, permitted actions and revisions. A roster entry never implies an assignment.
const professionalDecisions = {
  link_source: ["同じ人の出典に追加", "この患者の別の部屋の投稿者と、登録した方が同じ人だと確認した場合だけ追加します。"],
  unlink_source: ["この出典を外す", "この部屋との対応付けだけを外します。連携先の登録と投稿は残ります。"],
  keep: ["担当を継続", "担当が続いていることを確認し、この患者の登録を維持します。"],
  spelling: ["表記の違いとして登録を維持", "同じ人・所属であることを確認し、登録の表記を維持します。"],
  update: ["登録を更新", "現在の紐付けと追加した出典を終了し、確認した内容で登録します。関係機関や直通番号は変わりません。"],
  add: ["兼務先を追加", "現在の登録を残し、この患者の連携先に兼務先を追加します。"],
  end: ["紐付けを終了", "この患者との紐付けと追加した出典を終了します。関係機関や直通番号は残るため、連絡前に確認してください。"],
  hold: ["チームで保留", "チームで確認が必要な項目として残します。登録は変わりません。"],
  later: ["自分だけ後で確認", "自分の一覧で後回しにします。チームの判断や登録は変わりません。"],
  bind: ["関係機関と紐付ける", "この方の連絡先であることを確認して紐付けます。電話番号は別に確認してください。"],
  verify_phone: ["電話番号を確認済みにする", "表示した電話番号がこの方への連絡に使えることを確認した場合だけ記録します。"],
  unbind: ["連絡先の紐付けを外す", "この方と連絡先の紐付けだけを外します。関係機関と電話番号は残ります。"]
};
function professionalIdentity(person) {
  return [person?.name, person?.organization, person?.profession].filter(Boolean).join(" ・ ") || "記録なし";
}
function professionalNumber(phone) {
  return [phone.organization, phone.contact_id == null ? "代表" : "直通", phone.name, phone.phone || "番号なし"]
    .filter(Boolean).join(" ・ ");
}
function professionalEvidence(item) {
  const source = item.source === "roster" ? "名簿" : "投稿";
  const rows = [];
  if (item.registered && item.kind !== "linked_source") rows.push(["登録", professionalIdentity(item.registered)]);
  if (item.kind === "registered") return [...rows, ["登録日時", postTime(item.observed_at)]];
  if (item.source === "roster" && item.before) rows.push(["前回の名簿", professionalIdentity(item.before)]);
  if (item.previous_at) rows.push(["前回取得", postTime(item.previous_at)]);
  if (item.after) rows.push([item.kind === "linked_source" ? "確認した出典" : source, professionalIdentity(item.after)]);
  if (item.review?.action === "hold") rows.push(["チームの再確認", longDay(item.review.until)]);
  if (item.deferred_until) rows.push(["自分の再確認", longDay(item.deferred_until)]);
  if (item.last_seen_at && item.kind === "missing") rows.push(["最後に確認", postTime(item.last_seen_at)]);
  if (item.kind === "missing" && item.continued && item.occurred_at) rows.push(["初めて確認できず", postTime(item.occurred_at)]);
  rows.push([source === "投稿" ? "投稿日時" : "名簿取得", postTime(item.observed_at)]);
  if (item.project_id) rows.push(["MCS ID", item.project_id]);
  return rows;
}
function professionalHistory(entries) {
  const rows = entries.map(entry => [postTime(entry.at), [entry.actor, professionalDecisions[entry.action]?.[0],
    entry.until && "再確認日 " + longDay(entry.until)].filter(Boolean).join(" ・ ")]);
  return el("details", null, "clinical-history", el("summary", "チームの確認履歴（" + entries.length + "件）"), kv(rows));
}

function professionalDecision(item, ctx, phoneOnly = false) {
  if (item.historical || !item.revision || hc.readOnly || !hc.actor) return null;
  const contacts = phoneOnly ? item.contacts || [] : [];
  const allowed = item.actions.filter(action => Object.hasOwn(professionalDecisions, action) &&
    ["bind", "verify_phone", "unbind"].includes(action) === phoneOnly &&
    (!["verify_phone", "unbind"].includes(action) || item.phone) &&
    (action !== "bind" || contacts.length) && (!["update", "add"].includes(action) || item.proposal));
  if (!allowed.length) return null;
  const decision = action => action === "later" && item.deferred ?
    ["後回しを解除", "自分の確認一覧に戻します。チームの判断や登録は変わりません。"] : professionalDecisions[action];
  const select = pickList([["", "操作を選択"], ...allowed.map(key => [key, decision(key)[0]])]);
  const contact = pickList([["", "連絡先を選択"], ...contacts.map((row, index) => [String(index), professionalNumber(row)])]);
  const target = el("label", "この患者の関係機関", "hc-field", contact, {hidden: true});
  const actions = recordActions("連携先の確認", ctx.reload);
  const check = el("button", "内容を確認", "button", {type: "button", disabled: true});
  function update() {
    target.hidden = select.value !== "bind";
    check.disabled = !select.value || !target.hidden && contact.value === "";
  }
  select.onchange = contact.onchange = update;
  check.onclick = () => {
    const action = select.value;
    if (!allowed.includes(action)) return;
    const [label, description] = decision(action);
    const fields = [patientRef(ctx.patient), ...professionalEvidence(item)];
    const body = {patient: ctx.patient.patient_id, revision: item.revision, action};
    if (action === "bind") {
      const choice = contacts[contact.value];
      if (!choice) return;
      body.link_id = choice.link_id;
      body.contact_id = choice.contact_id;
      fields.push(["紐付け先", professionalNumber(choice)]);
    } else if (["verify_phone", "unbind"].includes(action)) {
      fields.push(["連絡先", professionalNumber(item.phone)]);
    } else if (["update", "add"].includes(action)) {
      fields.push(["登録する内容", professionalIdentity(item.proposal)]);
      if (item.phone) fields.push(["登録中の連絡先", professionalNumber(item.phone)]);
    }
    if (action === "end" && item.phone) fields.push(["登録に残る連絡先", professionalNumber(item.phone)]);
    const reminder = ["end", "update"].includes(action) && item.phone?.contact_id ? "直通番号を使う前に、担当者を確認してください。" : "";
    const review = {title: "連携先の確認", fields, description, accept: label};
    if (action === "hold" || action === "later" && !item.deferred) {
      const tomorrow = shiftDay(siteToday(), 1);
      const date = reviewDate("再確認日", item.next_visit || tomorrow, {min: tomorrow, max: item.next_visit || ""});
      review.controls = [date.node];
      review.collect = () => date.input.value ? {...body, until: date.input.value} : null;
      if (item.next_visit) fields.push(["次回訪問", longDay(item.next_visit)]);
    }
    actions.submit({op: "patient-professional.review", body: review.collect ? choice => choice : body,
      verify: result => result.done === true, review, cancelFocus: check,
      staleNotice: "登録や確認状況が変わりました。下の「画面を更新する」を押してください。",
      saved: "「" + label + "」を記録しました。" + reminder}, {guard: ctx.active});
  };
  actions.controls.append(el("label", "確認結果", "hc-field", select), target, check);
  return el("div", null, "organization-editor", actions.box);
}

function professionalChangeTitle(item) {
  const titles = {registered: "登録済み", source: "別の部屋で同じ人か確認", linked_source: "同じ人と確認した別の出典", added: "名簿で新たに確認", returned: "名簿で再び確認",
    missing: item.continued ? "今回も名簿で確認できず" : "今回は名簿で確認できず",
    facility: "所属の表記に違い", professions: "職種の記載に違い", post: "登録と投稿の記載に違い"};
  return titles[item.kind] || "連携先を確認";
}

function professionalDifference(item, ctx) {
  const who = item.kind === "linked_source" ? item.after : item.registered || item.after || item.before;
  const details = el("details", null, "clinical-history org-choice",
    el("summary", [who?.name || who?.organization, professionalChangeTitle(item), item.review?.action === "hold" ? "チームで保留" : ""]
      .filter(Boolean).join(" ・ ")), kv(professionalEvidence(item)));
  if (!item.registered && item.source === "roster") {
    details.append(el("p", "名簿で確認した情報です。この患者の担当かどうかは分かりません。", "hc-quiet"));
  }
  if (item.historical) details.append(el("p", "過去の記録です。現在の名簿とは比較できません。", "state-note"));
  if (item.gap) details.append(el("p", "取得できなかった期間の変化は分かりません。", "hc-quiet"));
  if (item.kind === "missing") details.append(el("p", "退室や担当の終了は確認できていません。", "hc-quiet"));
  if (item.source === "post" || item.message_id) {
    details.append(el("p", "投稿日時から変更時期は分かりません。", "hc-quiet"));
    if (item.message_id) details.append(el("button", "投稿を開く", "text-button", {type: "button",
      onclick: () => ctx.active() && openLinkedMessage(item.project_id, item.message_id,
        {patient: ctx.patient.patient_id, room: ctx.mcs}).catch(fail)}));
  }
  const controls = professionalDecision(item, ctx);
  if (controls) details.append(controls);
  if (item.history?.length) details.append(professionalHistory(item.history));
  return details;
}

function renderProfessionalReview(box, entries, data, ctx) {
  const pending = [], held = [], deferred = [], reviewed = [], historical = [], sources = [], attached = [];
  const caution = new Set();
  for (const item of data.items) {
    const phone = item.phone;
    const history = (item.history || []).filter(event => event.action !== "later");
    if (item.kind !== "registered") {
      const target = item.historical ? historical : item.kind === "linked_source" ? sources :
        ["keep", "spelling", "add"].includes(item.review?.action) ? reviewed :
        item.deferred ? deferred : item.review?.action === "hold" ? held : pending;
      target.push(professionalDifference({...item, history}, ctx));
    }
    if (!["registered", "post"].includes(item.kind)) continue;
    const entry = entries.get(item.professional_id);
    if (!entry) continue;
    const decision = professionalDecision(item, ctx, true);
    if (!phone && !decision && !(item.kind === "registered" && history.length)) continue;
    const content = el("details", null, "clinical-history", el("summary", "関係機関・電話の確認"));
    if (phone) {
      const number = professionalNumber(phone);
      content.append(kv([["連絡先", number], ["人物", phone.person_verified ? "確認済み" : "要確認"],
        ["電話番号", phone.verified ? "確認済み" : "未確認"],
        ["番号の確認日時", phone.verified_at ? postTime(phone.verified_at) : null]]));
      if ((!phone.person_verified || !phone.verified) && !ctx.phones.some(line =>
        !line.warning.hidden && line.linkId === phone.link_id && line.contactId === phone.contact_id)) {
        caution.add(item.registered.name + " ・ " + number);
      }
    }
    if (decision) content.append(decision);
    if (item.kind === "registered" && history.length) content.append(professionalHistory(history));
    entry.append(content);
    attached.push(content);
  }
  if (caution.size) box.append(el("div", null, "state-note",
    el("strong", "電話する前に、連携先と番号を確認してください。"),
    [...caution].map(text => el("p", text))));
  if (pending.length) box.append(el("h4", "連携先の変化（" + pending.length + "件）"), ...pending);
  for (const [label, nodes] of [["チームで保留", held], ["自分が後回しにした項目", deferred], ["チームで確認済み", reviewed],
    ["確認した別の出典", sources], ["前回の記録・現在は比較できません", historical]]) {
    if (nodes.length) box.append(el("details", null, "clinical-history", el("summary", label + "（" + nodes.length + "件）"), nodes));
  }
  const states = {failed: acquisitionLabel("fetch_failed"), held: "比較を保留", stale: "期限切れ", unknown: acquisitionLabel("not_fetched"),
    baseline: "初回の基準", compared: "比較済み"};
  if (!hc.actor && !hc.readOnly && pending.length) {
    box.append(el("p", "確認結果を記録するには、操作者を選んでください。", "hc-quiet"));
  }
  const rooms = data.rooms;
  const incomplete = rooms.some(room => ["failed", "held", "stale"].includes(room.state));
  if (incomplete || pending.length && rooms.length) {
    box.append(el("details", null, "clinical-history", el("summary", incomplete ? "名簿の比較を保留中" : "名簿の取得状況"),
      kv(rooms.map(room => ["MCS ID " + room.project_id, [states[room.state],
        room.attempted_at && "試行 " + postTime(room.attempted_at),
        room.last_failed_at && "前回の失敗 " + postTime(room.last_failed_at),
        room.last_success_at && "最終取得 " + postTime(room.last_success_at)].filter(Boolean).join(" ・ ")]))));
  }
  return attached;
}

// An ended registration may no longer be in items. Only a fresh comparison covering every room can clear the notice.
function professionalPhoneState(line, mcs, page) {
  const projects = channelIds(mcs);
  if (!Array.isArray(page?.rooms) || !Array.isArray(page.phone_warnings) || !Array.isArray(page.phone_versions) ||
      !projects.length || mcs.restricted || mcs.on_hold || projects.length !== page.rooms.length ||
      !projects.every(id => page.rooms.some(room => room?.project_id === id))) return "unknown";
  const matches = row => row?.link_id === line.linkId && row.contact_id === line.contactId;
  if (page.phone_warnings.some(matches)) return "risk";
  const version = page.phone_versions.find(matches)?.version;
  return typeof version === "string" && version && version === line.version ? "same" : "changed";
}

function professionalPhoneWarnings(phones, mcs, page = null) {
  for (const line of phones || []) {
    const {linkId, contactId, warning, link} = line;
    const state = professionalPhoneState(line, mcs, page);
    warning.hidden = state === "same";
    warning.textContent = state === "risk" ? "電話の前に担当者と番号を再確認" : "未照合・電話前に確認";
    if (!link) continue;
    line.reset?.();
    if (warning.hidden) link.removeAttribute("aria-describedby");
    else {
      warning.id = "call-check-" + linkId + "-" + (contactId ?? "main");
      link.setAttribute("aria-describedby", warning.id);
    }
  }
}

// Keep the final tel: activation native. A late reply must never launch a call.
function prepareProfessionalCalls(phones, patientId, mcs, active, current, reload) {
  let close;
  for (const line of phones) {
    const {link, warning} = line;
    if (!link || !warning.hidden || !link.parentNode) continue;
    const number = link.textContent;
    const check = el("button", number, "text-button", {type: "button", "aria-label": number + " の発信先を確認"});
    const status = el("span", null, "state-note", {role: "status", hidden: true});
    const refresh = el("button", "番号の表示を更新する", "text-button", {type: "button", hidden: true, onclick: reload});
    link.before(check, status, refresh);
    link.hidden = true;
    let pending = 0, expiry;
    function dismiss() {
      clearTimeout(expiry);
      pending++;
      status.hidden = refresh.hidden = link.hidden = true;
      link.onclick = null;
      link.removeAttribute("aria-label");
      link.textContent = number;
    }
    line.reset = () => {
      dismiss();
      link.hidden = false;
      check.remove(); status.remove(); refresh.remove();
      delete line.reset;
    };
    check.onclick = async () => {
      if (!active() || !check.isConnected) return;
      if (close === dismiss && !status.hidden) return;
      close?.();
      close = dismiss;
      const request = ++pending, started = Date.now();
      status.textContent = "未照合・電話前に確認";
      status.hidden = link.hidden = false;
      link.textContent = "表示中の番号に電話";
      link.setAttribute("aria-label", number + " に電話");
      link.onclick = () => setTimeout(() => {if (request === pending) dismiss();}, 0);
      const params = scopeParams({patient: patientId, actor: hc.actor, limit: 1});
      const result = await api("hc/team", params, {signal: current.signal}).catch(() => null);
      if (request !== pending || !active() || !check.isConnected) return;
      const expires = Math.min(started + result?.valid_for_seconds * 1000, result?.valid_until * 1000);
      const state = expires > Date.now() ? professionalPhoneState(line, mcs, result) : "unknown";
      status.textContent = state === "same" ? "表示中の番号と一致" :
        state === "risk" ? "電話の前に担当者と番号を再確認" :
        state === "changed" ? "番号が変わった可能性があります" : "照合できません。電話前に確認してください";
      refresh.hidden = state === "same";
      if (state === "same") {
        expiry = setTimeout(() => {
          if (request !== pending) return;
          status.textContent = "照合の期限切れ・電話前に確認";
          refresh.hidden = false;
        }, Math.max(0, expires - Date.now()));
      }
    };
  }
}

function professionalReview(patient, mcs, current, reload) {
  const box = el("div", null, "actor-restricted", {hidden: true});
  const patientId = patient.patient_id, projects = channelIds(mcs);
  let turn = 0, timer, entries, phones, attached = [];
  function clear() {
    turn++;
    clearTimeout(timer);
    professionalPhoneWarnings(phones);
    for (const detail of attached) detail.remove();
    attached = [];
    box.hidden = true;
    box.replaceChildren();
  }
  function problem(text, retry = read) {
    const focused = box.contains(document.activeElement) || attached.some(node => node.contains(document.activeElement));
    clear();
    box.hidden = false;
    box.append(readProblem(text, null, retry));
    if (focused) box.querySelector("button").focus();
  }
  async function read() {
    clear();
    if (!current() || !entries) return;
    const guard = patientWriteGuard(patientId), id = turn;
    const live = () => id === turn && current() && guard();
    const items = [];
    let expires = Infinity, page, total, revision;
    do {
      const started = Date.now();
      const params = scopeParams({patient: patientId, actor: hc.actor, offset: items.length});
      page = await api("hc/team", params, {signal: current.signal}).catch(() => null);
      if (!live()) return;
      if (page && (page.more || items.length)) {
        revision ??= page.page_revision;
        if (typeof revision !== "string" || !revision.trim() || revision !== page.page_revision) {
          return problem("取得中に連携先の一覧が変わった可能性があります。もう一度読み込んでください。");
        }
      }
      total ??= page?.total;
      if (!Array.isArray(page?.items) || !Array.isArray(page.rooms) || !Array.isArray(page.phone_warnings) ||
          !Number.isFinite(page.valid_for_seconds) ||
          !Number.isFinite(page.valid_until) || !Number.isSafeInteger(total) || page.total !== total ||
          page.offset !== items.length || page.more && !page.items.length ||
          (page.more ? page.offset + page.items.length >= total : page.offset + page.items.length !== total)) {
        return problem("連携先の変化を読み込めませんでした。");
      }
      if (page.rooms.some(room => !projects.includes(room?.project_id) || !scopeAllowsProject(room.project_id)) ||
          page.items.some(item => item?.patient_id !== patientId || item.patient_version !== patient.version ||
            !page.rooms.some(room => room.project_id === item.project_id) || !Array.isArray(item.actions) ||
            item.kind !== "linked_source" && item.professional_id != null && !entries.has(item.professional_id))) {
        return problem("患者の登録かMCSの部屋が変わりました。患者情報を更新してください。",
          () => current() && guard() && showHcPatient(patientId, "edit", "organizations"));
      }
      expires = Math.min(expires, started + page.valid_for_seconds * 1000, page.valid_until * 1000);
      items.push(...page.items);
    } while (page.more);
    const expired = () => problem("連携先の比較の有効期限が切れました。");
    const active = () => live() && Date.now() < expires;
    if (!active()) return expired();
    professionalPhoneWarnings(phones, mcs, page);
    prepareProfessionalCalls(phones, patientId, mcs, active, current, reload);
    attached = renderProfessionalReview(box, entries, {...page, items}, {patient, mcs, active, reload, phones});
    box.hidden = !box.children.length;
    if (!box.hidden || attached.length || phones.length) {
      timer = setTimeout(() => {if (live()) expired();}, Math.ceil(expires - Date.now()));
    }
  }
  current.signal?.addEventListener("abort", clear, {once: true});
  box.refreshActor = read;
  box.refreshActorRead = clear;
  return {box, clear() {clear(); entries = null; phones = null;},
    show(rows, lines = []) {entries = rows; phones = lines; return read();}};

}
