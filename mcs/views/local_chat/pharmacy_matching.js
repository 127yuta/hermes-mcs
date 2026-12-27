"use strict";
// Candidate reads live only while this operator is looking at the same patient's chart.
function matchingPanel(patient, label, render) {
  const panel = el("details", null, "review-evidence actor-restricted", el("summary", label));
  panel.querySelector("summary").style.minHeight = "var(--control)";
  const body = el("div", null, "pharmacy-evidence");
  panel.append(body);
  let generation = 0;
  const clear = () => {generation++; body.replaceChildren();};
  panel.refreshActorRead = panel.refreshActor = () => {clear(); panel.open = false;};
  const load = async () => {
    if (hasEditors(panel)) return;
    clear();
    if (!panel.open) return;
    const turn = generation, scope = careScopeGuard(), selected = hc.patient;
    const current = () => turn === generation && panel.isConnected && panel.open && scope() &&
      selected === hc.patient && scopeAllowsPatient(patient);
    const read = async params => {
      const result = await api("hc/pharmacy/matching", {patient, ...params});
      if (!current() || result.patient_id !== patient) throw new Error("患者または表示範囲が変わりました。");
      return result;
    };
    body.append(el("p", "MCSの投稿を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const result = await render(read, load, current);
      if (current()) body.replaceChildren(result);
    } catch (error) {
      if (current()) body.replaceChildren(readProblem("投稿を確認できませんでした。", error, load));
    }
  };
  panel.ontoggle = load;
  return panel;
}

const MENTION_REASON = {
  not_listed: "台帳の処方に見当たらない薬の言及があります", stop: "中止の記載があります",
  surface: "規格・剤形の記載が異なります", dose: "用量の記載が異なります", route: "投与経路の記載が異なります",
  ambiguous: "照合できる処方が複数あります", no_reference: "照合する処方を特定できません",
  time_unknown: "変更日を特定できません", period_unknown: "変更時点の処方期間を確認できません", details_unknown: "変更内容を照合できません"
};
const MENTION_OUTCOMES = {ledger: "台帳が正しい", changed: "処方が変わった", other: "別の人・過去の話"};

function rxMentionReview(patient) {
  return matchingPanel(patient, "MCSの薬の記載と処方を照合", async (read, reload, current) => {
    const data = await read({});
    if (data.state === "missing") return el("p", "本人の部屋の投稿を取得できませんでした。");
    if (data.state === "no_prescription") return el("p", "照合できる処方の記録がありません。");
    const result = el("div", null, "", el("p", data.latest.issued_on + "の処方日から、各部屋の直近50投稿まで", "hc-quiet"));
    if (data.state === "partial") result.append(el("p", "未取得・未解析または表示範囲外の投稿があります。"));
    if (!data.items.length) result.append(el("p", "確認できた投稿には照合の候補が見つかりません。"));
    for (const item of data.items) {
      const title = [item.date, item.name, item.dose, item.reason !== "stop" && item.action, item.event_day && "変更日 " + item.event_day].filter(Boolean).join("　");
      result.append(el("strong", title), el("p", MENTION_REASON[item.reason] + (item.name_only ? "（名前だけで照合）" : "")));
      const evidence = pharmacyEvidence("投稿の原文", async () => {
        const {original, key} = await read({key: item.key});
        if (key !== item.key || original.project_id !== item.project_id || original.message_id !== item.post_id) return null;
        return el("div", null, "", el("p", [fmt(original.posted_at_ts), original.sender_name].join("　")),
          el("p", original.body_text, "post-body"));
      }, reload);
      evidence.querySelector("summary").style.minHeight = "var(--control)";
      result.append(evidence);
      const prescriptions = new Map();
      for (const line of item.matches) {
        result.append(el("p", ["処方", line.institution, line.name, line.dose].filter(Boolean).join("　")));
        if (line.start && line.end) result.append(el("p", line.start + "〜" + line.end, "hc-quiet"));
        prescriptions.set(line.prescription_id, line);
      }
      if (!prescriptions.size) prescriptions.set(data.latest.prescription_id, data.latest);
      for (const [id, row] of prescriptions) {
        const button = el("button", [row.issued_on, row.institution, "の処方を開く"].filter(Boolean).join(" "), "text-button", {type: "button"});
        button.onclick = async () => {
          button.disabled = true;
          try {
            const fresh = await read({});
            if (!fresh.items.some(entry => entry.key === item.key)) return reload();
            if (current()) pharmacyOpenRegister({patient, prescription: id}, "prescriptions");
          } catch {if (current()) reload();}
          finally {button.disabled = false;}
        };
        result.append(button);
      }
      if (item.decision) {
        result.append(el("p", "確認結果　" + MENTION_OUTCOMES[item.decision]));
        if (item.decision === "changed") result.append(el("button", "処方の入力へ", "button",
          {type: "button", onclick: () => {if (current()) pharmacyPatientOpen(patient, "prescriptions")();}}));
      } else if (canConfirmClinical() && rxProfession()) {
        const actions = recordActions("照合結果を記録", reload);
        const choice = field(["outcome", "確認結果", "select", {"": "選択してください", ...MENTION_OUTCOMES}], "", "rx-mention");
        const select = choice.querySelector("select");
        const save = el("button", "照合結果を記録", "button", {type: "button", disabled: true});
        select.onchange = () => {save.disabled = !select.value;};
        save.onclick = () => {
          const outcome = select.value;
          return actions.submit({op: "pharmacy/matching.review", body: {patient_id: patient, key: item.key, outcome},
            review: {title: "照合結果を記録しますか？", fields: [rxPatient(patient), ["投稿", title],
              ["確認結果", MENTION_OUTCOMES[outcome]]], accept: "照合結果を記録"},
            verify: ({record}) => record?.patient_id === patient && record.key === item.key && record.outcome === outcome,
            onResult: reload}, {guard: current});
        };
        actions.controls.append(choice, save);
        result.append(actions.box);
      }
    }
    return result;
  });
}
