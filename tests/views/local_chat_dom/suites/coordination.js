"use strict";
// Coordination, organizations, absences, facility candidates and participation, and the reads of these and the
// neighbouring office screens that answer out of order.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, listeners, document, sandbox, content, find, button, tick, reply, pharmacyLoaded} = require("../runtime");
const {direct} = require("../registry");

async function checkPatientOrganizations() {
  const run = code => vm.runInContext(code, sandbox);
  const patient = {name: "合成 患者", patient_id: 7}, today = "2026-12-10";
  const row = {link_id: 14, relation: "physician", relation_label: "主治医", organization_id: 3, organization_name: "合成 医院",
    organization_phone: "000-0000-0000", contact: {contact_id: 21, role: "窓口", hours: "平日"}, started_on: "2026-12-05", version: 4};
  const ended = {...row, ended_on: today};
  assert.equal(run("relationState")(ended, "2026-12-04"), "開始予定");
  assert.equal(run("relationState")(ended, row.started_on), "現在");
  assert.equal(run("relationState")(ended, today), "現在");
  assert.equal(run("relationState")(ended, "2026-12-11"), "終了");
  assert.equal(run("overlappingRelation")([ended], {...row, started_on: today}), ended);
  assert.equal(run("overlappingRelation")([ended], {...row, started_on: "2026-12-11"}), undefined);
  assert.equal(run("overlappingRelation")([ended], {...row, relation: "nursing"}), undefined);
  const display = run("relatedOrganization")(patient, ended, today, () => {});
  assert.equal(display.querySelector(".tel").href, "tel:00000000000");
  assert.match(content(display), /窓口.*平日/);
  assert.equal(button(display, "終了日を記録"), null);
  const priorReview = sandbox.reviewAction, priorFetch = sandbox.fetch, priorApi = sandbox.api;
  const posted = [];
  let question, accept = false, reads = 0;
  try {
    run("hc.actor = 1");
    sandbox.reviewAction = async review => {
      question = review;
      if (!accept) return null;
      const date = review.controls[0].querySelector("input");
      assert.equal(date.min, row.started_on);
      date.value = today;
      return review.collect();
    };
    sandbox.fetch = async (url, options) => {
      posted.push([url, JSON.parse(options.body)]);
      return reply({done: true});
    };
    const entry = run("relatedOrganization")(patient, row, today, () => {reads++;});
    const end = button(entry, "終了日を記録");
    end.click(); await tick();
    assert.match(question.fields[0][1], /患者ID 7/);
    assert.match(question.fields[1][1], /事業所ID 3/);
    assert.match(question.fields[2][1], /担当者ID 21/);
    assert.equal(posted.length, 0);
    accept = true; end.click(); await tick();
    assert.deepEqual(posted, [["api/hc/patient-organization.end", {id: 14, expected_version: 4, ended_on: today, actor: 1}]]);
    assert.equal(reads, 1);

    // A mismatching success response must not select a different directory entry.
    const choices = [], requests = [];
    const fixture = {name: "合成 事業所", facility_id: null, kind: "other", kana: "", phone: "000", fax: "", address: ""};
    const found = {...fixture, organization_id: 6, version: 1};
    let items = [{...found, phone: "111"}], pick = "";
    sandbox.fetch = async url => {requests.push(url); return reply({record: items[0]});};
    sandbox.api = async (kind, params) => {requests.push([kind, params.picker]); return {items};};
    sandbox.reviewAction = async review => {
      if (!review.collect) return true;
      const select = review.controls[0].querySelector("select");
      assert.equal(select.required, true);
      assert.equal(select.options[0].value, "");
      select.value = pick;
      return review.collect();
    };
    const form = run("directoryForm")({items: [], facilities: [], kinds: {other: "その他"}}, null,
      (item, context) => choices.push([item.organization_id, context.existing]));
    const input = key => form.querySelector(`[name="${key}"]`);
    input("name").value = " 合成 事業所 ";
    input("phone").value = "000";
    input("kind").value = "other";
    const save = () => form.onsubmit({preventDefault() {}});
    await save();
    assert.equal(input("name").readOnly, true);
    assert.equal(input("kind").disabled, true);
    const compare = button(form, "最新の記録と比べる");
    await save(); await compare.onclick();
    assert.match(content(form), /同じ内容の機関は確認できません/);
    assert.equal(input("name").value, " 合成 事業所 ");
    items = [found, {...found, organization_id: 8}];
    await compare.onclick();
    assert.deepEqual(choices, [], "an identical name and phone cannot silently decide an ID");
    pick = "8"; await compare.onclick();
    assert.deepEqual(choices, [[8, true]]);
    assert.deepEqual(requests, ["api/hc/organization.create", ...Array(3).fill(["hc/organizations", 1])]);
    sandbox.api = async (kind, params) => {
      assert.deepEqual([kind, params.id, params.contacts_only], ["hc/organization", 8, 1]);
      return {contacts: [{organization_id: 6, contact_id: 21, role: "窓口"}]};
    };
    const check = run("chooseSharedEntry");
    const other = await check(items[1], {role: "窓口"}, [], () => true);
    assert.match(other.notice, /同じ内容の担当者は確認できません/);
    assert.equal(await check(items[1], {role: "窓口"}, [], () => false), null);
  } finally {
    sandbox.reviewAction = priorReview; sandbox.fetch = priorFetch; sandbox.api = priorApi;
  }
}

