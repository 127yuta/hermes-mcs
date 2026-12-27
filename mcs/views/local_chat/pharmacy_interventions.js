"use strict";
// Active only inside the ledger. A changed actor cannot retain the last operator's period or counts.
const ROUND_CATEGORY = {assessed: "評価あり", difficult: "評価困難のみ", closed: "評価なく追跡終了", pending: "未評価"};
const ROUND_DUE = {overdue: "期限超過", upcoming: "期限前・当日", unknown: "期限不明"};
const ROUND_OUTSIDE = {undated: "実施日不明", unused: "未実施", proposal: "提案のみ", cancelled: "取消", stale: "根拠を再確認"};
function roundNumbers(data) {
  const c = data.counts;
  if (!Number.isSafeInteger(data.total) || data.total < 0 ||
      Object.keys(ROUND_CATEGORY).reduce((n, k) => n + c[k], 0) !== data.total ||
      Object.keys(ROUND_DUE).reduce((n, k) => n + c[k], 0) !== c.pending) throw new Error();
  const list = labels => kv(Object.entries(labels).map(([k, name]) => [name, observedCount(c[k], "回")]));
  return el("div", null, "care-reviews", el("h4", "実施した介入　" + data.total + "回"),
    el("p", data.start + " 〜 " + data.end + " の実施分", "hc-quiet"),
    el("p", "評価の基準日　" + data.as_of, "hc-quiet"),
    list(ROUND_CATEGORY), c.pending ? el("div", null, "", el("h4", "未評価の内訳"), list(ROUND_DUE)) : null,
    el("details", null, "stats-extra", el("summary", "実施範囲・評価時期と集計対象外"),
      list({partial: "部分実施", planned: "確認予定あり", after_period: "期間後に評価", closed_after: "評価後に追跡終了"}),
      el("h4", "集計対象外"), el("p", "実施日がない回は判断の適用日で表示します。", "hc-quiet"), list(ROUND_OUTSIDE)));
}

function myInterventions(day) {
  const body = el("div"), toggle = el("summary", "期間を選んで振り返る");
  const panel = el("details", null, "stats-extra", toggle, body);
  const section = card("自分が実施した介入", [panel]);
  section.classList.add("actor-restricted", "no-print");
  let turn = 0;
  const allowed = () => hc.resident && hc.officeWide && rxProfession();
  const clear = () => {turn++; body.replaceChildren();};
  section.refreshActor = section.refreshActorRead = () => {clear(); panel.open = false; section.hidden = !allowed();};
  panel.ontoggle = () => {
    clear();
    if (!panel.open || !allowed()) return;
    const scope = careScopeGuard(), actor = hc.actor;
    const live = () => section.isConnected && panel.open && scope() && allowed();
    const spec = [["from", "実施日・開始", "date"], ["to", "実施日・終了", "date"], ["as_of", "評価の基準日", "date"]];
    const defaults = {from: day.slice(0, 7) + "-01", to: day, as_of: day};
    const output = el("div", null, "", {role: "region", "aria-label": "介入の集計"});
    const submit = el("button", "集計する", "button", {type: "submit"});
    const form = el("form", null, "work-fields", spec.map(entry => field(entry, defaults[entry[0]], "rounds")), submit);
    const reset = () => {turn++; output.replaceChildren();};
    form.oninput = reset;
    const load = async params => {
      if (!live()) return;
      const request = ++turn, valid = () => request === turn && live();
      output.replaceChildren(el("p", "集計しています…", "hc-quiet", {role: "status"}));
      try {
        const data = await api("hc/pharmacy/my-interventions", {...params, actor});
        if (!valid()) return;
        if (data.actor != null && data.actor !== actor || data.start !== params.from ||
            data.end !== params.to || data.as_of !== params.as_of) throw new Error();
        output.replaceChildren(roundNumbers(data));
      } catch (error) {
        if (valid()) output.replaceChildren(readProblem("介入の集計を読み込めませんでした。", error, () => load(params)));
      }
    };
    form.onsubmit = event => {
      event.preventDefault();
      reset();
      const values = formValues(form, spec);
      if (!values.from || values.from > values.to || values.to > values.as_of || values.as_of > day) {
        output.append(el("p", "開始日、終了日、基準日の順に、今日までの日付を指定してください。", "state-note", {role: "alert"}));
        return;
      }
      return load(values);
    };
    body.append(form, output);
  };
  return section;
}
