"use strict";
// Re-enter through the selected visit. No clinical text, edit state or acknowledgement follows a staff switch.
function pharmacyVisitHandoff(person, visit, current) {
  const id = visit.patient_id, actor = hc.actor, same = careScopeGuard();
  if (person.patient_id && person.patient_id !== id || !onsiteAssigned(id, visit)) return null;
  const title = el("summary", "初めて・代行");
  const box = el("details", null, "hc-details actor-restricted", title);
  const valid = () => box.isConnected && box.open && current() && same() && actor === visit.staff_id;
  const reset = () => {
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
    const panel = pharmacyOnsiteChecks({patient_id: id, name: visit.patient_name || person.name}, visit, valid,
      {profile: handoffSections});
    if (panel) box.append(panel);
  };
  return box;
}

function handoffSections(profile, visit, valid, recheck) {
  const id = visit.patient_id;
  const quiet = text => el("p", text, "hc-quiet");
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
  const heading = el("strong", profile.name + "（患者ID " + id + "）　" + visitWhen(visit) + "　", "",
    el("span", "訪問番号 " + visit.visit_id, "hc-key"));
  const safety = group("重要な注意", profile.caution_note ? el("p", profile.caution_note, "visit-caution") :
    quiet("台帳の注意事項は未登録です。"),
    profile.caution_note ? quiet((profile.caution_at ? postTime(profile.caution_at) + " 記載" : "記載時期不明") +
      "。今回も該当するか確かめてください。") : null,
    profile.allergies ? allergyNotice(profile.allergies) : el("p", "アレルギー・副作用歴を取得できませんでした。", "state-note"));
  for (const row of profile.allergies?.items || []) safety.append(quiet(row.cause + "　" +
    (row.confirmed_on ? row.confirmed_on + " 確認" : "確認日不明")));
  const status = {no_baseline: "普段の基準なし", unconfirmed: "未確認", changed: "変化あり",
    same: "普段と同じ", not_comparable: "比較できません"};
  const changes = group("普段からの変化");
  if (!["ok", "empty"].includes(profile.state_status)) changes.append(quiet("取得できない資料があります。"));
  else if (!profile.changes.length) changes.append(quiet("比較できる普段の記録はありません。"));
  for (const row of profile.changes) changes.append(el("p", [row.day, row.label, status[row.comparison],
    row.reason, row.delta].filter(Boolean).join("　")));
  changes.append(current("状態の原文と確認記録", null, "overview"));
  before.append(heading, safety, changes);

  const wishes = group("本人・家族の希望");
  if (!profile.wishes?.length) wishes.append(quiet(profile.wishes ? "有効な希望の記録はありません。" : "希望を取得できませんでした。"));
  for (const row of profile.wishes || []) {
    wishes.append(el("p", [wishLabel(row), row.observed_on, wishOriginLabel(row)].filter(Boolean).join("　"), "hc-quiet"),
      el("p", row.quote, "post-body"));
    for (const goal of profile.goals || []) if (goal.wish_id === row.wish_id)
      wishes.append(el("p", "目標　" + goal.goal + (goal.review_on ? "　見直し " + goal.review_on : "")));
  }
  if (!profile.goals) wishes.append(quiet("目標を取得できませんでした。"));
  wishes.append(current("希望の原文と入力", "wishes"));
  const problems = group("追跡中の課題");
  if (!profile.problems?.items.length) problems.append(quiet(profile.problems ? "追跡中の課題はありません。" : "課題を取得できませんでした。"));
  for (const row of profile.problems?.items || []) problems.append(el("p", [row.started_on, row.title].filter(Boolean).join("　")));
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
