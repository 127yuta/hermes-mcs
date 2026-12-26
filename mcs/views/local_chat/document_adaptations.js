"use strict";
// Proposed ways of writing documents, gathered from how staff corrected the drafts (#1113). Counts only: the server
// sends no document text and no patient. An approval is a record of the decision and changes no document.
const ADAPTATION_STATES = {approved: ["承認済み", "done"], dismissed: ["見送り", "muted"]};

function documentAdaptationsCard(current, isAdmin) {
  const body = el("div", null, "hc-section-body");
  const box = card("文書の表し方の候補", [
    el("p", "確定時の直し方から集めた候補です。承認しても、文書の作り方はまだ変わりません。", "hc-quiet"), body], {wide: true});
  // Shown once the office has a document with a declared way of writing, or when that cannot be read.
  box.hidden = true;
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
    if (typeof page?.available !== "boolean" || !Array.isArray(page.items)) {
      box.hidden = false;
      body.replaceChildren(readProblem("文書の表し方の候補を読み込めませんでした。", null, load));
      return;
    }
    box.hidden = !page.available;
    if (page.available) draw(page);
  }

  function draw({items, collecting}) {
    const list = el("ul", null, "staff-assignments-list");
    for (const item of items) list.append(proposalRow(item));
    body.replaceChildren(items.length ? list : el("p", "候補はありません。", "hc-quiet"));
    if (!hc.resident) body.append(el("p", "候補を集める・決める操作は、職員認証付きのまちそいで行います。", "state-note"));
    else if (collecting) body.append(collector());
    else body.append(el("p", "候補を集めるには、共通設定の「文書の表し方の候補を集める」を有効にします。", "state-note"));
  }

  function collector() {
    const result = el("p", "", "state-note", {role: "status", tabIndex: -1});
    const start = el("button", "候補を集める", "button", {type: "button"});
    start.onclick = async () => {
      start.disabled = true;
      result.textContent = "集めています…";
      try {
        const {created} = await hcPost("document-adaptation.collect", {},
          {quiet: true, verify: data => Number.isInteger(data?.created)});
        if (!current()) return;
        showNotice(created ? `候補を${created}件追加しました。` : "新しい候補はありません。", "done");
        await load();
      } catch (error) {
        if (!current()) return;
        result.textContent = error.message;
        start.disabled = false;
        result.focus();
      }
    };
    return el("div", null, "hc-actions", start, result);
  }

  function proposalRow(item) {
    const name = `${item.scope_label}　${item.document_label}　${item.label}: ${item.value_label}`;
    const text = el("div", null, "", el("span", name),
      el("p", `標準は${item.default_label}　患者${item.patient_count}人・修正${item.evidence_count}件` +
        (item.status === "proposed" ? `　期限 ${postTime(item.expires_at)}` : ""), "hc-quiet"));
    const row = el("li", null, "", text);
    if (item.status !== "proposed") {
      const [label, tone] = ADAPTATION_STATES[item.status] || ["状態を確認できません", "warn"];
      row.append(chip(label, tone));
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
          description: status === "approved" ? "承認を記録します。文書の作り方はまだ変わりません。" : "同じ候補は90日間出ません。",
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
