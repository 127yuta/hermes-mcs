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
      view.append(el("p", item.label, item.level === "confirm" ? "hc-caution" : "hc-quiet"));
    }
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
