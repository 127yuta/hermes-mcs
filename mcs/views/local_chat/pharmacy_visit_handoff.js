"use strict";
// Re-enter through the selected visit. No clinical text, edit state or acknowledgement follows a staff switch.
function pharmacyVisitHandoff(person, visit, current) {
  const id = visit.patient_id, actor = hc.actor, same = careScopeGuard();
  if (person.patient_id && person.patient_id !== id || !onsiteAssigned(id, visit)) return null;
  const title = el("summary", "初めて・代行");
  const box = el("details", null, "hc-details actor-restricted visit-handoff", title);
  const valid = () => box.isConnected && box.open && current() && same() && actor === visit.staff_id;
  let layout;
  const reset = () => {
    layout?.disconnect();
    box.open = false;
    for (const node of [...box.children]) if (node !== title) node.remove();
  };
  box.refreshActorRead = box.refreshActor = reset;
  box.ontoggle = () => {
    if (!box.open) {
      if (!hasEditors(box)) return reset();
      box.open = true;
      return leaveEditors(box, reset, {closing: true, current: valid});
    }
    if (!valid() || box.children.length !== 1) return;
    const header = box.closest(".visit-run")?.querySelector(".visit-run-head");
    if (header && globalThis.ResizeObserver) {
      // In landscape the warning may sit below the fold of the header itself. Keep it in the handoff then.
      const fit = () => {
        if (!valid()) return layout.disconnect();
        box.classList.toggle("handoff-header-visible", header.clientHeight > 0 && header.scrollHeight <= header.clientHeight);
      };
      layout = new ResizeObserver(fit);
      for (const node of [header, ...header.children]) layout.observe(node);
      fit();
    }
    const panel = pharmacyOnsiteChecks({patient_id: id, name: visit.patient_name || person.name}, visit, valid,
      {profile: (data, row, live, recheck) => handoffSections(data, row, live, recheck, header)});
    if (panel) box.append(panel);
  };
  return box;
}

