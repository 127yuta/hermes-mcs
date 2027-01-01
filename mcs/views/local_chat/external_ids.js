"use strict";
// 外のシステムの患者番号の照合（#634）: 保留の記録と候補を並べ、人が1件ずつ確定する。
// 候補は選んだ状態で出さない。強い一致でも自動では結ばない。

function externalGradeText(grade) {
  return {strong: "氏名・かな・生年月日が一致", medium: "氏名と一部が一致", weak: "氏名だけが一致"}[grade] || grade;
}

async function showExternalIdsOffice() {
  shell.heading("外部番号の照合");
  const admin = hc.resident ? hc.staffAdmin === true : staffCanManage();
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("external-ids", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/external-intakes", {all: "1"}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("外部番号の照合を読み込めませんでした。", null, load));
      return;
    }
    draw(data.items);
  }

  function draw(items) {
    const open = items.filter(one => one.state === "open");
    const parts = [el("p", "外のシステムから届いた患者番号の記録です。結ぶのは人が確かめたときだけで、"
      + "一致する候補があっても自動では結びません。", "hc-quiet")];
    if (!open.length) {
      parts.push(el("p", "照合を待っている記録はありません。", "state-note"));
    } else {
      parts.push(el("p", `${open.length}件の記録が照合を待っています。`, "state-note"));
      for (const item of open) parts.push(intakeCard(item));
    }
    body.replaceChildren(...parts);
  }

  function intakeCard(item) {
    const lines = [el("h4", `${item.external_number}（${item.source}）`)];
    const clues = [item.name || "氏名なし"];
    if (item.kana) clues.push(item.kana);
    if (item.birth_date) clues.push(`生年月日 ${item.birth_date}`);
    lines.push(el("p", clues.join(" ・ "), "hc-quiet"));
    if (!admin) {
      lines.push(el("p", "照合できるのは管理者です。", "hc-quiet"));
      return card("保留の記録", lines);
    }
    if (!item.candidates.length) {
      lines.push(el("p", "台帳に一致する患者がいません。患者の登録から新しく作ってください。", "state-note"));
    } else {
      if (item.candidates.length > 1) {
        lines.push(el("p", "候補が複数あります。確かめるまでどれも選ばれていません。", "state-note"));
      }
      const list = el("ul", null, "candidate-list");
      for (const cand of item.candidates) {
        const confirming = recordActions("番号を結ぶ", () => load());
        const pick = el("button", "この患者に結ぶ", "button", {type: "button"});
        pick.onclick = () => confirming.submit({
          op: "external-id.confirm",
          body: {intake_id: item.intake_id, patient_id: cand.patient_id, expected_version: item.version},
          review: {title: "この番号を患者に結びますか", fields: [
            ["番号", `${item.external_number}（${item.source}）`],
            ["患者", `${cand.name}${cand.birth_date ? ` ・ ${cand.birth_date}` : ""}`],
            ["一致", externalGradeText(cand.grade)]],
            description: "結ぶとこの番号の記録はこの患者のものとして扱います。間違いに気づいたときは外せますが、"
              + "いったん反映された記録は自動では動きません。", accept: "結ぶ"},
          saved: "番号を結びました。"});
        confirming.controls.append(pick);
        list.append(el("li", null, "",
          el("span", `${cand.name}${cand.kana ? `（${cand.kana}）` : ""}${cand.birth_date ? ` ・ ${cand.birth_date}` : ""}`),
          el("span", ` ${externalGradeText(cand.grade)}`, "hc-quiet"),
          confirming.box));
      }
      lines.push(list);
    }
    const dismissing = recordActions("対象外にする", () => load());
    const dismiss = el("button", "対象外にする", "button", {type: "button"});
    dismiss.onclick = () => dismissing.submit({
      op: "external-intake.dismiss",
      body: {intake_id: item.intake_id, expected_version: item.version},
      review: {title: "この記録を対象外にしますか", fields: [["番号", `${item.external_number}（${item.source}）`]],
        description: "患者には結びません。記録は残り、患者が自動で作られることはありません。", accept: "対象外にする"},
      saved: "対象外にしました。"});
    dismissing.controls.append(dismiss);
    lines.push(dismissing.box);
    return card("保留の記録", lines);
  }

  await load();
}

officeScreens.register("external-ids", {
  label: "外部番号の照合", order: 47,
  show: () => showExternalIdsOffice(),
  available: () => hc.enabled});