// Only the saved item may lose its draft. A retry must not replace an unrelated form.
async function checkOrganizationDrafts() {
  const run = code => vm.runInContext(code, sandbox);
  const root = document.getElementById("staff-workspace-body");
  const previous = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const directory = {kinds: {office: "事業所"}, facilities: [], items: [1, 2].map(id =>
    ({organization_id: id, name: "合成機関" + id, active: true, kind: "office", version: 1}))};
  const entries = () => root.querySelectorAll(".organization-dir-entry");
  const writes = [];
  let loadList = 0, loadContacts = 0, allow = true, mismatch = true;
  const type = (form, name, text) => {
    const field = form.querySelector('[name="' + name + '"]');
    field.value = text; field.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.equal(form.dataset.unsaved, "true");
    return field;
  };
  try {
    Element.prototype.setCustomValidity = function(value) {this.customValidity = value;};
    sandbox.api = async (path, {id, contacts_only}) => {
      if (path === "hc/organizations") {loadList++; return directory;}
      assert.equal(path, "hc/organization");
      assert.equal(contacts_only, 1);
      loadContacts++;
      return {contacts: [1, 2].map(n => ({organization_id: mismatch ? 3 : id, contact_id: n,
        name: mismatch ? "別機関の担当" : "合成担当" + n, version: 1}))};
    };
    sandbox.reviewAction = async () => allow;
    sandbox.hcPost = async (op, body) => {writes.push([op, body.id]); return {ok: true};};
    await run("renderOrganizationDirectory")(root, () => true);
    const [first, second] = entries();
    const search = root.querySelector(".staff-tools").querySelector("input");
    search.value = "機関2"; search.oninput();
    assert.equal(first.hidden, true); assert.equal(second.hidden, false);
    button(root, "検索条件をリセット").click();
    assert.equal(first.hidden, false); assert.equal(document.activeElement, search);
    first.open = true; first.ontoggle(); await tick();
    assert.doesNotMatch(content(first), /別機関の担当/);
    button(first, "機関情報を編集").onclick();
    const orgForm = first.querySelector(".organization-edit-form");
    const orgName = type(orgForm, "name", "編集中の機関");
    search.value = "機関2"; search.oninput();
    assert.equal(first.hidden, false);
    assert.match(content(root.querySelector(".directory-results")), /編集中の1件/);
    button(root, "検索条件をリセット").click();
    mismatch = false;
    await button(first, "もう一度読み込む").onclick();
    assert.equal(first.querySelector(".organization-edit-form"), orgForm);
    const contacts = first.querySelector(".organization-dir-contacts");
    for (const li of contacts.querySelectorAll("li")) button(li, "編集").onclick();
    const [saving, editing] = contacts.querySelectorAll(".organization-contact-edit");
    const draft = type(editing, "name", "別の担当者の入力");
    type(saving, "name", "保存する担当者");
    saving.reportValidity = () => true;
    saving.onsubmit({preventDefault() {}}); await tick();
    assert.deepEqual(writes, [["organization-contact.update", 1]]);
    assert.match(content(saving), /担当者情報を更新しました/);
    assert.doesNotMatch(content(saving), /保存しています/);
    assert.equal(loadContacts, 2);
    const read = button(contacts, "担当者一覧の表示を更新する");
    allow = false; await read.onclick();
    assert.equal(draft.value, "別の担当者の入力");
    assert.equal(run("hasEditors")(contacts), true);
    assert.equal(loadContacts, 2);
    allow = true; await read.onclick();
    assert.equal(loadContacts, 3);
    assert.equal(orgName.value, "編集中の機関");
    assert.equal(run("hasEditors")(root), true);
    second.open = true; second.ontoggle(); await tick();
    await button(second, "無効にする").onclick();
    assert.deepEqual(writes.at(-1), ["organization.update", 2]);
    assert.equal(entries()[0], first);
    assert.equal(loadList, 1);
    const register = button(root, "＋ 機関を登録");
    search.value = "機関2"; search.oninput();
    register.onclick();
    const area = root.querySelector(".hc-adder");
    const create = area.querySelector("form");
    type(create, "name", "合成機関3");
    create.querySelector('[name="kind"]').value = "office";
    sandbox.hcPost = async (op, body) => {
      writes.push([op, body.values.name]);
      return {record: {...body.values, organization_id: 3, version: 1}};
    };
    await create.onsubmit({preventDefault() {}});
    assert.deepEqual(writes.at(-1), ["organization.create", "合成機関3"]);
    assert.equal(loadList, 1);
    assert.equal(orgName.isConnected, true);
    assert.equal(orgName.value, "編集中の機関");
    assert.equal(area.hidden, true);
    assert.equal(area.querySelector("form"), null);
    register.onclick();
    assert.equal(area.querySelector('[name="name"]').value, "");
    directory.items.push({organization_id: 3, name: "合成機関3", kind: "office", active: true, version: 1});
    await button(root, "関係機関一覧の表示を更新する").onclick();
    assert.equal(loadList, 2);
    assert.notEqual(entries()[0], first);
    assert.equal(run("hasEditors")(root), false);
    const restored = root.querySelector(".staff-tools").querySelector("input");
    assert.equal(restored.value, "機関2");
    assert.deepEqual(entries().map(row => row.hidden), [true, false, false]);
    assert.match(content(root.querySelector(".directory-results")), /条件外の関係機関1件/);
    restored.oninput();
    assert.equal(entries()[2].hidden, true);
    const state = root.querySelector(".staff-tools").querySelectorAll("select")[1];
    state.value = "inactive"; state.onchange();
    button(root, "検索条件をリセット").click();
    assert.equal(state.value, "active"); assert.equal(restored.value, "");

    // Opening a search result replaces its button. A retry also replaces its own button.
    let failures = 2;
    sandbox.api = async () => {
      document.body.focus();
      if (failures-- > 0) throw new Error("合成の読込失敗");
      return directory;
    };
    const linked = () => run("renderOrganizationDirectory")(root, () => true, {}, 2, true);
    const wheels = () => listeners.wheel?.length || 0;
    const before = wheels();
    const hc = run("hc"), {mode, officeSection} = hc, hash = sandbox.location.hash;
    const connection = run("connection"), priorConnection = {...connection};
    const band = document.getElementById("connection-band");
    hc.mode = "office"; hc.officeSection = "staff";
    sandbox.location.hash = "#" + run("currentScreenHash()").toString();
    try {
      new Element("button").focus();
      await linked();
      for (let attempt = 0; attempt < 2; attempt++) {
        const again = button(root, "関係機関を更新する");
        assert.equal(document.activeElement, again, "the failed link hands focus to its retry");
        const next = again.onclick();
        assert.equal(root.firstChild.dataset.keepSnapshot, "1", "a reconnect must not discard the pending link");
        await next;
      }
      assert.equal(entries()[1].open, true);
      assert.equal(document.activeElement, entries()[1].querySelector("summary"));
      assert.equal(wheels(), before);
      const moved = linked();
      assert.equal(wheels(), before + 1);
      for (const handler of [...listeners.wheel]) handler({type: "wheel", target: document.body});
      assert.equal(wheels(), before, "a newer interaction ends the watch before the response arrives");
      await moved;
      assert.equal(document.activeElement, document.body);

      // Keep the destination on the panel, since the URL only identifies the staff screen.
      connection.recovery = {};
      run("afterReconnect")(true);
      const again = button(band, "もう一度読み込む");
      assert.ok(again, "reconnecting must not navigate away before the reader chooses");
      let reads = 0;
      sandbox.api = async () => {reads++; return directory;};
      const oldRetry = root.retryDirectory;
      await oldRetry(() => false);
      assert.equal(reads, 0, "a later outage invalidates the earlier action");
      await Promise.all([again.onclick(), again.onclick()]);
      assert.equal(reads, 1, "the two requests for the same pending list share the read");
      assert.equal(band.hidden, false, "the directory cannot stand in for other missed reads");
      assert.equal(entries()[1].open, true);
      assert.equal(document.activeElement, entries()[1].querySelector("summary"));
      await oldRetry(() => true);
      assert.equal(reads, 1, "an earlier panel cannot replace this list");
      const query = root.querySelector(".staff-tools").querySelector("input");
      query.value = "機関1"; query.oninput();
      await again.onclick();
      assert.equal(root.querySelector(".staff-tools").querySelector("input").value, "機関1");
      assert.equal(entries()[1].hidden, true);
      assert.ok(!entries()[1].open, "filtering clears the old destination");
      await linked();
      sandbox.api = async () => ({...directory, items: directory.items.slice(0, 1)});
      await again.onclick();
      assert.match(content(root), /選んだ関係機関が一覧に見つかりません/);
      assert.equal(document.activeElement, root.querySelector(".staff-tools").querySelector("input"));

      sandbox.api = async () => {throw new Error("合成の取得失敗");};
      await linked();
      sandbox.api = async () => {reads++; return directory;};
      const reading = button(root, "関係機関を更新する").onclick();
      await again.onclick();
      await reading;
      assert.equal(reads, 4, "the inline retry and connection band share one read");
      assert.equal(entries()[1].open, true);
      const stale = again.onclick();
      connection.recovery = {};
      await stale;
      assert.ok(!entries()[1].open, "an earlier answer cannot reopen the item after another outage");
      assert.notEqual(document.activeElement, entries()[1].querySelector("summary"));
      assert.equal(wheels(), before);

      // Another failure in the same outage is different from a new outage.
      const unreachable = async () => {
        await run("reachServer")(async () => ({status: 502}), true);
        throw new Error("合成の取得失敗");
      };
      sandbox.api = unreachable;
      await linked();
      const waiting = connection.recovery;
      await button(root, "関係機関を更新する").onclick();
      assert.equal(connection.recovery, waiting);
      assert.equal(document.activeElement, button(root, "関係機関を更新する"));
      connection.lost = false;
      sandbox.api = async () => directory;
      await button(root, "関係機関を更新する").onclick();
      assert.equal(entries()[1].open, true);

      sandbox.api = unreachable;
      await linked();
      await button(root, "関係機関を更新する").onclick();
      connection.lost = false;
      run("connectionFailed(true)");
      connection.lost = false;
      sandbox.api = async () => directory;
      await button(root, "関係機関を更新する").onclick();
      assert.ok(!entries()[1].open, "a second outage after the failure invalidates the earlier destination");

      // A proxy can fail before its body arrives. Retry once even then, and ignore the old response.
      const delayed = async (open = linked) => {
        let release;
        sandbox.api = async () => {
          await run("reachServer")(async () => ({status: 502}), true);
          await new Promise(resolve => {release = resolve;});
          throw new Error("合成の遅延応答");
        };
        const pending = open();
        await tick();
        connection.lost = false;
        sandbox.api = async () => {reads++; return directory;};
        run("afterReconnect")(true);
        return async () => {release(); await pending;};
      };
      const late = await delayed(), count = reads;
      await button(band, "もう一度読み込む").onclick();
      await late();
      assert.equal(reads, count + 1);
      assert.equal(entries()[1].open, true);
      const tab = await delayed(() => run("renderOrganizationDirectory")(root, () => true));
      await button(band, "もう一度読み込む").onclick();
      await tab();
      assert.equal(reads, count + 2);
      assert.equal(document.activeElement, root.querySelector(".staff-tools").querySelector("input"));
      const interrupted = await delayed();
      run("connectionFailed(true)");
      await interrupted();
      connection.lost = false;
      await button(root, "関係機関を更新する").onclick();
      assert.ok(!entries()[1].open, "the delayed error belongs to the first outage");

      // A save reveals a filtered-out row without opening it as a search result.
      sandbox.api = async () => {throw new Error("合成の取得失敗");};
      await run("renderOrganizationDirectory")(root, () => true, {query: "機関2"}, 3);
      sandbox.api = async () => directory;
      await button(root, "関係機関を更新する").onclick();
      assert.equal(entries()[2].hidden, false);
      assert.ok(!entries()[2].open);
      assert.match(content(root.querySelector(".directory-results")), /条件外の関係機関1件/);
    } finally {
      delete root.retryDirectory;
      if (connection.timer !== priorConnection.timer) sandbox.clearTimeout(connection.timer);
      Object.assign(connection, priorConnection);
      band.replaceChildren(); band.hidden = true;
      Object.assign(hc, {mode, officeSection});
      sandbox.location.hash = hash;
    }
  } finally {
    for (const form of run("editingControls")(root)) run("trackEditor")(form, false);
    Object.assign(sandbox, previous);
    delete Element.prototype.setCustomValidity;
  }
}

