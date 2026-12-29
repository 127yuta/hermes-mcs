"use strict";
const LIFE_ORDER = {...LIFE_SCENES, prn: "頓用", unknown: "定時予定に置けない薬"};
const lifeOrderKey = row => [row.scene, row.prescription_id, row.prescription_version, row.position, row.timing].join(":");
function lifeUnmatchedMatchesOrder(entry, row) {
  const r = entry.record;
  if (entry.kind === "outcome") {
    return !r.stale && r.prescription_id === row.prescription_id && r.position === row.position;
  }
  if (entry.kind === "event") {
    return r.prescription_id === row.prescription_id && r.prescription_version === row.prescription_version && r.position === row.position;
  }
  if (entry.kind === "observation") {
    return !r.stale && Boolean(r.targets?.some(t =>
      t.prescription_id === row.prescription_id && t.prescription_version === row.prescription_version && t.position === row.position));
  }
  return false;
}
function lifeOrderBasis(patient, row, original, reload) {
  const label = ["処方 " + row.prescription_id, "第" + row.prescription_version + "版", row.position + "行目",
    row.issued_on && dayLabel(row.issued_on) + "発行", row.institution].filter(Boolean).join(" ・ ");
  return pharmacyEvidence(label, async () => {
    const {items} = await original("hc/pharmacy/prescriptions", {id: row.prescription_id});
    const rx = items?.[0];
    return rx?.patient_id === patient && rx.prescription_id === row.prescription_id &&
      rx.version === row.prescription_version && !rx.voided_at ? rxSummary(rx) : null;
  }, reload);
}
function lifeOrder(row, patient, original, reload, savedNote = false) {
  const period = row.start || row.end ? (row.start || "開始日不明") + " 〜 " + (row.end || "終了日不明") : "服用期間は未確認";
  const meta = el("span", null, "life-order-meta",
    el("span", [row.usage, rxDose(row) || "量未確認"].filter(Boolean).join(" ・ ")),
    row.reason === "開始日不明" && !row.end ? null : el("span", period, "hc-quiet"));
  const node = el("div", null, "life-order",
    el("div", null, "life-drug", el("strong", row.drug_name),
      row.drug_code ? el("span", "薬品コード " + row.drug_code, "hc-quiet") : null, meta),
    savedNote ? el("p", "記録を保存しました。", "state-note", {role: "status"}) : null,
    row.reason ? el("p", row.reason, "state-note") : null,
    lifeOrderBasis(patient, row, original, reload));
  node.dataset.lifeOrder = lifeOrderKey(row);
  return node;
}
function lifeScene(data, scene, actions) {
  const {original, reload} = actions;
  const place = el("div", null, "life-place-column", el("h5", "生活と分担"));
  const orders = el("div", null, "life-orders", el("h5", scene === "unknown" || scene === "prn" ? "処方" : "処方上の予定"));
  const rules = data.rules.filter(r => r.scene === scene), rows = data.items.filter(r => r.scene === scene);
  if (!rules.length) place.append(el("p", "時刻・担当未確認", "hc-quiet"));
  const shown = new Set();
  place.append(...lifeAssignments(rules, (line, rule) => {
    for (const change of rule.exceptions || []) {
      line.append(lifeChangeBasis(change));
      shown.add(change.exception_id);
    }
  }));
  for (const change of data.exceptions.filter(c => c.scene === scene && !shown.has(c.exception_id))) {
    if (change.day !== data.day) place.append(el("p", "前日から続く変更", "state-note"));
    place.append(lifeChangeBasis(change));
  }
  if (!rows.length) orders.append(el("p", "対応する処方を確認できません。", "hc-quiet"));
  for (const row of rows) {
    const key = lifeOrderKey(row);
    const savedNote = actions.savedOrderKey === key;
    const order = lifeOrder(row, data.patient_id, original, reload, savedNote);
    order.append(lifeProgress(data, row, actions));
    orders.append(order);
  }
  return el("section", null, "life-scene", el("h4", LIFE_ORDER[scene]), el("div", null, "life-compare", place, orders));
}
function pharmacyLifeTimeline(patient, current, options = {}) {
  let day = options.day, scene = "", saved = false, resume = null;
  const panel = pharmacyReadPanel(patient, "生活と服薬", async (reload, valid, summary, original) => {
    const savedFlag = saved, targetResume = resume;
    saved = false; resume = null;
    const refreshOutcomes = outcomeTimelineSave(patient, summary, valid, reload);
    const data = await original("hc/pharmacy/life-timeline", day ? {day} : {});
    if (data.patient_id !== patient || day && data.day !== day || data.items.some(r => r.day !== data.day)) throw new Error();
    refreshOutcomes.compare(data.outcome_revision);
    if (!valid()) return;
    day = data.day;
    const list = el("div", null, "life-panel");
    const pick = field(["scene", "場面", "select", {"": "すべての場面", ...LIFE_ORDER}], scene, "timeline");
    const input = pick.querySelector("select"), body = el("div", null, "previsit-lines");
    const notice = el("p", "", "state-note", {role: "status"});
    const showBlocked = message => {
      const back = el("button", "未保存の入力に戻る", "text-button", {type: "button",
        onclick: () => {if (valid()) focusChangedEditor(editingControls(list));}});
      notice.replaceChildren(message, " ", back);
    };
    const blocked = () => {
      if (!valid()) return true;
      if (hasEditors(list)) {
        showBlocked("記録を保存するか、入力を取り消してから表示を切り替えてください。");
        return true;
      }
      notice.replaceChildren();
      return false;
    };
    const move = (value, source) => {
      if (blocked()) return;
      if (panel.contains(document.activeElement)) summary.focus({preventScroll: true});
      day = value;
      resume = source ? {kind: "control", name: source} : null;
      reload();
    };
    const refresh = (target = null) => {
      if (!valid()) return;
      if (hasEditors(panel)) {
        preserveEditors(panel.querySelector(".pharmacy-evidence"), () => {resume = target; return reload();}, "生活と服薬", false,
          "記録を保存しました。ほかの未保存入力が残っているため、表示の更新を保留しています。入力を保存するか、破棄して表示を更新してください。");
        return;
      }
      if (panel.contains(document.activeElement)) summary.focus({preventScroll: true});
      saved = true;
      resume = target;
      return reload();
    };
    const wrapOutcomes = target => {
      const wrapped = () => {resume = target; return refreshOutcomes();};
      return Object.assign(wrapped, {onDenied: refreshOutcomes.onDenied,
        onReadBack: () => {resume = target; return refreshOutcomes.onReadBack();}});
    };
    const savedOrderKey = savedFlag && targetResume?.kind === "order" &&
      data.items.some(row => lifeOrderKey(row) === targetResume.key) ? targetResume.key : null;
    const savedInUnmatched = savedFlag && targetResume?.kind === "unmatched" && data.unmatched.length > 0;
    const actions = {original, reload, valid, saved: refresh, refreshOutcomes, wrapOutcomes, savedOrderKey, savedInUnmatched,
      fallbackReturn: () => {
        if (barJump?.isConnected) {barJump.focus?.(); barJump.scrollIntoView?.({block: "center"});}
        else {input.focus?.(); input.scrollIntoView?.({block: "center"});}
      }};
    const unmatchedNav = lifeUnmatched(data, actions);
    actions.unmatchedNav = unmatchedNav;
    const barJump = data.unmatched.length ? el("button", "未確認の記録へ移動", "button", {type: "button",
      onclick: () => unmatchedNav.focusTop({label: "", target: barJump})}) : null;
    const unmatchedBar = data.unmatched.length ? el("div", null, "life-unmatched-bar",
      el("span", "時点や使用回との対応が未確認（" + data.unmatched.length + "件）"), barJump) : null;
    const show = () => {
      const scenes = scene ? [scene] : Object.keys(LIFE_ORDER).filter(key =>
        [data.items, data.rules, data.exceptions].some(rows => rows.some(row => row.scene === key)));
      body.replaceChildren(...scenes.map(key => lifeScene(data, key, actions)));
      if (!scenes.length) body.append(el("p", "この日に対応する分担・処方は見つかりません。", "hc-quiet"));
    };
    input.onchange = () => {
      if (blocked()) {input.value = scene; return;}
      scene = input.value;
      show();
    };
    show();
    if (savedFlag && !savedOrderKey && !savedInUnmatched) {
      list.append(el("p", "記録を保存しました。", "state-note", {role: "status"}));
    }
    const update = el("button", "この日の記録を再読込", "text-button", {type: "button", onclick: () => move(day, "reload")});
    update.dataset.lifeControl = "reload";
    list.append(el("div", null, "life-controls", lifeDayControl(day, move, () => hasEditors(list), {onBlocked: showBlocked}),
      el("div", null, "life-picker", pick, update)), notice, ...(unmatchedBar ? [unmatchedBar] : []), body, unmatchedNav.section);
    list.afterMount = () => {
      if (!valid() || !list.isConnected || !targetResume) return;
      const follow = panel.contains(document.activeElement) || document.activeElement === document.body;
      if (!follow) return;
      if (targetResume.kind === "order") {
        const order = Array.from(body.querySelectorAll(".life-order"))
          .find(n => n.dataset.lifeOrder === targetResume.key);
        if (order) {
          const btn = Array.from(order.querySelectorAll("button"))
            .find(b => b.textContent.startsWith("準備・持参"));
          if (btn) {btn.focus?.({preventScroll: true}); btn.scrollIntoView?.({block: "nearest"});}
          else {order.tabIndex = -1; order.focus?.({preventScroll: true}); order.scrollIntoView?.({block: "nearest"});}
        } else summary.focus?.({preventScroll: true});
      } else if (targetResume.kind === "unmatched") {
        if (data.unmatched.length) unmatchedNav.focusHeading();
        else summary.focus?.({preventScroll: true});
      } else if (targetResume.kind === "control") {
        const target = list.querySelector('[data-life-control="' + targetResume.name + '"]');
        (target || summary).focus?.({preventScroll: true});
      }
    };
    return list;
  }, {current, className: "hc-details"});
  const resetActor = panel.refreshActorRead;
  panel.refreshActorRead = panel.refreshActor = () => {
    saved = false; resume = null;
    resetActor();
  };
  return panel;
}

