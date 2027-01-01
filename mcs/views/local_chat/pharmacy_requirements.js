"use strict";
// The address match is a suggestion. Show two identities and read their current addresses only when comparing them.
function buildingReview(patientId, candidate, reload) {
  const reply = flag => flag ? "同じ建物" : "別の建物";
  const recorded = candidate.confirmed != null;
  const button = el("button", recorded ? "回答を確認・修正" : "住所を見て確認", "button", {type: "button"});
  const {box, controls, submit} = recordActions(`${candidate.name}（患者ID ${candidate.patient_id}）との建物の確認`, reload);
  const info = el("div", null, "building-person", el("strong", `${candidate.name}（患者ID ${candidate.patient_id}）`));
  info.append(el("span", recorded ? `前回の回答　${reply(candidate.confirmed)}　${(candidate.confirmed_at || "").slice(0, 10)}` : "未確認",
    recorded ? "hc-quiet" : "hc-caution"));
  controls.append(info, button);
  button.onclick = () => submit(async () => {
    const changed = {notice: "候補か回答が変わりました。画面を更新して最新の記録を確認してください。", stale: true};
    let pair;
    try {
      ({pair} = await api("hc/pharmacy/building-candidates", {patient: patientId, candidate: candidate.patient_id}));
    } catch (error) {
      if (["version_conflict", "not_found"].includes(error.code)) return changed;
      throw error;
    }
    const {patient, other} = pair;
    if (patient.patient_id !== patientId || other.patient_id !== candidate.patient_id || other.name !== candidate.name ||
        pair.version !== (candidate.confirmation_version || 0)) return changed;
    const choice = pickList([["", "回答を選択"], ["same", "同じ建物"], ["other", "別の建物"]]);
    choice.name = "building_choice"; choice.required = true;
    if (recorded) choice.value = candidate.confirmed ? "same" : "other";
    const note = el("textarea", null, "", {name: "building_note", maxLength: 200, rows: 2, value: pair.note || ""});
    const fields = [patientRef(patient), ["登録住所", patient.address], ["比較する患者", patientRef(other)[1]],
      ["比較先の住所", other.address]];
    if (recorded) fields.push(["前回の回答", reply(candidate.confirmed)]);
    return {op: "pharmacy/building.confirm",
      body: answer => ({patient_a: patientId, patient_b: other.patient_id, same_building: answer.same, note: answer.note,
        expected_version: pair.version, expected_patient_versions: [patient.version, other.version]}),
      review: {title: "2人の建物を確認", fields, description: "住所が似ているため候補に挙がりました。建物名や部屋番号も確認してください。",
        controls: [reviewField("この2人の建物（必須）", choice), reviewField("確認メモ（200字まで）", note)],
        collect: () => choice.value ? {same: choice.value === "same", note: note.value.trim()} : null,
        accept: "回答を記録"}, saved: "建物についての回答を記録しました。"};
  });
  return box;
}

const CONTACT_DOC_KIND = "pharmacy.emergency_contact_doc";
const contactDeliveryMethods = doc => Object.entries(doc?.methods || hc.meta?.delivered_methods?.[doc?.doc_kind] || {});

const validContactDocVersion = value => Number.isSafeInteger(value) && value > 0;

function contactDocWriteGuard(patientId) {
  const inScope = careScopeGuard(), initialPatient = hc.patient;
  return () => inScope() && scopeAllowsPatient(patientId) &&
    (hc.patient === patientId || (initialPatient == null && hc.patient == null));
}

// The server supplies the first edition when the setting is absent. Never infer it from a failed read.
function contactDocDisplay(doc) {
  let summary = doc.label;
  if (doc.source === "care_plan") {
    const date = doc.delivered_on ? `（${doc.delivered_on}）` : "";
    const next = doc.status === "redelivery_candidate" ? `　第${doc.current_version}版の渡し直し候補です。` :
      doc.status === "version_unknown" ? "　" + doc.label : "";
    summary = `計画書に交付日の記録あり${date}。交付時の版・渡し方は記録なし。${next}`;
  } else if (doc.source === "delivered_documents" && doc.method_label) {
    summary += "　渡し方は" + doc.method_label + "です。";
  }
  if (doc.status === "version_unknown") return {version: null, label: summary, caution: true};
  if (!validContactDocVersion(doc.current_version)) return {version: null, caution: true,
    label: "連絡先の版を確認できません。画面を更新してから交付を記録してください。"};
  return {version: doc.current_version, label: `連絡先文書: ${summary}`, caution: doc.level === "confirm"};
}