async function checkCoordination() {
  const run = code => vm.runInContext(code, sandbox);
  const previousFetch = sandbox.fetch, posted = [];
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.meta = {modules: [], qualifications: {}, roles: {}, visit_kinds: {}}; hc.staff = []');
  const patient = {name: "合成 例", patient_id: 7};
  const initial = {patient_id: 7, preferred_weekdays: "0,4", preferred_start: "10:00", preferred_end: "12:00", avoid_note: "", version: 5};
  const form = run("preferenceForm")(initial, () => {});
  const days = form.querySelectorAll('[name="weekday"]');
  assert.equal(days.length, 7);
  assert.deepEqual(days.map(item => item.checked), [true, false, false, false, true, false, false]);
  days[1].checked = true; days[4].checked = false;
  sandbox.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    posted.push({url, body});
    return reply({done: true, record: {...initial, ...body.values, version: 6}});
  };
  await form.onsubmit({preventDefault() {}});
  assert.deepEqual(posted, [{url: "api/hc/patient-preferences.update", body: {
    patient: 7, expected_version: 5, actor: 1, values: {preferred_weekdays: "0,1", preferred_start: "10:00", preferred_end: "12:00", avoid_note: ""},
  }}]);
  sandbox.fetch = previousFetch;
  const row = {external_id: 8, kind: "house_call", start_date: "2099-02-01", start_time: "10:10",
    facility_name: "合成施設", facility_id: 9, from_facility: true, version: 3};
  const shared = run("externalEnd")(patient, row, "往診", "合成医院", true);
  assert.match(shared.review.title, /施設共通/);
  assert.match(shared.review.fields[1][1], /合成施設.*施設ID 9/);
  assert.match(shared.review.description, /ほかの入居者/);
  assert.deepEqual(JSON.parse(JSON.stringify(shared.body(shared.review.collect()))), {
    id: 8, patient: 7, expected_version: 3, values: {active: 0},
  });
  const personal = {...row, patient_id: 7, facility_id: null, from_facility: false, facility_name: ""};
  const make = run("externalEntry");
  const entry = make(patient, personal, {kinds: {house_call: "往診"}}, [], () => {}, () => {});
  assert.equal(Boolean(button(entry, "同行の訪問を予定する")), false, "no accompanying visits without an enabled module");
  run('hc.meta.modules = [{name:"pharmacy"}]');
  const facility = make(patient, row, {kinds: {house_call: "往診"}}, [], () => {}, () => {});
  assert.equal(Boolean(button(facility, "同行の訪問を予定する")), false);
  assert.ok(button(facility, "施設共通の予定を取り下げる"));
  const restricted = make(patient, {...row, facility_read_only: true}, {kinds: {house_call: "往診"}}, [], () => {}, () => {});
  assert.match(content(restricted), /合成施設[\s\S]*患者の範囲では、施設共通の予定を変更できません/);
  assert.equal(restricted.querySelectorAll("button").length, 0);
  const declared = make(patient, {...personal, kind: "care.monitoring"},
    {kinds: {house_call: "往診"}, labels: {house_call: "往診", "care.monitoring": "合成のモニタリング訪問"}}, [], () => {}, () => {});
  assert.match(content(declared.querySelector("h4")), /^合成のモニタリング訪問/, "a kind of a disabled module keeps its name");
  const unknown = make(patient, {...personal, kind: "gone.kind"}, {kinds: {house_call: "往診"}, labels: {house_call: "往診"}}, [], () => {}, () => {});
  assert.match(content(unknown.querySelector("h4")), /^外部の予定/, "a kind no module declares reads as it does in the search");
  assert.doesNotMatch(content(unknown), /gone\.kind/);
  assert.equal(Boolean(button(make(patient, personal, {kinds: {house_call: "往診"}}, [], () => {}, () => {}), "同行の訪問を予定する")),
    run("Boolean(hc.modules.pharmacy)"));
}

