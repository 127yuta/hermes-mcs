"use strict";
// Candidate reads live only while this operator is looking at the same patient's chart.
function matchingPanel(patient, label, render) {
  return pharmacyReadPanel(patient, label, (reload, valid) => {
    const read = async params => {
      const result = await api("hc/pharmacy/matching", {patient, ...params});
      if (!valid() || result.patient_id !== patient) throw new Error("患者または表示範囲が変わりました。");
      return result;
    };
    return render(read, reload, valid);
  }, {loading: "MCSの投稿を確認しています…", failure: "投稿を確認できませんでした。"});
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

function inquiryPost(item) {
  return el("div", null, "", el("p", item.at.replace("T", " ") + "　" + item.by, "hc-quiet"),
    el("p", item.text, "post-body"));
}

function inquiryReplyEvidence(row) {
  return matchingPanel(row.patient_id, "回答の原文を確認", async read => {
    const data = await read({inquiry: row.inquiry_id, version: row.version, saved: "1"});
    if (data.inquiry_id !== row.inquiry_id || data.version !== row.version) throw new Error("照会が更新されました。");
    if (data.state === "manual") return el("p", "MCSの投稿に結んだ回答はありません。");
    if (data.state !== "ok") return el("p", "記録した回答と現在の投稿を照合できません。回答の根拠を確認してください。");
    return inquiryPost(data.item);
  });
}

function inquiryReplyPicker(row, reload, context, spec) {
  const patient = row.patient_id;
  const request = {inquiry: row.inquiry_id, version: row.version};
  const base = {id: row.inquiry_id, expected_version: row.version};
  return matchingPanel(patient, "MCSの返事を確認", async (read, refresh, current) => {
    if (!hc.resident || !hc.actor) return el("p", "投稿の照合には職員のサインインが必要です。回答は手入力できます。");
    const data = await read(request);
    if (data.inquiry_id !== row.inquiry_id || data.version !== row.version) throw new Error("照会が更新されました。");
    const result = el("div");
    if (data.state === "missing") return el("p", "本人の部屋または自事業所の投稿を確認できませんでした。");
    if (data.state === "changed") result.append(el("p", "元の投稿を照合できません。投稿を選び直してください。"));
    if (data.state === "partial") result.append(el("p", "未取得・未解析または表示範囲外の投稿があります。"));
    if (data.days >= 0) result.append(el("p", "伝えてから" + data.days + "日", "hc-quiet"));
    const choices = el("div", null, "", el("p", "実施日に自事業所から送った元の投稿を選んでください。"));
    for (const choice of data.choices) {
      if (choice.key === data.origin?.key) continue;
      const actions = recordActions("元の投稿を結ぶ", refresh);
      const button = el("button", "この投稿を結ぶ", "button", {type: "button"});
      button.onclick = () => actions.submit({op: "pharmacy/matching.link",
        body: {...base, patient_id: patient, selection: choice.selection},
        review: {title: "この投稿を提案・照会に結びますか？",
          fields: [...context, ["投稿日時", choice.at], ["投稿者", choice.by], ["原文", choice.text]], accept: "投稿を結ぶ"},
        verify: ({record}) => record?.patient_id === patient && record.inquiry_id === row.inquiry_id &&
          record.selection === choice.selection, onResult: refresh}, {guard: current});
      if (canWriteNonclinical()) actions.controls.append(button);
      choices.append(inquiryPost(choice), actions.box);
    }
    if (!data.origin) {
      if (!data.choices.length) result.append(el("p", "実施日の投稿を確認できませんでした。回答は手入力できます。"));
      else result.append(choices);
      return result;
    }
    result.append(el("strong", "元の投稿"), inquiryPost(data.origin));
    if (data.choices.length > 1) result.append(el("details", null, "hc-details", el("summary", "投稿を選び直す"), choices));
    if (!data.items.length && data.state === "ok") result.append(el("p", "MCSに返事の記載が見つかりません。"));
    for (const item of data.items) {
      const label = {receipt: "受け取りの記載あり", unknown: "返事の種類を確認できません", answer: "回答の候補"}[item.kind];
      result.append(el("strong", label), inquiryPost(item));
      if (item.kind !== "answer" || !canWriteNonclinical()) continue;
      result.append(rxPaperAction("回答欄に日時と根拠を入れる", async () => {
        const fresh = await read({...request, key: item.key});
        if (fresh.inquiry_id !== row.inquiry_id || fresh.item?.key !== item.key || fresh.item.kind !== "answer") {
          throw new Error("投稿が変わりました。画面を更新してください。");
        }
        const form = rxPaperForm("回答を記録", "inquiry.answer", spec,
          {answered_at: item.answered_at, answer_source: item.answer_source}, reload, values => {
            if (!current()) return WRITE_GUARD_MOVED;
            return {...base, ...values, reply_evidence: {patient_id: patient, key: item.key}};
          }, context, {guard: current});
        for (const name of ["answered_at", "answer_source"]) form.querySelector('[name="' + name + '"]').readOnly = true;
        return form;
      }));
    }
    return result;
  });
}
