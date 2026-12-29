"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
function section(file, start, end) {
  const source = fs.readFileSync("mcs/views/local_chat/" + file + ".js", "utf8");
  const from = source.indexOf(start), to = source.indexOf(end, from);
  assert(from >= 0 && to > from);
  return source.slice(from, to);
}
const code = section("homecare_registry", "function careRangeGuard(", "function canFocusCareTarget(") +
  section("patient_register", "function patientDifferences(", "// Only the exact first page") +
  section("patient_profile", "  async function compare(", "  const form = recordForm");
const keys = ["emergency_name", "emergency_relation", "emergency_phone"];
const original = ["合成甲", "兄", "000"];
const contact = parts => Object.fromEntries(keys.map((key, i) => [key, parts[i]]));
async function check(local, remote, choice, expected, switchActor = false) {
  const radios = [];
  function el(tag, textContent, cls, ...children) {
    const node = {textContent, children, firstChild: children[0], append(...items) {children.push(...items);}};
    if (tag === "input") {
      Object.assign(node, children[0]);
      radios.push(node);
      Object.defineProperty(node, "validity", {get: () => ({valid: radios.some(r => r.name === node.name && r.checked)})});
    }
    return node;
  }
  const record = {patient_id: 1, version: 1, profile: contact(original), name: "合成", note: ""};
  const latest = {...record, version: 2, profile: contact(remote), note: "保存側"};
  let reflected;
  const context = {
    el, closingSession: false, current: () => true, scopeAllowsPatient: () => true, hc: {patient: 1, actor: 1},
    api: async () => {
      if (switchActor) context.hc.actor = 2;
      return {patient: latest};
    }, schema: {}, profileMatches: () => true,
    patientFields: ({name, note}) => ({name, note}), PATIENT_FORM: [["name", "名前"], ["note", "備考"]],
    profile: {entries: new Map(keys.map((key, i) => [key, {spec: {kind: "text"}, read: () => local[i]}]))},
    conditions: {differences: () => ({additions: [], closed: []})}, patientRef: () => "",
    reviewAction: ({collect}) => {
      assert.equal(radios.length, choice ? 2 : 0);
      if (choice) {
        assert.equal(collect(), null);
        assert(radios.every(r => r.required && !r.checked));
        radios.find(r => r.value === choice).checked = true;
      }
      return collect();
    },
    panels: {current() {}}, patientEditor: (patient, schema, page, panel, {values}) => {
      reflected = values;
      return {addEventListener() {}, querySelector: selector => selector === "form" ? {dataset: {}} : null};
    },
    patientHeading() {}, form: {closest: () => ({replaceWith() {}})}, showNotice() {}, scroller: () => ({})
  };
  vm.runInNewContext(code, context);
  const result = await context.compare(record, {name: "入力側", note: ""}, () => true);
  if (switchActor) {
    assert.equal(result, null);
    assert.equal(radios.length, 0);
    return;
  }
  result.replaceEditor();
  assert.deepEqual(keys.map(key => reflected["profile-" + key]), expected);
  assert.equal(reflected.name, "入力側");
  assert.equal(reflected.note, "保存側");
}
process.exitCode = 1;
(async () => {
  const local = ["合成乙", "妹", "000"], remote = ["合成甲", "兄", "111"];
  await check(local, remote, null, null, true);
  await check(local, remote, "draft", local);
  await check(local, remote, "saved", remote);
  await check(local, original, null, local);
  await check(original, remote, null, remote);
  await check(local, local, null, local);
  await check(["", "", ""], remote, "draft", ["", "", ""]);
})().then(() => {process.exitCode = 0;}, error => {console.error(error);});
