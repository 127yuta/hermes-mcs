"use strict";
// A round is explicitly grouped by a pharmacist. An entry author need not have taken part.
const ROUND_STATES = {done: "実施", partial: "部分実施", unused: "未実施", proposal: "提案のみ", cancelled: "取消"};
const ROUND_CLOSURES = {hospital: "入院", transfer: "引継ぎ", finished: "確認を終了", other: "その他"};
const roundStaff = ids => ids.map(id => staffLabel(id)).join("、");

function roundEditor(data, old, reload, valid) {
  const isRecord = Boolean(data.record_id != null && data.inquiry_id == null);
  const label = old ? "介入回を更新" : "介入回を記録";
  const defaults = {...old, effective_on: "", reason: ""};
  const states = {"": "選択してください", ...ROUND_STATES};
  if (!old) delete states.cancelled;
  if (isRecord) delete states.proposal;
  if (old?.use_ids.length) {delete states.proposal; delete states.unused;}
  const spec = [["purpose", "介入の目的（必須）", "textarea"], ["state", "実施範囲（必須）", "select", states],
    ["effective_on", old ? "変更日（必須）" : "この判断の適用日（必須）", "date"]];
  const choices = {};
  function group(ids, prefix, rows) {
    choices[ids] = rows;
    for (const [id, text] of rows) {
      spec.push([prefix + id, text, "checkbox"]);
      defaults[prefix + id] = !!old?.[ids].includes(id);
    }
  }
  group("performers", "by_", hc.staff.filter(s => s.active && s.qualifications?.includes("pharmacy.pharmacist"))
    .map(s => [s.staff_id, "実施者　" + staffLabel(s.staff_id)]));
  const taken = new Set(data.items.filter(r => !r.replaced_by && r !== old).flatMap(r => r.use_ids));
  group("use_ids", "use_", data.uses.filter(u => !taken.has(u.outcome_id)).map(u => [u.outcome_id, "対象　" + goalUseLabel(u)]));
  group("excluded_assessments", "exclude_", data.assessments.filter(a => old?.use_ids.includes(a.use_id))
    .map(a => [a.outcome_id, "この回の集計から除外　使用" + a.use_id + "・" + a.observed_at.replace("T", " ") + "　" + a.item]));
  spec.push(["review_on", "次の確認日", "date"], ["closed_on", "追跡終了日", "date"],
    ["closure", "追跡終了の理由", "select", {"": "追跡中", ...ROUND_CLOSURES}]);
  if (old) spec.push(["reason", "変更・取消の理由（必須）", "textarea"]);
  return clinicalReferenceForm(data.patient_id, {op: "round.record", label, spec, defaults, reload, valid,
    draftKey: isRecord ? ["record", data.record_id, data.record_version, data.history_version, data.revision, old?.round_id] :
      [data.inquiry_id, data.inquiry_version, data.history_version, data.revision, old?.round_id],
    verify: r => (isRecord ? r.record_id === data.record_id && r.record_version === data.record_version :
      r.inquiry_id === data.inquiry_id && r.inquiry_version === data.inquiry_version) &&
      r.version === (old?.version || 0) + 1 && Number.isSafeInteger(r.round_id),
    prepare: values => {
      function take(key, prefix) {
        values[key] = choices[key].filter(([id]) => values[prefix + id]).map(([id]) => id);
        for (const [id] of choices[key]) delete values[prefix + id];
      }
      take("performers", "by_"); take("use_ids", "use_"); take("excluded_assessments", "exclude_");
      if (!values.performers.length) return "実施を担当した薬剤師を選んでください。";
      if (values.state === "cancelled") values.use_ids = old.use_ids;
      else if (["done", "partial"].includes(values.state) !== !!values.use_ids.length)
        return "実施・部分実施の場合だけ、直接確認した使用回を選んでください。";
      const uses = data.uses.filter(u => values.use_ids.includes(u.outcome_id));
      if (new Set(uses.map(u => u.observed_at.slice(0, 10))).size > 1) return "同じ実施日の使用回を選んでください。";
      if (!!values.closed_on !== !!values.closure) return "追跡終了日と理由を両方指定してください。";
      const anchor = isRecord ? {record: data.record_id, record_version: data.record_version} :
        {inquiry: data.inquiry_id, inquiry_version: data.inquiry_version};
      const body = {values, ...anchor,
        history_version: data.history_version, expected_version: data.revision, supersedes: old?.round_id ?? null};
      return {body, review: [["目的", values.purpose], ["実施範囲", states[values.state]], ["実施者", roundStaff(values.performers)],
        ["適用日", values.effective_on], ["対象", uses.map(goalUseLabel).join("、")],
        ["除外する評価", values.excluded_assessments.join("、")], ["次の確認日", values.review_on],
        ["追跡終了", [values.closed_on, ROUND_CLOSURES[values.closure]].filter(Boolean).join("　")], ["理由", values.reason]]};
    }});
}

function interventionRounds(row, current, refreshProposal = null) {
  const patient = row.patient_id, isRecord = Boolean(row.record_id != null && row.inquiry_id == null);
  return pharmacyReadPanel(patient, "介入回と実施者", async (reload, active) => {
    const valid = () => active() && current() && wishAccess();
    const query = isRecord ? {patient, record: row.record_id, record_version: row.record_version} :
      {patient, inquiry: row.inquiry_id, inquiry_version: row.inquiry_version};
    const data = await api("hc/pharmacy/intervention-rounds", query);
    const sameAnchor = isRecord ? data.record_id === row.record_id && data.record_version === row.record_version :
      data.inquiry_id === row.inquiry_id && data.inquiry_version === row.inquiry_version;
    if (!valid() || data.patient_id !== patient || !sameAnchor) throw new Error();
    if (data.history_version !== row.version || data.round_revision !== row.round_revision)
      throw Object.assign(new Error(), {code: "version_conflict"});
    const box = el("div", null, "care-reviews", el("p", "実施者を選び、同じ日に一緒に実施した薬を1回にまとめます。実施日は使用の記録から読み取ります。", "hc-quiet"));
    // A changed due date also changes whether the proposal belongs in the outer list.
    // A read-back has no receipt. The proposal is still known from the checked editor.
    const refresh = refreshProposal ? Object.assign(record => {
      if (valid()) return refreshProposal(record, isRecord ? row.record_id : row.inquiry_id);
    }, reload) : reload;
    const edit = old => rxPaperAction(old ? "介入回を更新" : "介入回を記録", () => roundEditor(data, old, refresh, valid));
    const history = el("details", null, "work-history", el("summary", "変更前の記録"));
    for (const r of data.items) {
      const entry = el("details", null, "work-history", el("summary", [r.implemented_on || "実施日なし",
        ROUND_STATES[r.state], r.purpose].join("　")), kv([["適用日", r.effective_on], ["実施者", roundStaff(r.performers)],
        ["使用記録", r.use_ids.join("、")], ["除外した評価", r.excluded_assessments.join("、")],
        ["次の確認日", r.review_on], ["追跡終了", r.closed_on], ["終了理由", ROUND_CLOSURES[r.closure]],
        ["変更理由", r.reason], ["記録者", staffLabel(r.actor)]]));
      if (r.replaced_by) history.append(entry);
      else {
        if (r.state !== "cancelled") entry.append(edit(r));
        box.append(entry);
      }
    }
    if (data.items.some(r => r.replaced_by)) box.append(history);
    box.append(edit(null));
    return box;
  }, {current});
}