// Keep the parent forms mounted. Only the contact-document status is shared by these four views.
// One delivery per patient is saved at a time. ``reread``: something asked for the row meanwhile.
const contactDocSaving = new Map();
// A completed write or an edition mismatch retires reads started in an earlier generation.
const contactDocSaves = new Map(), contactDocReads = new Map(), contactDocAsked = new WeakMap();
const contactDocSaved = patientId => contactDocSaves.get(patientId);
const contactDocSaveEnded = patientId => contactDocSaves.set(patientId, {view: hc.view});
// A history row identifies a reversal by the original delivery ID. It cannot identify a delivery request:
// another operator may have recorded exactly the same thing. Hold each missing receipt until its own retry
// succeeds. No field or request key is persisted or offered to a different operator.
const contactDocDoubts = new Map();
function contactDocResend(patientId, templateVersion) {
  const doubt = contactDocDoubts.get(patientId);
  if (!doubt?.deliveries || !hc.meta?.request_key_ops?.includes?.("delivered-document.record")) return [];
  const now = Date.now();
  // Keep the warning, but drop the form values once their key cannot be used.
  const live = doubt.deliveries.filter(({at}) => now >= at && now - at <= RESEND_WINDOW_MS);
  if (live.length !== doubt.deliveries.length) {
    doubt.unkeyed = true;
    doubt.deliveries = live;
  }
  return live.filter(({actor, user, sent}) => actor === hc.actor && user === hc.user &&
    sent.values.template_version === templateVersion).map(entry => entry.sent);
}
// A normal register starts its read before the sections exist. A shortcut waits for expansion instead:
// registerReads checks the operator who opened it before releasing the pages to the waiting sections.
function contactDocReader(patientId, readPart, rowOf = answer => answer.contact_document) {
  let bundled = readPart !== api && !readPart.deferRefresh && contactDocSaved(patientId)?.view === hc.view;
  return async read => {
    const revision = bundled ? null : contactDocSaved(patientId);
    const requested = readPart.deferRefresh ? null : careOperatorReadGuard();
    bundled = false;
    const answer = await read(), row = answer && rowOf(answer);
    if (row) {
      const inScope = requested || readPart.initialScope;
      contactDocAsked.set(row, () => revision === contactDocSaved(patientId) && inScope?.());
    }
    return answer;
  };
}
function liveContactDocs(patientId) {
  return [...document.body.querySelectorAll(".contact-doc-slot")].map(slot => slot.contact)
    .filter(contact => contact?.patientId === patientId && contact.live());
}
// Leave the evidence open where it was read. Retire the same edition in the other entries until a shared recheck.
function invalidateContactDocPeers(source, patientId, version) {
  const owner = source.closest(".contact-doc-slot")?.contact;
  if (!owner?.live() || owner.version() !== version) return;
  contactDocSaves.set(patientId, {view: hc.view, retired: version});
  for (const contact of liveContactDocs(patientId)) {
    if (contact !== owner && contact.version() === version) contact.invalidate()(null);
  }
}
// Use a fresh patient-scoped read, never the register's initial snapshot. All four routes
// use contact_document_status; the enrollment and the care plan keep their own lifetimes.
// Each entry takes the answer only while it still belongs to the operator who asked.
async function refreshContactDocs(patientId, {heldOnly = false, checked = false} = {}) {
  // A row read now may be the one from before the delivery. It is read when the save ends.
  const saving = contactDocSaving.get(patientId);
  if (saving) {saving.reread = true; return;}
  const inScope = careOperatorReadGuard(), apply = [];
  for (const contact of liveContactDocs(patientId)) {
    if (!heldOnly || contact.held()) apply.push(contact.invalidate());
  }
  if (!apply.length) return;
  const reading = {inScope, apply, revision: contactDocSaved(patientId)};
  contactDocReads.set(patientId, reading);
  const doubt = contactDocDoubts.get(patientId);
  let latest, denied, landed = false;
  try {
    // Look up the reversal first, then read the resulting status. A delivery receipt is never inferred from these rows.
    if (doubt) {
      const history = await api("hc/delivered-documents", {patient: patientId, doc_kind: CONTACT_DOC_KIND});
      if (history?.patient_id !== patientId || !Array.isArray(history.items)) throw new Error("contact_doc_history");
      landed = doubt.landed && history.items.some(item => item.patient_id === patientId &&
        item.doc_kind === CONTACT_DOC_KIND && doubt.landed(item));
    }
    const {contact_document: row} = await api("hc/pharmacy/cooperation/enrollment", {patient: patientId});
    if (inScope() && row?.patient_id === patientId && row.doc_kind === CONTACT_DOC_KIND &&
        ["version_unknown", "before_first_visit", "missing", "delivered", "redelivery_candidate"].includes(row.status) &&
        (row.status === "version_unknown" || validContactDocVersion(row.current_version))) latest = row;
  } catch (error) {
    if (patientReadDenied(error)) denied = error;
  }
  const current = contactDocReads.get(patientId) === reading && reading.revision === contactDocSaved(patientId);
  if (contactDocReads.get(patientId) === reading) contactDocReads.delete(patientId);
  if (current && doubt && latest && contactDocDoubts.get(patientId) === doubt) {
    doubt.view = hc.view;
    doubt.checked ||= checked;
    // Taking a record back twice is refused by the server. Only a delivery can be recorded twice.
    if (landed || checked && doubt.landed) contactDocDoubts.delete(patientId);
    // A row that was asked for earlier may be the one from before the write.
    if (landed || checked) contactDocSaveEnded(patientId);
  }
  for (const update of apply) update(current ? latest : null, current && inScope() ? denied : null);
}
function contactDocSlot(patientId, initial, current, render, onDenied = null) {
  const slot = el("div", null, "contact-doc-slot actor-restricted");
  let doc = initial, guard = contactDocWriteGuard(patientId), turn = 0, unread = false, held = false;
  const live = () => current() && guard() && slot.isConnected;
  // Drawn before the entry is on the page, too.
  const recheck = text => [el("p", text, "hc-caution", {role: "alert"}), ...(current() && guard() ?
    [el("button", "交付状況を再確認", "text-button", {type: "button", onclick: () => refresh({checked: true})})] : [])];
  const requireCheck = () => slot.replaceChildren(...recheck("交付状況は要再確認です。記録を確かめてください。"));
  const draw = () => {
    const doubt = contactDocDoubts.get(patientId), offered = !doubt || doubt.checked;
    const child = offered && render(doc, refresh);
    slot.hidden = !doubt && !child;
    slot.replaceChildren(...(!offered ? recheck("交付状況は要再確認です。直前の保存が反映されたか、まだ確認できません。少し待ってから再確認してください。") :
      [
        ...(doubt ? recheck("保存結果が分からない交付があります。" +
          (canWriteNonclinical() ? "もう一度記録すると二重になることがあります。" : "")) : []),
        ...(child ? [child] : []),
      ]));
  };
  function invalidate() {
    const asked = ++turn;
    unread = held = false;
    doc = null;
    const open = slot.querySelector(".contact-doc-history")?.open;
    const focus = slot.contains(document.activeElement);
    for (const button of slot.querySelectorAll("button")) button.disabled = true;
    slot.hidden = false;
    slot.replaceChildren(el("p", "交付状況を確認しています…", "hc-quiet", {role: "status"}));
    return (latest, denied) => {
      if (asked !== turn || !slot.isConnected) return;
      if (denied && onDenied && live()) return onDenied(denied);
      held = live() && contactDocSaving.has(patientId);
      if (held) {
        slot.replaceChildren(el("p", "交付の記録を確認中です。終わると交付状況を表示します。", "hc-quiet", {role: "status"}));
      } else if (!live() || !latest) {
        requireCheck();
      } else {
        doc = latest;
        draw();
        const history = open && slot.querySelector(".contact-doc-history");
        if (history) {
          history.open = true;
          history.ontoggle();
        }
      }
      if (focus && !slot.hidden && document.activeElement === document.body) {
        slot.tabIndex = -1;
        slot.focus({preventScroll: true});
      }
    };
  }
  const refresh = async ({checked = false} = {}) => {if (guard() && current()) await refreshContactDocs(patientId, {checked});};
  slot.contact = {patientId, live, invalidate, held: () => held, version: () => doc?.current_version};
  // The entries asked together share one read. ``ready`` is the parent's own read, which may replace this entry first.
  const reread = ready => {
    invalidate();
    unread = true;
    Promise.resolve(ready).then(() => {
      if (!unread || !slot.isConnected) return;
      if (contactDocSaving.has(patientId)) invalidate()(null);
      else refresh();
    });
  };
  // What the earlier operator read is not offered again.
  slot.refreshActor = (ready = null) => {
    if (!slot.isConnected || !current() || guard()) return;
    guard = contactDocWriteGuard(patientId);
    if (guard() && !contactDocSaving.has(patientId)) reread(ready);
    else invalidate()(null);
  };
  const fresh = contactDocAsked.get(initial), reading = contactDocReads.get(patientId), doubt = contactDocDoubts.get(patientId);
  const shared = reading?.inScope() && reading.revision === contactDocSaved(patientId);
  // While a delivery is being saved, whatever was read may be the row from before it.
  if (contactDocSaving.has(patientId)) reread();
  // A write in doubt is looked for once in each screen turn, for all entries.
  else if ((!fresh || fresh()) && (!doubt || doubt.view === hc.view && !shared)) draw();
  // Sections of one register are drawn one after another. A later one joins the read an earlier one has started.
  else if (shared) reading.apply.push(invalidate());
  // A late parent read must not replace the open history or revive the edition it just disproved.
  else if (!doubt && validContactDocVersion(initial.current_version) && contactDocSaved(patientId)?.retired === initial.current_version) {
    doc = null;
    requireCheck();
  } else reread();
  return slot;
}

