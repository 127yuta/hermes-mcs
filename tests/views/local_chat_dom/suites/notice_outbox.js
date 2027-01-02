"use strict";
// 外への知らせと返信の確認（#942）: 結果不明の案内と送信前取消のDOM検査 — 完全合成。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, settle, content} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);

function harness() {
  const home = run("hc"), before = {...home};
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "hcMain"].map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, answers: {}, reviews: [], posts: []};
  Object.assign(home, {enabled: true, actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 管理者", active: true, admin: true}],
    meta: {qualifications: {}, roles: {}, visit_kinds: {}, modules: [], write_level: "clinical_confirm"}});
  sandbox.api = async route => {
    if (route === "hc/notice-drafts") return {items: h.answers.notices || []};
    if (route === "hc/reply-drafts") return {items: h.answers.replies || []};
    return {};
  };
  sandbox.hcPost = async (op, body) => { h.posts.push({op, body}); return {ok: true, record: {}}; };
  sandbox.reviewAction = async review => { h.reviews.push(review); return true; };
  h.restore = () => {
    host.remove();
    Object.keys(home).forEach(key => { if (!(key in before)) delete home[key]; });
    Object.assign(home, before);
    for (const [name, value] of Object.entries(saved)) sandbox[name] = value;
  };
  return h;
}

function rows() {
  return {
    notices: [
      {draft_id: 5, patient_id: 11, patient_name: "合成 花子", day: "2027-01-10",
        time_before: "10:00", time_after: "13:00", body: "13時ごろに変更になります。",
        project_id: 55, schedule_version: 3, state: "unsent"},
      {draft_id: 6, patient_id: 12, patient_name: "合成 太郎", day: "2027-01-10",
        time_before: "10:00", time_after: "15:00", body: "15時ごろに変更になります。",
        project_id: 56, schedule_version: 2, state: "approved"},
      {draft_id: 7, patient_id: 13, patient_name: "合成 咲子", day: "2027-01-11",
        time_before: "11:00", time_after: "14:00", body: "14時ごろに変更になります。",
        project_id: 57, schedule_version: 4, state: "unknown", result_note: "応答を確認できませんでした"},
    ],
    replies: [
      {reply_id: 8, patient_id: 11, patient_name: "合成 花子", parent_post: "post-1",
        body: "承知しました。", project_id: 55, parent_version: 2, state: "draft"},
      {reply_id: 9, patient_id: 12, patient_name: "合成 太郎", parent_post: "post-2",
        body: "確認して連絡します。", project_id: 56, parent_version: 1, state: "approved"},
    ],
  };
}

async function showOffice(h) {
  const data = rows();
  h.answers.notices = data.notices;
  h.answers.replies = data.replies;
  const shown = [];
  sandbox.hcMain = node => { h.home.page = node; shown.push(node); };
  sandbox.shell = sandbox.shell || {};
  sandbox.shell.heading = () => {};
  await run("showOutboxOffice")();
  await settle();
  return shown[0];
}

async function checkUnknownGuidanceAndNoResend() {
  const h = harness();
  try {
    const page = await showOffice(h);
    const text = content(page);
    assert.match(text, /送信はこの画面からは行わず、結果不明は自動で送り直しません/, "the page states the no-resend rule");
    assert.match(text, /結果が確定していません。自動では送り直しません。相手先で確かめてください/, "unknown says what a person does next");
    assert.match(text, /応答を確認できませんでした/, "the recorded failure reason is visible");
    const unknown = page.querySelectorAll(".outbox-row").find(row => content(row).includes("合成 咲子"));
    assert.equal(unknown.querySelectorAll("button").filter(node => /再送|取消/.test(node.textContent)).length, 0,
      "an unknown result offers neither resend nor cancel");
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkApprovedRowsOfferReviewedCancel() {
  const h = harness();
  try {
    const page = await showOffice(h);
    const rowsShown = page.querySelectorAll(".outbox-row");
    const approvedNotice = rowsShown.find(row => content(row).includes("15時ごろ"));
    assert.match(content(approvedNotice), /まだ送出されていなければ取消できます/, "an approved row explains the cancel boundary");
    const cancel = approvedNotice.querySelectorAll("button").find(node => node.textContent === "取消");
    assert(cancel, "an unsent approved receipt can be cancelled");
    cancel.onclick();
    await settle();
    assert.equal(h.reviews.at(-1).title, "承認済みの受付を取り消しますか");
    assert.match(h.reviews.at(-1).description, /送信済み・結果不明は取り消せません/);
    assert.equal(h.posts.at(-1).op, "notice-draft.cancel");
    assert.equal(h.posts.at(-1).body.draft_id, 6);

    const approvedReply = rowsShown.find(row => content(row).includes("確認して連絡します"));
    approvedReply.querySelectorAll("button").find(node => node.textContent === "取消").onclick();
    await settle();
    assert.equal(h.posts.at(-1).op, "reply.cancel");
    assert.equal(h.posts.at(-1).body.reply_id, 9);
  } finally { h.restore(); delete sandbox.hcMain; }
}

async function checkDraftApprovalStillRequiresReason() {
  const h = harness();
  try {
    const page = await showOffice(h);
    const draft = page.querySelectorAll(".outbox-row").find(row => content(row).includes("13時ごろ"));
    draft.querySelectorAll("button").find(node => node.textContent === "承認").onclick();
    await settle();
    const review = h.reviews.at(-1);
    assert.equal(review.title, "この知らせを承認しますか");
    assert.equal(review.reason.required, true, "approval keeps the human reason");
    assert.equal(h.posts.at(-1).op, "notice-draft.approve");
    assert.equal(h.posts.at(-1).body.draft_id, 5);
    assert.equal(h.posts.at(-1).body.reason, "");
  } finally { h.restore(); delete sandbox.hcMain; }
}

module.exports = [
  collected("notice outbox unknown guidance", checkUnknownGuidanceAndNoResend),
  collected("notice outbox approved cancel", checkApprovedRowsOfferReviewedCancel),
  collected("notice outbox draft approval reason", checkDraftApprovalStillRequiresReason),
];