// ---------- Absences: bulk cancel preview and result, undo of a batch, and the same-address candidate card ----------
async function checkAbsenceCancelAndUndo() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.meta = {qualifications: {}, roles: {}, visit_kinds: {}}; hc.staff = []');
  const patient = {name: "合成 例", patient_id: 7};
  const absence = {absence_id: 3, kind: "hospital", started_on: "2026-12-10", ended_on: null, version: 4, note: ""};
  const visits = [{visit_id: 1, visit_date: "2026-12-11", start_time: "10:15"}, {visit_id: 2, visit_date: "2026-12-20"}];
  let preview = {absence, visits, count: 2, first_date: visits[0].visit_date, last_date: visits[1].visit_date,
    open_ended: true, digest: "d".repeat(64)};
  let batches = {items: [{absence_id: 3, batch_id: 9, at: 1793491200, item_count: 2, status: "confirmed"}]};
  const plan = {absence, digest: "a".repeat(64), items: [
    {...visits[0], revertible: true}, {...visits[1], revertible: false, skip_reason: "round_not_planned"}]};
  const asked = [];
  let record = null;
  sandbox.api = async (kind, params) => {
    asked.push([kind, params]);
    if (kind === "hc/patient") return {patient, absences: [absence]};
    if (kind === "hc/visit-batches") {if (!batches) throw new Error("x"); return batches;}
    if (kind === "hc/absence-visits") return preview;
    if (kind === "hc/visit-batch") return plan;
    if (kind === "hc/history/batch") return record;
    throw new Error(`unexpected ${kind}`);
  };
  const body = run('el("div")');
  const reload = () => run("patientAbsences")(body, 7, reload, () => true);
  await reload();
  assert.equal(JSON.stringify(asked.find(([kind]) => kind === "hc/visit-batches")[1]), JSON.stringify({patient: 7, kind: "core.absence"}));
  const priorReview = sandbox.reviewAction, posted = [];
  let question = null, accept = false;
  sandbox.reviewAction = async options => {
    question = options;
    return accept && (options.collect ? options.collect() : true);
  };
  const send = async (route, options) => {
    posted.push([route, JSON.parse(options.body)]);
    return reply({record: route.endsWith("absence.cancel-visits") ? {count: 2} : {reverted: [{}], skipped: [{}]}});
  };
  sandbox.fetch = send;
  const cancel = () => button(body, "期間内の予定を取り消す").onclick();
  {
    // The record of a bulk cancellation is read on request, apart from the button that undoes it.
    const reads = () => asked.filter(([kind]) => /^hc\/history\//.test(kind)).map(([kind, params]) => [kind, {...params}]);
    assert.deepEqual(reads(), []);
    const node = find(body, item => item.tagName === "details" && /^この取り消しの記録/.test(content(item).trim()));
    assert.ok(node, "the cancellation opens its own record");
    record = {kind: "core.absence", kind_label: "不在のまとめての取り消し", visits: [1, 2], entries: [{at: 1793491200, kind: "visit_batch.apply",
      kind_label: "その他の操作", actor: "合成職員", entity_id: 9, fields: [{field: "visit_ids", before: null, after: [1, 2]}]}]};
    node.open = true;
    await node.ontoggle();
    assert.deepEqual(reads(), [["hc/history/batch", {id: 9}]]);
    assert.match(content(node), /1、2.*元に戻した記録なし.*実行.*合成職員/s);
    assert.ok(!node.querySelector("button") && button(body, "元に戻す"));
    assert.deepEqual(posted, []);
    assert.ok(!asked.some(([kind]) => kind === "hc/visit-batch"));
  }
  await cancel();
  assert.match(question.title, /訪問予定を2件取り消します/);
  assert.match(question.fields[0][1], /合成 例.*患者ID 7/);
  assert.match(question.fields.at(-1)[1], /12\/11.*〜.*12\/20/);
  assert.match(question.description, /以降の訪問予定がすべて対象/);
  assert.equal(question.controls[0].children.length, 2);
  assert.match(content(question.controls[0]), /10:15/);
  assert.deepEqual(posted, [], "returning from the review writes nothing");
  preview = {...preview, under_way: [{visit_id: 5, visit_date: "2026-12-12", start_time: "09:00"}]};
  await cancel();
  assert.match(content(question.controls[1]), /進行の記録があるため残す予定　1件/);
  assert.match(content(question.controls[2]), /12\/12[\s\S]*09:00.*訪問番号 5/);
  accept = true;
  await cancel();
  assert.match(run("hc.notice.text"), /2件取り消しました。進行の記録がある1件は残しています。/);
  posted.length = 0; delete preview.under_way;
  await cancel();
  assert.deepEqual(posted[0], ["api/hc/absence.cancel-visits", {id: 3, expected_digest: "d".repeat(64), actor: 1}]);
  assert.match(run("hc.notice.text"), /2件取り消しました。/, "the result survives the section reload");
  for (const code of ["batch_stale", "invalid_fields"]) {
    sandbox.fetch = async () => reply({error: code, fields: code === "invalid_fields" ? ["expected_digest"] : []}, false, 409);
    await cancel();
    assert.match(content(body), /画面を更新して最新の記録を確認してください/, code);
    assert.ok(button(body, "画面を更新する"));
    await reload();
  }
  sandbox.fetch = async () => reply({error: "invalid_fields", fields: ["id"]}, false, 400);
  await cancel();
  assert.match(content(body), /入力を確認してください/, "another refused field is not reported as a stale preview");
  sandbox.fetch = send;
  question = null; posted.length = 0;
  preview = {...preview, absence: {...absence, version: 5}};
  await cancel();
  assert.equal(question, null); assert.deepEqual(posted, []);
  assert.match(content(body), /不在の記録が変わりました/);
  await reload();
  preview = {absence, count: 0, first_date: null, last_date: null, open_ended: true};
  await cancel();
  assert.equal(question, null); assert.deepEqual(posted, []);
  assert.match(content(body), /対象となる訪問予定はありません/);
  assert.doesNotMatch(content(body), /進行の記録/);
  preview = {...preview, under_way: [visits[0]]};
  await cancel();
  assert.match(content(body), /対象となる訪問予定はありません。進行の記録がある1件/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  const undo = () => button(body, "元に戻す").onclick();
  accept = false;
  await undo();
  assert.match(question.title, /訪問予定を1件元に戻します/);
  assert.match(content(question.controls[0]), /10:15/);
  assert.match(content(question.controls[2]), /12\/20.*巡回が実施済みか取り消し済みです/);
  assert.deepEqual(posted, [], "the plan alone writes nothing");
  const beforeItems = plan.items;
  plan.items = [{...visits[0], revertible: true}, {...visits[0], visit_id: 2, revertible: false,
    status: "done", skip_reason: "already_done", actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1}];
  await undo();
  assert.match(content(question.controls[0]), /10:15.*訪問番号 1/);
  assert.match(content(question.controls[2]), /10:15.*訪問番号 2.*実施済みです.*実際 23:40〜翌 00:25/);
  assert.doesNotMatch(content(run('visitReviewList([{date: "2026-12-11"}], "追加する訪問日")')), /訪問番号/);
  question = null;
  plan.items = [plan.items[0]];
  await undo();
  assert.match(content(body), /最新の記録を確認できません/);
  plan.items = beforeItems;
  preview = {absence};
  await cancel();
  assert.doesNotMatch(content(body), /対象となる訪問予定はありません/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  const priorBatches = batches;
  batches = {};
  await reload();
  assert.match(content(body), /取り消し履歴を読み込めませんでした/);
  batches = priorBatches;
  await reload();
  accept = true;
  await undo();
  assert.deepEqual(posted[0], ["api/hc/visit-batch.revert", {id: 9, expected_digest: "a".repeat(64), actor: 1}]);
  assert.match(run("hc.notice.text"), /1件元に戻しました。1件は戻していません。/);
  plan.items = plan.items.map(row => ({...row, revertible: false, skip_reason: "changed_after_batch"}));
  question = null; posted.length = 0;
  await undo();
  assert.match(content(body), /元に戻せる訪問予定はありません/);
  plan.items = plan.items.map(row => ({...row, skip_reason: "under_way"}));
  await undo();
  assert.match(content(body), /進行の記録があるため変更しません/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  plan.items[0].skip_reason = "restore_staff_unavailable";
  plan.items[1].skip_reason = "restore_kind_unavailable";
  await undo();
  assert.match(content(body), /12\/11.*元の担当者が在籍していません/);
  assert.match(content(body), /12\/20.*元の訪問の種類は現在使えません/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  // Ending and correcting carry the version that the operator saw.
  await button(body, "最終日を記録").onclick();
  assert.equal(posted[0][0], "api/hc/absence.end"); assert.equal(posted[0][1].expected_version, 4);
  assert.ok(posted[0][1].ended_on >= absence.started_on);
  button(body, "訂正").onclick();
  const edit = body.querySelector("form");
  assert.ok(edit.classList.contains("absence-form"));
  edit.querySelector('[name="ended_on"]').value = "2026-12-24";
  await edit.onsubmit({preventDefault() {}});
  assert.equal(posted[1][0], "api/hc/absence.update");
  assert.deepEqual(posted[1][1], {id: 3, expected_version: 4, values: {kind: "hospital", started_on: "2026-12-10", ended_on: "2026-12-24", note: ""}, actor: 1});
  batches = null;
  await reload();
  assert.match(content(body), /取り消し履歴を読み込めませんでした/);
  assert.ok(button(body, "訂正"), "failed history does not hide the period");
  sandbox.reviewAction = priorReview;
}
// A post's admission, discharge or move is adopted with the day the operator settled; a plan has nothing to adopt.
async function checkStaySuggestions() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc");
  const previous = {reviewAction: sandbox.reviewAction, fetch: sandbox.fetch, readablePost: sandbox.readablePost};
  const {meta, scope} = home;
  const base = {suggestion_id: 5, status: "pending", version: 1, patient_version: 2, patient_id: 7, patient_name: "合成 例", source_current: true};
  const evidence = {post_id: 9, project_id: 3, post_date: "2026-12-10", event: "admission", event_day: null};
  const absence = {absence_id: 3, kind: "hospital", started_on: "2026-12-01", ended_on: null, version: 4};
  const start = {...base, kind: "core.absence_start_from_post", kind_label: "入院の候補", evidence,
    payload: {op: "absence.start", body: {values: {patient_id: 7, kind: "hospital"}}}};
  const end = {...base, kind: "core.absence_end_from_post", kind_label: "退院の候補", absence,
    evidence: {...evidence, event: "discharge", event_day: "2026-12-09", absence_id: 3},
    payload: {op: "absence.end", body: {id: 3, expected_version: 4, ended_on: "2026-12-09"}}};
  const plan = {...base, kind: "core.absence_planned_from_post", kind_label: "入院・退院の予定", evidence, payload: {}};
  const posted = [], decided = [];
  let question = null, fill = () => {};
  const draw = item => run("suggestionRow")(item, {}, () => true, () => {}, (...answer) => decided.push(answer[3]));
  const adopt = async row => {button(row, "変更内容を確認").onclick(); await tick(); await tick();};
  try {
    home.enabled = true; home.actor = 1; home.csrf = "synthetic"; home.scope = "all"; home.meta = {modules: [{name: "pharmacy", label: "薬局"}], qualifications: {}, roles: {}, visit_kinds: {}};
    sandbox.readablePost = async () => run("el")("p", "合成の投稿");
    sandbox.reviewAction = async review => {question = review; fill(review); return review.collect();};
    sandbox.fetch = async (url, options) => {posted.push([url, JSON.parse(options.body)]); return reply({record: {}, result: {}});};
    const control = (review, tag) => review.controls.map(node => node.querySelector(tag)).find(Boolean);
    fill = review => {
      assert.equal(control(review, "input").value, "", "the day of the post is not filled in");
      control(review, "input").value = "2026-12-08"; control(review, "select").value = "overnight";
    };
    const row = draw(start);
    assert.match(content(row), /入院の言及があります。入院中にしますか。/);
    assert.match(content(row), /投稿からは確定できません/);
    await adopt(row);
    assert.equal(posted[0][0], "api/hc/suggestion.accept");
    assert.deepEqual(posted[0][1].overrides, {values: {patient_id: 7, kind: "overnight", started_on: "2026-12-08"}});
    fill = review => {assert.equal(control(review, "input").value, "2026-12-09"); assert.equal(control(review, "input").min, "2026-12-01");};
    await adopt(draw(end));
    assert.deepEqual(posted[1][1].overrides, {ended_on: "2026-12-09"});
    if (pharmacyLoaded) assert.match(decided[1], /確かめること：持参薬、処方の変更、次の訪問の予定/);
    else {
      assert.match(decided[1], /確かめること：次の訪問の予定。/);
      assert.doesNotMatch(decided[1], /持参薬|処方の変更/);
    }
    assert.doesNotMatch(decided[0], /確かめること/);
    for (const [item, why] of [[plan, "a plan"], [{...end, absence: {...absence, version: 5}}, "a corrected period"],
      [{...end, absence: undefined}, "a missing period"], [{...start, source_current: false}, "an unlinked room"],
      [{...start, post_state: "changed"}, "an edited post"], [{...start, post_state: "unreadable"}, "a deleted post"]]) {
      const shown = draw(item);
      assert.equal(button(shown, "変更内容を確認"), null, `${why} cannot be adopted`);
      assert.ok(button(shown, "不採用の理由を選ぶ"), `${why} can still be put away`);
    }
    assert.match(content(draw({...start, post_state: "changed"})), /元の投稿が変わりました/);
    const unreadable = content(draw({...start, post_state: "unreadable"}));
    assert.match(unreadable, /元の投稿の現在の内容を確認できません/);
    assert.doesNotMatch(unreadable, /変わりました/, "a post that cannot be read is not called edited");
    assert.match(content(draw(plan)), /期間は登録されません/);
    assert.match(content(run("suggestionReport")({made: 1, overdue: 2, examined: 2, no_room: 0, missing: 0,
      absences: {made: 2, examined: 4, missing: 1}})), /新しい候補 3件.*1人の部屋/s);
    assert.match(content(run("suggestionReport")({made: 0, overdue: 0, examined: 0, no_room: 0, missing: 0, absences: null})),
      /投稿は確認していません/);
  } finally {Object.assign(sandbox, previous); Object.assign(home, {meta, scope});}
}
async function checkParticipationCard() {
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view");
  run('hc.enabled = true; hc.scope = "all"; hc.scopeResolved = null; hc.mode = "patients"; preparePatientScreen({})');
  const prior = sandbox.api;
  sandbox.api = async kind => {
    if (kind === "hc/participation") return {
      window_days: 30,
      unlinked: [{patient_id: 7, name: "合成 未参加", kana: "ゴウセイ ミサンカ", next_visit: {visit_date: "2026-12-11", start_time: "09:00"}}],
      narrow: [{patient_id: 8, name: "合成 偏り", kana: "ゴウセイ カタヨリ", project_id: 11, profession: "医師", posts: 4},
               ...Array.from({length: 11}, (_, i) => ({patient_id: 20 + i, name: `合成 偏り${i + 2}`, kana: "", project_id: 20 + i, profession: "薬剤師", posts: 2}))],
      unmeasured: {out_of_scope: 0, incomplete: 1, no_posts: 0, profession_unknown: 0, shared_room: 0},
      projects: [11]};
    return {items: [], next_cursor: null};
  };
  try {
    await run("showPatientsScreen({})");
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.ok(panel.querySelector(".directory"), "the patient directory still renders with the card");
    const participation = panel.querySelector(".hc-participation");
    const details = participation.querySelector("details");
    assert.match(content(details), /MCS未連携 1人[\s\S]*投稿が1職種 12人/);
    assert.equal(details.querySelectorAll(".item-row").length, 0);
    assert.match(content(panel), /取得未完了1件/);
    details.open = true;
    details.ontoggle();
    assert.match(content(details), /合成 未参加（患者ID 7）/);
    assert.match(content(details), /直近30日　医師のみ 4件/);
    assert.equal(details.querySelectorAll(".item-row").length, 11);
    const next = details.querySelectorAll("button").find(b => b.textContent === "さらに表示（残り2人）");
    next.onclick();
    assert.equal(next.hidden, true);
    assert.match(content(document.activeElement), /合成 偏り11/);
    assert.match(content(panel), /合成 偏り12/);
    details.ontoggle();
    assert.equal(details.querySelectorAll(".item-row").length, 13, "reopening the summary keeps a single list");
    assert.doesNotMatch(content(panel), /未対応|見ていない/);
    button(details, "対象者を閉じる").click();
    assert.equal(details.open, false);
    assert.equal(document.activeElement, details.firstChild);

    const counts = {out_of_scope: 3, incomplete: 2, no_posts: 7, profession_unknown: 1, shared_room: 4};
    let response = {unlinked: [], narrow: []};
    sandbox.api = async () => response;
    const card = run("unlinkedPatientsCard()");
    panel.append(card);
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.match(content(card), /集計に必要な情報が不足/);
    assert.doesNotMatch(content(card), /0人|undefined|null/);
    response = {...response, unmeasured: {...counts, incomplete: -1}};
    await button(card, "もう一度読み込む").onclick();
    assert.match(content(card), /集計に必要な情報が不足/);
    response = {...response, unmeasured: counts};
    await button(card, "もう一度読み込む").onclick();
    const breakdown = card.querySelector("details");
    assert.equal(document.activeElement, breakdown.firstChild);
    assert.match(content(breakdown.firstChild), /集計外 17件.*取得未完了2件/);
    breakdown.open = true; breakdown.ontoggle(); breakdown.ontoggle();
    assert.equal(breakdown.querySelectorAll(".participation-reasons").length, 1);
    assert.match(content(breakdown), /直近の記録なし7件[\s\S]*職種不明1件[\s\S]*共用ルーム4件[\s\S]*閲覧範囲外3件/);
    assert.equal(breakdown.querySelectorAll(".item-row").length, 0);
    card.remove();
  } finally {sandbox.api = prior;}
}
function checkSelectEnterKeepsForm() {
  const prior = sandbox.HTMLSelectElement;
  class Select extends Element {}
  sandbox.HTMLSelectElement = Select;
  try {
    const press = target => {
      let blocked = false;
      listeners.keydown.forEach(handler => handler({key: "Enter", target, preventDefault() {blocked = true;}}));
      return blocked;
    };
    const form = new Element("form"), select = new Select("select"), input = new Element("input");
    form.append(select, input); select.form = input.form = form;
    assert.equal(press(select), true, "Enter in a select inside a form does not submit it");
    assert.equal(press(input), false, "Enter in a text field keeps its usual submit");
    assert.equal(press(new Select("select")), false, "a select outside a form is left alone");
  } finally {if (prior === undefined) delete sandbox.HTMLSelectElement; else sandbox.HTMLSelectElement = prior;}
}
async function checkFacilityCandidateCard() {
  const run = code => vm.runInContext(code, sandbox), errors = document.getElementById("error");
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"');
  const group = {address: "合成県見本市1-2-3", residence_prefix: "見本ホーム", patients: [
    {patient_id: 7, name: "合成 花子", residence: "見本ホーム 101", room_label: "101"},
    {patient_id: 8, name: "合成 太郎", residence: "見本ホーム 102", room_label: "102"},
    {patient_id: 9, name: "合成 次郎", residence: "合成マンション", room_label: ""}]};
  const form = run("facilityCandidateCard")(group);
  const priorReview = sandbox.reviewAction;
  let reviewed;
  sandbox.reviewAction = async options => {reviewed = options; return true;};
  const checks = form.querySelectorAll("input").filter(node => node.type === "checkbox");
  assert.deepEqual(checks.map(check => check.checked), [false, false, false]);
  let posted = null;
  sandbox.fetch = async (_route, options) => {posted = JSON.parse(options.body); return reply({error: "already_resident", fields: ["residents.8"]}, false, 409);};
  await form.onsubmit({preventDefault() {}});
  assert.equal(posted, null);
  checks[0].checked = checks[1].checked = true;
  await form.onsubmit({preventDefault() {}});
  assert.match(reviewed.controls.map(content).join(" "), /合成 花子[\s\S]*患者ID 7[\s\S]*合成 太郎/);
  assert.doesNotMatch(reviewed.controls.map(content).join(" "), /合成 次郎/);
  sandbox.reviewAction = priorReview;
  assert.deepEqual(posted.values.residents, [{patient_id: 7, room_label: "101"}, {patient_id: 8, room_label: "102"}]);
  assert.equal(posted.values.facility.name, "見本ホーム");
  assert.match(content(form), /合成 太郎（患者ID 8）　この患者はその日にほかの入居が続いています/);
  // A failed candidate read is said so on the facility screen, never shown as no candidates.
  sandbox.api = async kind => {if (kind === "hc/facility-candidates") throw new Error("x"); return {items: []};};
  await run("showFacilities()");
  const page = document.getElementById("panel-view");
  page.querySelectorAll("button").find(node => node.textContent === "同じ住所の患者から登録").onclick();
  await tick();
  assert.match(content(page), /同じ住所の候補を読み込めませんでした/);
  errors.textContent = "";
}
function checkResidencyDisplay() {
  const run = code => vm.runInContext(code, sandbox);
  const rows = run(`contactPairs({postal_code:"1234567",address:"合成市1-2-3",residence:"旧入力 101",current_residency:{label:"合成施設 / 北棟 / 101"}}).slice(0,2).map(row => row[0] + "=" + row[1]).join("|")`);
  assert.equal(rows, "今の入居先=合成施設 / 北棟 / 101|本人の住所=〒1234567 合成市1-2-3");
  const legacy = run(`contactPairs({postal_code:"1234567",address:"合成市1-2-3",residence:"旧入力 101",current_residency:null}).slice(0,1).map(row => row[0] + "=" + row[1]).join("|")`);
  assert.equal(legacy, "住所=〒1234567 合成市1-2-3\n旧入力 101");
  const card = run("visitCard")({patient_id: 1, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "planned",
    address: "合成市1-2-3", residence: "旧入力 101", current_residency: {label: "合成施設 / 北棟 / 101"}});
  assert.match(content(card), /合成施設 \/ 北棟 \/ 101/);
  assert.doesNotMatch(content(card), /旧入力 101/);
  const homeCard = run("visitCard")({patient_id: 1, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "planned",
    address: "合成市1-2-3", residence: "旧入力 101", current_residency: null});
  assert.match(content(homeCard), /合成市1-2-3　旧入力 101/);
}

// ---------- Answers out of order: only the newest read of a section is drawn ----------
// Reads the check answers by hand, in any order. An aborted read still answers here: the answer can win that race.
function heldReads() {
  const reads = [];
  return {reads, read: (kind, params, options) => new Promise((resolve, reject) =>
    reads.push({kind, params, signal: options?.signal, resolve, reject}))};
}
const OFFICE_KEYS = ["enabled", "resident", "readOnly", "user", "actor", "scope", "staff", "meta", "page"];
function officeState(home) {
  const before = Object.fromEntries(OFFICE_KEYS.map(key => [key, home[key]]));
  Object.assign(home, {enabled: true, resident: true, readOnly: false, user: "synthetic", actor: 1, scope: "all",
    staff: [{staff_id: 1, name: "合成 一", active: true, version: 1}],
    meta: {modules: [], qualifications: {}, roles: {}, visit_kinds: {visit: "合成の訪問"}}});
  return () => Object.assign(home, before);
}

async function checkClosingHistoryOrder() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), restore = officeState(home);
  const {api, AbortController: controller} = sandbox;
  const {reads, read} = heldReads();
  const answer = end => ({items: [], start: run("shiftDay")(end, -13), end});
  try {
    Object.assign(sandbox, {api: read, AbortController});
    const today = run("siteToday()"), earlier = run("shiftDay")(today, -14);
    const opening = run("showClosingHistory()"), page = home.page, area = page.querySelector(".closing-calendar");
    const older = button(page, "前の14日").onclick();
    assert.deepEqual(reads.map(({kind, params}) => [kind, params.through]),
      [["ops/closing.history", today], ["ops/closing.history", earlier]]);
    assert.deepEqual(reads.map(({signal}) => signal.aborted), [true, false], "the server is not left on the replaced read");
    reads[1].resolve(answer(earlier)); await older;
    const drawn = content(area);
    assert.match(drawn, /この期間の記録なし/);
    reads[0].resolve(answer(today)); await opening;
    assert.equal(content(area), drawn, "the first period does not replace the one chosen after it");
    // A failure of the replaced read is as stale as its answer, also when it comes first.
    const slow = button(page, "今日まで").onclick(), fast = button(page, "前の14日").onclick();
    reads[2].reject(new Error("合成の読取り失敗")); await slow;
    assert.match(content(area), /読み込んでいます/);
    reads[3].resolve(answer(earlier)); await fast;
    assert.equal(content(area), drawn);
    // Nothing is drawn once another screen has taken over.
    const left = button(page, "今日まで").onclick();
    run("hcScreen()");
    assert.equal(reads[4].signal.aborted, true, "leaving the screen ends its read");
    reads[4].resolve(answer(today)); await left;
    assert.match(content(area), /読み込んでいます/);
    // The previous calendar can still be attached while the next screen opens.
    const reopen = run("showClosingHistory()");
    const row = {close_date: today, at: 1796123400, version: 2, revisions: 2, counts: {}};
    reads[5].resolve({...answer(today), items: [row]}); await reopen;
    const versions = home.page.querySelector(".closing-versions");
    const previous = button(versions, "以前の版を表示（1件）").onclick();
    assert.equal(reads[6].params.before, 2);
    run("hcScreen()");
    reads[6].resolve({items: [{...row, version: 1}]}); await previous;
    assert.match(content(versions), /読み込んでいます/, "a late historical entry must not take focus");
    assert.equal(reads[6].signal.aborted, true);
  } finally {Object.assign(sandbox, {api, AbortController: controller}); restore();}
}

async function checkUrgentStaffingOrder() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), restore = officeState(home);
  const {api, AbortController: controller} = sandbox;
  const checks = {reportValidity: {value: () => true}, validity: {get: () => ({valid: true}), set() {}},
    valueAsNumber: {get() {return Number(this.value);}, set() {}}};
  const own = Object.fromEntries(Object.keys(checks).map(key => [key, Object.getOwnPropertyDescriptor(Element.prototype, key)]));
  const {reads, read} = heldReads();
  const answer = ({params}, from) => ({day: params.day, minutes: params.minutes,
    proposals: [{staff_id: 1, name: "合成 一", free_from: from, free_until: "18:00", visits_that_day: 0}]});
  try {
    for (const [key, value] of Object.entries(checks)) Object.defineProperty(Element.prototype, key, {configurable: true, ...value});
    Object.assign(sandbox, {api: read, AbortController});
    const opening = run("showUrgentStaffing()"), page = home.page, find = button(page, "空きを検索");
    const shown = () => content(page.querySelector(".urgent-summary")) + content(page.querySelector(".urgent-slots"));
    button(page, "翌日").onclick();
    assert.deepEqual(reads.map(({kind}) => kind), ["hc/urgent-staffing", "hc/urgent-staffing"]);
    assert.notEqual(reads[0].params.day, reads[1].params.day);
    assert.deepEqual(reads.map(({signal}) => signal.aborted), [true, false]);
    reads[0].reject(new Error("合成の読取り失敗")); await opening;
    assert.match(shown(), /職員の予定を確認しています/);
    assert.equal(find.disabled, true, "the replaced read does not end the wait of the newer one");
    reads[1].resolve(answer(reads[1], "13:00")); await tick();
    assert.match(shown(), /1人の最初の空き[\s\S]*13:00〜18:00/);
    assert.equal(find.disabled, false);
    const previous = button(page, "予定案に選ぶ");
    assert.match(previous.getAttribute("aria-label"), /合成 一.*13:00〜18:00/);
    assert.match(shown(), /移動時間は含みません[\s\S]*予定案に選ぶ/);
    // The newer answer first, then the older one.
    const drawnBy = button(page, "今から"), next = button(page, "翌日");
    drawnBy.onclick(); next.onclick();
    reads[3].resolve(answer(reads[3], "14:00")); await tick();
    const drawn = shown();
    assert.match(drawn, /14:00〜18:00/);
    previous.onclick();
    assert.ok(!page.querySelector(".urgent-plan").open, "a replaced slot cannot select a member");
    reads[2].resolve(answer(reads[2], "15:00")); await tick();
    assert.equal(shown(), drawn);
    // Changed conditions drop the read under way without starting another.
    page.querySelector(".urgent-form").onsubmit({preventDefault() {}});
    page.querySelector(".urgent-fields").oninput();
    assert.equal(find.disabled, false);
    reads[4].resolve(answer(reads[4], "16:00")); await tick();
    assert.equal(reads.length, 5);
    assert.match(shown(), /条件を変更しました/);
    assert.doesNotMatch(shown(), /16:00/);
    // A manual search keeps a focus target while the submit button is disabled.
    find.focus();
    page.querySelector(".urgent-form").onsubmit({preventDefault() {}});
    assert.equal(document.activeElement, page.querySelector(".urgent-summary"));
    reads[5].resolve({...answer(reads[5], "13:00"), proposals: []}); await tick();
    assert.match(shown(), /空きはありません/);
    page.querySelector(".urgent-form").onsubmit({preventDefault() {}});
    const mismatch = answer(reads[6], "13:00");
    mismatch.proposals[0].date = reads[0].params.day;
    reads[6].resolve(mismatch); await tick();
    assert.match(shown(), /空き時間は未取得/);
    assert.doesNotMatch(shown(), /空きはありません|予定案に選ぶ/);
    // A changed assignment keeps a screen with an unsaved form and only ends its reads.
    page.querySelector(".urgent-form").onsubmit({preventDefault() {}});
    assert.equal(find.disabled, true);
    run("hcViewReads.cancel()");
    assert.equal(reads[7].signal.aborted, true);
    reads[7].resolve(answer(reads[7], "17:00")); await tick();
    assert.doesNotMatch(shown(), /17:00/);
    assert.equal(find.disabled, false, "a read ended with its screen does not leave the button waiting");
  } finally {
    for (const [key, value] of Object.entries(own)) {
      if (value) Object.defineProperty(Element.prototype, key, value); else delete Element.prototype[key];
    }
    Object.assign(sandbox, {api, AbortController: controller}); restore();
  }
}