// A second entry point may be visible while the first one is waiting for a response.
// Only a reversal can be confirmed from the history alone.
function contactDocAction(patientId, label, reload) {
  const action = recordActions(label, reload);
  const submit = async (decide, options) => action.submit(async () => {
    const request = await decide();
    if (!request?.op) return request;
    const {op, body, blocked, landed, onDenied} = request;
    let sent;
    return {...request,
      body: answer => sent = typeof body === "function" ? body(answer) : body,
      blocked: () => {
        if (contactDocSaving.has(patientId)) return "交付の記録を確認中です。";
        const doubt = contactDocDoubts.get(patientId);
        return doubt && !doubt.checked ? "直前の保存結果は要再確認です。画面を更新して、交付状況を確かめてください。" : blocked?.();
      },
      // However the save ends, and whoever is on whichever screen by then, the entries are settled here. recordActions
      // itself tells only the control that was pressed, while it is still on the screen of the same operator.
      hold: () => {
        const saving = {reread: false}, inScope = careScopeGuard(), {view, mode, user, actor} = hc, started = Date.now();
        contactDocSaving.set(patientId, saving);
        return error => {
          contactDocSaving.delete(patientId);
          contactDocSaveEnded(patientId);
          const unknown = error?.code === "outcome_unknown", earlier = contactDocDoubts.get(patientId);
          if (op === "delivered-document.record") {
            const waiting = earlier?.deliveries || [];
            // Only an exact resend uses the original object. Never restart its expiry on another lost reply.
            const retry = waiting.find(entry => entry.sent === sent);
            if (unknown) {
              const deliveries = waiting.filter(entry => entry !== retry);
              if (sent.request_key) deliveries.unshift(retry || {sent, actor, user, at: started});
              contactDocDoubts.set(patientId, {deliveries, unkeyed: earlier?.unkeyed || !sent.request_key, checked: false});
            } else if (!error && retry) {
              earlier.deliveries = waiting.filter(entry => entry !== retry);
              if (!earlier.deliveries.length && !earlier.unkeyed) contactDocDoubts.delete(patientId);
            }
          } else if (unknown) {
            // Recheck the state after a reversal even if another delivery is still pending.
            contactDocDoubts.set(patientId, {...(earlier?.deliveries ? earlier : {landed}), checked: false});
          }
          // Said to anyone still on this patient's screen. Elsewhere it would seem to be about whoever is shown there;
          // the entries say it themselves when the patient is opened again.
          if (unknown && !closingSession && hc.enabled && hc.mode === mode && hc.patient === patientId && hc.user === user && canWriteNonclinical() &&
              scopeAllowsPatient(patientId)) {
            showNotice("交付記録の保存結果は要再確認です。記録を確認してから操作してください。", "warn");
          }
          const attached = action.box.isConnected && inScope() && view === hc.view;
          // Beside the pressed control, the reason of a refusal stays and only the entries that waited are read. Without
          // that control nobody has asked for the row, and a refusal such as ``already_reversed`` is news to every entry.
          if (error && !unknown && attached && !saving.reread) refreshContactDocs(patientId, {heldOnly: true});
          else if (error || !attached) refreshContactDocs(patientId);
        };
      },
      onDenied: error => error.code === "outcome_unknown" || onDenied?.(error),
    };
  }, options);
  return {...action, submit};
}

function contactDocDeliveryControl(patientId, doc, reload, options = {}) {
  if (!canWriteNonclinical()) {
    return {box: el("p", "閲覧のみです。交付の履歴を確認できます。", "hc-quiet"), button: null};
  }
  const {box, controls, submit} = contactDocAction(patientId, "連絡先文書の交付を記録", reload);
  const templateVersion = doc.current_version;
  const redeliveryLabel = options.redeliveryLabel || "新しい版の渡し直しを記録";
  const label = doc.status === "redelivery_candidate" ? redeliveryLabel : "連絡先文書の交付を記録";
  const button = el("button", label, options.buttonClass || "button", {type: "button"});
  const deliveryMethods = contactDeliveryMethods(doc);
  button.disabled = !validContactDocVersion(templateVersion) || doc.status === "version_unknown" || !deliveryMethods.length ||
    (doc.patient_id != null && doc.patient_id !== patientId) || (doc.doc_kind != null && doc.doc_kind !== CONTACT_DOC_KIND);
  const guard = options.guard || contactDocWriteGuard(patientId);
  button.onclick = () => !button.disabled && submit(() => {
    const today = siteToday();
    const day = el("input", null, "", {type: "date", name: "delivered_on", value: today, max: today, required: true});
    const method = pickList(deliveryMethods);
    method.name = "method";
    method.value = deliveryMethods[0][0];
    const recipient = el("input", null, "", {type: "text", name: "recipient", maxLength: 100, placeholder: "例: 本人、家族"});
    const note = el("textarea", null, "", {name: "note", maxLength: 200, rows: 2});
    const op = "delivered-document.record", pending = contactDocResend(patientId, templateVersion);
    const again = pending[0]?.values;
    let retry;
    if (again) for (const field of [day, method, recipient, note]) field.value = again[field.name];
    return {
      op,
      blocked: () => {
        if (button.disabled) return "下書きや設定の版を確認できるまで、交付は記録できません。";
        const live = contactDocResend(patientId, templateVersion);
        if (pending.some(sent => !live.includes(sent))) return "同じ番号で送り直せません。交付の履歴を確認してください。";
      },
      body: answer => {
        const values = {
          patient_id: patientId, doc_kind: doc.doc_kind || CONTACT_DOC_KIND, template_version: templateVersion,
          delivered_on: answer.delivered_on, method: answer.method, recipient: answer.recipient, note: answer.note,
        };
        retry = pending.find(sent => Object.keys(values).every(name => sent.values[name] === values[name]));
        if (retry) return retry;
        const key = hc.meta?.request_key_ops?.includes?.(op) && newRequestKey();
        return key ? {values, request_key: key} : {values};
      },
      verify: data => !retry || (Number.isSafeInteger(data?.record?.delivery_id) && data.record.delivery_id > 0 &&
        Object.keys(retry.values).every(name => (data.record[name] ?? "") === retry.values[name])),
      review: {
        title: label,
        fields: [rxPatient(patientId), ["文書", "連絡先と緊急時の注意事項の文書"], ["記録される版", `第${templateVersion}版`]],
        description: "患者・家族へ連絡先と緊急時の注意事項を説明して渡した事実を記録します（薬袋に記載した場合も同じ記録に残せます）。医師等への文書提供の記録とは別です。" +
          (again ? "保存結果が分からない交付の内容を入れています。同じ内容なら同じ受付番号で送り直すため、二重になりません。別の内容は新しい交付になります。" :
            contactDocDoubts.has(patientId) ? "前の送信が後から反映されると、二重の記録になります。" : ""),
        controls: [
          reviewField("渡した日（必須）", day),
          reviewField("渡し方", method),
          reviewField("渡した相手（任意・100字まで）", recipient),
          reviewField("メモ（任意・200字まで）", note),
        ],
        collect: () => day.value && /^\d{4}-\d{2}-\d{2}$/.test(day.value)
          ? {delivered_on: day.value, method: method.value, recipient: recipient.value.trim(), note: note.value.trim()}
          : null,
        accept: "交付を記録",
      },
      saved: "連絡先文書の交付を記録しました。",
    };
  }, {guard});
  controls.append(button);
  return {box, button};
}

