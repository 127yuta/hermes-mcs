"use strict";
const assert = require("node:assert/strict");
const {document, sandbox, content, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const route = "hc/pharmacy/problem-candidates";
const source = {kind: "post", source_id: 1, row_key: 11, source_version: "original:1"};
const item = {key: "1".repeat(64), version: 0, source, reasons: ["同じ患者"], excerpt: "朝食は3割"};
const sample = {patient_id: 1, problem_id: 6, problem_version: 3, items: [item, {...item, key: "2".repeat(64),
  excerpt: "昼食は8割", held: true, version: 1}], state: "ok"};
async function chooseReference() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const view = sandbox.problemCandidates(1, {problem_id: 6, version: 3}, () => {}, () => true, {post: "投稿"}, sandbox.problemOriginal);
  document.body.append(view);
  try {
    h.answers[route] = sample;
    assert.deepEqual(h.reads, []);
    view.open = true;
    await view.ontoggle();
    assert.match(content(view), /保留/);
    assert.match(content(view), /昼食は8割/);
    assert.deepEqual(h.posts, []);
    const form = view.querySelector("form");
    form.querySelector("select").value = "hold";
    h.writes["pharmacy/problem.decide"] = () => ({ok: true, data: {record: {patient_id: 1, actor: 1, problem_id: 6,
      problem_version: 3, candidate_key: item.key, version: 1, decision: "hold"}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [path, body] = h.posts[0];
    assert.equal(path, "api/hc/pharmacy/problem.decide");
    assert.equal(body.decision, "hold");
    assert.equal(body.key, item.key);
    assert.equal(body.expected_version, 0);
    h.answers[route] = {...sample, problem_version: 4};
    await view.ontoggle();
    assert.doesNotMatch(content(view), /昼食は8割/);
  } finally {view.remove(); h.restore();}
}
module.exports = [whenPharmacy(collected("1580 holds a single fact without deciding the other", chooseReference))];

async function invalidCandidate() {
  for (const code of ["project_not_allowed", "version_conflict"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const view = sandbox.problemCandidates(1, {problem_id: 6, version: 3}, () => {}, () => true, {post: "投稿"}, sandbox.problemOriginal);
    document.body.append(view);
    try {
      let stale = false, reject;
      const second = {...item, excerpt: "合成の旧抜粋"};
      h.answers[route] = params => {
        if (!params.offset) return {...sample, more: true};
        assert.equal(params.offset, 25);
        if (!params.key) return {...sample, items: [stale ? {...item, key: "3".repeat(64), excerpt: "合成の新版"} : second]};
        if (stale) throw Object.assign(new Error(), {code, status: code === "project_not_allowed" ? 403 : 409});
        return new Promise((_, fail) => {reject = fail;});
      };
      view.open = true;
      await view.ontoggle();
      const byText = name => view.querySelectorAll("button").find(b => b.textContent === name);
      await byText("次の候補").onclick();
      await settle();
      const child = view.querySelector(".review-evidence");
      const old = view.querySelector("form");
      assert.match(content(view), /合成の旧抜粋/);
      child.open = true;
      const slow = child.ontoggle();
      child.open = false; await child.ontoggle();
      stale = true;
      child.open = true; await child.ontoggle();
      await settle();
      assert.doesNotMatch(content(view), /合成の旧抜粋/);
      assert.equal(view.querySelectorAll("form").includes(old), false);
      reject(Object.assign(new Error(), {code: "project_not_allowed"}));
      await slow;
      old.querySelector("select").value = "hold";
      await old.onsubmit({preventDefault() {}});
      assert.deepEqual(h.posts, []);
      assert.equal(document.activeElement, view.querySelector("summary"));
      if (code === "project_not_allowed") {
        assert.equal(view.querySelector("form"), null);
        assert.match(content(view), /閲覧権限/);
      } else {
        assert.match(content(view), /合成の新版/);
        assert.equal(h.reads.at(-1)[1].offset, 25);
        assert.ok(byText("前の候補"));
      }
    } finally {view.remove(); h.restore();}
  }
}
module.exports.push(whenPharmacy(collected("1580 2頁目の原文拒否・版変更で抜粋と旧判断を無効化する", invalidCandidate)));