async function checkVisitPlanOrder() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), restore = officeState(home);
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, readPatientRows: sandbox.readPatientRows};
  const focused = document.activeElement, {reads, read} = heldReads(), submitted = [];
  const input = value => ({value, validity: {valid: true}}), form = new Element("form"), message = new Element("div");
  const controls = new Element("fieldset");
  const answer = (start, end) => ({proposal: {staff_id: 1, day: "2026-11-27", kind: "visit", visit_minutes: 30, ordering_note: "合成の順序",
    items: [{patient_id: 31, start_time: start, end_time: end}], unplaceable: [], versions: {staff: 1, patients: {31: 3}}}});
  try {
    sandbox.readPatientRows = async () => [{patient_id: 31, name: "合成 いち", status: "active", version: 3}];
    sandbox.hcPost = read;
    const planner = run("visitPlanner")({day: input("2026-11-27"), time: input("09:00"), kind: input("visit"), minutes: input("30"),
      save: {submit: decision => submitted.push(decision), message, controls}, form, current: () => true, reload() {}});
    const {box} = planner, result = box.querySelector(".urgent-result"), progress = box.querySelector(".urgent-status");
    box.open = true; await box.ontoggle();
    const [staff, pick] = box.querySelectorAll("select"), plan = button(box, "予定案を表示");
    // A condition far above keeps the place its focus gave it. The picker is close enough to show the reason as well.
    staff.validity = {valid: true}; await plan.onclick();
    assert.equal(document.activeElement, staff);
    assert.equal(progress.scrollOptions, undefined);
    staff.value = "1"; staff.onchange(); await plan.onclick();
    assert.match(content(progress), /訪問する患者を追加してください/);
    assert.equal(document.activeElement, pick);
    assert.equal(progress.scrollOptions?.block, "nearest", "the reason is not left behind the bar at the foot of a phone");
    assert.equal(reads.length, 0);
    pick.value = "31"; pick.onchange();
    const confirm = () => button(result, "登録内容を確認");
    // Changed conditions let the reader ask again while the first plan is still being made.
    const slow = plan.onclick(); planner.reset();
    const fast = plan.onclick();
    assert.deepEqual(reads.map(({kind}) => kind), ["visit-proposal.preview", "visit-proposal.preview"]);
    reads[1].resolve(answer("10:00", "10:30")); await fast;
    const drawn = content(result);
    assert.match(drawn, /10:00〜10:30/);
    reads[0].resolve(answer("09:00", "09:30")); await slow;
    assert.equal(content(result), drawn, "an older plan does not replace the newer one");
    // A plan taken off the screen can no longer be registered, whichever way it went.
    const first = confirm();
    planner.reset(); first.click();
    assert.equal(submitted.length, 0, "changed conditions withdraw the plan on the screen");
    let asked = plan.onclick();
    first.click();
    reads[2].resolve(answer("11:00", "11:30")); await asked;
    const second = confirm();
    asked = plan.onclick(); second.click();
    reads[3].resolve(answer("12:00", "12:30")); await asked;
    second.click();
    assert.equal(submitted.length, 0, "a newer plan withdraws the one before it");
    home.actor = 2; confirm().click(); home.actor = 1;
    assert.equal(submitted.length, 0, "a plan belongs to the operator who asked for it");
    confirm().click();
    assert.deepEqual(submitted.map(({op, body}) => [op, body.proposal.items[0].start_time]), [["visit-proposal.confirm", "12:00"]]);
    const release = submitted[0].hold();
    assert.equal(document.activeElement, message, "the focus waits on the progress while the controls are off");
    release();
    assert.equal(message.scrollOptions?.block, "nearest", "an outcome longer than the progress is brought into view");
    // A failure after the conditions changed is not shown, and the reader can ask again.
    asked = plan.onclick(); planner.reset();
    reads[4].reject(new Error("合成の読取り失敗")); await asked;
    assert.equal(content(result).trim(), "");
    assert.doesNotMatch(content(progress), /作成しています/);
    assert.equal(plan.disabled, false);
    assert.equal(plan.getAttribute("aria-disabled"), null);
    // #1575: the pressed button keeps the focus while the plan is made, and a second press asks nothing.
    progress.scrollOptions = null;
    asked = plan.onclick(); await plan.onclick();
    assert.equal(progress.scrollOptions?.block, "nearest", "the progress is in view while the plan is made");
    assert.equal(reads.length, 6);
    assert.equal(plan.disabled, false);
    assert.equal(plan.getAttribute("aria-disabled"), "true");
    assert.equal(document.activeElement, plan);
    reads[5].reject(new Error("合成の読取り失敗")); await asked;
    assert.equal(plan.getAttribute("aria-disabled"), null);
    assert.match(content(result), /予定案を取得できませんでした/);
    // The retry goes away with the failure it stands in, so its focus moves to the same button.
    const retry = button(result, "もう一度読み込む"); retry.focus();
    asked = retry.onclick();
    assert.equal(reads.length, 7);
    assert.equal(document.activeElement, plan);
    reads[6].resolve(answer("13:00", "13:30")); await asked;
    assert.match(content(result), /13:00〜13:30/);
    assert.equal(document.activeElement, result);
    message.scrollOptions = null;
    submitted[0].onResult({visits: [{visit_id: 1}]});
    assert.match(content(message), /訪問を1件登録しました/);
    assert.equal(document.activeElement, message);
    assert.equal(message.scrollOptions?.block, "nearest", "the finished registration is brought into view");
  } finally {
    run("trackEditor")(form, false); run("holdUrgentDraft(null)");
    Object.assign(sandbox, saved); restore(); document.activeElement = focused;
  }
}