function contactDocHistoryState(data, docKind, doc) {
  const kindInfo = data.kinds?.[docKind], summary = data.summary?.[docKind];
  if (!kindInfo || !summary) {
    return {
      enabled: false, currentVersion: null, chipText: "種別無効", tone: "muted",
      text: "この文書種別はいま無効です。過去の記録のみ確認できます。",
    };
  }
  const curVer = validContactDocVersion(summary.current_version) ? summary.current_version : null;
  const latest = summary.latest;
  if (!curVer) return {
    enabled: true, currentVersion: null, chipText: "現在の版は要確認", tone: "warn",
    text: latest ? "交付の記録があります。現在の連絡先の版を確認できません。" : "現在の連絡先の版を確認できません。",
  };
  if (!latest) {
    if (doc?.source === "care_plan") return {
      enabled: true, currentVersion: curVer, chipText: "計画書に交付日の記録あり", tone: "muted",
      text: "共通台帳に有効な交付記録はありません。計画書の交付日はこの履歴では打ち消せません。",
    };
    return {
      enabled: true, currentVersion: curVer, chipText: "未交付", tone: "warn",
      text: "現在有効な交付の記録はありません（未交付）。",
    };
  }
  if (!validContactDocVersion(latest.template_version) || latest.template_version > curVer) return {
    enabled: true, currentVersion: curVer, chipText: "交付時の版は要確認", tone: "warn",
    text: "交付の記録があります。交付時の版と現在の版を照合できません。",
  };
  if (summary.redelivery_needed || latest.template_version < curVer) {
    return {
      enabled: true, currentVersion: curVer, chipText: "旧版を交付", tone: "warn",
      text: `旧版を交付済みです（第${latest.template_version}版 → 現行 第${curVer}版・渡し直し候補）。`,
    };
  }
  return {
    enabled: true, currentVersion: curVer, chipText: "現行版を交付", tone: "done",
    text: `現行版を交付済みです（第${curVer}版）。`,
  };
}

