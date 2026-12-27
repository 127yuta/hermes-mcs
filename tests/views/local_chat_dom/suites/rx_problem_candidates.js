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

async function candidatePage(run) {
  const h = rxWorkspaceHarness({pharmacist: true}), refreshed = [];
  const view = sandbox.problemCandidates(1, {problem_id: 6, version: 3, title: "食事"},
    confirmed => refreshed.push(confirmed), () => true, {post: "投稿"}, sandbox.problemOriginal);
  document.body.append(view);
  const next = {...item, key: "3".repeat(64), excerpt: "更新後の候補"};
  const byText = label => view.querySelectorAll("button").find(b => b.textContent === label);
  h.answers[route] = query => query.offset === 0 ? {...sample, more: true} : sample;
  try {
    view.open = true;
    await view.ontoggle();
    await byText("次の候補").onclick();
    await settle();
    const forms = view.querySelectorAll("form");
    const pick = (index, value) => h.type(forms[index], value, forms[index].querySelector("select"));
    await run({h, view, forms, pick, byText, refreshed, latest: {...sample, items: [next]}});
  } finally {view.remove(); h.restore();}
}

async function lateRejection() {
  for (const mode of ["denied", "changed", "actor", "patient", "sibling"]) {
    await candidatePage(async ({h, view, forms, pick, latest}) => {
      let reject;
      h.answers[route] = query => query.key ? new Promise((_, no) => {reject = no;}) : latest;
      const sourcePanel = view.querySelector(".review-evidence");
      sourcePanel.open = true;
      const pending = sourcePanel.ontoggle();
      sourcePanel.open = false;
      await sourcePanel.ontoggle();
      if (mode === "actor") h.model.actor = 2;
      if (mode === "patient") h.model.patient = 2;
      if (mode === "sibling" || mode === "denied") pick(1, "separate");
      const conflict = ["changed", "sibling"].includes(mode);
      reject(Object.assign(new Error(), {status: conflict ? 409 : 403}));
      await pending;
      await settle();
      assert.deepEqual(h.posts, []);
      if (["actor", "patient"].includes(mode)) {
        assert.equal(view.querySelector("form"), forms[0]);
        assert.doesNotMatch(content(view), /閲覧権限/);
        return;
      }
      assert.doesNotMatch(content(view), /朝食は3割/);
      assert.equal(view.querySelectorAll("form").includes(forms[0]), false);
      if (mode === "sibling") {
        assert.ok(view.querySelectorAll("form").includes(forms[1]));
        assert.equal(forms[1].querySelector("select").value, "separate");
        assert.match(content(view), /再表示を保留/);
      } else if (mode === "denied") {
        assert.equal(view.querySelector("form"), null);
        assert.match(content(view), /閲覧権限/);
      } else {
        assert.match(content(view), /更新後の候補/);
        assert.equal(h.reads.at(-1)[1].offset, 25);
      }
    });
  }
}

async function decisionReadback() {
  for (const mode of ["deny", "conflict", "unknown", "adopted", "unverified", "receiptLost"]) {
    await candidatePage(async ({h, view, forms, pick, byText, refreshed, latest}) => {
      const adoption = ["adopted", "receiptLost"].includes(mode);
      pick(0, adoption ? "adopt" : "hold");
      h.answers[route] = mode === "receiptLost" ? {...latest, problem_version: 4} : latest;
      h.writes["pharmacy/problem.decide"] = () => {
        if (mode === "deny") return {ok: false, status: 403, data: {error: "not_qualified"}};
        if (mode === "conflict") return {ok: false, status: 409, data: {error: "version_conflict"}};
        if (mode === "unknown" || mode === "receiptLost") return {unknown: true};
        return {ok: true, data: {record: {patient_id: 1, actor: 1, problem_id: 6,
          problem_version: 3, candidate_key: item.key, version: 1, decision: "adopt"}}};
      };
      await forms[0].onsubmit({preventDefault() {}});
      await settle();
      if (mode === "deny") {
        assert.equal(view.querySelector("form"), null);
        assert.doesNotMatch(content(view), /朝食は3割|昼食は8割/);
        assert.match(content(view), /閲覧権限/);
      } else if (mode === "adopted") assert.deepEqual(refreshed, [true]);
      else {
        const update = byText("画面を更新する");
        h.review(() => false);
        await update.onclick();
        assert.equal(h.reads.length, 2);
        assert.equal(forms[0].querySelector("select").value, adoption ? "adopt" : "hold");
        h.review(() => true);
        await update.onclick();
        await settle();
        assert.equal(h.reads.length, 3);
        assert.equal(h.reads.at(-1)[1].offset, 25);
        if (mode === "receiptLost") assert.deepEqual(refreshed, [false]);
        else {
          assert.deepEqual(refreshed, []);
          assert.match(content(view), /更新後の候補/);
        }
      }
      assert.equal(h.posts.length, 1);
    });
  }
}
module.exports.push(whenPharmacy(collected("1580 原文を閉じた後の拒否と変更は元の患者・職員の候補にだけ反映する", lateRejection)),
  whenPharmacy(collected("1580 判断の拒否で表示を閉じ、競合と応答不明は再送せず読み直す", decisionReadback)));