// #1575: the picker's rows and the proposal are the server's own replies (test_homecare_proposals.py holds the server to
// this fixture), so the plan reaches its confirmation only if the directory really carries the version it is checked by.
async function checkVisitPlanFromDirectory() {
  const replies = require("../../../fixtures/urgent_plan_replies.json");
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), restore = officeState(home);
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost}, focused = document.activeElement, submitted = [], asked = [];
  const plain = value => JSON.parse(JSON.stringify(value));
  const {proposal} = replies.preview, input = value => ({value, validity: {valid: true}}), form = new Element("form");
  const [target] = proposal.items;
  let answer = replies.preview;
  try {
    Object.assign(home, {staff: replies.staff, actor: replies.staff[0].staff_id});
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/patients"); assert.equal(params.directory, "1");
      return replies.directory;
    };
    sandbox.hcPost = async (op, body) => {asked.push([op, plain(body.patient_ids)]); return answer;};
    const {box} = run("visitPlanner")({day: input(proposal.day), time: input("09:00"), kind: input(proposal.kind),
      minutes: input(String(proposal.visit_minutes)), save: {submit: (decision, {guard}) => submitted.push({...decision, guard})}, form,
      current: () => true, reload() {}});
    const result = box.querySelector(".urgent-result"), plan = button(box, "予定案を表示");
    box.open = true; await box.ontoggle();
    const [staff, pick] = box.querySelectorAll("select");
    staff.validity = {valid: true}; staff.value = String(proposal.staff_id); staff.onchange();
    const ids = replies.directory.items.map(row => row.patient_id);
    for (const id of ids) {pick.value = String(id); pick.onchange();}
    await plan.onclick();
    assert.deepEqual(asked, [["visit-proposal.preview", ids]]);
    assert.doesNotMatch(content(result), /情報が変わりました/);
    button(result, "登録内容を確認").click();
    assert.deepEqual(submitted.map(({op, body}) => [op, plain(body.proposal)]), [["visit-proposal.confirm", proposal]]);
    const [{verify, guard}] = submitted;
    const batch = {batch_id: 7, kind: "core.proposal", status: "confirmed", actor_staff_id: home.actor};
    const visit = {...target, visit_id: 4, staff_id: proposal.staff_id, status: "planned", visit_date: proposal.day,
      kind: proposal.kind, planned_minutes: proposal.visit_minutes};
    assert.equal(guard(), true);
    assert.equal(verify({batch, visits: [visit]}), true);
    for (const visits of [[], [null], [visit, visit], [{...visit, patient_id: 8}], [{...visit, start_time: "14:00"}]])
      assert.equal(verify({batch, visits}), false);
    assert.equal(verify({visits: [visit]}), false);
    assert.equal(verify({batch: {...batch, actor_staff_id: 9}, visits: [visit]}), false);
    // A change while the confirmation dialog is open withdraws the earlier decision too.
    staff.onchange();
    assert.equal(guard(), false);
    // Someone else changed the patient after the list was read.
    const patients = {...proposal.versions.patients, [target.patient_id]: proposal.versions.patients[target.patient_id] + 1};
    answer = {proposal: {...proposal, versions: {...proposal.versions, patients}}};
    await plan.onclick();
    assert.match(content(result), /患者または職員の情報が変わりました/);
    assert.equal(button(result, "登録内容を確認"), null);
    assert.equal(submitted.length, 1);
  } finally {
    run("trackEditor")(form, false); run("holdUrgentDraft(null)");
    Object.assign(sandbox, saved); restore(); document.activeElement = focused;
  }
}

