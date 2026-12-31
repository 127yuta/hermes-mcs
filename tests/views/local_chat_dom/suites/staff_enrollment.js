"use strict";
// Device guide, staff visit assignments and security, passkey sign-in and enrollment.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, tick, pharmacyLoaded} = require("../runtime");
const {direct} = require("../registry");

async function checkFirstStaffFields() {
  const home = vm.runInContext("hc", sandbox);
  const snapshot = {...home}, {reviewAction, hcPost} = sandbox;
  const reviews = [];
  try {
    Object.assign(home, {actor: null, resident: false, staff: [], meta: {qualifications: {}}});
    sandbox.reviewAction = async decision => {reviews.push(decision); return false;};
    let posts = 0;
    sandbox.hcPost = async () => {posts++;};
    const form = sandbox.staffForm(null, () => {}, true).querySelector("form");
    const field = name => form.querySelector('[name="' + name + '"]');
    const submit = () => form.onsubmit({preventDefault() {}});
    const login = field("tailscale_login"), name = field("name"), hint = login.getAttribute("aria-describedby");
    name.value = "　 "; login.value = "合 成";
    await submit();
    assert.equal(reviews.length, 0, "never review an empty administrator name or a malformed login");
    assert.equal(name.getAttribute("aria-invalid"), "true");
    assert.equal(login.getAttribute("aria-invalid"), "true");
    assert.ok(hint && login.getAttribute("aria-describedby").startsWith(hint + " "));
    const errors = form.querySelector(".form-problems");
    assert.match(content(errors), /氏名を入力/); assert.match(content(errors), /ログイン名.*3〜254文字/);
    name.value = "　合成 職員　"; login.value = "a ";
    await submit();
    assert.equal(reviews.length, 0);
    assert.equal(name.getAttribute("aria-invalid"), null);
    login.value = "";
    await submit();
    assert.equal(reviews.length, 1);
    assert.equal(reviews[0].fields[0][1], "合成 職員");
    assert.equal(reviews[0].accept, "管理者として登録");
    assert.equal(login.getAttribute("aria-describedby"), hint);
    login.value = "SYNTHETIC@EXAMPLE.INVALID";
    await submit();
    assert.equal(reviews[1].fields.at(-1)[1], "synthetic@example.invalid");
    assert.equal(posts, 0);
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async () => {throw Object.assign(Error("合成の重複"), {code: "invalid_fields", fields: ["tailscale_login"]});};
    await submit();
    assert.match(content(errors), /ほかの職員に登録されていないか/);
    assert.equal(login.value, "SYNTHETIC@EXAMPLE.INVALID");
  } finally {
    Object.assign(home, snapshot);
    Object.assign(sandbox, {reviewAction, hcPost});
  }
}

async function checkSeriesReassignment() {
  const workspace = vm.runInContext("hc", sandbox);
  const previous = {staff: workspace.staff, actor: workspace.actor, notice: workspace.notice,
    review: sandbox.reviewAction, post: sandbox.csrfPost};
  const root = document.createElement("div");
  document.body.append(root);
  const patient = {patient_id: 6, name: "合成対象"};
  const row = {staff_id: 18, kind: "pharmacy.home_visit", series_id: 9, version: 3, rule: "weekly",
    start_date: "2026-01-06", weekday: 1, exceptions: []};
  const read = async () => ({items: [row]});
  const render = () => sandbox.patientSeries(root, patient, render, () => true, read);
  const button = label => root.querySelectorAll("button").find(node => node.textContent === label);
  try {
    workspace.actor = 17;
    workspace.staff = [{staff_id: 17, name: "合成在籍", active: true}, {staff_id: 18, name: "合成退職", active: false}];
    const saved = [], reviews = [];
    sandbox.reviewAction = async review => {reviews.push(review); return reviews.length > 1;};
    sandbox.csrfPost = async (url, body, token) => {
      assert.equal(token, workspace.csrf);
      saved.push([url, JSON.parse(JSON.stringify(body))]);
      row.staff_id = body.values.staff_id;
      row.staff_active = true;
      return {ok: true, data: {record: {created: 0, moved: 0}}};
    };
    for (const selected of ["17", "none"]) {
      row.staff_id = 18;
      // A different terminal retired the assignee after this directory was loaded.
      workspace.staff[1].active = selected === "none";
      row.staff_active = selected === "none" ? false : undefined;
      saved.length = reviews.length = 0;
      await render();
      const picker = root.querySelector("select"), change = button("担当を変更");
      assert.ok(change.disabled && button("繰り返しを終了") && !button("次の予定を確認"));
      assert.deepEqual(picker.querySelectorAll("option").map(item => item.value), ["", "none", "17"]);
      picker.value = selected;
      picker.onchange();
      assert.equal(change.disabled, false);
      await change.onclick();
      assert.match(reviews[0].description, /登録済みの訪問は変わりません/);
      assert.equal(saved.length, 0, "declining the change preserves the original assignment");
      await change.onclick();
      assert.deepEqual(saved, [["api/hc/series.update", {actor: 17, id: 9, expected_version: 3,
        values: {staff_id: selected === "none" ? null : 17, new_visits_only: true}}]]);
      assert.ok(button("次の予定を確認") && !button("担当を変更"));
    }
  } finally {
    root.remove();
    workspace.staff = previous.staff; workspace.actor = previous.actor; workspace.notice = previous.notice;
    sandbox.reviewAction = previous.review; sandbox.csrfPost = previous.post;
  }
}

// The member's login list, the revoke-all result and the administrator's audit log, all on synthetic records.
async function checkStaffVisitAssignments() {
  await checkSeriesReassignment();
  const privateProfile = content(sandbox.staffProfile({staff_id: 18}, false));
  assert.match(privateProfile, /本人と管理者/);
  assert.doesNotMatch(privateProfile, /未登録/);
  assert.match(content(sandbox.staffProfile({staff_id: 18, tailscale_login: null}, false)), /未登録/);
  const workspace = vm.runInContext("hc", sandbox);
  const saved = {actor: workspace.actor, api: sandbox.api, review: sandbox.reviewAction, csrfPost: sandbox.csrfPost};
  const member = {staff_id: 18, name: "合成職員", active: true, admin: false, version: 2, tailscale_login: ""};
  const reviews = [], requests = [], posted = [];
  const empty = {staff_id: 18, upcoming_visits: 0, open_tasks: 0, active_duties: 0, active_identities: 0, active_care_team: 0};
  let summary = {...empty, module_work_items: [{label: "薬局", open: 2, unavailable: 1}], open_tasks: 3};
  try {
    workspace.actor = 17;
    sandbox.api = async (kind, params) => {requests.push([kind, {...params}]); return summary;};
    sandbox.reviewAction = async options => {reviews.push(options); return false;};
    const box = sandbox.staffForm(member, () => {});
    const form = box.querySelector("form");
    form.querySelector('[name="active"]').checked = false;
    const submit = () => form.onsubmit({preventDefault() {}});
    await submit();
    assert.deepEqual(requests[0], ["hc/staff-offboarding", {actor: 17, staff_id: 18}]);
    const warning = reviews[0].fields.find(([key]) => key === "退職前の残存状況")[1];
    assert.match(warning, /未完了タスク 3件/);
    assert.match(warning, /薬局の未完了作業 2件/);
    assert.match(warning, /担当変更ができない作業 1件/);
    assert.match(reviews[0].description, /退職後も担当が変わりません/);
    summary = empty;
    await submit();
    assert.match(reviews[1].fields.at(-1)[1], /ありません/);
    sandbox.reviewAction = async options => {reviews.push(options); return true;};
    sandbox.csrfPost = async (path, body) => {
      posted.push({path, body});
      return {ok: false, status: 409, data: {error: "offboarding_changed"}};
    };
    await submit();
    assert.equal(posted[0].path, "api/hc/staff.update");
    assert.deepEqual(posted[0].body.values.expected_offboarding, empty);
    assert.match(content(form), /もう一度「保存」を押して最新の件数/);
    assert.equal(form.querySelector('[name="active"]').checked, false);
    summary = {...empty, upcoming_visits: 1, module_work_items: [{label: "薬局", open: 1, unavailable: 0}]};
    await submit();
    assert.match(reviews[3].fields.at(-1)[1], /今後の予定訪問 1件.*薬局の未完了作業 1件/);
    assert.deepEqual(posted[1].body.values.expected_offboarding, summary);
    sandbox.api = async () => {throw Error("synthetic");};
    await submit();
    assert.match(content(form), /退職前の残存状況を取得できませんでした/);
    assert.equal(posted.length, 2, "a failed review read never falls back to an unchecked deactivation");
    sandbox.api = async () => {workspace.actor = 19; return summary;};
    await submit();
    assert.equal(reviews.length, 4, "do not present the previous administrator's review");
  } finally {
    workspace.actor = saved.actor;
    sandbox.api = saved.api;
    sandbox.reviewAction = saved.review;
    sandbox.csrfPost = saved.csrfPost;
  }
}