function handoffSections(profile, visit, valid, recheck, header) {
  const id = visit.patient_id;
  const quiet = text => el("p", text, "hc-quiet");
  const date = (label, value) => value ? el("span", label + " " + value, "hc-quiet handoff-date") : null;
  const group = (label, ...nodes) => el("section", null, "previsit-lines", el("h4", label), ...nodes);
  const current = (text, section, tab = "edit") => {
    const button = el("button", text, "text-button", {type: "button"});
    button.onclick = async () => {
      if (!valid() || button.disabled) return;
      button.disabled = true;
      try {
        if (!await recheck() || !valid() || !button.isConnected) return;
        const link = button.closest(".visit-wrap")?.querySelector(".visit-card");
        const day = link?.closest(".day-visits");
        const back = day && link.dayRecord?.visitId === visit.visit_id ? dayChartTarget(link, day) : patientChartOrigin(id);
        return openPatient(id, {tab, section, back});
      } finally {button.disabled = false;}
    };
    return el("div", null, "card-actions", button);
  };
  const before = el("div", null, "previsit-parts");
  // Only omit exact repeats on screen. Keep the full standalone and printed handoff, including updated alerts.
  const name = header?.querySelector("strong")?.textContent;
  const embedded = name?.startsWith(profile.name + " ・ ") && name.endsWith("患者ID " + id) &&
    header.querySelector("div")?.textContent.startsWith(visitWhen(visit) + " ・ ");
  const band = embedded && header.querySelector(".visit-run-safety");
  const repeated = node => {
    if (band && [...band.querySelectorAll("p")].some(p => p.textContent === node.textContent))
      node.classList.add("handoff-in-header");
    return node;
  };
  const heading = el("strong", null, "", el("span", profile.name + "（患者ID " + id + "）　" + visitWhen(visit) + "　",
    embedded ? "handoff-in-header" : ""), el("span", "訪問番号 " + visit.visit_id, "hc-key"));
  const caution = profile.caution_note && repeated(el("p", "注意事項　" + profile.caution_note, "visit-caution"));
  const allergies = allergyNotice(profile.allergies);
  const safety = group("重要な注意", caution || quiet("台帳の注意事項は未登録です。"),
    caution ? quiet("注意事項の記載　" + (profile.caution_at ? postTime(profile.caution_at) : "記載時期不明") +
      "。今回も該当するか確かめてください。") : null,
    allergies ? repeated(allergies) : el("p", "アレルギー・副作用歴を取得できませんでした。", "state-note"));
  if (caution && caution.classList.contains("handoff-in-header") && allergies?.classList.contains("handoff-in-header"))
    safety.firstChild.classList.add("handoff-in-header");
  for (const row of profile.allergies?.items || []) safety.append(quiet(row.cause + "　" +
    (row.confirmed_on ? row.confirmed_on + " 確認" : "確認日不明")));
  const status = {no_baseline: "普段の基準なし", unconfirmed: "未確認", changed: "変化あり",
    same: "普段と同じ", not_comparable: "比較できません"};
  const changes = group("普段からの変化");
  if (!["ok", "empty"].includes(profile.state_status)) changes.append(quiet("取得できない資料があります。"));
  else if (!profile.changes.length) changes.append(quiet("比較できる普段の記録はありません。"));
  const unchanged = [];
  for (const row of profile.changes) {
    const detail = [row.reason, row.delta].filter(Boolean).join("　");
    const line = el("div", null, "handoff-change", el("strong", row.label), el("span", status[row.comparison]),
      date("対象日", row.day || "不明"), detail ? el("p", detail) : null);
    if (row.comparison === "same") unchanged.push(line);
    else changes.append(line);
  }
  if (unchanged.length) changes.append(el("details", null, "hc-details",
    el("summary", "普段と同じ　" + unchanged.length + "件"), ...unchanged));
  changes.append(current("状態の原文と確認記録", null, "overview"));
  before.append(heading, safety, changes);

  const wishes = group("本人・家族の希望");
  if (!profile.wishes?.length) wishes.append(quiet(profile.wishes ? "有効な希望の記録はありません。" : "希望を取得できませんでした。"));
  for (const row of profile.wishes || []) {
    wishes.append(el("p", [wishLabel(row), wishOriginLabel(row)].filter(Boolean).join("　"), "hc-quiet",
      date("発言日", row.observed_on || "不明")),
      el("p", row.quote, "post-body"));
    for (const goal of profile.goals || []) if (goal.wish_id === row.wish_id)
      wishes.append(el("p", "目標　" + goal.goal, "", date("見直し", goal.review_on)));
  }
  if (!profile.goals) wishes.append(quiet("目標を取得できませんでした。"));
  wishes.append(current("希望の原文と入力", "wishes"));
  const problems = group("追跡中の課題");
  if (!profile.problems?.items.length) problems.append(quiet(profile.problems ? "追跡中の課題はありません。" : "課題を取得できませんでした。"));
  for (const row of profile.problems?.items || [])
    problems.append(el("p", row.title, "", date("開始", row.started_on || "不明")));
  problems.append(current(profile.problems?.more ? "続きを含む課題の原文と入力" : "課題の原文と入力", "problems"));
  const support = group("介助・持参と使用");
  if (!profile.support) support.append(quiet("訪問日の分担と服薬記録を取得できませんでした。"));
  else {
    const {rules, items, unmatched} = profile.support;
    if (!rules.length) support.append(quiet("この日の分担は未確認です。"));
    for (const rule of rules) support.append(el("p", "予定　" + lifeTitle(rule) + (rule.unconfirmed ? "　要確認" : "")));
    for (const row of items) support.append(el("p", [homeTiming(row.timing), row.drug_name,
      row.carried ? "持参の記録あり" : "持参未確認", row.used ? "使用確認 " + row.used + "回" : "使用未確認"].join("　")));
    if (unmatched) support.append(quiet("薬や時間帯との対応を確かめる記録　" + unmatched + "件"));
  }
  const timeline = pharmacyLifeTimeline(id, valid, {day: visit.visit_date});
  const after = el("div", null, "previsit-parts", el("div", null, "brief-grid", wishes, problems), support);
  return {before, after, timeline};
}