async function checkCoordinationReadOrder() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), restore = officeState(home);
  const registerSection = sandbox.registerSection, patient = {name: "合成 例", patient_id: 7};
  let live = true;
  try {
    sandbox.registerSection = (_title, fill) => fill;
    const preferences = weekday => ({preferences: {patient_id: 7, preferred_weekdays: weekday, preferred_start: "",
      preferred_end: "", avoid_note: "", version: 1}});
    const {reads, read} = heldReads(), box = new Element("div");
    const fill = run("preferenceSection")(patient, () => live, read), again = () => fill(box, () => {});
    let slow = again(), fast = again();
    reads[1].resolve(preferences("1")); await fast;
    const drawn = content(box);
    assert.match(drawn, /火曜/);
    reads[0].resolve(preferences("0")); await slow;
    assert.equal(content(box), drawn);
    slow = again(); fast = again();
    reads[3].resolve(preferences("1")); await fast;
    reads[2].reject(new Error("合成の読取り失敗")); await slow;
    assert.equal(content(box), drawn, "a stale failure is not shown either");
    slow = again(); live = false;
    reads[4].resolve(preferences("2")); await slow;
    assert.equal(content(box), drawn, "a read of a screen that was left is not drawn");
    live = true;

    const visits = heldReads(), list = new Element("div");
    const draw = run("externalVisitSection")(patient, () => live, () => {}, visits.read), refill = () => draw(list, () => {});
    slow = refill(); fast = refill();
    assert.equal(content(list).match(/他の事業所の予定を読み込んでいます/g)?.length, 1, "the first read says it is reading");
    assert.deepEqual(visits.reads.map(({kind}) => kind),
      ["hc/external-visits", "hc/organizations", "hc/external-visits", "hc/organizations"]);
    visits.reads[2].resolve({items: [], kinds: {}}); visits.reads[3].reject(new Error("合成の読取り失敗")); await fast;
    const newest = content(list);
    assert.match(newest, /事業所の一覧を読み込めませんでした/);
    assert.doesNotMatch(newest, /読み込んでいます/);
    visits.reads[0].resolve({items: [], kinds: {}}); visits.reads[1].resolve({items: []}); await slow;
    assert.equal(content(list), newest);
  } finally {sandbox.registerSection = registerSection; restore();}
}