const LIFE_EVENTS = {prepare: "準備", carry: "持参", assist: "介助", use: "使用回との対応"};
function lifeUseLabel(use) {
  return [use.stale && "要再確認・回数外", use.drug_name, use.observed_at?.replace("T", " ") || "使用日不明", use.informant, outcomeResult(use),
    use.kind === "assessment" && [use.item, use.scale, use.value, use.unit].filter(Boolean).join(" "),
    "記録 " + use.outcome_id + " ・ 第" + use.version + "版"].filter(Boolean).join(" ・ ");
}
function lifeUseBasis(use, valid, saved) {
  const proposal = {patient_id: use.patient_id, inquiry_id: use.inquiry_id, version: use.inquiry_version};
  return el("details", null, "hc-details", el("summary", lifeUseLabel(use)),
    kv([["出所", OUTCOME_SOURCE[use.source_kind]], ["記録", use.evidence],
      ["元の使用回", use.use_id ? "使用 " + use.use_id + (use.use_valid ? " ・ 第" + use.use_version + "版" : " ・ 要再確認") : ""],
      ["記録日時", fmt(use.created_at)]].filter(([, value]) => value)),
    use.stale ? el("p", outcomeOldBasis(use), "state-note") :
      proposalOutcomes(proposal, use.kind === "use" && use.result === "used" && use.source_kind === "direct" ? use : null, valid, saved));
}
function lifeObservationDetail(row) {
  return el("details", null, "hc-details", el("summary", homeObservationText(row)), homeObservationBasis(row));
}
function lifeEventEditor(data, row, valid, reload, old = null, cancel = false) {
  const patient = data.patient_id, label = cancel ? "記録を取り消す" : old ? "記録を訂正" : "準備・持参・介助や使用回の対応を記録";
  const target = row || old, fixed = cancel || !row;
  const choices = {"": "選択してください"};
  const add = (kind, key, title) => {
    if (!old || old.kind === kind) choices[kind + "/" + key] = title;
  };
  for (const kind of ["prepare", "carry", "assist"]) add(kind, "", LIFE_EVENTS[kind] + "（分担の指定なし）");
  for (const r of row?.rules || []) {
    if (["prepare", "carry", "assist"].includes(r.role) && !r.unconfirmed) add(r.role, r.rule_id + ":" + r.version, lifeTitle(r));
  }
  const uses = row ? data.unmatched.filter(entry => entry.kind === "outcome").map(entry => entry.record) : [];
  if (row && old?.outcome_id) uses.push(...row.uses.filter(u => u.outcome_id === old.outcome_id));
  for (const u of uses) {
    if (!u.stale && u.kind === "use" && u.result === "used" && u.source_kind === "direct" && !u.use_id && u.precision !== "unknown" &&
        u.prescription_id === row.prescription_id && u.position === row.position && row.timing !== "prn")
      add("use", u.outcome_id + ":" + u.version, "使用回を結ぶ ・ " + lifeUseLabel(u));
  }
  const initial = old ? old.kind + "/" + (old.rule_id ? old.rule_id + ":" + old.rule_version :
    old.outcome_id ? old.outcome_id + ":" + old.outcome_version : "") : "";
  return rxPaperAction(label, () => {
    const guard = patientWriteGuard(patient);
    const spec = [["source", cancel ? "取消理由（必須）" : "誰が何を確認したか（必須）"]];
    if (!fixed) spec.unshift(["action", "確認したこと（必須）", "select", choices]);
    return rxPaperForm(label, "life-event.save", spec, {action: initial, source: cancel ? "" : old?.source || ""}, reload, fields => {
      if (!fields.source.trim() || !(fixed || fields.action)) return "確認した内容と出所を入力してください。";
      const [kind, ref] = (fixed ? initial : fields.action).split("/");
      const key = newRequestKey();
      if (!key) return "受付番号を作れません。画面を更新してください。";
      const values = {patient_id: patient, prescription_id: target.prescription_id, prescription_version: target.prescription_version,
        position: target.position, day: data.day, timing: target.timing, kind, source: fields.source, cancelled: cancel,
        ...lifeReference(ref, kind === "use" ? "outcome" : "rule")};
      return {values, request_key: Date.now() + "-" + key, revision: data.revision,
        supersedes: old?.event_id || null, expected_version: old?.version || 0};
    }, [rxPatient(patient), ["対象", [data.day, homeTiming(target.timing), row ? row.drug_name : LIFE_EVENTS[old.kind], "処方 " + target.prescription_id,
      "第" + target.prescription_version + "版", target.position + "行目"].join(" ・ ")],
    ...(old ? [["変更前", (choices[initial] || LIFE_EVENTS[old.kind]) + " ・ " + old.source]] : [])], {
      draft: [patient, data.day, data.revision, target.prescription_id, target.prescription_version, target.position, target.timing,
        old?.event_id || 0, old?.version || 0, cancel],
      inline: {current: () => valid() && guard() && canWriteNonclinical(), once: true,
        verify: record => record.event_id > 0 && record.patient_id === patient, saved: reload}});
  });
}
function lifeEventBasis(event, inRow = false) {
  const label = LIFE_EVENTS[event.kind] + " ・ " + event.source;
  return el("details", null, "hc-details life-event", el("summary", inRow ? event.source : label, "", {"aria-label": label}),
    kv([["記録", event.event_id + " ・ 第" + event.version + "版"], ["記録者", event.actor_name + " ・ " + fmt(event.created_at)],
      ["処方", event.prescription_id + " ・ 第" + event.prescription_version + "版 ・ " + event.position + "行目"],
      ["変更元", event.supersedes && "記録 " + event.supersedes],
      ["時点", event.day + " ・ " + homeTiming(event.timing)],
      ["分担", event.rule_id && event.rule_id + " ・ 第" + event.rule_version + "版"],
      ["使用回", event.outcome_id && event.outcome_id + " ・ 第" + event.outcome_version + "版"]].filter(([, value]) => value)));
}
function lifeProgress(data, row, {valid, saved, wrapOutcomes, unmatchedNav}) {
  const target = {kind: "order", key: lifeOrderKey(row)};
  const saveOrder = () => saved(target);
  const outcomes = wrapOutcomes(target);
  const editable = hc.actor && canWriteNonclinical() && row.timing !== "unknown";
  const block = el("div", null, "previsit-lines");
  const steps = el("dl", null, "life-steps");
  for (const kind of ["prepare", "carry", "assist", "use"]) {
    const events = row.events.filter(e => e.kind === kind);
    const value = el("dd");
    if (kind === "use") value.append(el("strong", row.uses.length ? row.uses.length + "回" : "未確認"), ...row.uses.map(use => lifeUseBasis(use, valid, outcomes)));
    else if (!events.length) value.append(el("span", "未確認", "hc-quiet"));
    for (const event of events) {
      const detail = lifeEventBasis(event, kind !== "use");
      if (editable) detail.append(lifeEventEditor(data, row, valid, saveOrder, event), lifeEventEditor(data, row, valid, saveOrder, event, true));
      value.append(detail);
    }
    steps.append(el("div", null, kind === "use" ? "life-use" : "", el("dt", kind === "use" ? "実際の使用" : LIFE_EVENTS[kind]), value));
  }
  block.append(steps);
  if (row.reports.length) block.append(el("p", "同じ使用回の報告・再評価", "hc-quiet"), ...row.reports.map(use => lifeUseBasis(use, valid, outcomes)));
  if (row.timing !== "unknown" && row.events.some(e => e.kind === "carry") && !row.uses.length)
    block.append(el("p", "持参の記録があります。本人や持参先に、実際に使ったかを確認してください。", "state-note"));
  const matchedUnmatched = data.unmatched.map((entry, idx) => lifeUnmatchedMatchesOrder(entry, row) ? idx : -1).filter(i => i >= 0);
  const jump = matchedUnmatched.length && unmatchedNav ? el("button", "この薬の未確認記録を見る（" + matchedUnmatched.length + "件）", "text-button life-unmatched-jump", {type: "button",
    "aria-label": "この薬の未確認記録を見る（" + matchedUnmatched.length + "件）　" + LIFE_ORDER[row.scene] + " ・ " + row.drug_name,
    onclick: () => unmatchedNav.focusEntry(matchedUnmatched[0],
      {label: LIFE_ORDER[row.scene] + " ・ " + row.drug_name, target: jump})}) : null;
  block.append(el("div", null, "life-order-hand",
    el("strong", row.observations.length ? "手元の薬" : "手元の薬　未確認"),
    ...row.observations.map(lifeObservationDetail)));
  const actions = el("div", null, "life-order-actions",
    editable ? lifeEventEditor(data, row, valid, saveOrder) : null,
    row.timing !== "unknown" ? pharmacyHomeObservations(data.patient_id, valid,
      {target: {prescription_id: row.prescription_id, version: row.prescription_version, position: row.position}}) : null,
    jump);
  if (actions.children.length) block.append(actions);
  return block;
}
function lifeUnmatched(data, {valid, saved, wrapOutcomes, savedInUnmatched, fallbackReturn}) {
  const list = el("div", null, "previsit-lines life-unmatched");
  const target = {kind: "unmatched"};
  const saveUnmatched = () => saved(target);
  const outcomes = wrapOutcomes(target);
  let heading = null, back = null, origin = null;
  const entries = [];
  if (data.unmatched.length) {
    heading = el("h4", "時点や使用回との対応が未確認（" + data.unmatched.length + "件）", "", {tabIndex: -1});
    back = el("button", "場面の一覧へ戻る", "text-button", {type: "button", onclick: () => {
      if (origin?.target?.isConnected && !origin.target.closest("[hidden]")) {
        origin.target.focus?.();
        origin.target.scrollIntoView?.({block: "center"});
      } else fallbackReturn?.();
    }});
    list.append(el("div", null, "life-unmatched-head", heading, back),
      ...(savedInUnmatched ? [el("p", "記録を保存しました。", "state-note", {role: "status"})] : []),
      el("p", "処方や使用回が変わった記録も含みます。使用回数には加えません。", "hc-quiet"));
    for (const {kind, record} of data.unmatched) {
      const detail = kind === "observation" ? lifeObservationDetail(record) :
        kind === "outcome" ? lifeUseBasis(record, valid, outcomes) : lifeEventBasis(record);
      if (kind === "event" && hc.actor && canWriteNonclinical()) {
        detail.append(el("p", "元の処方や使用回との対応は変えずに、確認内容と出所を訂正できます。", "hc-quiet"),
          lifeEventEditor(data, null, valid, saveUnmatched, record), lifeEventEditor(data, null, valid, saveUnmatched, record, true));
      }
      entries.push(detail);
    }
    list.append(el("div", null, "life-unmatched-list", ...entries));
  }
  if (data.event_history?.length) {
    const history = el("details", null, "hc-details", el("summary", "この日の訂正・取消履歴"));
    for (const event of data.event_history) {
      history.append(el("p", event.cancelled ? "取消理由" : "変更前の記録", "hc-quiet"), lifeEventBasis(event));
    }
    list.append(history);
  }
  const review = el("details", null, "hc-details", el("summary", "観察の違いと両方の根拠を確認"));
  review.ontoggle = () => {
    if (review.open && valid() && review.children.length === 1) review.append(pharmacyStateReview(data.patient_id, valid));
  };
  list.append(review);
  const setOrigin = from => {
    origin = from || null;
    if (back) back.textContent = origin?.label ? "元の薬へ戻る（" + origin.label + "）" : "場面の一覧へ戻る";
  };
  const focusHeading = () => {
    if (!heading) return;
    heading.focus?.();
    heading.scrollIntoView?.({block: "start"});
  };
  return {
    section: list,
    focusHeading,
    focusTop: from => {setOrigin(from); focusHeading();},
    focusEntry: (index, from) => {
      setOrigin(from);
      const detail = entries[index];
      if (!detail) return focusHeading();
      detail.open = true;
      const sum = detail.querySelector("summary");
      (sum || detail).focus?.();
      (sum || detail).scrollIntoView?.({block: "center"});
    }
  };
}
