"use strict";
const LIFE_SCENES = {breakfast: "朝食", lunch: "昼食", dinner: "夕食", bedtime: "就寝", waking: "起床", daycare: "通所", other: "その他"};
const LIFE_ROLES = {prepare: "準備", carry: "持参", remind: "声かけ", assist: "介助", check: "確認", unknown: "役割不明", none: "支援なし"};
const LIFE_BANDS = {unknown: "時刻不明", irregular: "不定", morning: "朝", noon: "昼", evening: "夕", night: "夜", clock: "時刻を指定"};
const lifeRange = rule => rule.starts_on === rule.ends_on ? rule.starts_on : rule.starts_on + " 〜 " + (rule.ends_on || "終了日なし");
function lifeTitle(row) {
  const who = row.supporter || (row.role === "none" ? "" : "担当未確認");
  return [LIFE_SCENES[row.scene], row.at_time || LIFE_BANDS[row.time_band], row.place, LIFE_ROLES[row.role], who].filter(Boolean).join(" ・ ");
}
function lifeBasis(row) {
  const days = row.weekdays.map(d => WEEKDAY_LABELS[d]).join("・");
  return el("details", null, "hc-details", el("summary", "分担の根拠 ・ 第" + row.version + "版"),
    kv([["期間", lifeRange(row)], ["曜日", days], ["出所", row.source],
      ["聞き取り", row.fact?.quote], ["外部予定", row.external_id ? "予定 " + row.external_id + " ・ 第" + row.external_version + "版" : ""],
      ["記録者", row.actor_name]].filter(([, value]) => value)),
    row.stale ? el("p", "元の記録が変わりました。今の分担を確認してください。", "state-note") : null);
}
function lifeFactField(data) {
  const facts = {"": "紐付けなし"};
  for (const f of data.facts) facts[f.fact_id + ":" + f.version] = [f.observed_on, f.quote].filter(Boolean).join(" ・ ");
  return ["fact", "聞き取った言葉", "select", facts];
}
function lifeReference(value, name) {
  const [id, version] = value ? value.split(":").map(Number) : [null, null];
  return {[name + "_id"]: id, [name + "_version"]: version};
}
function lifeEditor(data, valid, reload, row = null, close = false) {
  const patient = data.patient_id, label = close ? "期間を閉じる" : row ? "分担を訂正" : "分担を追加";
  return rxPaperAction(label, () => {
    const people = {unknown: "担当未確認", none: "支援なし"}, external = {"": "予定と連動しない"};
    const personKey = r => r.supporter_kind + (r.supporter_id ? ":" + r.supporter_id : "");
    for (const person of data.supporters) people[personKey(person)] = person.supporter;
    for (const r of data.external) external[r.external_id + ":" + r.version] = [
      ({daycare: "通所", helper: "ヘルパー", nursing: "訪問看護", house_call: "往診"})[r.kind] || "外部予定",
      r.start_date, r.start_time, r.weekday == null ? "" : WEEKDAY_LABELS[r.weekday] + "曜", "予定 " + r.external_id].filter(Boolean).join(" ・ ");
    const end = ["ends_on", close ? "終了日（必須）" : "終了日（当日まで）", "date"];
    const spec = close ? [end] : [["starts_on", "開始日（必須）", "date"], end,
      ["weekdays", "曜日（1日だけなら開始日と終了日を同じ日に）", "weekdays"],
      ["external", "外部予定がある日だけ", "select", external], ["scene", "生活場面（必須）", "select", {"": "選択", ...LIFE_SCENES}],
      ["time_band", "時間帯", "select", LIFE_BANDS], ["at_time", "指定した時刻", "time"], ["place", "場所（必須）"],
      ["person", "担当", "select", people], ["role", "役割", "select", LIFE_ROLES],
      lifeFactField(data), ["source", "出所（聞き取り・予定を選ばない場合は必須）"]];
    const initial = row ? {...row, weekdays: row.weekdays.join(","), person: personKey(row),
      external: row.external_id ? row.external_id + ":" + row.external_version : "",
      fact: row.fact_id ? row.fact_id + ":" + row.fact_version : ""} :
      {starts_on: data.day, time_band: "unknown", role: "unknown", person: "unknown"};
    const guard = patientWriteGuard(patient);
    return rxPaperForm(label, "life-rule.save", spec, initial, reload, fields => {
      const {person, weekdays, external, fact, ...rest} = fields;
      const values = {patient_id: patient, ...rest};
      if (values.ends_on && values.ends_on < (values.starts_on || row?.starts_on)) return "終了日は開始日以降にしてください。";
      if (!close) {
        if (!weekdays && !external && values.starts_on !== values.ends_on) return "曜日か外部予定を選んでください。";
        if (!values.source.trim() && !fact && !external) return "出所を入力するか、聞き取りか外部予定を選んでください。";
        if (!person || (person === "none") !== (values.role === "none")) return "担当と役割の両方で支援の有無を確かめてください。";
        if ((values.time_band === "clock") !== Boolean(values.at_time)) return "時刻を入力する場合は時間帯で「時刻を指定」を選んでください。";
        Object.assign(values, lifeReference(fact, "fact"), lifeReference(external, "external"),
          data.supporters.find(r => personKey(r) === person) || {supporter_kind: person},
          {weekdays: weekdays ? weekdays.split(",").map(Number) : []});
      }
      const key = newRequestKey();
      if (!key) return "受付番号を作れません。画面を更新してからお試しください。";
      return {values, request_key: Date.now() + "-" + key, revision: data.revision,
        supersedes: row?.rule_id || null, expected_version: row?.version || 0};
    }, [rxPatient(patient), ...(row ? [["変更前", lifeTitle(row)]] : [])], {
      draft: [patient, data.revision, data.day, row?.rule_id || 0, row?.version || 0, close],
      inline: {current: () => valid() && guard() && canWriteNonclinical(), once: true,
        verify: record => record.rule_id > 0 && record.patient_id === patient, saved: reload}});
  });
}
function lifeDayControl(day, change, blocked) {
  const dayField = field(["selected_day", "表示日", "date"], day, "life");
  const input = dayField.querySelector("input"), note = el("p", "", "state-note", {role: "status"});
  function move(value) {
    if (!value || value === day) return;
    if (blocked()) {
      input.value = day;
      note.textContent = "入力中の内容を保存するか、入力欄を閉じてから日付を変えてください。";
      return;
    }
    change(value);
  }
  input.onchange = () => move(input.value);
  const step = (label, by) => el("button", label, "button", {type: "button", onclick: () => move(shiftDay(day, by))});
  return el("div", null, "hc-section-body", dayField, el("div", null, "relationship-form", step("前日", -1), step("翌日", 1)), note);
}
function pharmacyLife(patient, current) {
  let day, saved = false;
  return pharmacyReadPanel(patient, "曜日別の分担", async (reload, valid, summary, original) => {
    const data = await original("hc/pharmacy/life-support", day ? {day} : {});
    if (data.patient_id !== patient || day && day !== data.day || data.rules.some(r => r.patient_id !== patient)) throw new Error();
    day = data.day;
    const list = el("div", null, "previsit-lines");
    const move = value => {day = value; summary.focus(); reload();};
    const refresh = () => {saved = true; summary.focus(); return reload();};
    list.append(lifeDayControl(day, move, () => hasEditors(list)));
    if (saved) {list.prepend(el("p", "分担を保存しました。", "state-note", {role: "status"})); saved = false;}
    if (!data.items.length) list.append(el("p", "この日の分担は登録されていません。", "hc-quiet"));
    const editable = hc.actor && canWriteNonclinical();
    for (const r of data.items) {
      const row = el("div", null, "hc-section-body", el("strong", lifeTitle(r)), lifeBasis(r));
      list.append(row);
    }
    if (editable) list.append(lifeEditor(data, valid, refresh));
    const rules = el("details", null, "hc-details", el("summary", "すべての期間と訂正履歴"));
    for (const r of data.rules) {
      const section = el("div", null, "hc-section-body", el("p", (r.current ? "" : "訂正前 ・ ") + lifeRange(r)),
        el("strong", lifeTitle(r)), lifeBasis(r));
      if (editable && r.current) section.append(lifeEditor(data, valid, refresh, r), lifeEditor(data, valid, refresh, r, true));
      rules.append(section);
    }
    if (data.rules.length) list.append(rules);
    list.append(el("button", "生活・訪問に戻る", "text-button", {type: "button", onclick: () => {
      summary.parentNode.open = false;
    }}));
    return list;
  }, {current, className: "hc-details"});
}
