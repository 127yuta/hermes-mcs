"use strict";
const LIFE_ORDER = {waking: "起床", breakfast: "朝食", lunch: "昼食", daycare: "通所", dinner: "夕食",
  bedtime: "就寝", other: "その他", prn: "頓用", unknown: "定時予定に置けない薬"};
function lifeOrderBasis(patient, row, original, reload) {
  const label = ["処方 " + row.prescription_id, "第" + row.prescription_version + "版", row.position + "行目",
    row.issued_on, row.institution].filter(Boolean).join(" ・ ");
  return pharmacyEvidence(label, async () => {
    const {items} = await original("hc/pharmacy/prescriptions", {id: row.prescription_id});
    const rx = items?.[0];
    return rx?.patient_id === patient && rx.prescription_id === row.prescription_id &&
      rx.version === row.prescription_version && !rx.voided_at ? rxSummary(rx) : null;
  }, reload);
}
function lifeOrder(row, patient, original, reload) {
  return el("div", null, "hc-section-body", el("strong", row.drug_name),
    row.drug_code ? el("span", "薬品コード " + row.drug_code, "hc-quiet") : null,
    row.reason ? el("p", row.reason, "state-note") : null,
    el("p", [row.usage, rxDose(row) || "量未確認"].filter(Boolean).join(" ・ ")),
    el("p", (row.start || "開始日不明") + " 〜 " + (row.end || "終了日不明"), "hc-quiet"),
    lifeOrderBasis(patient, row, original, reload));
}
function lifeScene(data, scene, original, reload) {
  const place = el("div", null, "hc-section-body", el("strong", "生活と分担"));
  const orders = el("div", null, "hc-section-body", el("strong", scene === "unknown" || scene === "prn" ? "処方" : "処方上の予定"));
  const rules = data.rules.filter(r => r.scene === scene), rows = data.items.filter(r => r.scene === scene);
  if (!rules.length) place.append(el("p", "時刻・担当未確認", "hc-quiet"));
  for (const rule of rules) {
    place.append(el("p", lifeTitle(rule)), lifeBasis(rule));
    if (rule.unconfirmed) place.append(el("p", "時刻・担当を確認してください。", "state-note"));
  }
  for (const change of data.exceptions.filter(c => c.scene === scene)) place.append(lifeChangeBasis(change));
  if (!rows.length) orders.append(el("p", "対応する処方を確認できません。", "hc-quiet"));
  for (const row of rows) orders.append(lifeOrder(row, data.patient_id, original, reload));
  return el("section", null, "hc-section-body", el("h4", LIFE_ORDER[scene]), el("div", null, "period-fields", place, orders));
}
function pharmacyLifeTimeline(patient, current, options = {}) {
  let day = options.day, scene = "";
  return pharmacyReadPanel(patient, "生活と服薬", async (reload, valid, summary, original) => {
    const data = await original("hc/pharmacy/life-timeline", day ? {day} : {});
    if (data.patient_id !== patient || day && data.day !== day || data.items.some(r => r.day !== data.day)) throw new Error();
    day = data.day;
    const list = el("div", null, "previsit-lines");
    const pick = field(["scene", "場面", "select", {"": "すべての場面", ...LIFE_ORDER}], scene, "timeline");
    const input = pick.querySelector("select"), body = el("div", null, "previsit-lines");
    const move = value => {day = value; summary.focus(); reload();};
    const show = () => {
      const scenes = scene ? [scene] : Object.keys(LIFE_ORDER).filter(key =>
        [data.items, data.rules, data.exceptions].some(rows => rows.some(row => row.scene === key)));
      body.replaceChildren(...scenes.map(key => lifeScene(data, key, original, reload)));
      if (!scenes.length) body.append(el("p", "この日に対応する分担・処方は見つかりません。", "hc-quiet"));
    };
    input.onchange = () => {
      if (!valid() || hasEditors(list)) {input.value = scene; return;}
      scene = input.value;
      show();
    };
    show();
    list.append(lifeDayControl(day, move, () => hasEditors(list)), pick, body);
    return list;
  }, {current, className: "hc-details"});
}