async function checkStaffDirectoryRefreshRecovery() {
  const run = code => vm.runInContext(code, sandbox);
  const workspace = run("hc"), prior = {...workspace}, active = document.activeElement;
  const saved = {api: sandbox.api, csrfPost: sandbox.csrfPost, reviewAction: sandbox.reviewAction};
  const host = document.getElementById("panel-view"), children = [...host.children];
  const flush = async () => {for (let i = 0; i < 30; i++) await tick();};
  const admin = {staff_id: 17, name: "合成 管理者", active: true, admin: true, version: 1, qualifications: []};
  const first = {staff_id: 18, name: "合成 一号", active: true, admin: false, version: 2, qualifications: []};
  const second = {staff_id: 19, name: "合成 二号", active: true, admin: false, version: 2, qualifications: []};
  const writes = [], staffReads = [];
  try {
    Object.assign(workspace, {mode: "office", actor: 17, user: admin, resident: false, enabled: true, readOnly: false,
      staff: [admin, first, second], meta: {...workspace.meta, qualifications: {synthetic: "合成資格"}}});
    sandbox.reviewAction = async () => true;
    sandbox.csrfPost = async (path, body) => {
      writes.push([path, structuredClone(body)]);
      return new Promise(resolve => {writes.at(-1).push(resolve);});
    };
    sandbox.api = async kind => {
      assert.equal(kind, "hc/staff");
      return new Promise((resolve, reject) => {staffReads.push({resolve, reject});});
    };
    run("showStaff")();
    const openEntry = index => {
      const entry = host.querySelectorAll(".staff-entry")[index];
      entry.open = true;
      entry.ontoggle();
      return entry;
    };
    const submit = index => {
      const entry = openEntry(index);
      button(entry, "職員情報を編集").click();
      return entry.querySelector("form").onsubmit({preventDefault() {}});
    };
    const firstSave = submit(1), secondSave = submit(2);
    await flush();
    assert.equal(writes.length, 2);
    writes[0][2]({ok: true, data: {record: {...first, version: 3}}});
    await flush();
    assert.equal(staffReads.length, 1);
    writes[1][2]({ok: true, data: {record: {...second, version: 3}}});
    await flush();
    assert.equal(staffReads.length, 2);
    const fresh = [admin, {...first, kana: "コテン"}, {...second, kana: "シンセイ", qualifications: ["synthetic"]}];
    staffReads[1].resolve({items: structuredClone(fresh)});
    await flush();
    assert.match(content(host), /シンセイ/);
    assert.match(content(host), /合成資格/);
    staffReads[0].resolve({items: [admin, first, second]});
    await flush();
    assert.match(content(host), /シンセイ/);
    assert.match(content(host), /コテン/);
    assert.deepEqual(workspace.staff.map(row => [row.staff_id, row.kana || ""]), [[17, ""], [18, "コテン"], [19, "シンセイ"]]);

    const before = writes.length;
    const thirdSave = submit(2);
    await flush();
    assert.equal(writes.length, before + 1);
    writes.at(-1)[2]({ok: true, data: {record: {...fresh[2], version: 4}}});
    await flush();
    assert.equal(staffReads.length, 3);
    staffReads[2].reject(new Error("合成の読取失敗"));
    await thirdSave;
    await flush();
    assert.match(content(host), /最新の職員一覧を取得できませんでした/);
    assert.doesNotMatch(content(host), /シンセイ/);
  } finally {
    Object.assign(sandbox, saved);
    host.replaceChildren(...children);
    for (const key of Object.keys(workspace)) if (!Object.hasOwn(prior, key)) delete workspace[key];
    Object.assign(workspace, prior);
    document.activeElement = active;
  }
}