async function problemDecision(run, drafts = false) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const problem = {problem_id: 6, title: "合成の食事量", version: 3, status: "tracking"};
  const box = sandbox.pharmacyProblems(1, () => true);
  const byLabel = label => box.querySelectorAll("button").find(b => b.textContent === label);
  const originalRead = sandbox.patientApi, crypto = sandbox.crypto;
  if (drafts) sandbox.crypto = {subtle: {digest: async () => new Uint8Array(32)}};
  h.answers["hc/pharmacy/problems"] = {items: [problem], closed_count: 0};
  h.answers["hc/pharmacy/problem"] = {problem, more: true, outstanding: 1, confirmed_at: 1795018702,
    items: [1, 2].map(link_id => ({kind: "post", relation: "action", link_id,
      recorded: "2026-02-02", situation: "合成の原文" + link_id}))};
  h.answers[route] = sample;
  sandbox.patientApi = sandbox.api;
  document.body.append(box);
  try {
    await byLabel("課題を開く").onclick();
    await byLabel(problem.title).onclick();
    const view = box.querySelectorAll("details").find(d => content(d).includes("課題に関連する候補と保留分"));
    view.open = true;
    await view.ontoggle();
    const form = view.querySelector("form");
    await run({h, box, view, form, byLabel});
  } finally {
    sandbox.crypto = crypto;
    sandbox.patientApi = originalRead;
    box.remove();
    h.restore();
  }
}

async function leaveDecision() {
  await problemDecision(async ({h, box, form, byLabel}) => {
    const decision = h.type(form, "hold", form.querySelector("select"));
    const reads = h.reads.length;
    h.review(() => false);
    const filter = box.querySelectorAll("form").find(node => node.querySelector('[name="order"]'));
    const moves = ["課題の一覧", "評価履歴", "根拠を選ぶ", "課題を訂正", "追跡を終了",
      "申し送りを表示（未解決 1件）", "次の25件", "解除"];
    for (const label of [...moves, "絞り込む"]) {
      const count = h.reviews.length;
      if (label === "絞り込む") await filter.onsubmit({preventDefault() {}});
      else await byLabel(label).onclick();
      await settle();
      assert.equal(h.reviews.length, count + 1, label);
      assert.equal(h.reads.length, reads, label);
      assert.ok(box.contains(form) && sandbox.hasEditors(box), label);
      assert.equal(decision.value, "hold", label);
      assert.ok(document.activeElement === decision, label);
    }
    h.review(() => true);
    await byLabel("課題の一覧").onclick();
    assert.equal(h.reads.length, reads + 1);
    assert.ok(!box.querySelectorAll("form").includes(form));
    assert.match(content(box), /追跡中の課題/);
    assert.deepEqual(h.posts, []);
  });
}
module.exports.push(whenPharmacy(collected("1580 根拠の判断を残したまま課題の表示変更を取り消せる", leaveDecision)));

async function decisionBesideOriginal(denied) {
  await problemDecision(async ({h, box, form, byLabel}) => {
    let refuse;
    h.answers["hc/pharmacy/problem-sources"] = p => p.link === 1 ? new Promise((_, reject) => {refuse = reject;}) :
      {source: {...source, situation: "後から開いた内容"}};
    const [first, second] = box.querySelectorAll("button").filter(b => b.textContent === "原文を開く");
    const pending = first.onclick();
    await second.onclick();
    const decision = h.type(form, "hold", form.querySelector("select"));
    decision.focus();
    refuse(Object.assign(new Error(), denied ? {status: 403} : {status: 409, code: "version_conflict"}));
    await pending;
    assert.doesNotMatch(content(box), /合成の原文|後から開いた内容/);
    if (denied) {
      assert.doesNotMatch(content(box), /朝食は3割/);
      assert.equal(box.querySelector("form"), null);
    } else {
      assert.ok(box.querySelectorAll("form").includes(form) && sandbox.hasEditors(box));
      assert.match(content(box), /合成の食事量/);
      assert.doesNotMatch(content(box), /申し送りを表示|絞り込む/);
      assert.equal(decision.value, "hold");
      assert.ok(document.activeElement === decision);
      assert.match(content(box), /入力を残し/);
      const refresh = byLabel("課題の表示を更新する");
      h.review(() => false);
      await refresh.onclick();
      assert.equal(decision.value, "hold");
      assert.ok(sandbox.hasEditors(box));
      h.review(() => true);
      await refresh.onclick();
      assert.match(content(box), /追跡中の課題/);
    }
    assert.deepEqual(h.posts, []);
  });
}
for (const denied of [false, true]) {
  module.exports.push(whenPharmacy(collected("1580 原文の " + (denied ? "閲覧拒否で判断も閉じる" : "版変更では別の判断を残す"),
    () => decisionBesideOriginal(denied))));
}

