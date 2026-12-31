"use strict";
// The synthetic browser transport supplies the audited response without the private projects array.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, sandbox, content, button, settle, timers, findAll} = require("../runtime");
const {direct} = require("../registry");

async function checkProfessionalReview() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc");
  const prev = {vocabulary: home.vocabulary, patient: home.patient, enabled: home.enabled, scope: home.scope, actor: home.actor,
    page: home.page, notice: home.notice, readOnly: home.readOnly};
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const offset = timers.length, now = Date.now() / 1000;
  const patient = {patient_id: 7, version: 3, name: "合成 患者"};
  const registered = {name: "合成 そら", profession: "看護師", organization: "合成相談室"};
  const after = {...registered, name: "合成 みどり", organization: "合成支援室"};
  const contact = {organization: registered.organization, link_id: 99, contact_id: 16, name: registered.name, phone: "000-0000-0123"};
  const post = {patient_id: 7, patient_version: 3, professional_id: 19, project_id: 12, revision: "choice",
    registered, after, before: registered, source: "post", kind: "post", observed_at: now - 60, proposal: after,
    actions: ["update", "add", "hold", "later", "spelling", "keep", "end", "bind"], contacts: [contact],
    history: [{action: "keep", actor: "合成職員", at: now - 121}, {action: "later", actor: "個人記録", at: now - 120}]};
  const answer = items => ({phone_warnings: [],
    phone_versions: [null, 16, 17].map(contact_id => ({link_id: 99, contact_id, version: "original"})), rooms: [{project_id: 12, state: "compared"}], items, offset: 0, total: items.length,
    more: false, valid_for_seconds: 300, valid_until: now + 300});
  const sends = [], reads = [], entries = new Map([[19, new Element("li")]]);
  let payload = answer([post]), dialog, choose = () => true, pending, reloads = 0;
  try {
    Object.assign(home, {patient: 7, actor: 1, enabled: true, scope: "all", readOnly: false, page: new Element("div")});
    sandbox.api = async (path, params) => {reads.push([path, structuredClone(params)]); return payload;};
    sandbox.hcPost = async (route, body, {verify}) => {
      assert(verify({done: true})); assert(!verify({})); sends.push([route, structuredClone(body)]);
      return {done: true};
    };
    sandbox.reviewAction = async review => {dialog = review; return choose(review);};
    home.vocabulary = {acquisition_states: {fetch_failed: "合成失敗", not_fetched: "合成未取得"}};
    const status = new Element("div");
    run("renderProfessionalReview")(status, new Map(), {items: [], rooms: [
      {project_id: 12, state: "failed"}, {project_id: 13, state: "unknown"}]}, {});
    assert.match(content(status), /合成失敗/);
    assert.match(content(status), /合成未取得/);
    home.vocabulary = prev.vocabulary;
    const view = run("professionalReview")(patient, {project_id: 12}, () => true, () => {reloads++;});
    const root = view.box, entry = entries.get(19);
    home.page.append(root, entry);
    const select = (node, value, n = 0) => {
      const input = findAll(node, child => child.tagName === "select")[n];
      assert(input.options.some(option => option.value === value), value);
      input.value = value; input.onchange();
    };
    const submit = async node => {button(node, "内容を確認").click(); await settle();};
    await view.show(entries);
    assert.deepEqual(reads, [["hc/team", {patient: 7, actor: 1, offset: 0}]]);
    assert.match(content(root), /合成職員/); assert.doesNotMatch(content(root), /個人記録|前回の名簿/);
    assert.equal(sends.length, 0);
    select(root, "update"); choose = () => null; await submit(root);
    assert.match(dialog.fields[0][1], /患者ID 7/);
    assert(dialog.fields.some(([label, text]) => label === "登録する内容" && text.includes(after.name)));
    const reviewText = dialog.fields.map(([, text]) => text).join("\n");
    for (const text of [registered.name, registered.organization, after.name, after.organization]) assert.ok(reviewText.includes(text), text);
    assert.equal(sends.length, 0);
    choose = () => new Promise(resolve => {pending = resolve;});
    await submit(root); await submit(root); home.actor = 2; pending(true); await settle();
    assert.equal(sends.length, 0);
    home.actor = 1; choose = () => true; await submit(root);
    assert.deepEqual(sends.pop(), ["patient-professional.review", {patient: 7, action: "update", revision: "choice"}]);
    select(entry, "bind"); assert(button(entry, "内容を確認").disabled);
    select(entry, "0", 1); await submit(entry);
    assert.deepEqual(sends.pop()[1], {patient: 7, action: "bind", link_id: 99, contact_id: 16, revision: "choice"});
    assert.equal(reloads, 2);
    payload = answer([{...post, phone: {...contact, person_verified: true, verified: false}, actions: ["verify_phone"]}]);
    await view.show(entries); assert.match(content(root), /電話する前/);
    select(entry, "verify_phone"); await submit(entry);
    assert.deepEqual(sends.pop()[1], {patient: 7, action: "verify_phone", revision: "choice"});
    payload = answer([{...post, kind: "linked_source", professional_id: 71, registered: after, actions: ["unlink_source"]}]);
    await view.show(entries);
    assert.doesNotMatch(content(root), /合成 そら/);
    select(root, "unlink_source"); await submit(root);
    assert.equal(sends.pop()[1].action, "unlink_source");
    payload = answer([{...post, kind: "missing", source: "roster", historical: true, after: null, actions: []}]);
    await view.show(entries);
    assert.match(content(root), /前回の名簿/); assert.equal(button(root, "内容を確認"), null);
    payload = answer([{...post, patient_id: 9}]); await view.show(entries); assert.doesNotMatch(content(root), /合成 みどり/);
    payload = answer([{...post, project_id: 99}]); await view.show(entries); assert.doesNotMatch(content(root), /合成 みどり/);
    payload = {...answer([post]), valid_for_seconds: 0}; await view.show(entries);
    assert.match(content(root), /有効期限/); assert.doesNotMatch(content(root), /合成 みどり/);
    // Ending a registration does not remove the manually entered number. Same digits are not a binding.
    const lines = [null, 16, 17].map(contactId => ({linkId: 99, contactId, version: "original", link: new Element("a"), warning: new Element("strong")}));
    const unchecked = () => {
      for (const {warning, link} of lines) {
        assert(!warning.hidden); assert.match(warning.textContent, /未照合/);
        assert(warning.id); assert.equal(link.getAttribute("aria-describedby"), warning.id);
      }
    };
    payload = null;
    const loading = view.show(new Map(), lines);
    unchecked();
    await loading; unchecked(); assert.match(content(root), /読み込めません/);
    payload = {...answer([]), rooms: []};
    await view.show(new Map(), lines); unchecked();
    payload = answer([]);
    for (const flag of ["restricted", "on_hold"]) {
      const partial = run("professionalReview")(patient, {project_id: 12, [flag]: true}, () => true, () => {});
      await partial.show(new Map(), lines); unchecked();
      partial.clear();
    }
    await view.show(new Map(), lines);
    assert(lines.every(line => line.warning.hidden));
    timers.at(-1)(); unchecked(); assert.match(content(root), /有効期限/);
    payload = answer([]);
    payload.phone_versions[1].version = "changed";
    await view.show(new Map(), lines);
    assert.deepEqual(lines.map(line => line.warning.hidden), [true, false, true]);
    delete payload.phone_versions;
    await view.show(new Map(), lines); unchecked();
    payload = {...answer([]), phone_warnings: [{link_id: 99, contact_id: 16}]};
    await view.show(new Map(), lines);
    assert.deepEqual(lines.map(line => line.warning.hidden), [true, false, true]);
    assert.equal(lines[1].link.getAttribute("aria-describedby"), lines[1].warning.id);
    assert.match(lines[1].warning.textContent, /担当者と番号を再確認/);
    payload.phone_warnings = [{link_id: 99, contact_id: null}];
    await view.show(new Map(), lines);
    assert.deepEqual(lines.map(line => line.warning.hidden), [false, true, true]);
    assert.equal(lines[1].link.getAttribute("aria-describedby"), null);
    const numbers = lines.map(({link, warning}, i) => {
      const node = new Element("span");
      link.textContent = "000-0000-000" + i;
      node.append(warning, link);
      home.page.append(node);
      return node;
    });
    payload = answer([]);
    await view.show(new Map(), lines);
    const dial = i => button(numbers[i], "000-0000-000" + i).click();
    const beforeDial = reads.length;
    payload.phone_versions[1].version = "new";
    dial(1); dial(1); await settle();
    assert.equal(reads.length, beforeDial + 1);
    assert.deepEqual(reads.at(-1), ["hc/team", {patient: 7, actor: 1, limit: 1}]);
    assert.match(content(numbers[1]), /番号が変わった/);
    assert(!lines[1].link.hidden);
    payload = null;
    dial(0); await settle();
    assert(lines[1].link.hidden);
    assert.match(content(numbers[0]), /照合できません/);
    payload = answer([]);
    dial(2); await settle();
    assert.match(content(numbers[2]), /表示中の番号と一致/);
    timers.at(-1)();
    assert.match(content(numbers[2]), /期限切れ/);
    const normalApi = sandbox.api;
    let resume;
    sandbox.api = () => new Promise(resolve => {resume = resolve;});
    dial(0);
    view.clear();
    resume(answer([])); await settle();
    unchecked();
    assert.doesNotMatch(content(numbers[0]), /表示中の番号と一致/);
    sandbox.api = normalApi;
    payload = answer([post]);
    await view.show(entries);
    select(root, "hold");
    choose = review => review.collect();
    await submit(root);
    assert.equal(sends.pop()[1].until, run("shiftDay(siteToday(), 1)"));
    payload = answer([{...post, deferred: true, deferred_until: run("shiftDay(siteToday(), 1)")}]);
    await view.show(entries); select(root, "later"); choose = () => true; await submit(root);
    assert.equal(dialog.accept, "後回しを解除"); assert(!("until" in sends.pop()[1]));
    const pages = [{...answer([post]), more: true, total: 2},
      {...answer([{...post, kind: "added", source: "roster", registered: null, professional_id: null, actions: []}]), offset: 1, total: 2}];
    sandbox.api = async (path, params) => pages[params.offset];
    for (const [first, second] of [[undefined, undefined], ["a", undefined], ["a", "b"], ["", ""]]) {
      pages[0].page_revision = first; pages[1].page_revision = second;
      await view.show(entries, lines);
      assert.match(content(root), /もう一度読み込んでください/); unchecked();
      assert.doesNotMatch(content(root), /合成 みどり|名簿で新たに確認/);
    }
    pages[0].page_revision = pages[1].page_revision = "consistent";
    button(root, "もう一度読み込む").click(); await settle();
    assert.match(content(root), /名簿で新たに確認/);
    sandbox.api = async () => payload;
    let release;
    payload = new Promise(resolve => {release = resolve;});
    const late = view.show(entries);
    payload = answer([]); await view.show(entries); release(answer([post])); await late;
    assert(root.hidden); assert.equal(entry.children.length, 0);
    view.clear();
    const candidate = run("professionalEntry")(patient, {...after, sender_id: "123", observed_at: now,
      revision: "choice", replace_previous: true}, () => {});
    home.page.append(candidate);
    sends.length = 0;
    sandbox.hcPost = async (route, body) => {sends.push([route, structuredClone(body)]); return {record: {patient_id: 7, professional_id: 21}};};
    choose = () => false; button(candidate, "登録し直す").click(); await settle();
    assert.equal(dialog.accept, "前の登録と追加出典を終了して登録し直す");
    assert.equal(sends.length, 0);
    choose = () => true; button(candidate, "登録し直す").click(); await settle();
    assert.equal(sends.length, 1); assert.equal(sends[0][1].replace_previous, true);
  } finally {
    Object.assign(home, prev); Object.assign(sandbox, saved); timers.splice(offset);
  }
}

module.exports = [direct(checkProfessionalReview)];
