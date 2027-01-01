"use strict";
// 依頼の記録と月ごとの数字（#669）: 相談中の人は患者に入らず、依頼の別表で受け入れの経過をたどる。

const REFERRAL_STAGE_LABELS = {consultation: "相談", preparation: "訪問前の調整", started: "開始", declined: "見送り"};
const DECLINE_REASON_LABELS = {out_of_scope: "対象外", other_office: "ほかの事業所へ", capacity: "受け入れ不能",
  withdrawn: "依頼の取り下げ", other: "その他"};

async function showReferralsOffice() {
  shell.heading("依頼の記録と数字");
  const current = hcTurn();
  const body = el("div");
  hcMain(officePage("referrals", body));

  async function load() {
    body.replaceChildren(el("p", "読み込んでいます…", "hc-quiet is-loading", {role: "status"}));
    const data = await api("hc/referrals", {}, {signal: current.signal}).catch(() => null);
    if (!hc.page?.contains(body)) return;
    if (!data || !Array.isArray(data.items)) {
      body.replaceChildren(readProblem("依頼の記録を読み込めませんでした。", null, load));
      return;
    }
    draw(data);
  }

  function referralLine(item) {
    const where = item.source_org ? `${item.source_org}から` : "依頼元 未入力";
    const lines = [el("p", `${item.name}　${where} ・ 依頼日 ${item.referral_date}`, "hc-quiet"),
      el("p", `段: ${REFERRAL_STAGE_LABELS[item.stage] || item.stage}`
        + (item.decline_reason ? `（${DECLINE_REASON_LABELS[item.decline_reason] || item.decline_reason}）` : ""), "hc-quiet")];
    const actions = el("div", null, "schedule-buttons");
    const move = async (toStage, extra = {}) => {
      const answer = await hcPost("referral.transition", {id: item.referral_id, to_stage: toStage,
        on_date: extra.on_date || new Date().toISOString().slice(0, 10), expected_version: item.version, ...extra});
      if (answer?.record) load();
    };
    if (item.stage === "consultation") {
      const prep = el("button", "訪問前の調整へ", "text-button", {type: "button"});
      prep.onclick = () => move("preparation");
      actions.append(prep);
    }
    if (item.stage === "consultation" || item.stage === "preparation") {
      const chooser = el("select", null, null, {"aria-label": "見送りの理由"},
        new Option("見送りの理由…", ""), ...Object.entries(DECLINE_REASON_LABELS).map(([value, label]) => new Option(label, value)));
      const decline = el("button", "見送りにする", "text-button", {type: "button", disabled: true});
      chooser.onchange = () => {decline.disabled = !chooser.value;};
      decline.onclick = () => {if (chooser.value) move("declined", {decline_reason: chooser.value});};
      actions.append(chooser, decline);
    }
    if (item.stage === "started" && item.patient_id) {
      const handoff = el("div", null, "referral-handoff");
      handoff.append(el("p", "確認済みの条件を読み込んでいます…", "hc-quiet"));
      api("hc/referral-handoff", {referral: String(item.referral_id)}).then(data => {
        if (!handoff.isConnected || !data?.items) return;
        const rows = Object.values(data.items).map(one => el("p", `${one.label}: ${one.value}（依頼 ${one.referral_date}）`, "hc-quiet"));
        for (const clash of data.contradictions || []) {
          rows.unshift(el("p", `連絡の条件が患者の記録（${clash.patient_value}）と異なります。どちらにするか確かめてください。`, "state-note"));
        }
        handoff.replaceChildren(...(rows.length ? rows : [el("p", "引き継ぐ確認済みの条件はありません。", "hc-quiet")]));
      }).catch(() => {});
      lines.push(el("details", null, "referral-handoff-fold", el("summary", "初回予定に引き継ぐ確認済みの条件"), handoff));
    }
    if (actions.children.length) lines.push(actions);
    return card("依頼", lines);
  }

  function draw(data) {
    const parts = [el("p", "相談の段階では患者の一覧に入りません。開始するとき、患者を明示して結びます。"
      + "見送りの記録は再依頼の照合のために残ります。", "hc-quiet")];
    const open = data.items.filter(item => item.stage === "consultation" || item.stage === "preparation");
    const done = data.items.filter(item => item.stage === "started" || item.stage === "declined");
    if (!data.items.length) parts.push(el("p", "まだ依頼の記録はありません。", "state-note"));
    for (const item of open) parts.push(referralLine(item));
    if (done.length) {
      const folded = el("details", null, "referral-past", el("summary", `開始・見送りの記録（${done.length}件）`));
      for (const item of done) folded.append(referralLine(item));
      parts.push(folded);
    }
    // 新しい依頼の記録
    const form = el("form", null, "round-fields");
    const nameField = field(["name", "名前", "text"], "", "referral-name");
    const orgField = field(["source_org", "依頼元", "text"], "", "referral-org");
    const dateField = field(["referral_date", "依頼の日", "date"], new Date().toISOString().slice(0, 10), "referral-date");
    const add = el("button", "依頼を記録", "button", {type: "submit"});
    form.append(nameField, orgField, dateField, add);
    form.onsubmit = async event => {
      event.preventDefault();
      const values = formValues(form, [["name", "名前", "text"], ["source_org", "依頼元", "text"],
        ["referral_date", "依頼の日", "date"]]);
      if (!values.name?.trim()) return;
      const answer = await hcPost("referral.create", {values: {...values, name: values.name.trim()}});
      if (answer?.record) {form.reset?.(); load();}
    };
    parts.push(card("依頼の記録", [form]));
    // 月ごとの数字
    parts.push(monthlyNumbers());
    body.replaceChildren(...parts);
  }

  function monthlyNumbers() {
    const box = el("section", null, "office-monthly");
    const now = new Date();
    const start = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    api("hc/office-monthly", {start, end: start}, {signal: current.signal}).then(data => {
      if (!hc.page?.contains(body) || !data?.months?.length) return;
      const month = data.months[0];
      const lines = [el("h4", `${month.month} の数字`),
        el("p", `新規 ${month.new_patients}人 ・ 終了 ${month.ended_patients}人 ・ 活動中 ${month.active_patients}人`, "hc-quiet"),
        el("p", `訪問 ${month.visits_done}件（個人宅 ${month.visits_home} ・ 施設 ${month.visits_facility}）`, "hc-quiet"),
        el("p", `依頼 ${month.referrals_received}件 ・ 開始 ${month.started}件`
          + (month.days_to_start.median != null ? ` ・ 開始までの日数の中央 ${month.days_to_start.median}日` : ""), "hc-quiet")];
      const sources = Object.entries(month.referrals_by_source || {});
      if (sources.length) lines.push(el("p", sources.map(([org, n]) => `${org || "未入力"} ${n}件`).join(" ・ "), "hc-quiet"));
      if (data.missing_source) lines.push(el("p", `依頼に結ばれていない既存の患者が ${data.missing_source}人います（未入力）。`, "hc-quiet"));
      lines.push(el("p", `${data.basis}です。職員ごとの数字は出しません。`, "hc-quiet"));
      box.replaceChildren(...lines);
    }).catch(() => {});
    return card("月ごとの数字", [box]);
  }

  await load();
}

officeScreens.register("referrals", {
  label: "依頼と数字", order: 49,
  show: () => showReferralsOffice(),
});