function contactDocHistoryDetails(patientId, doc, reload, options = {}) {
  const readPart = options.readPart || api;
  const docKind = doc?.doc_kind || CONTACT_DOC_KIND;
  const shownVersion = validContactDocVersion(doc?.current_version) ? doc.current_version : null;
  const scopeGuard = careScopeGuard();
  const details = el("details", null, "hc-details contact-doc-history", el("summary", "交付の履歴を確認"));
  const body = el("div", null, "contact-doc-history-body");
  details.append(body);
  let loaded = false, turn = 0;

  const failClosed = error => {
    loaded = true;
    body.replaceChildren(el("p", error?.code === "project_not_allowed"
      ? HC_ERRORS.project_not_allowed : "この患者の交付履歴を見る権限がありません。", "hc-caution", {role: "alert"}));
  };

  const renderHistory = data => {
    if (!scopeGuard() || !scopeAllowsPatient(patientId)) return failClosed({code: "project_not_allowed"});
    const state = contactDocHistoryState(data, docKind, doc);
    const wrap = el("div", null, "contact-doc-history-panel");
    const head = el("div", null, "hc-inline",
      chip(state.chipText, state.tone),
      el("span", state.text, state.tone === "warn" ? "hc-caution" : "hc-quiet"),
      el("button", "履歴を更新", "text-button", {type: "button", onclick: () => load()}));
    wrap.append(head);
    if (shownVersion && state.enabled && state.currentVersion !== shownVersion) {
      const msg = state.currentVersion ?
        `連絡先の設定版が第${shownVersion}版から第${state.currentVersion}版に変わっています。画面を更新してから交付を記録してください。` :
        "現在の連絡先の版を確認できません。画面を更新してから交付を記録してください。";
      if (state.currentVersion) wrap.append(el("p", msg, "hc-caution"));
      wrap.append(el("button", "画面を更新する", "text-button", {type: "button", onclick: reload}));
      options.onVersionMismatch?.(msg);
      invalidateContactDocPeers(details, patientId, shownVersion);
    }
    const items = data.items.filter(row => row.patient_id === patientId && row.doc_kind === docKind);
    if (!items.length) {
      wrap.append(el("p", "この文書の交付履歴はまだありません。", "hc-quiet"));
      body.replaceChildren(wrap);
      return;
    }
    const list = el("ul", null, "hc-list contact-doc-history-list");
    for (const item of items) {
      const li = el("li", null, "contact-doc-history-item");
      const active = item.state === "active";
      const verText = validContactDocVersion(item.template_version) ? `第${item.template_version}版` : "版なし";
      const lineHead = el("div", null, "hc-inline",
        chip(active ? "有効" : "打ち消し済み", active ? "info" : "muted"),
        el("strong", `${item.delivered_on || "日付不明"} ・ ${verText} ・ ${item.method_label || item.method || ""}`));
      if (item.enabled === false) lineHead.append(chip("種別無効", "muted"));
      li.append(lineHead);
      const metaParts = [
        `文書: ${item.label || item.doc_kind}`,
        `渡した相手: ${item.recipient || "未記入"}`,
        item.note ? `メモ: ${item.note}` : "",
        `記録: ${item.created_at ? postTime(item.created_at) : "不明"}${item.staff_name ? ` ${item.staff_name}` : ""}`,
        `記録番号 ${item.delivery_id}`,
      ].filter(Boolean);
      li.append(el("p", metaParts.join(" ／ "), "hc-quiet"));
      if (!active) {
        const revMeta = [item.reversed_at ? postTime(item.reversed_at) : "", item.reversed_by || ""].filter(Boolean).join(" ");
        li.append(el("p", `打ち消し済み${revMeta ? `（${revMeta}）` : ""}`, "hc-quiet"));
      } else if (item.enabled !== false && docKind === CONTACT_DOC_KIND && state.enabled &&
          Number.isSafeInteger(item.delivery_id) && item.delivery_id > 0 &&
          canWriteNonclinical() && scopeAllowsPatient(patientId)) {
        const reread = async () => {
          await reload?.();
          if (details.isConnected && !details.closest(".contact-doc-slot")) await load();
        };
        const task = contactDocAction(patientId, `交付記録 ${item.delivery_id} の打ち消し`, reread);
        const reverseBtn = el("button", "この記録を打ち消す", "text-button", {type: "button"});
        reverseBtn.onclick = () => !reverseBtn.disabled && task.submit(async () => {
          let fresh;
          try {
            fresh = await readPart("hc/delivered-documents", {patient: patientId, doc_kind: item.doc_kind});
          } catch (error) {
            if (patientReadDenied(error)) {
              failClosed(error);
              return {notice: error.code === "project_not_allowed" ? HC_ERRORS.project_not_allowed : "権限を確認できないため操作を止めました。"};
            }
            if (error?.code === "module_disabled") {
              await load();
              return {notice: "この文書種別はいま無効のため打ち消せません。"};
            }
            throw error;
          }
          if (!details.isConnected || !scopeGuard() || !scopeAllowsPatient(patientId)) {
            failClosed({code: "project_not_allowed"});
            return {notice: WRITE_GUARD_MOVED};
          }
          if (fresh?.patient_id !== patientId || !Array.isArray(fresh?.items)) {
            return {notice: "最新の履歴を確認できませんでした。画面を更新してやり直してください。", stale: true};
          }
          const latestRow = fresh.items.find(row => row.delivery_id === item.delivery_id &&
            row.patient_id === patientId && row.doc_kind === docKind);
          if (!latestRow) {
            renderHistory(fresh);
            return {notice: "対象の記録が見つかりませんでした。最新の履歴を表示しました。"};
          }
          if (latestRow.enabled === false) {
            renderHistory(fresh);
            return {notice: "この文書種別はいま無効のため打ち消せません。"};
          }
          if (latestRow.state !== "active") {
            renderHistory(fresh);
            return {notice: "この記録はすでに打ち消し済みです。最新の履歴を表示しました。"};
          }
          const freshVer = validContactDocVersion(latestRow.template_version) ? `第${latestRow.template_version}版` : "版なし";
          return {
            op: "delivered-document.reverse",
            body: {id: latestRow.delivery_id},
            landed: row => row.delivery_id === latestRow.delivery_id && row.state !== "active",
            review: {
              title: "交付の記録を打ち消しますか",
              fields: [
                rxPatient(patientId),
                ["文書", latestRow.label || latestRow.doc_kind],
                ["記録された版", freshVer],
                ["渡した日", latestRow.delivered_on || "不明"],
                ["渡し方", latestRow.method_label || latestRow.method || "不明"],
                ["渡した相手", latestRow.recipient || "未記入"],
                ["記録日時", latestRow.created_at ? postTime(latestRow.created_at) : "不明"],
                ["記録番号", String(latestRow.delivery_id)],
              ],
              description: "元の記録を残して、打ち消しの記録を追加します。新しい交付の記録は自動で登録されません。医師等への文書提供の記録とは別です。",
              accept: "この記録を打ち消す",
            },
            onDenied: error => {
              if (patientReadDenied(error)) {failClosed(error); return true;}
              if (["already_reversed", "not_reversible", "not_found", "module_disabled"].includes(error?.code)) {
                showNotice(error.code === "already_reversed" ? "この記録はすでに打ち消し済みです。最新の履歴を読み込み直しました。" :
                  error.code === "module_disabled" ? HC_ERRORS.module_disabled : "記録の状態が変わっていました。最新の履歴を読み込み直しました。", "warn");
                reread();
                return true;
              }
              return false;
            },
            onResult: async () => {
              showNotice("交付の記録を打ち消しました。", "done");
              await reread();
            },
          };
        }, {guard: contactDocWriteGuard(patientId)});
        task.controls.append(reverseBtn);
        li.append(task.box);
      }
      list.append(li);
    }
    wrap.append(list);
    body.replaceChildren(wrap);
  };

  async function load() {
    if (!scopeGuard() || !scopeAllowsPatient(patientId)) {failClosed({code: "project_not_allowed"}); return;}
    const now = ++turn;
    loaded = true;
    body.replaceChildren(el("p", "交付の履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await readPart("hc/delivered-documents", {patient: patientId, doc_kind: docKind});
      if (now !== turn || !details.isConnected || !scopeGuard()) return;
      if (!scopeAllowsPatient(patientId)) return failClosed({code: "project_not_allowed"});
      if (!data || data.patient_id !== patientId || !Array.isArray(data.items)) {
        body.replaceChildren(readProblem("交付の履歴を読み込めませんでした。", null, load));
        return;
      }
      renderHistory(data);
    } catch (error) {
      if (now !== turn || !details.isConnected || !scopeGuard()) return;
      if (patientReadDenied(error)) return failClosed(error);
      if (error?.code === "module_disabled") {
        body.replaceChildren(el("p", "この文書種別はいま無効です。", "hc-quiet"));
        return;
      }
      body.replaceChildren(readProblem("交付の履歴を読み込めませんでした。", error, load));
    }
  }

  details.ontoggle = () => {
    if (details.open && !loaded) return load();
  };
  return details;
}

function contactDocRedeliveryCard(current, readPart = api, openScoped = null) {
  const title = "連絡先文書の渡し直し候補";
  const scopeGuard = careScopeGuard();
  const details = el("details", null, "hc-details contact-doc-redelivery", el("summary", "連絡先文書の渡し直し候補を確認する"));
  const body = el("div", null, "contact-doc-redelivery-body");
  details.append(body);
  let loaded = false, turn = 0;

  const scopedNodes = (label, allowed, open) => {
    if (openScoped) return openScoped(label, allowed, open);
    if (allowed) return [el("button", label, "hc-toggle", {type: "button", onclick: open})];
    const all = el("button", "全体に切り替えて開く", "text-button", {type: "button", onclick: async () => {
      if (await applyScope("all")) await open();
    }});
    return [el("span", label), el("span", "（選んだ範囲の外）", "hc-quiet"), " ", all];
  };

  async function load() {
    const now = ++turn;
    loaded = true;
    body.replaceChildren(el("p", "渡し直し候補を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await readPart("hc/delivered-documents.redelivery", {doc_kind: CONTACT_DOC_KIND});
      if (now !== turn || !current() || !details.isConnected || !scopeGuard()) return;
      if (!data || !Array.isArray(data.items) || !validContactDocVersion(data.current_version)) {
        body.replaceChildren(readProblem(`${title}を読み込めませんでした。`, null, load));
        return;
      }
      const wrap = el("div", null, "contact-doc-redelivery-panel",
        el("div", null, "hc-inline",
          el("strong", `現在の連絡先版: 第${data.current_version}版`),
          el("button", "最新の候補を読み込む", "text-button", {type: "button", onclick: () => load()})),
        el("p", "旧版を交付済みの有効な患者だけを表示します。未交付の患者は含まれません（現行版を交付済みの患者も対象外です）。", "hc-note"));
      if (!data.items.length) {
        wrap.append(el("p", "旧版を交付済みの渡し直し候補はいません（未交付の患者はここには含まれません）。", "hc-quiet"));
        body.replaceChildren(wrap);
        return;
      }
      const rows = rowTable(["患者", "前回の交付", "確認先"], {label: title});
      for (const row of data.items) {
        const allowed = row.patient_name !== null && scopeAllowsPatient(row.patient_id);
        const patientLabel = (allowed && (ledgerPatient(row.patient_id)?.name || row.patient_name)) || `患者ID ${row.patient_id}`;
        const openDoc = pharmacyPatientOpen(row.patient_id, "requirements", tab => {
          if (tab !== "edit" || hc.patient !== row.patient_id) return;
          return hc.page?.querySelector('[data-register-section="requirements"]')?.focusContactDocument?.();
        });
        const patientCell = el("td");
        patientCell.append(...scopedNodes(patientLabel, allowed, openDoc));
        const infoParts = [
          row.delivered_on || "日付不明",
          validContactDocVersion(row.delivered_version) ? `第${row.delivered_version}版 → 現行 第${data.current_version}版` : "",
          row.method_label || row.method || "",
          allowed && row.recipient ? `渡した相手: ${row.recipient}` : "",
        ].filter(Boolean);
        const openCell = el("td");
        if (allowed) openCell.append(el("button", "連絡先文書を開く", "text-button", {type: "button", onclick: openDoc}));
        else openCell.append(el("span", "左の「全体に切り替えて開く」から開けます", "hc-quiet"));
        rows.body.append(el("tr", null, "", patientCell, el("td", infoParts.join(" ・ ")), openCell));
      }
      wrap.append(rows.table);
      body.replaceChildren(wrap);
    } catch (error) {
      if (now !== turn || !current() || !details.isConnected || !scopeGuard()) return;
      if (error?.code === "module_disabled") {
        body.replaceChildren(el("p", "この文書種別はいま無効です。", "hc-quiet"));
        return;
      }
      if (patientReadDenied(error)) {
        body.replaceChildren(el("p", HC_ERRORS[error.code] || "この一覧を見る権限がありません。", "hc-caution", {role: "alert"}));
        return;
      }
      body.replaceChildren(readProblem(`${title}を読み込めませんでした。`, error, load));
    }
  }

  details.ontoggle = () => {
    if (details.open && !loaded) return load();
  };
  return card(title, [
    el("p", "連絡先の設定版が上がったあとに、旧版を交付済みの患者だけを必要なときに確認できます。", "hc-quiet"),
    details,
  ], {wide: true});
}

function contactDocumentSection(patientId, doc, reload, readPart = api) {
  if (!doc) return null;
  const section = el("div", null, "contact-doc-section", el("h4", "連絡先と緊急時の注意事項の文書"));
  const {version, label, caution} = contactDocDisplay(doc);
  const legacy = doc.source === "care_plan";
  if (version) section.append(el("p", legacy ? label : doc.label, caution ? "hc-caution" : "hc-quiet"));
  const versionLabel = value => validContactDocVersion(value) ? `第${value}版` : "確認できません";
  const rows = [["現在の連絡先版", versionLabel(version)]];
  if (!legacy && doc.delivered_on) {
    rows.push(["直近の交付日", doc.delivered_on]);
    if (doc.delivered_version > 0) rows.push(["交付時の版", `第${doc.delivered_version}版`]);
    if (doc.method_label) rows.push(["渡し方", doc.method_label]);
    if (version && doc.recipient) rows.push(["渡した相手", doc.recipient]);
  }
  const {box, button} = contactDocDeliveryControl(patientId, doc, reload);
  const notice = el("div", null, "record-result", {role: "status"});
  const requireRefresh = text => {
    if (button) button.disabled = true;
    notice.replaceChildren(el("p", text, "hc-caution"),
      el("button", "画面を更新する", "text-button", {type: "button", onclick: reload}));
  };
  section.append(kv(rows), box, notice);
  if (!version) {
    requireRefresh(label);
    return section;
  }
  const draftDetails = el("details", null, "hc-details", el("summary", "文書に記載する事業所の連絡先を確認"));
  draftDetails.ontoggle = async () => {
    if (draftDetails.hidden || !draftDetails.open || draftDetails.childElementCount > 1) return;
    if (button) button.disabled = true;
    const preview = el("div", "下書きを読み込んでいます…");
    draftDetails.append(preview);
    try {
      const {draft} = await readPart("hc/pharmacy/contact-document-draft", {});
      if (!draftDetails.isConnected || draftDetails.hidden) return;
      const draftVersion = draft?.template_version;
      if (draftVersion !== version) {
        preview.replaceChildren(kv([["下書きの版", versionLabel(draftVersion)]]));
        const issue = validContactDocVersion(draftVersion) ? "下書きの版が表示中の版と異なります。" : "下書きの版を確認できません。";
        requireRefresh(issue + "画面を更新し、連絡先を確かめてから交付を記録してください。");
        invalidateContactDocPeers(draftDetails, patientId, version);
        return;
      }
      preview.replaceChildren(
        kv([
          ["下書きの版", versionLabel(draftVersion)],
          ["事業所名", draft.office_name || "未設定"],
          ["緊急時の連絡先（事業所）", draft.office_phone || "未設定"],
          ["緊急時の注意事項", draft.emergency_notes || "未設定"],
          ["在宅協力薬局の名称", draft.backup_pharmacy_name || "未設定"],
          ["在宅協力薬局の所在地", draft.backup_pharmacy_address || "未設定"],
          ["在宅協力薬局の電話番号", draft.backup_pharmacy_phone || "未設定"],
        ]),
        el("p", draft.note, "hc-quiet"),
      );
      if (button) button.disabled = false;
    } catch {
      if (!draftDetails.isConnected || draftDetails.hidden) return;
      preview.textContent = "事業所の連絡先設定を読み込めませんでした。";
      requireRefresh("画面を更新し、連絡先を確かめてから交付を記録してください。");
    }
  };
  const historyDetails = contactDocHistoryDetails(patientId, doc, reload, {readPart, onVersionMismatch: message => {
    // A matching draft requested before this history is no longer evidence of the current edition.
    draftDetails.hidden = true;
    requireRefresh(message);
  }});
  section.append(draftDetails, historyDetails);
  return section;
}

function jointMultiConfirmationControl(entry, sources, reload) {
  const isJoint = entry.check_kind === "physician_joint";
  const conf = entry.confirmation || {};
  const title = isJoint ? "医師との同時訪問の確認記録" : "複数名での訪問の確認記録";
  const {box, controls, submit} = recordActions(title, reload);
  const button = el("button", conf.confirmation_id ? "確認記録を修正" : "確認を記録", "button", {type: "button"});
  button.onclick = () => submit(() => {
    const consentOn = el("input", null, "", {type: "date", name: "consent_on", value: conf.consent_on || ""});
    const consentRecipient = el("input", null, "", {type: "text", name: "consent_recipient", maxLength: 100, value: conf.consent_recipient || "", placeholder: "例: 本人、家族"});
    const note = el("textarea", null, "", {name: "note", maxLength: 300, rows: 2, value: conf.note || ""});
    const extraControls = [];
    let zaisokanOn, physicianName, visitSource, visitRef, necessityOn, necessitySource, necessityReason;
    if (isJoint) {
      zaisokanOn = el("input", null, "", {type: "date", name: "zaisokan_confirmed_on", value: conf.zaisokan_confirmed_on || ""});
      physicianName = el("input", null, "", {type: "text", name: "physician_name", maxLength: 100, value: conf.physician_name || ""});
      const sourceEntries = [["", "選択してください"], ...Object.entries(sources || {
        external_visit: "他事業所の訪問（往診予定）", mcs_post: "MCS の投稿", manual: "手入力",
      })];
      visitSource = pickList(sourceEntries);
      visitSource.name = "physician_visit_source";
      visitSource.value = conf.physician_visit_source || (entry.external_visits_on_day?.length ? "external_visit" : "");
      visitRef = el("input", null, "", {type: "text", name: "physician_visit_ref", maxLength: 120, value: conf.physician_visit_ref || ""});
      extraControls.push(
        reviewField("主治医の在総管算定を確認した日", zaisokanOn),
        reviewField("主治医名（任意）", physicianName),
        reviewField("医師の訪問日の出所", visitSource),
        reviewField("出所の補足（予定名・投稿日など）", visitRef),
      );
    } else {
      necessityOn = el("input", null, "", {type: "date", name: "necessity_confirmed_on", value: conf.necessity_confirmed_on || ""});
      necessitySource = el("input", null, "", {type: "text", name: "necessity_source", maxLength: 120, value: conf.necessity_source || "", placeholder: "例: 処方箋の備考欄"});
      necessityReason = el("textarea", null, "", {name: "necessity_reason", maxLength: 500, rows: 3, value: conf.necessity_reason || ""});
      extraControls.push(
        reviewField("処方医の複数名必要性確認日", necessityOn),
        reviewField("確認した根拠（処方箋備考欄など）", necessitySource),
        reviewField("複数名での訪問が必要な理由", necessityReason),
      );
    }
    return {
      op: "pharmacy/joint-multi.confirm",
      body: answer => ({
        visit_id: entry.visit_id,
        expected_version: conf.version || 0,
        values: answer,
      }),
      review: {
        title,
        fields: [["訪問日", entry.visit_date], ["種類", kindLabel(entry.visit_kind)]],
        description: "確認した事実を記録します。算定の可否は事業所が判断します。",
        controls: [
          reviewField("患者・家族の同意日", consentOn),
          reviewField("同意を得た相手（任意）", consentRecipient),
          ...extraControls,
          reviewField("メモ（任意・300字まで）", note),
        ],
        collect: () => ({
          confirmation_kind: entry.check_kind,
          consent_on: consentOn.value || null,
          consent_recipient: consentRecipient.value.trim(),
          zaisokan_confirmed_on: isJoint ? (zaisokanOn.value || null) : (conf.zaisokan_confirmed_on || null),
          physician_name: isJoint ? physicianName.value.trim() : (conf.physician_name || ""),
          physician_visit_source: isJoint ? (visitSource.value || "") : (conf.physician_visit_source || ""),
          physician_visit_ref: isJoint ? visitRef.value.trim() : (conf.physician_visit_ref || ""),
          necessity_confirmed_on: isJoint ? (conf.necessity_confirmed_on || null) : (necessityOn.value || null),
          necessity_source: isJoint ? (conf.necessity_source || "") : necessitySource.value.trim(),
          necessity_reason: isJoint ? (conf.necessity_reason || "") : necessityReason.value.trim(),
          note: note.value.trim(),
        }),
        accept: "確認を記録",
      },
      saved: "確認の記録を保存しました。",
    };
  });
  controls.append(button);
  return box;
}

function jointMultiSection(req, reload) {
  const checks = req.joint_multi_checks || [];
  if (!checks.length) return null;
  const wrap = el("div", null, "joint-multi-checks",
    el("h4", "医師との同時訪問・複数名での訪問の確認"),
    el("p", "台帳の事実と人による確認記録を並べて示します。算定の可否は断定しません。", "hc-quiet"));
  for (const entry of checks) {
    const isJoint = entry.check_kind === "physician_joint";
    const block = el("div", null, "joint-multi-item",
      el("strong", `${entry.visit_date} ・ ${isJoint ? "医師との同時訪問" : "複数名での訪問"}（${kindLabel(entry.visit_kind)}）`));
    const facts = [["単一建物の確認済み人数", `${entry.building?.confirmed_same_building_count || 1}人`]];
    if (isJoint) {
      facts.push(["前回の同時訪問", entry.previous_joint_date || "記録なし"]);
      if (entry.confirmation?.physician_visit_source) {
        const srcLabel = (req.physician_visit_sources || {})[entry.confirmation.physician_visit_source] || entry.confirmation.physician_visit_source;
        facts.push(["医師訪問日の出所", srcLabel + (entry.confirmation.physician_visit_ref ? `（${entry.confirmation.physician_visit_ref}）` : "")]);
      }
      if (entry.confirmation?.zaisokan_confirmed_on) facts.push(["在総管算定の確認日", entry.confirmation.zaisokan_confirmed_on]);
    } else {
      const names = (entry.companions || []).map(c => c.name).filter(Boolean).join("、");
      facts.push(["同行職員", names || "記録なし"]);
      if (entry.confirmation?.necessity_confirmed_on) facts.push(["処方医の必要性確認日", entry.confirmation.necessity_confirmed_on]);
      if (entry.confirmation?.necessity_reason) facts.push(["必要性の理由", entry.confirmation.necessity_reason]);
    }
    if (entry.confirmation?.consent_on) facts.push(["同意日", entry.confirmation.consent_on]);
    block.append(kv(facts));
    for (const finding of entry.findings || []) {
      block.append(el("p", finding.label, finding.level === "confirm" ? "hc-caution" : "hc-quiet"));
    }
    block.append(jointMultiConfirmationControl(entry, req.physician_visit_sources, reload));
    wrap.append(block);
  }
  return wrap;
}

function requirementFacts(req) {
  const summary = el("div", null, "requirement-summary");
  const totals = el("details", null, "requirement-counts",
    el("summary", `月の集計対象　${req.monthly_count}回 ・ 種類別の内訳`));
  const seen = new Set(req.monthly_kinds);
  const all = Object.keys(hc.meta.visit_kinds).filter(kind => kind.startsWith("pharmacy.") && !kind.includes(".task."))
    .map(kind => [kind, req.per_kind[kind] || 0]);
  totals.append(el("p", "実施済みの訪問を数えます。", "hc-quiet"),
    kv(all.filter(([kind]) => seen.has(kind)).map(([kind, count]) => [kindLabel(kind), `${count}回`])));
  const rest = all.filter(([kind]) => !seen.has(kind));
  if (rest.length) totals.append(el("p", "月の集計対象外", "hc-quiet"),
    kv(rest.map(([kind, count]) => [kindLabel(kind), `${count}回`])));
  const filing = req.filing;
  const distanceText = req.distance_km != null ? `${req.distance_km} km` :
    req.office_coordinates_configured === false ? "未設定（事業所設定で座標を登録すると表示）" :
    acquisitionLabel("not_fetched");
  summary.append(totals, kv([[`${req.month}-01 時点の例外`, req.has_count_exception ? "あり" : "登録なし"],
    ["届出の記録", filing.filed ? ["届出済み", filing.filed_on, filing.destination].filter(Boolean).join(" ・ ") : "届出済みの記録なし。状況を要確認"],
    ["薬局からの直線距離", distanceText]]));
  if (filing.needs_review) summary.append(el("p", "届出の見直し日は未登録です。", "hc-quiet"));
  return summary;
}

function pharmacyRequirements(patientId, current, readPart = api) {
  const title = "算定の確認";
  let month = siteToday().slice(0, 7);
  const picker = el("input", null, "", {type: "month", value: month, name: "check_month", required: true});
  const change = el("button", "この月を確認", "button", {type: "submit"});
  const choose = el("form", null, "hc-inline requirement-month", reviewField("集計する月", picker), change);
  const readDoc = contactDocReader(patientId, readPart, answer => answer.requirements?.contact_document);
  const read = () => readDoc(() => readPart("hc/pharmacy/requirements", {patient: patientId, month}));
  const part = pharmacyPart(title, current, read, ({requirements: req}, reload) => {
    const view = el("div", null, "requirement-list",
      el("h4", `${req.month} の確認事項`),
      el("p", "月の回数は目安です。届出の状況と算定できるかを、職員が確認します。", "hc-quiet"),
      requirementFacts(req));
    for (const item of req.items) {
      if (item.code === "building_unconfirmed" || item.code === "filing_missing") continue;
      if (req.contact_document && item.code.startsWith("contact_doc_")) continue;
      if (req.joint_multi_checks?.length && (item.code.startsWith("joint_") || item.code.startsWith("multi_"))) continue;
      view.append(el("p", item.label, item.level === "confirm" ? "hc-caution" : "hc-quiet"));
    }
    if (req.contact_document) view.append(contactDocSlot(patientId, req.contact_document, current,
      (doc, refresh) => contactDocumentSection(patientId, doc, refresh, readPart)));
    const jmNode = jointMultiSection(req, reload);
    if (jmNode) view.append(jmNode);
    const candidates = req.building_candidates;
    if (candidates.length) {
      const open = candidates.filter(c => c.confirmed == null), done = candidates.filter(c => c.confirmed != null);
      const group = el("div", null, "building-candidates", el("h4", `同じ建物の候補　未確認 ${open.length}人`),
        el("p", "現在の登録住所を比べます。集計する月を変えても、回答は2人の記録に残ります。", "hc-quiet"));
      for (const c of open) group.append(buildingReview(patientId, c, reload));
      if (done.length) {
        const history = el("details", null, "building-history", el("summary", `回答済み　${done.length}人`));
        for (const c of done) history.append(buildingReview(patientId, c, reload));
        group.append(history);
      }
      view.append(group);
    }
    return view;
  });
  picker.oninput = () => picker.setCustomValidity("");
  choose.onsubmit = event => {
    event.preventDefault();
    if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(picker.value) || picker.value < "0001-01" || picker.value > "9999-12") {
      picker.setCustomValidity("年月を 2026-01 の形式で入力してください。");
      picker.reportValidity(); return;
    }
    month = picker.value;
    return part.refresh();
  };
  const node = card(title, [choose, part.box], {wide: true});
  node.dataset.registerSection = "requirements";
  node.focusContactDocument = async () => {
    const heading = node.querySelector("h3"), signal = heading?.registerFocus;
    await part.ready;
    if (!current() || !node.isConnected || !scopeAllowsPatient(patientId) || signal?.aborted ||
        !heading || heading.registerFocus !== signal || document.activeElement !== heading) return;
    const target = node.querySelector(".contact-doc-section")?.querySelector("h4");
    if (target) focusRegisterSection(node, target);
  };
  return {node, refresh: part.refresh};
}
