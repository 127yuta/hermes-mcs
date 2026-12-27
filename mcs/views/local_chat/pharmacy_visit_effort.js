"use strict";
// These durations describe the past. No estimate or extra minutes enter the visit editor.
function pharmacyVisitEffort(visit) {
  const history = visit.visit_history;
  if (!history || visit.status !== "planned") return null;
  const labels = {round: "施設巡回は個人の実績から除外", insufficient: "実績不足", empty: "比較できる実績なし"};
  const actual = history.status === "history";
  const description = actual ? "過去の中央値 " + history.median + "分（" + history.count + "件）" :
    labels[history.status] || "実績を取得できません";
  const work = history.work, parts = [];
  if (work?.initial) parts.push("初回の聞き取り");
  if (work?.physical) parts.push("現物の未確認 " + work.physical + "件");
  if (work?.discharge) parts.push("退院後の照合 " + work.discharge + "件");
  if (work?.verify_posts) parts.push("退院時の投稿は再照合待ち");
  if (work?.present) parts.push("同席の指定あり");
  const failed = [];
  for (const [key, label] of [["physical", "現物"], ["discharge", "退院後の照合"], ["present", "同席の指定"]]) {
    if (key === "present" && work?.verify_presence) parts.push("同席の要否は訪問前に確認");
    else if (work?.failed?.includes(key)) failed.push(label);
    else if (work?.[key] == null) parts.push(label + "は未取得");
  }
  if (failed.length) parts.push(failed.join("、") + "を取得できませんでした");
  const label = [parts.join("・") || "現地の用件", description].join("　");
  const summary = el("summary", label, "", {"aria-label": visitActionLabel(label, visit)});
  const details = el("details", null, "hc-details", summary);
  const same = careScopeGuard(), version = visit.version, id = visit.patient_id, day = visit.visit_date;
  const current = () => details.isConnected && same() && version === visit.version && id === visit.patient_id &&
    visit.status === "planned" && day === visit.visit_date && scopeAllowsPatient(id);
  details.ontoggle = () => {
    if (!details.open) return;
    if (!current()) {
      details.replaceChildren(summary, el("p", "画面を更新して、担当と訪問日を確かめてください。", "state-note"));
      return;
    }
    if (details.children.length > 1) return;
    const reasons = {planned: "予定のみ", cancelled: "取消", kind: "別の訪問種別", round: "施設巡回", joined: "同行の違い",
      physician: "医師同行の違い", facility: "場所の違い", date: "日付の不一致", missing: "実績の不足", later: "集計時点以降",
      invalid: "時刻の不整合", other_series: "別の時間区分"};
    const excluded = Object.entries(history.excluded || {}).map(([key, count]) => (reasons[key] || "その他") + " " + count + "件");
    const fields = [["現地の用件", parts.join("、") || "該当する指定はありません"],
      ["予定", visit.planned_minutes == null ? "時間未定" : visit.planned_minutes + "分"], ["参考実績", description]];
    if (actual) fields.push(["範囲", history.low + "～" + history.high + "分"],
      ["集計した時間", history.source === "actual" ? "訪問の実績開始から終了まで" : "薬局で記録した到着から訪問終了まで"]);
    if (history.from) fields.push(["集計開始日", history.from], ["集計の締切", history.before.slice(0, 16).replace("T", " ")],
      ["比較条件", [kindLabel(visit.kind), history.facility ? "施設" : "居宅", history.joined ? "同行あり" : "同行なし",
        history.physician ? "医師同行あり" : ""].filter(Boolean).join("・")]);
    if (history.excluded) fields.push(["除外", excluded.join("、") || "なし"]);
    details.append(kv(fields));
    if (failed.length) details.append(el("p", "予定表を更新して、取得できなかった用件を確かめてください。", "state-note"));
    if (work?.verify_posts) details.append(pharmacyDischarge(id, current, {verify_posts: work.verify_posts}));
    const check = work?.verify_presence ? "同席の要否と訪問の用件を確認" : "この訪問で確かめること";
    details.append(previsitCheck({patient_id: id, name: visit.patient_name}, visit, undefined, current, check));
  };
  return details;
}
