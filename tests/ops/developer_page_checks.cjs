// developer.js against a fake page, fetch and clock. Another copy of the script can be named as the argument.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[2] || "mcs/views/local_chat/developer.js", "utf8");
const UPDATE = "api/developer/update", SESSION = "api/developer/session";
const SIGNED_IN = {signed_in: true, staff: false, csrf: "c", login: "synthetic", version: "v1.5.2"};
const SIGNED_OUT = {signed_in: false, staff: false, login: "synthetic"};
const UNDO = {tag: "v1.5.2", to_name: "v1.5.1", reach: "program", reason: null, gate: false, lost: null};
const state = extra => ({csrf: "c", blocked: null, reservation: null, undo: null, storage: {free_bytes: 1, need_bytes: 1},
  offer: {state: "available", tag: "v1.6.0", versions: [], impact: {rollback: "program"}}, ...extra});
const running = extra => state({blocked: "in_progress", reservation: {command_id: "r", status: "running", tag: "v1.6.0", ...extra}});
const flush = async () => { for (let i = 0; i < 40; i++) await Promise.resolve(); };

async function open({session = SIGNED_IN, update = [200, state()]} = {}) {
  const page = {nodes: {}, reads: [], paths: [], notes: [], timers: new Map(), now: 0, focused: null,
    answers: {[SESSION]: [200, session], [UPDATE]: update}};
  const node = () => ({children: [], listeners: {}, elements: {start: {value: "now"}}, value: "",
    focus() { page.focused = this; }, append() {}, addEventListener(name, run) { this.listeners[name] = run; },
    replaceChildren(...items) { this.children = items; }});
  const $ = id => page.nodes[id] ||= node();
  const el = (tag, text, cls, ...rest) => Object.assign(node(), {tag, text, children: rest.flat(9)});
  // An answer is [status, body], null for no connection, or a promise of one. A string body is sent as it is.
  const fetch = async (path, options) => {
    const route = path.split("?")[0];
    page.notes.push(options?.headers?.["X-MCS-Release-Notes"]);
    page.paths.push(path);
    page.reads.push(route);
    const answer = await page.answers[route];
    if (!answer) throw new TypeError("no connection");
    const [status, body = ""] = answer, text = typeof body === "string" ? body : JSON.stringify(body);
    return {ok: status === 200, status, text: async () => text, json: async () => JSON.parse(text)};
  };
  let last = 0;
  const context = {$, el, fetch, AbortSignal, fmt: String, location: {hash: ""},
    setTimeout: (run, delay) => { page.timers.set(++last, {run, at: page.now + delay}); return last; },
    clearTimeout: id => page.timers.delete(id)};
  vm.runInNewContext(fs.readFileSync("mcs/views/local_chat/system_news.js", "utf8"), context);
  vm.runInContext(source, context);
  page.$ = $;
  page.count = route => page.reads.filter(path => path === route).length;
  page.pass = async seconds => {
    for (const end = page.now + seconds * 1000; ;) {
      const next = [...page.timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      page.now = next ? next[1].at : end;
      if (!next) return;
      page.timers.delete(next[0]);
      next[1].run();
      await flush();
    }
  };
  page.answer = async (answer, seconds = 5) => { page.answers[UPDATE] = answer; await page.pass(seconds); };
  page.press = async (id, event = "click") => { $(id).listeners[event]({preventDefault() {}}); await flush(); };
  page.said = () => $("notice").hidden ? "" : $("notice").textContent;
  page.failed = () => $("problem").hidden ? "" : $("problem").textContent;
  page.situation = () => $("situation").children.flatMap(box => box.children).map(item => item.text).join("|");
  await flush();
  return page;
}

// The undo of the last update is accepted, and the version it returns to has no update page.
async function leave() {
  const page = await open({update: [200, state({undo: UNDO})]});
  page.answers[`${UPDATE}/undo`] = [200, {payload: {cmd: "ops.update_undo", not_after: 1, reason: "synthetic"}, payload_hash: "h"}];
  page.answers[`${UPDATE}/confirm`] = [200, {receipt: {command_id: "r", payload_hash: "h", outcome: "queued"}}];
  await page.press("undo-form", "submit");
  page.answers[UPDATE] = [200, {...running({undo: true}), receipt: {outcome: "applied"}}];
  await page.press("accept");
  assert.match(page.situation(), /戻しています/);
  return page;
}

const checks = {
  async "a restart behind the relay is waited out and the result appears"() {
    const page = await open({update: [200, running()]});
    for (const down of [[502], [502], [504], null]) {
      const before = page.count(UPDATE);
      await page.answer(down);
      assert.equal(page.count(UPDATE), before + 1);
      assert.match(page.said(), /接続を待っています/);
      assert.equal(page.failed(), "");
    }
    await page.answer([200, state({reservation: {command_id: "r", status: "applied", tag: "v1.6.0"}})]);
    assert.match(page.situation(), /v1\.6\.0 に更新しました/);
    assert.equal(page.said(), "");
  },
  async "only an answer of the older version itself ends an undo"() {
    // To these reads v1.5.1 and older ask for a staff login in a sentence, or answer a signed-in staff member that
    // the route is unknown. The refusals of the version still running carry a code instead.
    for (const end of [[404], [403, "職員認証が必要です。"], [403, "このTailscaleのアカウントは職員として登録されていません。"],
        [400, {error: "bad_request"}]]) {
      const page = await leave();
      for (const down of [[502], [504], [503, {error: "storage_unavailable"}], null, [403, {error: "developer_not_registered"}]]) {
        await page.answer(down);
        assert.doesNotMatch(page.said(), /戻りました/);
        assert.equal(page.timers.size, 1);
      }
      await page.answer(end);
      assert.match(page.said(), /元の版（v1\.5\.1）に戻りました/);
      assert.equal(page.failed(), "");
      assert.equal(page.timers.size, 0);
      assert.equal(page.count(SESSION), 1);
    }
  },
  async "a registration removed during an undo is explained and the end still watched for"() {
    const page = await leave();
    await page.answer([403, {error: "developer_not_registered"}]);
    assert.match(page.said(), /開発者として登録されていません/);
    await page.answer([200, {...running({undo: true})}]);
    assert.equal(page.said(), "");
    await page.answer([403, "職員認証が必要です。"]);
    assert.match(page.said(), /元の版（v1\.5\.1）に戻りました/);
  },
  async "a session that ends during an undo is not taken for its end"() {
    const page = await leave();
    page.answers[SESSION] = [200, SIGNED_OUT];
    await page.answer([403]);
    assert.doesNotMatch(page.said(), /戻りました/);
    assert.equal(page.$("enroll").hidden, false);
    // The older version may be the one that answers the question about the session.
    const other = await leave();
    other.answers[SESSION] = [403, "職員認証が必要です。"];
    await other.answer([403]);
    assert.match(other.said(), /元の版（v1\.5\.1）に戻りました/);
  },
  async "the confirmation shows how to return from the version it was asked for"() {
    const page = await open();
    let reply;
    page.answers[`${UPDATE}/preview`] = new Promise(done => { reply = done; });
    await page.press("plan", "submit");
    await page.answer([200, state({offer: {state: "available", tag: "v1.7.0", versions: [], impact: {rollback: "none"}}})], 60);
    reply([200, {payload: {cmd: "ops.update", tag: "v1.6.0", start: "now", not_after: 1, reason: "導入先の了承: 合成"}, payload_hash: "h"}]);
    await flush();
    const words = node => [node.text, ...(node.children || []).flatMap(words)].filter(Boolean);
    const shown = words(page.$("confirm-rows")).join("|");
    assert.match(shown, /v1\.6\.0/);
    assert.match(shown, /プログラムだけを戻せます/);
    assert.equal(page.$("accept").disabled, true);
    assert.match(page.$("confirm-warning").textContent, /戻って直す/);
    await page.press("accept");
    assert.equal(page.count(`${UPDATE}/confirm`), 0);
    await page.press("back");
    assert.equal(page.$("plan").hidden, false);
    assert.equal(page.focused, page.$("review"));
  },
  async "space and a fresh check do not disturb the release the reader has open"() {
    const page = await open();
    const content = page.$("release").children;
    const data = state({storage: {free_bytes: 20 * 1024 ** 3, need_bytes: 3 * 1024 ** 3}});
    data.offer.checked_at = 55;
    await page.answer([200, data], 60);
    assert.equal(page.$("release").children, content);
    assert.match(page.$("update-storage").textContent, /20\.0 GB.*3\.0 GB/);
    data.offer.versions = [{version: "1.6.0", notes: "合成の注意", cut: []}];
    await page.answer([200, data], 60);
    assert.notEqual(page.$("release").children, content);
  },
  async "only reuse notes from this release and retry a mismatched read in full"() {
    const key = "a".repeat(64);
    const full = state();
    full.offer.notes_revision = key;
    full.offer.versions = [{version: "1.6.0", notes: "合成の注意", cut: []}];
    const page = await open({update: [200, full]});
    const compact = state({blocked: "insufficient_disk"});
    compact.offer.notes_revision = key;
    compact.offer.notes_unchanged = true;
    delete compact.offer.versions;
    const release = page.$("release").children;
    await page.answer([200, compact], 60);
    assert.equal(page.notes.at(-1), key);
    assert.equal(page.$("release").children, release);
    assert.equal(page.$("plan").hidden, true);
    compact.offer.tag = "v1.8.0";
    await page.answer([200, compact], 60);
    assert.deepEqual(page.notes.slice(-2), [key, undefined]);
    assert.match(page.said(), /接続を待っています/);
    assert.equal(page.$("release").children, release);
    full.offer.tag = "v1.8.0";
    full.offer.notes_revision = "b".repeat(64);
    full.offer.versions = [{version: "1.8.0", notes: "変更後の注意", cut: []}];
    await page.answer([200, full]);
    assert.notEqual(page.$("release").children, release);
    assert.equal(page.$("plan").hidden, false);
    await page.answer([200, full], 60);
    assert.equal(page.notes.at(-1), full.offer.notes_revision);
    await page.press("plan", "submit");
    assert.equal(page.notes.at(-1), undefined);
  },
  async "retained or unverified visit audio blocks undo until a fresh review is possible"() {
    for (const [reason, message] of [
      ["rollback_audio_retained", /訪問の録音が残っています.*期限後に音声を削除/],
      ["rollback_audio_unverified", /訪問の録音の保管状況を確認できません/],
    ]) {
      const page = await open({update: [200, state({undo: UNDO})]});
      page.$("undo").open = true;
      page.answers[`${UPDATE}/undo`] = [200, {payload: {cmd: "ops.update_undo", tag: UNDO.tag, not_after: 1,
        reason: "合成の確認"}, payload_hash: "h"}];
      await page.press("undo-form", "submit");
      assert.equal(page.$("accept").disabled, false);
      await page.answer([200, state({undo: {...UNDO, reach: "none", reason}})], 60);
      assert.equal(page.$("undo").hidden, false);
      assert.match(page.$("undo-lead").textContent, message);
      assert.equal(page.$("undo-form").hidden, true);
      assert.equal(page.$("confirm").hidden, true);
      assert.equal(page.$("accept").disabled, true);
      await page.press("accept");
      assert.equal(page.count(`${UPDATE}/confirm`), 0);

      await page.answer([200, state({undo: UNDO})], 60);
      assert.doesNotMatch(page.$("undo-lead").textContent, message);
      assert.equal(page.$("undo-form").hidden, false);
      assert.equal(page.$("undo-review").disabled, false);
      assert.equal(page.$("accept").disabled, true, "a cleared block must not revive an old confirmation");
      await page.press("undo-form", "submit");
      assert.equal(page.count(`${UPDATE}/undo`), 2);
      assert.equal(page.$("confirm").hidden, false);
      assert.equal(page.$("accept").disabled, false);
    }
  },
  async "a newer loss count requires another look before an undo"() {
    const undo = {...UNDO, reach: "homecare", lost: {events: 2, since: 1, until: 2}};
    const page = await open({update: [200, state({undo})]});
    page.answers[`${UPDATE}/undo`] = [200, {payload: {cmd: "ops.update_undo", tag: undo.tag, not_after: 1,
      reason: "合成の確認"}, lost: undo.lost, payload_hash: "h"}];
    await page.press("undo-form", "submit");
    assert.equal(page.$("accept").disabled, false);
    await page.answer([200, state({undo: {...undo, lost: {events: 4, since: 1, until: 4}}})], 60);
    assert.equal(page.$("accept").disabled, true);
    await page.press("accept");
    assert.equal(page.count(`${UPDATE}/confirm`), 0);
    await page.press("back");
    assert.equal(page.focused, page.$("undo-review"));
    assert.match(page.$("undo-loss-count").textContent, /4件/);
  },
  async "only one confirmation runs and a pending receipt survives a missed read"() {
    const page = await open();
    let preview, enqueue;
    page.answers[`${UPDATE}/preview`] = new Promise(done => { preview = done; });
    await page.press("plan", "submit");
    await page.press("plan", "submit");
    await page.press("undo-form", "submit");
    assert.equal(page.count(`${UPDATE}/preview`), 1);
    assert.equal(page.count(`${UPDATE}/undo`), 0);
    preview([200, {payload: {cmd: "ops.update_schedule", tag: "v1.6.0", start: "now", not_after: 1,
      reason: "導入先の了承: 合成"}, payload_hash: "h"}]);
    await flush();
    page.answers[`${UPDATE}/confirm`] = new Promise(done => { enqueue = done; });
    await page.press("accept");
    await page.press("back");
    await page.press("accept");
    assert.equal(page.$("back").disabled, true);
    assert.equal(page.$("confirm").hidden, false);
    page.answers[UPDATE] = [503, {error: "status_unavailable"}];
    enqueue([200, {receipt: {command_id: "r", payload_hash: "h", outcome: "queued"}}]);
    await flush();
    assert.match(page.situation(), /受付結果を確認/);
    assert.equal(page.$("confirm").hidden, true);
    assert.equal(page.$("plan").hidden, true);
    await page.press("accept");
    await page.answer([200, state()]);  // reply interrupted before the receipt
    assert.match(page.situation(), /受付結果を確認/);
    await page.answer([200, {...state(), receipt: {outcome: "rejected", error: "reservation_window_passed"}}]);
    assert.match(page.failed(), /時刻が過ぎました/);
    assert.equal(page.$("plan").hidden, false);
    assert.equal(page.$("review").disabled, false);
    assert.equal(page.count(`${UPDATE}/confirm`), 1);
    assert.deepEqual(page.paths.slice(-3), Array(3).fill(`${UPDATE}?command_id=r&payload_hash=h`));
  },
  async "a refusal cannot resubmit an expired preview when the same offer is read again"() {
    const page = await open();
    page.answers[`${UPDATE}/preview`] = [200, {payload: {cmd: "ops.update_schedule", tag: "v1.6.0",
      start: "now", not_after: 1, reason: "導入先の了承: 合成"}, payload_hash: "h"}];
    await page.press("plan", "submit");
    page.answers[`${UPDATE}/confirm`] = [409, {error: "reservation_window_passed"}];
    await page.press("accept");
    assert.equal(page.$("accept").disabled, true);
    assert.match(page.failed(), /時刻が過ぎました/);
    await page.press("accept");
    assert.equal(page.count(`${UPDATE}/confirm`), 1);
    assert.equal(page.$("back").disabled, false);
  },
  async "a failed undo is still reported after the relay's 502"() {
    const page = await leave();
    await page.answer([502]);
    await page.answer([200, state({reservation: {command_id: "r", status: "rollback_failed", tag: "v1.5.2", undo: true}})]);
    assert.match(page.situation(), /元に戻せませんでした/);
  },
  async "a refused or interrupted undo never turns into a successful return on a later 404"() {
    for (const status of ["developer_not_registered", "interrupted_recovered"]) {
      const page = await leave();
      await page.answer([200, state({reservation: {command_id: "r", status, tag: "v1.5.2", undo: true}})]);
      assert.match(page.situation(), /元に戻せませんでした/);
      await page.answer([404], 60);
      assert.doesNotMatch(page.said(), /戻りました/);
      assert.match(page.failed(), /確認できませんでした/);
    }
  },
  async "a truncated status during a restart is tried again"() {
    const page = await open({update: [200, running()]});
    await page.answer([200, '{"offer":']);
    assert.match(page.said(), /接続を待っています/);
    await page.answer([200, state({reservation: {command_id: "r", status: "applied", tag: "v1.6.0"}})]);
    assert.match(page.situation(), /v1\.6\.0 に更新しました/);
    assert.equal(page.said(), "");
  },
  async "a relay refusal is not a staff login request from an older version"() {
    const page = await leave();
    page.answers[SESSION] = [502];
    await page.answer([403, "Forbidden"]);
    assert.doesNotMatch(page.said(), /戻りました/);
    assert.equal(page.timers.size, 1);
  },
  async "a passing 503 leaves the reader's cursor alone and clears itself"() {
    const page = await open();
    page.$("agreed-with").focus();
    await page.answer([503, {error: "status_unavailable"}], 60);
    await page.pass(10);
    assert.match(page.said(), /確認できません/);
    assert.equal(page.failed(), "");
    await page.answer([200, state()]);
    assert.equal(page.said(), "");
    assert.equal(page.focused, page.$("agreed-with"));
  },
  async "a failed operation stays on screen when the next read succeeds"() {
    const page = await open();
    page.answers[`${UPDATE}/preview`] = [400, {error: "agreed_with_required"}];
    await page.press("plan", "submit");
    await page.answer([503, {error: "status_unavailable"}], 60);
    await page.answer([200, state()]);
    assert.match(page.failed(), /了承した方の名前/);
  },
  async "signing out ends the reads, also one still under way"() {
    const page = await open();
    let late;
    await page.answer(new Promise(done => { late = done; }), 60);
    page.answers["api/developer/signout"] = [200, {ok: true}];
    page.answers[SESSION] = [200, SIGNED_OUT];
    await page.press("signout");
    const reads = page.reads.length;
    late([403]);
    await flush();
    await page.pass(120);
    assert.equal(page.reads.length, reads);
    assert.equal(page.failed(), "");
    assert.equal(page.$("enroll").hidden, false);
    assert.equal(page.$("work").hidden, true);
  },
  async "a new session never inherits a confirmation or its agreement"() {
    const page = await open({update: [200, state({undo: UNDO})]});
    page.$("agreed-with").value = "合成の担当者";
    page.$("agreed-on").value = "2026-12-01";
    page.$("undo-reason").value = "合成の理由";
    page.$("undo-understood").checked = page.$("undo-loss-understood").checked = true;
    page.answers[`${UPDATE}/preview`] = [200, {payload: {cmd: "ops.update_schedule", tag: "v1.6.0",
      start: "now", not_after: 1, reason: "導入先の了承: 合成の担当者"}, payload_hash: "h"}];
    await page.press("plan", "submit");
    assert.equal(page.$("confirm").hidden, false);
    page.answers[SESSION] = [200, SIGNED_OUT];
    await page.answer([403], 60);
    assert.equal(page.$("confirm-rows").children.length, 0);
    for (const id of ["agreed-with", "agreed-on", "undo-reason"]) assert.equal(page.$(id).value, "");
    for (const id of ["undo-understood", "undo-loss-understood"]) assert.equal(page.$(id).checked, false);
    page.answers[SESSION] = [200, SIGNED_IN];
    page.answers["api/developer/enroll"] = [200, {ok: true}];
    page.answers[UPDATE] = [200, state({undo: UNDO})];
    await page.press("form", "submit");
    assert.equal(page.$("confirm").hidden, true);
    assert.equal(page.$("plan").hidden, false);
  },
  async "signing out discards a late approval and needs no further read to hide the page"() {
    const page = await open();
    let late;
    page.answers[`${UPDATE}/preview`] = new Promise(done => { late = done; });
    await page.press("plan", "submit");
    page.answers["api/developer/signout"] = [200, {ok: true}];
    page.answers[SESSION] = [502];
    await page.press("signout");
    assert.equal(page.$("work").hidden, true);
    late([200, {payload: {cmd: "ops.update_schedule", tag: "v1.6.0", start: "now", not_after: 1, reason: "合成"}}]);
    await flush();
    assert.equal(page.$("confirm-rows").children.length, 0);
    assert.equal(page.$("confirm").hidden, true);
    assert.equal(page.timers.size, 0);
  },
  async "the management page closes when registration is removed"() {
    const page = await open();
    page.$("agreed-with").value = "合成の担当者";
    await page.answer([403, {error: "developer_not_registered"}], 60);
    assert.equal(page.$("work").hidden, true);
    assert.equal(page.$("agreed-with").value, "");
    assert.match(page.failed(), /開発者として登録されていません/);
    assert.equal(page.timers.size, 0);
  },
  async "a registration read outage preserves input and keeps checking the same receipt"() {
    const page = await open();
    const unavailable = [503, {error: "developer_unverified"}];
    page.$("agreed-with").value = "合成の担当者";
    await page.answer(unavailable, 60);
    assert.match(page.said(), /開発者の登録/);
    assert.equal(page.$("work").hidden, false);
    assert.equal(page.$("agreed-with").value, "合成の担当者");
    await page.answer([200, state()]);
    assert.equal(page.said(), "");
    page.answers[`${UPDATE}/preview`] = [200, {payload: {cmd: "ops.update_schedule", tag: "v1.6.0",
      start: "now", not_after: 1, reason: "導入先の了承: 合成の担当者"}, payload_hash: "h"}];
    await page.press("plan", "submit");
    page.answers[`${UPDATE}/confirm`] = [200, {receipt: {command_id: "r", payload_hash: "h", outcome: "queued"}}];
    page.answers[UPDATE] = unavailable;
    await page.press("accept");
    assert.match(page.said(), /開発者の登録/);
    await page.answer([200, {...running({}), receipt: {outcome: "applied"}}]);
    assert.deepEqual(page.paths.slice(-2), Array(2).fill(`${UPDATE}?command_id=r&payload_hash=h`));
    assert.equal(page.count(`${UPDATE}/confirm`), 1);
    assert.equal(page.said(), "");
  },
  async "an ended session shows the registration"() {
    const page = await open();
    page.answers[SESSION] = [200, SIGNED_OUT];
    await page.answer([403], 60);
    assert.equal(page.$("enroll").hidden, false);
    assert.equal(page.$("work").hidden, true);
    assert.equal(page.failed(), "");
    assert.equal(page.timers.size, 0);
  },
  async "a refusal that a new session does not explain is asked about once"() {
    const page = await open();
    await page.answer([403], 60);
    await page.pass(120);
    assert.equal(page.count(SESSION), 2);
    assert.equal(page.count(UPDATE), 3);
    assert.match(page.failed(), /確認できませんでした/);
    assert.equal(page.timers.size, 0);
  },
  async "a session that cannot be read during the restart is asked for again"() {
    const page = await open();
    page.answers[SESSION] = [502];
    await page.answer([403], 60);
    assert.match(page.said(), /接続を待っています/);
    page.answers[SESSION] = [200, SIGNED_OUT];
    await page.pass(5);
    assert.equal(page.$("enroll").hidden, false);
    assert.equal(page.said(), "");
  },
};

(async () => {
  for (const [name, check] of Object.entries(checks)) {
    try {
      await check();
    } catch (error) {
      console.error(`FAILED: ${name}\n`, error);
      process.exitCode = 1;
    }
  }
})();
