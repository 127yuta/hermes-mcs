"use strict";
// Selection and staff additions only live on this panel. Leaving it follows the ordinary unsaved-editor guard.
function hearingReuse({patient, visit, fact, guard, invalidate, refresh, labels, button}) {
  const details = el("details", null, "hc-details hearing-reuse", el("summary", "使う欄を選ぶ"));
  const body = el("div"), status = el("p", "", "state-note", {role: "status", tabIndex: -1});
  details.append(body, status);
  const current = error => guard(error) && details.isConnected;
  const params = {patient, visit: visit.visit_id, id: fact.fact_id};
  let loading = false, loaded = false;
  const dirty = input => {
    trackEditor(details, Boolean(input), "聞き取りの反映");
    if (input) changedField.set(details, input);
    else changedField.delete(details);
  };
  const describe = item => [labels[item.purpose], item.office, item.contact, item.label,
    item.valid_from && item.valid_from + "から", item.target_id ? "番号 " + item.target_id + " ・ 第" + item.target_version + "版" :
      "新規"].filter(Boolean).join("　");
  function compare(target, picker, editor) {
    const external = ["doctor", "care_manager"].includes(target.purpose);
    const source = el("textarea", null, "hc-memo-text", {value: fact.quote, readOnly: true, rows: 4,
      autocomplete: "off", "aria-label": "引用する原文"});
    const addition = el("textarea", null, "hc-memo-text", {rows: 2, maxLength: 500, autocomplete: "off", "aria-label": "職員の加筆"});
    const chosen = el("p", "", "hc-memo-old", {role: "status"});
    const result = el("p", "", "hc-memo-old");
    let range;
    const update = () => {
      const quote = range ? [...fact.quote].slice(...range).join("") : "";
      chosen.textContent = quote || "使う部分を原文から選んでください。";
      result.textContent = [target.value, quote, addition.value.trim()].filter(Boolean).join("\n") || "未入力";
      const changed = range || addition.value;
      picker.disabled = Boolean(changed);
      dirty(changed && (range ? addition : source));
    };
    const choose = (start, end) => {
      if (!current()) return;
      if (!target.ranges.some(([a, b]) => a <= start && start < end && end <= b) ||
          ![...fact.quote].slice(start, end).join("").trim()) {
        status.textContent = external ? "確定記録にある範囲から選んでください。" : "原文から使う部分を選んでください。";
        source.focus();
        return;
      }
      status.textContent = "";
      range = [start, end];
      update();
    };
    const pick = button("選択した範囲を引用", () =>
      choose(...[source.selectionStart, source.selectionEnd].map(n => [...fact.quote.slice(0, n)].length)));
    const choices = target.ranges.map(([a, b]) => button("引用する　" + [...fact.quote].slice(a, b).join(""), () => choose(a, b)));
    const left = el("div", null, "hearing-source", el("label", "原文", "hc-field", source), pick, ...choices);
    const right = el("div", null, "hearing-selection", el("strong", "現在の内容"),
      el("p", target.value || "未入力", "hc-memo-old"), el("strong", "引用する部分"), chosen,
      el("label", "職員の加筆", "hc-field", addition), el("strong", "反映後の内容"), result);
    addition.addEventListener("input", update);
    const reset = () => {
      dirty(null);
      editor.replaceChildren();
      picker.value = "";
      picker.disabled = false;
      picker.focus();
      status.textContent = "";
    };
    const controls = el("div", null, "hearing-source", button("選択を取り消す", reset));
    editor.replaceChildren(el("p", describe(target), "hc-quiet"), el("div", null, "hearing-compare", left, right), controls);
    update();
    source.focus();
  }
  function display(data) {
    const targets = data.targets.filter(t => !t.link);
    const picker = el("select", null, "", {"aria-label": "使う欄"}, el("option", "欄と宛先を選択", "", {value: ""}),
      ...targets.map((item, i) => el("option", describe(item), "", {value: String(i)})));
    const editor = el("div", null, "hearing-reuse-editor");
    picker.onchange = () => {
      if (!current() || picker.disabled) return;
      editor.replaceChildren();
      status.textContent = "";
      if (picker.value !== "") compare(targets[Number(picker.value)], picker, editor);
    };
    body.replaceChildren();
    if (targets.length) body.append(el("label", "使う欄", "hc-field", picker), editor);
    for (const item of data.targets.filter(t => t.link)) body.append(button(labels[item.purpose], () => {
      if (!current()) return;
      const section = {visit: visit.visit_id, date: visit.visit_date};
      return item.purpose === "dispensing" ? pharmacyDispensingTarget({patient, ...section}) :
        setScreen("patients", {patient, tab: "visits", section});
    }));
    const unavailable = fact.purposes.filter(p => p !== "organize" && !data.targets.some(t => t.purpose === p));
    if (unavailable.length) body.append(el("p", unavailable.map(p => labels[p]).join("、") +
      "は今は使えません。対象期間、利用許可、保存先の状態を確認してください。" +
      (unavailable.some(p => ["doctor", "care_manager"].includes(p)) ?
        " 報告には確定した訪問記録と宛先別の下書きが必要です。" : ""), "hc-quiet"));
    if (!data.targets.length && !unavailable.length) body.append(el("p", "今使える欄はありません。", "hc-quiet"));
  }
  async function load() {
    if (!current() || loading || loaded || !details.open) return;
    loading = true;
    status.textContent = "使える欄を確認しています。";
    try {
      const data = await api("hc/pharmacy/hearing-reuse", params);
      if (!current()) return;
      if (data.patient_id !== patient || data.visit?.visit_id !== visit.visit_id || data.visit.version !== visit.version ||
          data.visit.visit_date !== visit.visit_date || data.fact_id !== fact.fact_id || data.version !== fact.version)
        throw new Error();
      display(data);
      loaded = true;
      status.textContent = "";
    } catch (error) {
      if (current(error)) status.replaceChildren("使える欄を確認できませんでした。", button("もう一度確認する", load));
    } finally {loading = false;}
  }
  details.ontoggle = load;
  return details;
}