async function twoRejectedOriginals(mode) {
  await problemDecision(async ({h, box, form, byLabel}) => {
    const reject = [];
    h.answers["hc/pharmacy/problem-sources"] = p => new Promise((_, refuse) => {reject[p.link] = refuse;});
    const [first, second] = box.querySelectorAll("button").filter(b => b.textContent === "原文を開く");
    const a = first.onclick(), b = second.onclick();
    const decision = h.type(form, "hold", form.querySelector("select"));
    decision.focus();
    const denied = Object.assign(new Error(), {status: 403});
    const changed = Object.assign(new Error(), {status: 409, code: "version_conflict"});
    reject[2](mode === "denied-first" ? denied : changed);
    await b;
    if (mode !== "denied-first") {
      assert.equal(decision.value, "hold");
      assert.ok(sandbox.hasEditors(box));
      assert.doesNotMatch(content(box), /合成の原文/);
      if (mode === "left") {
        h.review(() => true);
        await byLabel("課題の表示を更新する").onclick();
      }
    }
    reject[1](mode === "denied-first" ? changed : denied);
    await a;
    if (mode === "left") {
      assert.match(content(box), /追跡中の課題/);
      assert.equal(byLabel("もう一度読み込む"), undefined);
    } else {
      assert.doesNotMatch(content(box), /合成の原文|合成の食事量|朝食は3割|入力を残し/);
      assert.equal(box.querySelector("form"), null);
      assert.equal(document.activeElement, byLabel("もう一度読み込む"));
    }
    assert.deepEqual(h.posts, []);
  });
}
for (const mode of ["changed-first", "denied-first", "left"]) {
  module.exports.push(whenPharmacy(collected("1580 版変更と閲覧拒否の順が異なっても同じ課題だけを保護 " + mode,
    () => twoRejectedOriginals(mode))));
}

async function collapsedDecision(mode) {
  await problemDecision(async ({h, box, view, form, byLabel}) => {
    let dropped, drops = 0;
    h.writes["editor-draft"] = body => {
      const result = {ok: true, data: {value: body.value ?? null, version: "a".repeat(64)}};
      if (body.op === "drop" && ++drops === 1 && mode === "failure") return {ok: false, status: 503};
      return body.op === "drop" ? new Promise(resolve => {dropped = () => resolve(result);}) : result;
    };
    const select = form.querySelector("select"), matches = form.matches.bind(form), query = form.querySelectorAll.bind(form);
    // The synthetic selector parser has no :not([multiple]) or attribute-presence selector.
    form.matches = selector => selector === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) : matches(selector);
    form.querySelectorAll = selector => selector.includes("select:not([multiple])") ? [select] : query(selector);
    select.hasAttribute = name => select.getAttribute(name) !== null;
    const emit = type => select.dispatchEvent(new sandbox.Event(type, {bubbles: true}));
    emit("focusin");
    select.value = "hold";
    emit("input"); emit("focusout");
    await settle();
    const ops = () => h.posts.map(([, body]) => body.op);
    assert.deepEqual(ops(), ["read", "save"]);
    view.open = false;
    await view.ontoggle();
    if (mode === "operator") {
      h.review(() => {h.model.actor = 2; return true;});
      await byLabel("課題の一覧").onclick();
      assert.deepEqual(ops(), ["read", "save"]);
      assert.doesNotMatch(content(box), /追跡中の課題/);
      return;
    }
    h.review(() => true);
    if (mode === "failure") {
      await byLabel("課題の一覧").onclick();
      assert.deepEqual(ops(), ["read", "save", "drop"]);
      assert.ok(sandbox.hasEditors(box));
      assert.equal(select.value, "hold");
      assert.doesNotMatch(content(box), /追跡中の課題/);
      await view.ontoggle();
      assert.equal(drops, 1);
    }
    const expected = ["read", "save", "drop"];
    if (mode === "failure") expected.push("drop");
    const leaving = byLabel("課題の一覧").onclick();
    await settle();
    assert.deepEqual(ops(), expected);
    assert.ok(sandbox.hasEditors(box));
    assert.doesNotMatch(content(box), /追跡中の課題/);
    dropped();
    await leaving;
    assert.match(content(box), /追跡中の課題/);
    assert.deepEqual(ops(), expected);
  }, true);
}
for (const mode of ["success", "failure", "operator"]) {
  module.exports.push(whenPharmacy(collected("1580 閉じた候補欄も同じ下書きの破棄を確認してから移動する " + mode,
    () => collapsedDecision(mode))));
}