async function checkAllergyNoticeOrder() {
  const run = code => vm.runInContext(code, sandbox), {reads, read} = heldReads();
  const {api, AbortController: controller} = sandbox;
  const answer = causes => ({patient: {patient_id: 12, allergies: {none: {},
    items: causes.map(cause => ({kind: "allergy", cause, symptom: ""}))}}});
  try {
    Object.assign(sandbox, {api: read, AbortController});
    const notice = run("prescriptionAllergies")(12), newer = notice.reload();
    assert.deepEqual(reads.map(({signal}) => signal.aborted), [true, false]);
    reads[1].resolve(answer(["合成ペニシリン"])); await newer;
    const drawn = content(notice);
    assert.match(drawn, /合成ペニシリン/);
    reads[0].resolve(answer([])); await tick();
    assert.equal(content(notice), drawn, "an older answer cannot erase a cause");
    assert.equal(notice.ready, true);
    const slow = notice.reload(), fast = notice.reload();
    reads[2].reject(new Error("合成の読取り失敗")); await slow;
    assert.match(content(notice), /確認しています/);
    assert.equal(notice.ready, false);
    reads[3].resolve(answer(["合成ペニシリン"])); await fast;
    assert.equal(content(notice), drawn);
  } finally {Object.assign(sandbox, {api, AbortController: controller});}
}

module.exports = [
  direct(checkCoordination),
  direct(checkPatientOrganizations),
  direct(checkOrganizationDrafts),
  direct(checkAbsenceCancelAndUndo),
  direct(checkStaySuggestions),
  direct(checkFacilityCandidateCard),
  direct(checkParticipationCard),
  direct(checkSelectEnterKeepsForm),
  direct(checkResidencyDisplay),
  direct(checkClosingHistoryOrder),
  direct(checkUrgentStaffingOrder),
  direct(checkVisitPlanOrder),
  direct(checkVisitPlanFromDirectory),
  direct(checkCoordinationReadOrder),
  direct(checkAllergyNoticeOrder),
];
