"use strict";
// These are references for manual selection, not proposed edits or medication instructions.
function problemCandidates(patient, problem, refresh, current, types, original) {
  let kind = "post", offset = 0;
  const panel = pharmacyReadPanel(patient, "課題に関連する候補と保留分", async (reload, active, summary) => {
    const owner = patientWriteGuard(patient);
    const valid = () => active() && current() && wishAccess();
    if (!valid()) return el("p", "ログインした薬剤師が確認できます。", "hc-quiet");
    const query = {problem: problem.problem_id, version: problem.version, kind, offset};
    const readCandidate = async values => {
      const data = await api("hc/pharmacy/problem-candidates", {patient, ...query, ...values});
      if (!valid()) throw new Error(WRITE_GUARD_MOVED);
      if (data.patient_id !== patient) throw Object.assign(new Error(), {code: "bad_scope"});
      if (data.problem_id !== problem.problem_id || data.problem_version !== problem.version)
        throw Object.assign(new Error(), {code: "version_conflict"});
      return data;
    };
    const data = await readCandidate({});
    const filter = field(["kind", "候補の種類", "select", types], kind, "problem-candidates");
    const select = filter.querySelector("select");
    const page = (next, start) => {
      select.value = kind;
      return leaveEditors(panel, async () => {
        kind = next;
        offset = start;
        await reload();
        if (panel.open && validScope()) panel.querySelector("select")?.focus();
      }, {current: valid});
    };
    const validScope = () => current() && panel.isConnected;
    select.onchange = () => page(select.value, 0);
    const box = el("div", null, "care-reviews", filter);
    if (!["ok", "empty", "complete"].includes(data.state)) {
      box.append(el("p", data.items.length ? "取得できた候補だけを表示しています。" : "元の記録を取得できませんでした。", "state-note"));
    } else if (!data.items.length) box.append(el("p", "この範囲に未選択・保留の候補はありません。", "hc-quiet"));
    const labels = {adopt: "この課題に関連付ける", separate: "別件として候補から外す", hold: "保留にする"};
    for (const row of data.items) {
      const title = [row.held && "保留", row.day || "時点不明", row.label || types[kind],
        row.source.row_key && kind === "prescription" && "処方" + row.source.source_id + "・" + row.source.row_key + "行目"].filter(Boolean).join(" ・ ");
      const detail = el("details", null, "rx-record", el("summary", null, "hc-note", el("strong", title),
        el("p", row.excerpt || "原文で確認してください。", "hc-note")), el("p", row.reasons.join(" ・ "), "hc-quiet"));
      // Closing the original only cancels its rendering. The excerpt belongs to this page until
      // the page, operator or patient changes. A late denial still retires it and its decision.
      const ownsRow = () => owner() && current() && panel.isConnected && panel.contains(detail);
      const source = pharmacyReadPanel(patient, "原文を確認", async () => {
        try {
          const found = await readCandidate({key: row.key});
          if (!found.source || found.key !== row.key || found.source.kind !== kind ||
              found.source.source_id !== row.source.source_id || found.source.source_version !== row.source.source_version ||
              found.source.row_key !== row.source.row_key) throw Object.assign(new Error(), {code: "version_conflict"});
          return original(found.source, patient);
        } catch (error) {
          if (!reload.onDenied(error) && ownsRow() && (error.code === "version_conflict" || error.status === 409)) {
            summary.focus();
            detail.remove();
            if (!preserveEditors(box, reload, "課題に関連する候補")) await reload();
          }
          throw error;
        }
      }, {current: valid});
      detail.append(source);
      const options = {"": "選択してください", ...labels};
      if (row.held) delete options.hold;
      if (row.blocked) delete options.adopt;
      const update = Object.assign(record => {
        if (!ownsRow()) return;
        summary.focus();
        if (record) detail.remove();
        if (record?.decision === "adopt") return refresh(true);
        if (!preserveEditors(box, reload, "課題に関連する候補")) return reload();
      }, reload);
      let submitted;
      detail.append(clinicalReferenceForm(patient, {
        label: "判断を記録", op: "problem.decide", spec: [["decision", "この課題との関係（必須）", "select", options]],
        reload: update, valid: () => valid() && detail.isConnected,
        draftKey: [problem.problem_id, problem.version, row.key, row.version],
        verify: record => record.candidate_key === row.key && record.version === row.version + 1 &&
          record.problem_id === problem.problem_id && record.problem_version === problem.version && record.decision === submitted,
        prepare: ({decision}) => {
          if (!decision || !Object.hasOwn(options, decision)) return "この課題との関係を選んでください。";
          submitted = decision;
          return {body: {...query, expected_version: row.version, key: row.key, decision},
            review: [["課題", problem.title], ["根拠", title], ["内容", row.excerpt], ["判断", labels[decision]]]};
        }
      }));
      box.append(detail);
    }
    const button = (label, next) => el("button", label, "text-button", {type: "button", onclick: () => page(kind, next)});
    if (offset || data.more) box.append(el("div", null, "card-actions", offset ? button("前の候補", Math.max(0, offset - 25)) : null,
      data.more ? button("次の候補", offset + 25) : null));
    return box;
  }, {current, className: "care-history"});
  // A confirmed adoption advances the problem version. On an uncertain write, read the current
  // problem without reporting success when even the list can no longer be read at the old version.
  panel.onReferenceInvalid = error => {
    if (!pharmacyReferenceDenied(error) && error.code === "version_conflict") return refresh(false);
  };
  return panel;
}
