"use strict";

// U1 owns the exact words and all edits. This optional index can only move to an existing checked span.
function hearingOrganization(patient, visit, current, rows) {
  const scope = careScopeGuard(), {actor} = hc, id = visit.visit_id, version = visit.version;
  const facts = new Map(rows.filter(row => row.patient_id === patient && row.visit_id === id &&
    !row.stale && row.purposes?.includes("organize")).map(row => [row.fact_id, row]));
  const box = el("details", null, "hc-details hearing-organization actor-restricted",
    el("summary", "聞き取りを見出しから探す"));
  const result = el("div");
  box.append(result);
  if (!facts.size || !actor || !rxProfession() || !canConfirmClinical() || hc.scope !== "all") box.hidden = true;
  let turn = 0, invalid = false, pending, back;
  const active = n => n === turn && !invalid && box.isConnected && box.open && scope() && rxProfession() && canConfirmClinical() &&
    visit.patient_id === patient && visit.visit_id === id && visit.version === version && current();
  const clear = () => {
    ++turn;
    pending?.abort();
    back?.remove();
    back = null;
    result.replaceChildren();
  };
  box.invalidateHearing = () => {
    invalid = true;
    clear();
    box.hidden = true;
  };
  box.refreshActor = box.refreshActorRead = () => {if (!scope() || !rxProfession() || !canConfirmClinical()) box.invalidateHearing();};
  const original = ref => {
    const fact = facts.get(ref?.fact_id);
    if (!fact || fact.version !== ref.version || !Number.isSafeInteger(ref.fact_id) || !Number.isSafeInteger(ref.version)) return null;
    const target = box.parentElement?.querySelector(`[data-hearing-fact="${ref.fact_id}"]`);
    if (target?.dataset.hearingVersion !== String(ref.version) || !target.querySelector("summary") ||
        target.querySelector(".hc-memo-old")?.textContent !== fact.quote) return null;
    return target;
  };
  const show = (answer, n) => {
    if (answer?.patient_id !== patient || answer.visit_id !== id || answer.version !== version ||
        answer.staff_id !== actor || !Array.isArray(answer.items) || !Array.isArray(answer.matches)) return false;
    const states = {
      disabled: "自動整理は無効です。記録の使い道は手動で選べます。",
      pending: "自動整理はまだ終わっていません。",
      empty: "整理の候補はありません。",
      partial: "一部の整理を完了できませんでした。記録の使い道は手動で選べます。",
      available: "整理の候補"
    };
    if (!Object.hasOwn(states, answer.state) ||
        answer.items.some(item => !answer.matches.some(ref => ref?.fact_id === item?.fact_id && ref?.version === item?.version))) return false;
    const list = (refs, key) => {
      const links = el("div", null, "previsit-lines");
      for (const ref of refs) {
        const target = original(ref), row = facts.get(ref?.fact_id);
        if (!target || !Array.isArray(ref[key]) || !ref[key].length ||
            !ref[key].every(word => typeof word === "string" && word &&
              (key !== "words" || row.quote.includes(word)))) return null;
        const jump = el("button", ref[key].join("・"), "text-button", {type: "button",
          "aria-label": ref[key].join("・") + "　" + target.querySelector("summary").textContent + "の原文を開く"});
        jump.onclick = () => {
          if (!active(n) || original(ref) !== target) return;
          back?.remove();
          back = el("button", "見出しに戻る", "text-button", {type: "button", onclick: () => {
            if (!active(n) || original(ref) !== target || !jump.isConnected) return;
            jump.focus();
            back.remove();
            back = null;
          }});
          target.querySelector(".hc-memo-old").after(back);
          target.open = true;
          target.querySelector("summary").focus({preventScroll: true});
          target.scrollIntoView({block: "center"});
        };
        links.append(el("div", null, "hc-quiet", jump, el("span", target.querySelector("summary").textContent)));
      }
      return links;
    };
    const words = list(answer.matches, "words"), candidates = list(answer.items, "headings");
    if (!words || !candidates || answer.items.length && !["partial", "available"].includes(answer.state)) return false;
    result.replaceChildren();
    if (answer.matches.length) result.append(el("h4", "原文にある言葉"), words);
    result.append(el("p", states[answer.state], "hc-quiet", {role: "status"}), candidates);
    return true;
  };
  const load = async () => {
    clear();
    const n = turn;
    if (box.hidden || !active(n)) return;
    pending = new AbortController();
    result.append(el("p", "見出しを読み込んでいます。", "hc-quiet", {role: "status"}));
    try {
      const answer = await patientApi("hc/pharmacy/hearing-organization",
        scopeParams({patient, visit: id, version}), pending.signal);
      if (!active(n) || show(answer, n)) return;
      result.replaceChildren(el("p", "元の記録が変わりました。画面を更新してください。", "state-note"));
    } catch (error) {
      if (!active(n)) return;
      if (visitAccessLost(error) || [401, 403].includes(error?.status)) {
        box.invalidateHearing();
        current(error);
        return;
      }
      if (error?.code === "version_conflict") {
        result.replaceChildren(el("p", "元の記録が変わりました。画面を更新してください。", "state-note"));
        return;
      }
      const message = error?.status ? "見出しを取得できませんでした。" : "見出しを取得できません。接続を確認してください。";
      result.replaceChildren(readProblem(message, error, load));
    }
  };
  box.ontoggle = () => box.open ? load() : clear();
  return box;
}
