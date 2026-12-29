"use strict";
// Proposed ways of writing documents, gathered from how staff corrected the drafts (#1113), and the rules made from the
// approved ones (#1114). Counts only: the server sends no document text and no patient. An approval changes no
// document; applying it is a separate operation.
const ADAPTATION_STATES = {approved: ["承認済み", "done"], dismissed: ["見送り", "muted"]};
const ADAPTATION_RULE_STATES = {applied: ["適用中", "done"], conflict: ["競合", "warn"], stopped: ["停止", "muted"],
  expired: ["期限切れ", "muted"], unavailable: ["今は使えない", "muted"]};

function documentAdaptationsCard(current, isAdmin) {
  const body = el("div", null, "hc-section-body");
  const box = card("文書の表し方", [
    el("p", "確定時の直し方から候補を集めます。承認した候補は、適用すると次に作る下書きから使います。", "hc-quiet"), body], {wide: true});
  // Shown once the office has a document with a declared way of writing, or when that cannot be read.
  box.hidden = true;
  const collected = el("p", "", "state-note", {role: "status", tabIndex: -1});
  let turn = 0;

  async function load() {
    const seq = ++turn;
    // The rows are replaced: a reader inside them continues at the card's heading. A button disabled while its
    // write was sent has already dropped the focus to the page.
    if (box.isConnected && (body.contains(document.activeElement) || document.activeElement === document.body)) {
      const heading = box.querySelector("h3");
      heading.tabIndex = -1; heading.focus({preventScroll: true});
    }
    let page = null;
    try {
      page = await api("hc/document-adaptations", {actor: hc.actor});
    } catch {}
    if (seq !== turn || !current()) return;
    if (typeof page?.available !== "boolean" || !Array.isArray(page.items) || !Array.isArray(page.rules)) {
      box.hidden = false;
      body.replaceChildren(readProblem("文書の表し方を読み込めませんでした。", null, load));
      return;
    }
    box.hidden = !page.available;
    if (page.available) draw(page);
  }

  function draw({items, collecting, rules, applying}) {
    const list = el("ul", null, "staff-assignments-list adaptation-list");
    for (const item of items) list.append(proposalRow(item, applying));
    body.replaceChildren();
    if (rules.length) {
      const applied = el("ul", null, "staff-assignments-list adaptation-list");
      for (const rule of rules) applied.append(ruleRow(rule, applying));
      body.append(el("h4", "適用の状態"), applied, el("h4", "候補"));
    }
    if (!applying && (rules.length || items.some(item => item.status === "approved"))) {
      body.prepend(el("p", "いまは標準の表し方で作っています。使うには、共通設定の「承認した表し方を文書に使う」を有効にします。", "state-note"));
    }
    body.append(items.length ? list : el("p", "候補はありません。", "hc-quiet"));
    if (!hc.resident) body.append(el("p", "候補を集める・決める操作は、職員認証付きのまちそいで行います。", "state-note"));
    else if (collecting) body.append(collector());
    else body.append(el("p", "候補を集めるには、共通設定の「文書の表し方の候補を集める」を有効にします。", "state-note"));
  }

  function collector() {
    collected.textContent = "";
    const start = el("button", "候補を集める", "button", {type: "button"});
    start.onclick = async () => {
      // A native disabled button would drop the focus: it stays focusable and refuses a second press.
      if (start.getAttribute("aria-disabled") === "true") return;
      start.setAttribute("aria-disabled", "true");
      start.focus({preventScroll: true});
      collected.textContent = "集めています…";
      try {
        const {created} = await hcPost("document-adaptation.collect", {},
          {quiet: true, verify: data => Number.isInteger(data?.created)});
        if (!current()) return;
        const text = created ? `候補を${created}件追加しました。` : "新しい候補はありません。";
        showNotice(text, "done");
        await load();
        collected.textContent = text;
      } catch (error) {
        if (!current()) return;
        collected.textContent = error.message;
        start.removeAttribute("aria-disabled");
        if ([start, document.body].includes(document.activeElement)) collected.focus();
      }
    };
    return el("div", null, "hc-actions adaptation-collect", start, collected);
  }

  // One operation on a rule or an approved proposal: a review with the reason, then the answer's own rule is checked.
  function ruleAction(actions, verb, name, {op, id, version, applied, fields, description, saved, primary = false}) {
    const button = el("button", verb, primary ? "button" : "text-button", {type: "button", "aria-label": `${verb}　${name}`});
    button.onclick = () => actions.submit({
      op, body: reason => ({id, expected_version: version, reason}),
      verify: result => result?.record?.rule_version === version + 1 && result.record.applied === applied,
      review: {title: `この表し方を${verb}`, fields, description,
        reason: {label: "理由（必須。患者の情報は書かない）", limit: 200}, accept: verb},
      saved,
    });
    return button;
  }

  function ruleRow(rule, applying) {
    const standard = rule.default_label ? `標準（${rule.default_label}）` : "標準";
    const value = rule.state === "stopped" ? standard : rule.value_label || "今は使えない値";
    const name = `${rule.scope_label}　${rule.document_label}　${rule.label}: ${value}`;
    const [label, tone] = ADAPTATION_RULE_STATES[rule.state] || ["状態を確認できません", "warn"];
    const unavailable = rule.state === "unavailable";
    const live = unavailable || ["applied", "conflict"].includes(rule.state);
    const text = el("div", null, "", el("span", name),
      el("p", `版 ${rule.rule_version}` + (rule.expires_at ? `　期限 ${postTime(rule.expires_at)}` : ""), "hc-quiet"));
    if (rule.state === "conflict") {
      text.append(el("p", "ほかの範囲と値が違うため、両方が当たる職員の文書は標準で作ります。どちらかを停止してください。", "hc-caution"));
    }
    if (unavailable) {
      text.append(el("p", "今は標準で作ります。期限までに使える状態へ戻ると、また適用されます。不要なら停止してください。", "hc-caution"));
    }
    const row = el("li", null, "", text, live && !unavailable && !applying ? chip("設定が無効", "muted") : chip(label, tone));
    const mayReturn = applying && rule.earlier_label;
    if (!hc.resident || !live && !mayReturn) return row;
    const actions = recordActions(`${name}の操作`, load);
    const fields = change => [["範囲", rule.scope_label], ["文書", rule.document_label], ["表し方", `${rule.label}: ${change}`]];
    const base = {id: rule.rule_id, version: rule.rule_version};
    if (live) {
      actions.controls.append(ruleAction(actions, "停止する", name, {...base, op: "document-adaptation.stop", applied: false,
        fields: fields(`${value} → ${standard}`),
        description: "この表し方で作った確定前の下書きは、作り直すまで確定できません。確定した文書は変わりません。",
        saved: "表し方を停止しました。"}));
    }
    if (mayReturn) {
      actions.controls.append(ruleAction(actions, "前の版へ戻す", name, {...base, op: "document-adaptation.rollback", applied: true,
        fields: fields(`${value} → ${rule.earlier_label}`),
        description: "次に作る下書きから90日間使います。確定した文書は変わりません。", saved: "前の版へ戻しました。"}));
    }
    row.append(actions.box);
    return row;
  }

  function proposalRow(item, applying) {
    const name = `${item.scope_label}　${item.document_label}　${item.label}: ${item.value_label}`;
    const text = el("div", null, "", el("span", name),
      el("p", `標準は${item.default_label}　患者${item.patient_count}人・修正${item.evidence_count}件` +
        (item.status === "proposed" ? `　期限 ${postTime(item.expires_at)}` : ""), "hc-quiet"));
    const row = el("li", null, "", text);
    if (item.status !== "proposed") {
      const [label, tone] = ADAPTATION_STATES[item.status] || ["状態を確認できません", "warn"];
      if (item.conflict) {
        text.append(el("p", "同じ範囲に、違う値の承認があります。適用できるのは1つだけです。", "hc-caution"));
      }
      row.append(chip(label, tone));
      if (item.status !== "approved" || !item.applicable || !applying || !hc.resident) return row;
      const actions = recordActions(`${name}の操作`, load);
      actions.controls.append(ruleAction(actions, "適用する", name, {op: "document-adaptation.apply", id: item.proposal_id,
        version: item.rule_version, applied: true, primary: true,
        fields: [["範囲", item.scope_label], ["文書", item.document_label],
          ["表し方", `${item.label}: ${item.default_label} → ${item.value_label}`]],
        description: "次に作る下書きから90日間使います。確定した文書は変わりません。", saved: "表し方を適用しました。"}));
      row.append(actions.box);
      return row;
    }
    if (!hc.resident) return row;
    const actions = recordActions(`${name}の操作`, load);
    const decide = (verb, status, op) => {
      const button = el("button", verb, status === "approved" ? "button" : "text-button",
        {type: "button", "aria-label": `${verb}　${name}`});
      button.onclick = () => actions.submit({
        op, body: reason => ({id: item.proposal_id, expected_version: item.version, reason}),
        verify: result => result?.record?.proposal_id === item.proposal_id && result.record.status === status,
        review: {title: `この候補を${verb}`, fields: [["範囲", item.scope_label], ["文書", item.document_label],
          ["表し方", `${item.label}: ${item.default_label} → ${item.value_label}`],
          ["根拠", `患者${item.patient_count}人・修正${item.evidence_count}件`]],
          description: status === "approved" ? "承認を記録します。文書に使うには、続けて「適用する」を押します。" : "同じ候補は90日間出ません。",
          reason: {label: "理由（必須。患者の情報は書かない）", limit: 200}, accept: verb},
        saved: status === "approved" ? "候補を承認しました。" : "候補を見送りました。",
      });
      return button;
    };
    actions.controls.append(decide("承認する", "approved", "document-adaptation.approve"),
      decide("見送る", "dismissed", "document-adaptation.dismiss"));
    row.append(actions.box);
    return row;
  }

  if (isAdmin && hc.actor && hc.officeWide) void load();
  return box;
}
