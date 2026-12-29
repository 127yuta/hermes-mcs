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

const CONTACT_DELIVERY_METHODS = [["hand", "手渡し"], ["bag", "薬袋に記載"], ["mail", "郵送"], ["other", "その他"]];

const validContactDocVersion = value => Number.isSafeInteger(value) && value > 0;

// The server supplies the first edition when the setting is absent. Never infer it from a failed read.
function contactDocDisplay(doc) {
  if (doc.status === "version_unknown") return {version: null, label: doc.label, caution: true};
  if (!validContactDocVersion(doc.current_version)) return {version: null, caution: true,
    label: "連絡先の版を確認できません。画面を更新してから交付を記録してください。"};
  return {version: doc.current_version, label: `連絡先文書: ${doc.label}`, caution: doc.level === "confirm"};
}

function contactDocDeliveryControl(patientId, doc, reload) {
  const {box, controls, submit} = recordActions("連絡先文書の交付を記録", reload);
  const templateVersion = doc.current_version;
  const label = doc.status === "redelivery_candidate" ? "新しい版の渡し直しを記録" : "連絡先文書の交付を記録";
  const button = el("button", label, "button", {type: "button"});
  button.onclick = () => !button.disabled && submit(() => {
    const today = siteToday();
    const day = el("input", null, "", {type: "date", name: "delivered_on", value: today, max: today, required: true});
    const method = pickList(CONTACT_DELIVERY_METHODS);
    method.name = "method";
    const recipient = el("input", null, "", {type: "text", name: "recipient", maxLength: 100, placeholder: "例: 本人、家族"});
    const note = el("textarea", null, "", {name: "note", maxLength: 200, rows: 2});
    return {
      op: "delivered-document.record",
      blocked: () => button.disabled && "下書きの版を確認できるまで、交付は記録できません。",
      body: answer => ({values: {
        patient_id: patientId, doc_kind: doc.doc_kind || "pharmacy.emergency_contact_doc", template_version: templateVersion,
        delivered_on: answer.delivered_on, method: answer.method, recipient: answer.recipient, note: answer.note,
      }}),
      review: {
        title: label,
        fields: [["文書", "連絡先と緊急時の注意事項の文書"], ["記録される版", `第${templateVersion}版`]],
        description: "患者・家族へ連絡先と緊急時の注意事項を説明して渡した事実を記録します（薬袋に記載した場合も同じ記録に残せます）。",
        controls: [
          reviewField("渡した日（必須）", day),
          reviewField("渡し方", method),
          reviewField("渡した相手（任意・100字まで）", recipient),
          reviewField("メモ（任意・200字まで）", note),
        ],
        collect: () => day.value && /^\d{4}-\d{2}-\d{2}$/.test(day.value)
          ? {delivered_on: day.value, method: method.value || "hand", recipient: recipient.value.trim(), note: note.value.trim()}
          : null,
        accept: "交付を記録",
      },
      saved: "連絡先文書の交付を記録しました。",
    };
  });
  controls.append(button);
  return {box, button};
}

function contactDocumentSection(patientId, doc, reload) {
  if (!doc) return null;
  const section = el("div", null, "contact-doc-section", el("h4", "連絡先と緊急時の注意事項の文書"));
  const {version, label, caution} = contactDocDisplay(doc);
  if (version) section.append(el("p", doc.label, caution ? "hc-caution" : "hc-quiet"));
  const versionLabel = value => validContactDocVersion(value) ? `第${value}版` : "確認できません";
  const rows = [["現在の連絡先版", versionLabel(version)]];
  if (doc.delivered_on) {
    rows.push(["直近の交付日", doc.delivered_on]);
    if (doc.delivered_version > 0) rows.push(["交付時の版", `第${doc.delivered_version}版`]);
    if (doc.method_label) rows.push(["渡し方", doc.method_label]);
    if (version && doc.recipient) rows.push(["渡した相手", doc.recipient]);
  }
  const {box, button} = contactDocDeliveryControl(patientId, doc, reload);
  const notice = el("div", null, "record-result", {role: "status"});
  const requireRefresh = text => {
    button.disabled = true;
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
    if (!draftDetails.open || draftDetails.childElementCount > 1) return;
    button.disabled = true;
    const preview = el("div", "下書きを読み込んでいます…");
    draftDetails.append(preview);
    try {
      const {draft} = await api("hc/pharmacy/contact-document-draft", {});
      if (!draftDetails.isConnected) return;
      const draftVersion = draft?.template_version;
      if (draftVersion !== version) {
        preview.replaceChildren(kv([["下書きの版", versionLabel(draftVersion)]]));
        const issue = validContactDocVersion(draftVersion) ? "下書きの版が表示中の版と異なります。" : "下書きの版を確認できません。";
        requireRefresh(issue + "画面を更新し、連絡先を確かめてから交付を記録してください。");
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
      button.disabled = false;
    } catch {
      if (!draftDetails.isConnected) return;
      preview.textContent = "事業所の連絡先設定を読み込めませんでした。";
      requireRefresh("画面を更新し、連絡先を確かめてから交付を記録してください。");
    }
  };
  section.append(draftDetails);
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
  const part = pharmacyPart(title, current, () => readPart("hc/pharmacy/requirements", {patient: patientId, month}), ({requirements: req}, reload) => {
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
    const contactNode = contactDocumentSection(patientId, req.contact_document, reload);
    if (contactNode) view.append(contactNode);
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
  return {node: card(title, [choose, part.box], {wide: true}), refresh: part.refresh};
}