async function checkStaffSecurityScreens() {
  const run = code => vm.runInContext(code, sandbox);
  const workspace = run("hc");
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, downloadBlob: sandbox.downloadBlob,
    Blob: sandbox.Blob, closeResidentScreen: sandbox.closeResidentScreen, fetch: sandbox.fetch,
    user: workspace.user, actor: workspace.actor, staff: workspace.staff, device: workspace.device, officeWide: workspace.officeWide};
  const reviews = [], posts = [], reads = [], closed = [];
  const plain = value => JSON.parse(JSON.stringify(value));
  try {
    const admin = {staff_id: 17, name: "合成 管理者", active: true, admin: true};
    const member = {staff_id: 18, name: "合成 職員", active: true, admin: false, version: 2, tailscale_login: "member@example.invalid"};
    Object.assign(workspace, {user: admin, actor: 17, staff: [admin, member], device: {mode: "personal"}});
    const security = {
      devices: [{device_key: "a".repeat(64), label: "合成 新しい端末", mode: "personal", last_used_at: 2000},
        {device_key: "b".repeat(64), label: "合成 古い端末", mode: "shared", last_used_at: 1000},
        {device_key: "c".repeat(64), label: null, mode: "personal", last_used_at: null}],
      passkeys: [{passkey_id: 4, label: null, created_at: 1000, last_used_at: 1500}],
      sessions: [{session_id: 9, device_label: "合成 手元", shared: false, created_at: 1000, last_used_at: 1200, current: true},
        {session_id: 10, device_label: "合成 別端末", shared: false, created_at: 1100, last_used_at: null, current: false}]};
    sandbox.api = async (kind, params) => {reads.push([kind, params]); return structuredClone(security);};
    sandbox.reviewAction = async review => {reviews.push(review); return false;};
    sandbox.closeResidentScreen = reason => closed.push(reason);
    const panel = sandbox.staffSessions(admin, () => {});
    await tick(); await tick();
    const text = content(panel);
    // The longest-unused device first, each with the ID the office Mac's --revoke takes.
    const order = ["cccccccccccccccc", "合成 古い端末", "合成 新しい端末"].map(name => text.indexOf(name));
    assert.ok(order.every(at => at >= 0) && order[0] < order[1] && order[1] < order[2], text);
    assert.match(text, /端末ID: \n?bbbbbbbbbbbbbbbb/);
    assert.match(text, /ログイン中の端末（2件）/);
    assert.equal(text.match(/（この端末）/g).length, 1);
    assert.match(text, /合成 手元（個人）（この端末）/);
    assert.doesNotMatch(text, /セッション|null/);
    const passkey = panel.querySelectorAll("button").find(node => node.textContent === "失効");
    assert.equal(passkey.getAttribute("aria-label"), "パスキー #4を失効");
    await passkey.onclick();
    const keyReview = reviews.at(-1);
    assert.deepEqual(plain(keyReview.fields.slice(1).map(([label]) => label)), ["パスキー", "登録日時", "最終利用"]);
    assert.equal(keyReview.fields[1][1], "パスキー #4");
    const logouts = panel.querySelectorAll("button").filter(node => node.textContent === "ログアウト");
    assert.equal(logouts.length, 2);
    await logouts[0].onclick();
    assert.match(reviews.at(-1).title, /この端末をログアウトしますか/);
    assert.match(reviews.at(-1).description, /この操作で、いま使っている画面もログアウトします/);
    await logouts[1].onclick();
    assert.doesNotMatch(reviews.at(-1).description, /いま使っている画面/);
    // Ending this screen's own login closes the screen instead of waiting for the next refusal.
    sandbox.reviewAction = async review => {reviews.push(review); return "合成の理由";};
    sandbox.hcPost = async (op, body) => {posts.push([op, body]); return {revoked: true};};
    await logouts[0].onclick();
    assert.deepEqual(plain(posts.at(-1)), ["session.revoke", {id: 9, reason: "合成の理由"}]);
    assert.deepEqual(closed, ["signed-out"]);

    // Revoking every login of another member says what was ended and reads the list again.
    sandbox.reviewAction = async review => {reviews.push(review); return true;};
    sandbox.hcPost = async (op, body) => {posts.push([op, body]); return {revoked: 3};};
    const other = sandbox.staffSessions(member, () => {});
    await tick(); await tick();
    reads.length = 0;
    await button(other, "全端末のログアウトを確認").onclick();
    await tick(); await tick();
    assert.match(reviews.at(-1).title, /この職員の全端末をログアウトしますか/);
    assert.doesNotMatch(reviews.at(-1).description, /いま使っている画面/);
    assert.deepEqual(plain(posts.at(-1)), ["session.revoke_staff", {staff_id: 18, expected_version: 2}]);
    assert.match(content(other), /合成 職員のログイン3件を終了し、パスキーと未使用の登録コードを無効にしました。/);
    assert.deepEqual(reads.map(([kind]) => kind), ["hc/staff-security"], "the list is read again");

    // The audit log: labelled period, a reversed period is caught, raw codes stay off the screen, CSV of this page.
    const root = new Element("div");
    const audit = {tab: "audit", items: [{at: 1000, kind: "session.revoke_staff", kind_label: "全端末ログアウト", actor: "合成 管理者",
      entity_id: 18, summary: "終了したログイン: 3件"}], kinds: [{label: "全端末ログアウト"}, {label: "その他の操作"}],
      more: false, through: 5};
    const device = {tab: "device", items: [{at: 1000, device_key: "d".repeat(64), device_label: null, mode: "shared",
      staff_name: null, source: "local"}], more: false, through: 3};
    const output = {tab: "output", items: [{at: 1000, actor: "合成 管理者", report: "daily-visits", format: "csv",
      fieldset: "contact", row_count: 4, scope_json: "{}"}], more: false, through: 2};
    sandbox.api = async (kind, params) => {
      reads.push([kind, params]);
      return structuredClone(params.tab === "device" ? device : params.tab === "output" ? output : audit);
    };
    reads.length = 0;
    workspace.officeWide = false;
    const limited = new Element("div");
    sandbox.renderAuditLog(limited, () => true);
    await tick(); await tick();
    assert.deepEqual(reads.map(([, params]) => params.tab), ["device"]);
    assert.ok(limited.querySelector("select").hidden);
    assert.match(content(limited), /全患者を対象/);
    workspace.officeWide = true;
    reads.length = 0;
    sandbox.renderAuditLog(root, () => true);
    await tick(); await tick();
    const form = root.querySelector("form");
    const labels = form.children.filter(node => node.tagName === "label");
    assert.deepEqual(plain(labels.map(node => node.children.find(child => child.tagName === "#text")?.textContent || node.textContent.trim()),
      ), ["期間（開始）", "期間（終了）"]);
    const [from, to] = labels.map(node => node.children.find(child => child.tagName === "input"));
    const kinds = form.children.find(node => node.tagName === "select");
    assert.deepEqual(plain(kinds.children.map(option => option.textContent)), ["すべての種別", "全端末ログアウト", "その他の操作"]);
    const csv = form.children.find(node => node.tagName === "button" && /CSV/.test(node.textContent));
    assert.equal(csv.textContent, "表示中の1件をCSV出力");
    const files = [];
    sandbox.Blob = class {constructor(parts) {this.parts = parts;}};
    sandbox.downloadBlob = (blob, name) => files.push([blob.parts.join(""), name]);
    from.value = "2026-12-01"; to.value = "2026-12-10";
    await form.onsubmit({preventDefault() {}});
    await tick();
    from.value = "2026-12-31";
    form.oninput();
    const status = root.querySelector(".audit-results");
    assert.match(content(status), /2026-12-01〜2026-12-10/);
    assert.doesNotMatch(content(status), /2026-12-31/);
    assert.match(csv.textContent, /変更前の1件をCSV出力/);
    assert.equal(csv.getAttribute("aria-describedby"), status.id);
    csv.onclick();
    const [body, name] = files.at(-1);
    const head = body.replace(/^\uFEFF/, "").split("\r\n")[0];
    assert.match(head, /監査イベント（表示中の1〜1件目） ／ 種別: すべて ／ 操作者: すべて ／ 期間: 2026-12-01〜2026-12-10/,
      "the conditions of the page on screen, not the edited form");
    assert.match(name, /^audit-audit-2026-12-01_2026-12-10-1-1\.csv$/);
    // A kind is chosen by its name: every kind under that name is read, and no internal code is sent or named.
    from.value = "";
    kinds.value = "その他の操作";
    await form.onsubmit({preventDefault() {}});
    await tick();
    assert.equal(reads.at(-1)[1].kind_label, "その他の操作");
    assert.equal(reads.at(-1)[1].kind, undefined);
    csv.onclick();
    assert.match(files.at(-1)[0].replace(/^\uFEFF/, "").split("\r\n")[0], /種別: その他の操作/);
    assert.match(files.at(-1)[1], /^audit-audit-start_2026-12-10-1-1\.csv$/);
    kinds.value = "";
    from.value = "2026-12-31";
    const before = reads.length;
    await form.onsubmit({preventDefault() {}});
    assert.equal(reads.length, before, "a reversed period reads nothing");
    const problem = form.querySelector("#audit-range-problem") || form.children.find(node => node.id === "audit-range-problem");
    assert.equal(problem.hidden, false);
    assert.match(problem.textContent, /期間（開始）が期間（終了）より後の日付です/);
    assert.equal(from.getAttribute("aria-invalid"), "true");
    from.value = "";
    form.oninput();
    assert.equal(problem.hidden, true);
    assert.equal(from.getAttribute("aria-invalid"), null);
    assert.match(content(status), /絞り込み/);
    await form.onsubmit({preventDefault() {}});
    assert.equal(problem.hidden, true);
    const savedOptions = audit.kinds;
    audit.kinds = [{label: "新しい操作名"}, savedOptions[1]];
    await form.onsubmit({preventDefault() {}}); await tick();
    assert.equal(kinds.options[1].textContent, "新しい操作名", "kind labels can change without changing the number of choices");
    audit.kinds = savedOptions;
    to.validity = {badInput: true};
    const partialBefore = reads.length;
    await root.querySelectorAll("button").find(node => node.textContent === "端末イベント").onclick();
    assert.equal(reads.length, partialBefore, "an incomplete date must not become an open-ended read on tab change");
    assert.equal(document.activeElement, to);
    assert.equal(to.getAttribute("aria-invalid"), "true");
    to.validity = {badInput: false};
    await root.querySelectorAll("button").find(node => node.textContent === "監査イベント").onclick();
    await tick();
    for (const [label, pattern, raw] of [["端末イベント", /経路: 事業所のMacで操作/, /local/], ["出力履歴", /その日の訪問の一覧（CSV）[\s\S]*項目: 連絡先あり/, /daily-visits|contact/]]) {
      await root.querySelectorAll("button").find(node => node.textContent === label).onclick();
      await tick(); await tick();
      assert.match(content(root.children.find(node => node.className === "audit-log-list")), pattern);
      assert.doesNotMatch(content(root.children.find(node => node.className === "audit-log-list")), raw);
    }
    for (const [fieldset, label] of Object.entries(vm.runInContext("OUTPUT_FIELDSETS", sandbox)))
      assert.equal(sandbox.auditOutput({report: "daily-visits", format: "print", fieldset, row_count: 1}).fields, label,
        "the history names the items as the output form does");

    const beforeTypes = sandbox.api;
    const kindsOfOutput = [
      ...[["patient", "患者向け"], ["facility", "施設向け"], ["organization", "関係機関向け"]]
        .map(([key, name]) => ["schedule-" + key, key, "訪問予定表", name]),
      ...(pharmacyLoaded ? [
        ["care-plan-document", "document", "薬学的管理指導計画書", "書面"],
        ["meeting-answer-document", "document", "照会回答書", "書面"],
        ["pharmacy.visit-record.chart-text", "chart", "訪問記録の薬歴への写し", "記入のある欄すべて"],
        ["pharmacy.prescription.copy-text", "line", "処方", "1行だけ"],
      ] : [])];
    sandbox.api = async () => ({...output, items: kindsOfOutput.map(([report, fieldset]) =>
      ({...output.items[0], report, format: "print", fieldset}))});
    await form.onsubmit({preventDefault() {}});
    await tick(); await tick();
    const entries = root.querySelectorAll(".audit-log-row");
    csv.onclick();
    for (const [index, [report, , title, item]] of kindsOfOutput.entries()) {
      const format = report.startsWith("pharmacy.") ? "コピー用テキスト" : "印刷";
      assert.ok(content(entries[index]).includes(title + "（" + format + "）"));
      assert.ok(content(entries[index]).includes("項目: " + item));
      assert.ok(files.at(-1)[0].includes('"' + [title, format, item].join('","') + '"'));
    }
    if (pharmacyLoaded) {
      assert.match(content(entries.at(-1)), /処方全体: 4行/);
      assert.match(content(entries.at(-2)), /写した文: 4行/);
    }
    // A module's own report and its items are named by its declaration, which outlives the module's being enabled.
    const beforeMeta = workspace.meta;
    sandbox.api = async () => ({...output, items: [{...output.items[0], report: "nursing.notes", format: "csv", fieldset: "nursing_detail"}]});
    for (const [fieldsets, items] of [[{nursing_detail: ["患者", "電話"]}, "患者・電話"], [{standard: ["患者"]}, "その他"]]) {
      workspace.meta = {...beforeMeta, reports: undefined, known_reports: {"nursing.notes": {label: "合成の一覧", fieldsets}}};
      await form.onsubmit({preventDefault() {}});
      await tick(); await tick();
      const [entry] = root.querySelectorAll(".audit-log-row");
      assert.match(content(entry), /合成の一覧（CSV）/);
      assert.ok(content(entry).includes("項目: " + items));
    }
    workspace.meta = beforeMeta;
    sandbox.api = beforeTypes;

    // Rejecting the period also retires the previous tab's rows, export and paging controls.
    const results = root.querySelector(".audit-log-list");
    const tab = label => root.querySelectorAll("button").find(node => node.textContent === label);
    const fileCount = files.length, beforeSwitch = reads.length;
    from.value = "2026-12-31";
    tab("端末イベント").click();
    assert.equal(reads.length, beforeSwitch);
    assert.equal(results.children.length, 0);
    assert.ok(csv.disabled && tab("前へ").disabled && tab("次へ").disabled);
    csv.onclick();
    assert.equal(files.length, fileCount);
    // A slow read belongs to the old tab, even if the invalid new tab starts no request.
    let answerAudit;
    sandbox.api = async () => new Promise(resolve => {answerAudit = resolve;});
    from.value = "2026-12-01";
    await form.onsubmit({preventDefault() {}});
    from.value = "2026-12-31";
    tab("出力履歴").click();
    answerAudit({...device, more: true});
    await tick(); await tick();
    assert.equal(results.children.length, 0);
    assert.ok(csv.disabled && tab("次へ").disabled);
    assert.equal(problem.hidden, false);
    assert.doesNotMatch(content(root), /読み込んでいます|undefined/);
    assert.equal(document.activeElement, from);
    // A pending filter change cannot combine a new range with the previous page's cursor.
    sandbox.api = async (kind, params) => {
      reads.push([kind, params]);
      return {...output, more: !params.offset};
    };
    from.value = "2026-12-01";
    await form.onsubmit({preventDefault() {}});
    await tick(); await tick();
    assert.equal(tab("次へ").disabled, false);
    from.value = "2026-12-03";
    form.oninput();
    assert.equal(tab("次へ").disabled, true);
    assert.equal(csv.disabled, false);
    tab("表示中の条件に戻す").click();
    assert.equal(from.value, "2026-12-01");
    assert.equal(tab("次へ").disabled, false);
    assert.equal(csv.textContent, "表示中の1件をCSV出力");
    assert.equal(document.activeElement, from);
    from.value = "2026-12-01";
    form.oninput();
    tab("次へ").click();
    await tick(); await tick();
    assert.equal(reads.at(-1)[1].offset, 50);
    assert.equal(document.activeElement, status);
    assert.match(content(status), /51〜51件/);
    assert.equal(reads.at(-1)[1].through, output.through);
    assert.equal(reads.at(-1)[1].range, "2026-12-01..2026-12-10");

    // Retrying a failed second page uses the same boundary only for the same filters.
    tab("前へ").click();
    await tick(); await tick();
    assert.equal(reads.at(-1)[1].through, output.through, "even page one is pinned when navigating back");
    await form.onsubmit({preventDefault() {}});
    await tick(); await tick();
    assert.equal(reads.at(-1)[1].through, undefined, "an explicit re-read starts a new boundary");
    sandbox.api = async () => {throw new Error("合成の失敗");};
    tab("次へ").click();
    await tick(); await tick();
    assert.ok(csv.disabled);
    assert.doesNotMatch(content(root), /表示中の1件をCSV出力/);
    assert.equal(document.activeElement, tab("もう一度読み込む"));
    from.value = "2026-12-02";
    sandbox.api = async (kind, params) => {reads.push([kind, params]); return output;};
    await tab("もう一度読み込む").onclick();
    assert.equal(reads.at(-1)[1].range, "2026-12-02..2026-12-10");
    assert.equal(reads.at(-1)[1].offset, undefined);
    assert.equal(reads.at(-1)[1].through, undefined);

    // A refused room read names the reason instead of the generic sentence.
    sandbox.fetch = async () => ({ok: false, status: 403, headers: {get: () => null}, json: async () => ({error: "project_not_allowed"})});
    sandbox.api = saved.api;
    await assert.rejects(run('api("timeline", {project: 101})'),
      {message: "この患者を見る権限がありません。必要なら管理者に担当の追加を依頼してください。"});
  } finally {
    for (const key of ["api", "hcPost", "reviewAction", "downloadBlob", "Blob", "closeResidentScreen", "fetch"]) {
      if (saved[key] === undefined) delete sandbox[key]; else sandbox[key] = saved[key];
    }
    Object.assign(workspace, {user: saved.user, actor: saved.actor, staff: saved.staff, device: saved.device, officeWide: saved.officeWide});
  }
}
async function checkDeviceGuide() {
  const person = {staff_id: 17, name: "合成 職員"};
  const guidance = options => content(sandbox.deviceSteps(person, options)).replaceAll("\n", "");
  assert.match(guidance({personal: true}), /remote-enroll --me --qr.*remote-enroll --me/);
  assert.match(guidance({manage: true}), /mcs setup remote-enroll --staff-id 17/);
  assert.doesNotMatch(guidance({}), /remote-enroll/);
  assert.doesNotMatch(content(sandbox.deviceSteps({staff_id: "invalid"}, {manage: true})), /remote-enroll/);

  const workspace = vm.runInContext("hc", sandbox);
  const previous = {user: workspace.user, personalViewer: workspace.personalViewer, device: workspace.device};
  const guide = sandbox.showDeviceGuide;
  try {
    Object.assign(workspace, {user: person, personalViewer: true});
    let steps;
    sandbox.showDeviceGuide = (member, options) => {steps = content(sandbox.deviceSteps(member, options)).replaceAll("\n", "");};
    sandbox.deviceGuideButton(person, true).click();
    assert.match(steps, /remote-enroll --me --qr/);
    assert.doesNotMatch(steps, /--staff-id/);
    const other = {staff_id: 18, name: "合成 管理者"};
    const panel = sandbox.staffSessions(other, () => {});
    assert.doesNotMatch(content(panel), /この職員の端末を追加/);
    assert.match(content(panel), /全端末のログアウトを確認/);
    workspace.personalViewer = false;
    button(sandbox.staffSessions(other, () => {}), "この職員の端末を追加").click();
    assert.match(steps, /--staff-id 18/);
    workspace.device = {mode: "personal", can_register: true, has_passkey: true};
    assert.match(guidance({manage: true}), /remote-device --shared 端末名.*remote-device --personal 端末名.*--staff-id 17 --device 端末名/);
    const loginNodes = sandbox.loginSettings(() => {});
    const passkeyBtn = button(loginNodes[1], "パスキーを追加");
    assert.ok(passkeyBtn && passkeyBtn.className.split(" ").includes("button-primary"),
      "passkey button uses button-primary class");
    assert.doesNotMatch(guidance({}), /remote-enroll|--shared|--personal/);
    assert.match(sandbox.loginSettings(() => {})[0].textContent, /登録済み/);
    workspace.device.can_register = false;
    assert.equal(sandbox.loginSettings(() => {})[1].children[0].hidden, true);
  } finally {
    sandbox.showDeviceGuide = guide;
    Object.assign(workspace, previous);
  }

  const location = sandbox.location, saved = sandbox.navigator, copied = [];
  const origin = "https://demo.example-tailnet.ts.net:8443";
  try {
    sandbox.location = {protocol: "http:", origin: "http://127.0.0.1:1234"};
    assert.equal(sandbox.deviceBookmark(), null);
    sandbox.location = {protocol: "https:", origin, href: origin + "/?example#item=" + "f".repeat(32)};
    sandbox.navigator = {clipboard: {async writeText(value) {copied.push(value);}}};
    const box = sandbox.deviceBookmark();
    const copy = box.querySelector("button");
    assert.deepEqual(copied, []);
    await copy.onclick();
    assert.deepEqual(copied, [origin + "/"]);
    assert.doesNotMatch(content(box), /example#item|#item=/);
    sandbox.navigator = {};
    await copy.onclick();
    assert.match(content(box), /コピーできません/);
  } finally {
    sandbox.location = location;
    if (saved) sandbox.navigator = saved;
    else delete sandbox.navigator;
  }
}

function enrollmentHistory(location, visits) {
  const origin = location.origin || "https://site.example";
  const target = path => {
    const next = new URL(path, origin + location.pathname);
    assert.equal(next.origin, origin);
    assert.equal(next.search, "");
    return next;
  };
  location.replace = path => {
    const next = target(path);
    assert.equal(location.pathname, "/enroll");
    assert.equal(next.pathname, "/", "a new navigation must fetch the protected page, not just change the hash");
    visits.push(next.pathname + next.hash);
  };
  return {replaceState(_state, _title, path) {
    const next = target(path);
    assert.equal(next.hash, "");
    location.pathname = next.pathname;
    location.hash = "";
  }};
}

async function checkPasskeyLogin(source, item) {
  for (const device of ["personal", "shared"]) {
    const fields = {}, calls = [], visits = [], shared = device === "shared";
    const document = {documentElement: {dataset: {device}}, getElementById: id => fields[id] ||= new Element("input")};
    const location = {hash: item, search: "", pathname: "/"};
    const history = enrollmentHistory(location, visits);
    let cancel = true, failure = null, prompts = 0, signedIn = false, deviceMode = null;
    let pause = null, broadcast, promptSignal;
    const answer = {type: "public-key", id: "test", authenticatorAttachment: "cross-platform",
      response: {clientDataJSON: [1], signature: [2], authenticatorData: [3], userHandle: [4], attestationObject: [5]}};
    const navigator = {credentials: {create: async ({publicKey}) => {
      assert.deepEqual([...publicKey.excludeCredentials[0].id], [3]);
      return answer;
    }, get: async ({signal}) => {
      promptSignal = signal;
      prompts++;
      if (pause?.step === "prompt") await pause.wait;
      if (cancel) throw Object.assign(Error("cancelled"), {name: "NotAllowedError"});
      return answer;
    }}};
    const fetch = async (path, options) => {
      const body = options.body && JSON.parse(options.body);
      calls.push({path, body, options});
      if (pause && path.endsWith(pause.step)) await pause.wait;
      if (failure && path.endsWith(failure.step)) return {ok: false, json: async () => ({error: failure.error})};
      if (path === "api/session" || path === "api/session?resume") return {ok: true, json: async () => signedIn
        ? {resident: true, user: {staff_id: 5}, device: {mode: deviceMode}} : {resident: true, authenticated: false}};
      if (path.endsWith(".begin")) return {ok: true, json: async () => ({publicKey: {challenge: "AQ", user: {id: "Ag"},
        excludeCredentials: [{type: "public-key", id: "Aw"}]}})};
      return {ok: true, json: async () => body.credential.attestationObject
        ? {ok: true, registered: true} : {ok: true, user: {staff_id: 5}}};
    };
    vm.runInNewContext(source, {document, location, history, fetch, navigator, AbortController, AbortSignal, PublicKeyCredential: class {},
      BroadcastChannel: class {
        set onmessage(fn) {broadcast = fn;}
        postMessage() {}
        close() {}
      },
      URLSearchParams, atob: value => Buffer.from(value, "base64").toString("binary"),
      btoa: value => Buffer.from(value, "binary").toString("base64"), sessionStorage: memoryStorage()});
    await new Promise(setImmediate);
    // Without an active session the personal page only asks the server once and stays on the login.
    assert.deepEqual(calls.map(req => req.path), shared ? [] : ["api/session?resume"]);
    calls.length = 0;
    signedIn = true;
    assert.equal(fields["remember-row"].hidden, shared);
    assert.equal(fields.f.hidden, true);
    assert.equal(fields.passkey.textContent, "パスキーでログイン");
    document.getElementById("remember").checked = true;
    if (shared) {
      fields.alternate.onclick();
      fields.t.value = "fixture";
      await fields.f.onsubmit({preventDefault() {}});
      assert.deepEqual(visits, [], "registration alone cannot open a shared PC");
      assert.match(fields.notice.textContent, /続けてログイン/);
      assert.equal(fields.t.value, "");
      assert.equal(calls[0].body.code, "fixture");
      assert.equal(calls[1].body.remember, false);
      calls.length = 0;
    }
    await fields.passkey.onclick();
    assert.match(fields.m.textContent, /本人確認が完了しませんでした/);
    assert.equal(fields.passkey.disabled, false);
    assert.deepEqual(visits, []);
    cancel = false;
    await fields.passkey.onclick();
    assert.deepEqual(calls.map(req => req.path), ["api/hc/passkey.begin", "api/hc/passkey.begin", "api/hc/passkey.finish", "api/session"]);
    assert.equal(calls[2].body.remember, !shared);
    assert.equal(calls[2].body.credential.userHandle, "BA");
    assert.equal(calls[2].options.credentials, "same-origin");
    assert.equal(calls[2].options.redirect, "error");
    assert.deepEqual(visits, ["/" + item]);
    visits.length = calls.length = 0;
    failure = {step: ".finish", error: "screen_changed"};
    await fields.passkey.onclick();
    assert.deepEqual(visits, [], "never replace a failed assertion with a login");
    assert.match(fields.m.textContent, /ログイン状態が変わり/);
    failure = {step: ".begin", error: "passkey_invalid"};
    for (const mode of [null, "shared", "personal"]) {
      calls.length = 0;
      deviceMode = mode;
      await fields.passkey.onclick();
      assert.deepEqual(calls.map(req => req.path), shared ? ["api/hc/passkey.begin"] :
        ["api/hc/passkey.begin", "api/session"]);
      assert.deepEqual(visits, !shared && mode === "personal" ? ["/" + item] : []);
      if (shared) assert.match(fields.m.textContent, /パスキーを確認できません/);
      else if (mode !== "personal") assert.match(fields.notice.textContent, /ログインを開始できません/);
      assert.equal(prompts, 3);
    }
    visits.length = calls.length = 0;
    signedIn = false;
    await fields.passkey.onclick();
    assert.deepEqual(visits, [], "no login if the session has expired");
    signedIn = true;
    calls.length = 0;
    failure = {step: ".finish", error: "passkey_invalid"};
    await fields.passkey.onclick();
    assert.deepEqual(calls.map(req => req.path), ["api/hc/passkey.begin", "api/hc/passkey.finish"]);
    assert.deepEqual(visits, [], "a failed assertion is never replaced with a session read");
    assert.match(fields.m.textContent, /パスキーを確認できません/);
    calls.length = 0;
    failure = {step: ".begin", error: "screen_changed"};
    await fields.passkey.onclick();
    assert.deepEqual(calls.map(req => req.path), ["api/hc/passkey.begin"]);
    assert.equal(prompts, 4);
    assert.deepEqual(visits, shared ? [] : ["/" + item]);
    if (shared) assert.match(fields.m.textContent, /ログイン状態が変わり/);
    else assert.equal(fields.m.textContent, "");
    if (!shared) {
      visits.length = 0;
      failure = null;
      for (const step of ["prompt", ".finish", "api/session"]) {
        let release;
        pause = {step, wait: new Promise(done => {release = done;})};
        calls.length = 0;
        const opening = fields.passkey.onclick();
        await new Promise(setImmediate);
        const expected = ["api/hc/passkey.begin", "api/hc/passkey.finish", "api/session"]
          .slice(0, step === "prompt" ? 1 : step === ".finish" ? 2 : 3);
        assert.deepEqual(calls.map(req => req.path), expected, step);
        assert.equal(promptSignal.aborted, false, "every attempt uses a new signal");
        assert.equal(calls[0].options.signal, promptSignal);
        if (step === ".finish") assert.equal(calls[1].options.signal, promptSignal);
        broadcast({data: "signout"});
        assert.equal(promptSignal.aborted, true, "logout aborts the waiting prompt and exchange");
        assert.equal(fields.passkey.disabled, false);
        release();
        await opening;
        assert.deepEqual(calls.map(req => req.path), expected, "no further requests after logout");
        assert.deepEqual(visits, []);
        assert.match(fields.notice.textContent, /ログアウトしました/);
      }
    }
  }
}

function memoryStorage(fail = false) {
  const values = new Map();
  return {getItem(key) {if (fail) throw Error("blocked"); return values.has(key) ? values.get(key) : null;},
    setItem(key, value) {if (fail) throw Error("blocked"); values.set(key, String(value));}};
}

// A link from another app (and its reload) can reach / without the SameSite=Strict cookie.
// The login page asks the server with a same-origin request and reopens a still valid personal session.
async function checkLoginResume(source, item) {
  // The server memory behind the api/session?resume verdict: it allows one reopen per session
  // and minute, and only an allowed reopen extends the record.
  const newServer = () => ({marks: {}});
  const load = async ({device = "personal", hash = "", session = {resident: true, user: {staff_id: 5},
    device: {mode: "personal"}}, server = newServer(), fail = false, pending = null, rejectBegin = false, heldBegin = null} = {}) => {
    const fields = {}, calls = [], visits = [], events = {}, prompts = [], starts = [];
    const document = {documentElement: {dataset: {device}}, getElementById: id => fields[id] ||= new Element("input")};
    const location = {hash, search: "", pathname: "/"};
    const history = enrollmentHistory(location, visits);
    const fetch = async (path, options) => {
      calls.push([path, options.method, options.mode]);
      if (path.endsWith(".begin")) starts.push(options.signal);
      if (heldBegin && path.endsWith(".begin")) return await heldBegin;
      if (rejectBegin && path.endsWith(".begin")) return {ok: false, json: async () => ({error: "passkey_invalid"})};
      if (rejectBegin && path.endsWith("?resume")) return {ok: true, json: async () => ({resident: true, authenticated: false})};
      const disconnected = fail;
      if (pending) await pending;
      if (disconnected) throw Error("offline");
      if (path === "api/session?resume" && session.user && session.device?.mode === "personal") {
        const now = Date.now(), last = server.marks[session.user.staff_id];
        if (last && now - last < 60000) return {ok: true, json: async () => ({...session, resume: false})};
        server.marks[session.user.staff_id] = now;
        return {ok: true, json: async () => ({...session, resume: true})};
      }
      return {ok: true, json: async () => session};
    };
    vm.runInNewContext(source, {document, location, history, fetch, sessionStorage: memoryStorage(), URLSearchParams,
      AbortController, AbortSignal, addEventListener(name, fn) {events[name] = fn;},
      BroadcastChannel: class {
        set onmessage(fn) {events.broadcast = fn;}
        postMessage() {}
        close() {}
      },
      PublicKeyCredential: class {}, atob, navigator: {credentials: {create() {}, get() {prompts.push(true);}}}});
    return {fields, calls, visits, location, events, prompts, starts, network: online => {fail = !online;}, settle: () => new Promise(setImmediate)};
  };
  {
    const server = newServer(), page = await load({hash: item, server});
    await page.settle();
    assert.deepEqual(page.calls, [["api/session?resume", "GET", "same-origin"]]);
    assert.deepEqual(page.visits, ["/" + item], "a valid personal session reopens the notification target");
    const again = await load({server});
    await again.settle();
    assert.deepEqual(again.visits, [], "a second automatic return within a minute is blocked");
    assert.equal(again.fields.passkey.disabled, false);
    assert.equal(again.fields.passkey.hidden, false);
    assert.equal(again.fields.passkey.textContent, "まちそいを開く");
    assert.ok(again.fields["remember-row"].hidden && again.fields.alternate.hidden);
    await again.fields.passkey.onclick();
    assert.deepEqual(again.calls.map(row => row[0]), ["api/session?resume", "api/session"]);
    assert.deepEqual(again.visits, ["/"]);
    const session = {resident: true, user: {staff_id: 5}, device: {mode: "personal"}};
    const revoked = await load({hash: "#expired", session, server});
    await revoked.settle();
    assert.equal(revoked.fields.notice.textContent, "", "do not announce expiry for a live session");
    session.authenticated = false;
    delete session.user;
    await revoked.fields.passkey.onclick();
    assert.deepEqual(revoked.visits, []);
    assert.equal(revoked.fields.passkey.textContent, "パスキーでログイン");
    assert.match(revoked.fields.notice.textContent, /有効期限/);
  }
  {
    const page = await load({fail: true, hash: item});
    await page.settle();
    page.network(true);
    page.events.online();
    await page.settle();
    assert.deepEqual(page.visits, ["/" + item]);
    page.events.online();
    assert.equal(page.calls.length, 2, "one recovery read after reconnect");
  }
  {
    const session = {resident: true, authenticated: false};
    const page = await load({session});
    await page.settle();
    page.events.pageshow({persisted: false});
    assert.equal(page.calls.length, 1);
    Object.assign(session, {authenticated: true, user: {staff_id: 5}, device: {mode: "personal"}});
    page.events.pageshow({persisted: true});
    await page.settle();
    assert.deepEqual(page.visits, ["/"]);
  }
  {
    let finish;
    const page = await load({pending: new Promise(done => {finish = done;})});
    page.location.hash = "#signed-out";
    page.events.hashchange();
    finish();
    await page.settle();
    page.events.pageshow({persisted: true});
    assert.equal(page.calls.length, 1);
    assert.deepEqual(page.visits, [], "sign-out cancels even a delayed successful resume");
  }
  {
    const page = await load({hash: "#expired"});
    await page.settle();
    assert.deepEqual(page.visits, ["/"], "a screen closed while the session stayed valid reopens");
  }
  let release;
  {
    const page = await load({fail: true, pending: new Promise(done => {release = done;})});
    page.network(true);
    page.events.online();
    page.events.online();
    release();
    await page.settle();
    assert.equal(page.calls.length, 2, "the recovery signal can precede the failed response");
    assert.deepEqual(page.visits, ["/"]);
  }
  for (const ended of ["broadcast", "hashchange"]) {
    const page = await load({pending: new Promise(done => {release = done;}), rejectBegin: true});
    await page.settle();
    const opening = page.fields.passkey.onclick();
    await page.settle();
    assert.deepEqual(page.calls.map(row => row[0]), ["api/session?resume", "api/hc/passkey.begin", "api/session"]);
    assert.equal(page.fields.passkey.disabled, true);
    if (ended === "broadcast") page.events.broadcast({data: "signout"});
    else {page.location.hash = "#signed-out"; page.events.hashchange();}
    release();
    await opening;
    assert.deepEqual(page.visits, [], ended + " cancels a legacy login recovery");
    assert.equal(page.fields.passkey.disabled, false);
    assert.equal(page.fields.passkey.textContent, "パスキーでログイン");
    assert.match(page.fields.notice.textContent, /ログアウトしました/);
  }
  for (const ended of ["broadcast", "hashchange"]) {
    for (const error of ["screen_changed", "passkey_invalid", null]) {
      const page = await load({rejectBegin: true, heldBegin: new Promise(done => {release = done;})});
      await page.settle();
      const opening = page.fields.passkey.onclick();
      await page.settle();
      assert.equal(page.fields.passkey.disabled, true);
      if (ended === "broadcast") page.events.broadcast({data: "signout"});
      else {page.location.hash = "#signed-out"; page.events.hashchange();}
      assert.equal(page.starts[0].aborted, true, "the pending request is cancelled on logout");
      release({ok: !error, json: async () => error ? {error} : {publicKey: {challenge: "AA"}}});
      await opening;
      assert.deepEqual(page.visits, [], ended + " cancels even an outstanding passkey start");
      assert.deepEqual(page.calls.map(row => row[0]), ["api/session?resume", "api/hc/passkey.begin"]);
      assert.deepEqual(page.prompts, [], "a cancelled challenge must not open a prompt");
      assert.equal(page.fields.passkey.disabled, false);
      assert.equal(page.fields.passkey.textContent, "パスキーでログイン");
      assert.equal(page.fields.t.readOnly, false);
      assert.match(page.fields.notice.textContent, /ログアウトしました/);
    }
  }
  for (const failure of ["connect", "body", "format"]) for (const beforeFailure of [false, true]) {
    let failBegin;
    const session = {resident: true, authenticated: false};
    const interrupted = new Promise((_, reject) => {failBegin = reject;});
    const heldBegin = failure === "connect" ? interrupted : {ok: true, json: () => interrupted};
    const page = await load({hash: item, session, heldBegin});
    await page.settle();
    const login = page.fields.passkey.onclick();
    Object.assign(session, {authenticated: true, user: {staff_id: 5}, device: {mode: "personal"}});
    await page.settle();
    if (beforeFailure) page.events.online();
    failBegin(failure === "format" ? new SyntaxError("invalid") : new TypeError("offline"));
    await login;
    page.events.online();
    page.events.online();
    await page.settle();
    if (failure === "format") {
      assert.equal(page.calls.length, 2);
      assert.deepEqual(page.visits, [], "invalid JSON must not trigger reconnection");
      assert.deepEqual(page.prompts, []);
      continue;
    }
    assert.deepEqual(page.calls.map(call => call[0]), ["api/session?resume", "api/hc/passkey.begin", "api/session?resume"]);
    assert.deepEqual(page.prompts, []);
    assert.deepEqual(page.visits, ["/" + item], "reconnection rechecks the session without retrying the passkey");
  }
  const pending = new Promise(resolve => {release = resolve;});
  const waiting = await load({pending, session: {resident: true, authenticated: false}});
  assert.equal(waiting.fields.passkey.disabled, true, "no second sign-in starts while the check is pending");
  assert.match(waiting.fields.intro.textContent, /ログイン状態を確認しています/);
  release();
  await waiting.settle();
  assert.deepEqual(waiting.visits, []);
  assert.equal(waiting.fields.passkey.disabled, false);
  assert.match(waiting.fields.intro.textContent, /顔認証や指紋認証/);
  for (const [label, options] of [
    ["signed out", {hash: "#signed-out"}], ["shared PC", {device: "shared"}], ["new device", {device: "new"}],
    ["registration link", {hash: "#t=fixture"}], ["passkey setup", {hash: "#passkey"}],
    ["unauthenticated", {session: {resident: true, authenticated: false}}],
    ["shared session", {session: {resident: true, user: {staff_id: 5}, device: {mode: "shared"}}}],
    ["offline", {fail: true}]]) {
    const page = await load(options);
    await page.settle();
    assert.deepEqual(page.visits, [], label);
    const asked = !["signed out", "shared PC", "new device", "registration link"].includes(label);
    assert.equal(page.calls.length, asked ? 1 : 0, label);
  }
}

async function checkEnrollmentRecovery(source, item) {
  for (const sessionCreated of [true, false]) {
    const fields = {}, requests = [], navigations = [];
    const document = {getElementById: id => fields[id] ||= new Element("input")};
    const origin = "https://desk.example:8443";
    const location = {origin, hash: item, search: "", pathname: "/"};
    const history = enrollmentHistory(location, navigations);
    const fetch = async (url, options) => {
      requests.push([url, options.method || "GET", options.body && JSON.parse(options.body)]);
      if (requests.length === 1) throw Error("response lost");
      if (url === "api/session") {
        const session = sessionCreated || requests.length >= 4 ? {user: {staff_id: 5}} : {authenticated: false};
        return {ok: true, json: async () => ({resident: true, ...session})};
      }
      return {ok: true, json: async () => ({ok: true, user: {staff_id: 5}})};
    };
    vm.runInNewContext(source, {document, location, history, fetch, URL, URLSearchParams});
    const submit = () => fields.f.onsubmit({preventDefault() {}});
    for (const bad of [origin + "/", "https://elsewhere.example/enroll#t=test", origin + "/other#t=test",
      origin + "/enroll?t=test#t=other", origin + "/enroll#t=test&project=9"]) {
      fields.t.value = bad;
      await submit();
      assert.equal(requests.length, 0);
      assert.equal(fields.t.getAttribute("aria-invalid"), "true");
      assert.doesNotMatch(fields["code-error"].textContent, /test|elsewhere/);
    }
    fields.t.value = origin + "/enroll" + (sessionCreated ? "#t=fixture" : "?t=fixture");
    fields.t.oninput();
    assert.equal(fields.t.getAttribute("aria-invalid"), null);
    await submit();
    assert.equal(fields.submit.textContent, "登録状態を確認");
    assert.equal(fields.t.readOnly, true);
    await submit();
    assert.deepEqual(requests, [["api/hc/enroll", "POST", {token: "fixture", name: ""}], ["api/session", "GET", undefined]]);
    if (!sessionCreated) {
      assert.equal(fields.t.readOnly, false);
      assert.equal(fields.submit.textContent, "登録して開く");
      assert.deepEqual(navigations, []);
      await submit();
      assert.deepEqual(requests.slice(2), requests.slice(0, 2));
    }
    assert.deepEqual(navigations, ["/" + item]);
    assert.equal(fields.t.value, "");
  }
}

async function checkEnrollmentSession(source) {
  const origin = "https://desk.example:8443", hash = "#t=example", member = {staff_id: 17};
  const registered = {resident: true, user: member};
  for (const issue of ["no-cookie", "changed", "timeout", "malformed"]) {
    const fields = {}, calls = [], pages = [];
    const document = {getElementById: id => fields[id] ||= new Element("input")};
    const location = {origin, hash, search: "", pathname: "/enroll"};
    const history = enrollmentHistory(location, pages);
    const fetch = async (url, options) => {
      if (options.method === "POST") {
        assert.equal(url, "api/hc/enroll");
        assert.equal(options.mode, "cors");
        assert.equal(options.referrerPolicy, "no-referrer");
        assert.equal(options.credentials, "same-origin");
      } else assert.equal(options.mode, "same-origin");
      assert.equal(options.redirect, "error");
      calls.push([url, options.method]);
      const reply = data => ({ok: true, json: async () => data});
      if (url === "api/hc/enroll") return reply({ok: true, user: member});
      assert.equal(options.body, undefined);
      assert.equal(fields.t.value + fields.n.value, "", "the code and name leave the form before verification");
      if (calls.length > 2) return reply(registered);
      if (issue === "no-cookie") return reply({resident: true, authenticated: false});
      if (issue === "changed") return reply({resident: true, user: {staff_id: 42}});
      if (issue === "malformed") return reply({resident: true, user: {staff_id: "17"}});
      throw Error("lost session reply");
    };
    vm.runInNewContext(source, {document, location, history, fetch, URL, URLSearchParams});
    const submit = () => fields.f.onsubmit({preventDefault() {}});
    assert.deepEqual(calls, []);
    fields.n.value = "合成職員";
    await submit();
    assert.deepEqual(calls, [["api/hc/enroll", "POST"], ["api/session", "GET"]]);
    assert.deepEqual(pages, []);
    assert.doesNotMatch(fields.m.textContent, /example|合成職員/);
    if (issue === "no-cookie") {
      assert.match(fields.m.textContent, /使用済み.*データ保存.*新しい/);
      assert.equal(fields.t.readOnly, false);
      await submit();
      assert.equal(calls.length, 2);
      fields.t.value = "newCode";
      fields.t.oninput();
    } else {
      if (issue === "changed") assert.match(fields.m.textContent, /職員が異なります/);
      assert.equal(fields.t.readOnly, true);
      assert.equal(fields.submit.textContent, "登録状態を確認");
    }
    await submit();
    assert.deepEqual(calls.slice(2), issue === "no-cookie" ? calls.slice(0, 2) : [["api/session", "GET"]]);
    assert.deepEqual(pages, ["/"]);
  }
}

// A screen that closed for an expired login (or left for passkey registration) passes its position in this
// page's fragment. Only a checked position opens, only for the same member, and only through "/" again.
async function checkEnrollmentReturn(source) {
  const position = "#screen=patients&patient=12&section=info";
  const back = (hash, staff = 5) => `&back=${encodeURIComponent(hash)}&staff=${staff}`;
  const load = async ({device = "personal", hash, member = 5, signedIn = true, setup = null}) => {
    const fields = {}, calls = [], visits = [];
    const document = {documentElement: {dataset: {device}}, getElementById: id => fields[id] ||= new Element("input")};
    const location = {hash, search: "", pathname: "/"};
    const history = enrollmentHistory(location, visits);
    let loggedIn = signedIn, cancel = false;
    const session = () => loggedIn ? {resident: true, user: {staff_id: member}, csrf: "synthetic",
      device: {mode: device, ...(setup || {})}} : {resident: true, authenticated: false};
    const fetch = async (path, options) => {
      calls.push(path);
      if (path === "api/session?resume") return {ok: true, json: async () => ({...session(), resume: loggedIn})};
      if (path === "api/session") return {ok: true, json: async () => session()};
      if (path.endsWith(".begin")) return {ok: true, json: async () => ({publicKey: {challenge: "AQ", user: {id: "Ag"}}})};
      loggedIn = true;
      return {ok: true, json: async () => JSON.parse(options.body).credential.attestationObject
        ? {ok: true, registered: true} : {ok: true, user: {staff_id: member}}};
    };
    const answer = {type: "public-key", id: "test", authenticatorAttachment: "platform",
      response: {clientDataJSON: [1], signature: [2], authenticatorData: [3], userHandle: [4], attestationObject: [5]}};
    const navigator = {credentials: {create: async () => answer, get: async () => {
      if (cancel) throw Object.assign(Error("cancelled"), {name: "NotAllowedError"});
      return answer;
    }}};
    vm.runInNewContext(source, {document, location, history, fetch, navigator, PublicKeyCredential: class {},
      URLSearchParams, atob: value => Buffer.from(value, "base64").toString("binary"),
      btoa: value => Buffer.from(value, "binary").toString("base64")});
    await new Promise(setImmediate);
    return {fields, calls, visits, cancel: on => {cancel = on;}};
  };
  {
    const page = await load({hash: "#expired" + back(position)});
    assert.deepEqual(page.visits, ["/" + position], "a still valid login returns to the closed screen");
  }
  for (const [label, options] of [
    ["another member", {hash: "#expired" + back(position, 6)}],
    ["free text kept out", {hash: "#expired" + back("#screen=patients&station=合成の地名")}],
    ["unknown key", {hash: "#expired" + back("#screen=patients&name=x")}],
    ["repeated key", {hash: "#expired" + back("#patient=12&patient=13")}],
    ["not a position", {hash: "#expired" + back("#t=fixture")}],
    ["absolute address", {hash: "#expired" + back("https://elsewhere.example/#screen=patients")}],
    ["extra field", {hash: "#expired" + back(position) + "&next=1"}],
    ["after a sign-out", {hash: "#signed-out" + back(position), signedIn: false}]]) {
    const page = await load(options);
    if (label === "after a sign-out") {
      page.fields.passkey.onclick();
      await new Promise(setImmediate);
    }
    assert.deepEqual(page.visits, ["/"], label);
  }
  {
    // An expired login is said as such, and the passkey login returns to the screen.
    const page = await load({hash: "#expired" + back(position), signedIn: false});
    assert.equal(page.fields.notice.textContent, "ログインの有効期限が切れました。パスキーでもう一度ログインしてください。");
    assert.equal(page.fields.destination.hidden, false);
    page.cancel(true);
    await page.fields.passkey.onclick();
    assert.match(page.fields.m.textContent, /パスキーが未登録なら「登録コードを使う」を押してください/);
    page.cancel(false);
    await page.fields.passkey.onclick();
    assert.deepEqual(page.visits, ["/" + position]);
  }
  {
    const page = await load({device: "shared", hash: "#expired" + back(position), signedIn: false});
    assert.match(page.fields.notice.textContent, /職員画面をロックしました/);
    page.cancel(true);
    await page.fields.passkey.onclick();
    assert.match(page.fields.m.textContent, /パスキーが未登録なら「初めて使う方のパスキー登録」を押してください/);
    page.cancel(false);
    await page.fields.passkey.onclick();
    assert.deepEqual(page.visits, ["/" + position], "the same member on a shared PC returns too");
  }
  {
    // A screen address opened before sign-in opens after it; the workspace checks the scope.
    const page = await load({hash: "#screen=visits&date=2026-12-01", signedIn: false});
    assert.match(page.fields.destination.textContent, /閲覧範囲を確認してから、開こうとした画面を開きます/);
    await page.fields.passkey.onclick();
    assert.deepEqual(page.visits, ["/#screen=visits&date=2026-12-01"]);
  }
  {
    // Passkey registration from the login settings returns to the screen it was opened from.
    const page = await load({hash: "#passkey" + back(position), setup: {can_register: true, has_passkey: false}});
    assert.equal(page.fields.heading.textContent, "パスキーを登録");
    await page.fields.passkey.onclick();
    assert.deepEqual(page.visits, ["/" + position]);
    const late = await load({hash: "#passkey" + back(position), setup: {can_register: false}});
    assert.equal(late.fields.alternate.textContent, "まちそいに戻る");
    late.fields.alternate.onclick();
    assert.deepEqual(late.visits, ["/" + position]);
    const other = await load({hash: "#passkey" + back(position, 6), setup: {can_register: false}});
    other.fields.alternate.onclick();
    assert.deepEqual(other.visits, ["/"]);
  }
}

async function checkEnrollmentFromNotification() {
  const path = require("node:path"), directory = path.dirname(process.argv[2]);
  const source = fs.readFileSync(path.join(directory, "enroll.html"), "utf8").split("<script>")[1].split("</script>")[0];
  const item = "#item=" + "d".repeat(32);
  await checkEnrollmentRecovery(source, item);
  await checkEnrollmentSession(source);
  await checkPasskeyLogin(source, item);
  await checkLoginResume(source, item);
  await checkEnrollmentReturn(source);
  {
    const fields = {}, listeners = {};
    const document = {getElementById: id => fields[id] ||= new Element("input")};
    const location = {hash: "#t=first", search: "", pathname: "/enroll"};
    const history = {replaceState(_state, _title, url) {assert.equal(url, "/enroll"); location.hash = "";}};
    const addEventListener = (name, callback) => {listeners[name] = callback;};
    vm.runInNewContext(source, {document, location, history, addEventListener, URLSearchParams});
    assert.equal(fields.t.value, "first");
    fields.n.value = "合成職員";
    const visit = hash => {location.hash = hash; listeners.hashchange(); assert.equal(location.hash, "");};
    visit("#t=second");
    assert.equal(fields.t.value, "second");
    assert.equal(fields.n.value, "");
    visit("#t=third&other=1");
    assert.equal(fields.t.value, "");
    assert.equal(fields.t.getAttribute("aria-invalid"), "true");
    visit("#t=last");
    assert.equal(fields.t.getAttribute("aria-invalid"), null);
    fields.t.readOnly = true;
    visit("#t=late");
    assert.equal(fields.t.value, "last", "a link received during verification cannot replace an ongoing exchange");
  }
  for (const [hash, search] of [["#t=example&project=9", ""], ["#t=example&t=second", ""],
    ["#t=example", "?t=second"], ["", "?ref=bad&t=example"]]) {
    const fields = {}, scrubbed = [];
    const document = {getElementById: id => fields[id] ||= new Element("input")};
    const location = {hash, search, pathname: "/enroll"};
    const history = {replaceState(_state, _title, url) {scrubbed.push(url);}};
    vm.runInNewContext(source, {document, location, history, URLSearchParams});
    assert.deepEqual(scrubbed, ["/enroll"]);
    assert.equal(fields.t.value, "");
    assert.equal(fields.t.getAttribute("aria-invalid"), "true");
    assert.doesNotMatch(fields["code-error"].textContent, /example|second/);
  }
  for (const fragment of [item, item + "&project=1", "#item=123", "#t=example", "#project=9", ""]) {
    const fields = {}, navigations = [], attempts = [];
    const document = {getElementById: id => fields[id] ||= new Element("input")};
    const location = {pathname: fragment.startsWith("#t=") ? "/enroll" : "/", hash: fragment, search: ""};
    const history = enrollmentHistory(location, navigations);
    const fetch = async (url, options) => {
      if (url === "api/session") {
        assert.equal(attempts.length, 2);
        assert.equal(options.method, "GET");
        return {ok: true, json: async () => ({resident: true, user: {staff_id: 5}})};
      }
      assert.equal(url, "api/hc/enroll");
      assert.equal(options.method, "POST");
      attempts.push(JSON.parse(options.body));
      const ok = attempts.length === 2;
      return {ok, json: async () => ok ? {ok, user: {staff_id: 5}} : {ok, error: "enrollment_invalid"}};
    };
    vm.runInNewContext(source, {document, location, history, fetch, URLSearchParams});
    // A checked screen address (here a room ID) is kept like a notification item; anything else is dropped.
    const kept = fragment === item || fragment === "#project=9";
    assert.equal(fields.destination.hidden, !kept);
    if (fragment.startsWith("#t=")) {
      assert.equal(location.hash, "");
      assert.match(fields.intro.textContent, /コードを読み込みました/);
    }
    else fields.t.value = "example";
    await fields.f.onsubmit({preventDefault() {}});
    assert.deepEqual(navigations, []);
    await fields.f.onsubmit({preventDefault() {}});
    assert.deepEqual(attempts, Array(2).fill({token: "example", name: ""}));
    assert.deepEqual(navigations, [kept ? "/" + fragment : "/"]);
    assert.equal(fields.t.value, "");
  }
}

module.exports = [
  direct(checkDeviceGuide),
  direct(checkFirstStaffFields),
  direct(checkStaffVisitAssignments),
  direct(checkStaffDirectoryRefreshRecovery),
  direct(checkStaffSecurityScreens),
  direct(checkEnrollmentFromNotification),
];
