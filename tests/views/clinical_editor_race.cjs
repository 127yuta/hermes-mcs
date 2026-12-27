"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
const source = file => fs.readFileSync(path.join(__dirname, "../../mcs/views/local_chat", file + ".js"), "utf8");
function extract(file, name) {
  const code = source(file), start = code.indexOf("function " + name + "(");
  assert.ok(start >= 0);
  return code.slice(start, code.indexOf("\n}", start) + 2);
}
function el(tag, text, cls, attrs, ...children) {
  return {tag, text, cls, children, ...attrs,
    get firstChild() {return this.children[0];},
    setAttribute() {}, focus() {}, closest() {return {querySelectorAll: () => [], querySelector: () => ({focus() {}})};},
    append(...nodes) {this.children.push(...nodes);},
    prepend(node) {this.children.unshift(node);},
    replaceChildren(...nodes) {this.children = nodes;},
    contains(node) {return node === this || this.children.some(child => child.contains?.(node));},
    querySelector() {return null;}, isConnected: true};
}
const content = node => [node.text, ...node.children.map(content)].join(" ");
const form = saved => Object.assign(el("form"), {saved});
const body = el("body");
const ctx = vm.createContext({
  document: {body, activeElement: body},
  el, card: (title, children, opts) => ({children, button: opts.actions[0]}),
  hasEditors: node => node.dirty || node.children.some(ctx.hasEditors),
  leaveEditors: (_, proceed) => proceed(), readProblem: msg => el("p", msg),
  ALLERGY_KINDS: {allergy: "アレルギー", side_effect: "副作用"},
  chip: text => el("span", text), kv: () => el("dl"), longDay: day => day,
  allergyCheck: () => el("button"), allergyEntry: (_, row) => el("article", row.cause),
  newAllergy: (_, markers, saved) => form(saved), renderConditions: () => [],
  canOpenPatientFiles: () => true, canUploadPatientFiles: () => true,
  sharedPdfNotice: () => "", fileForm: (_, rules, saved) => form(saved),
});
for (const [file, names] of Object.entries({
  homecare: ["adder", "sectionAdder"], record_forms: ["preserveEditors", "patientRecordSection"],
  clinical: ["renderAllergies", "refreshAllergyGroups", "clinicalSections"], patient_files: ["filesCard"],
})) for (const name of names) vm.runInContext(extract(file, name), ctx);

const side = {kind: "side_effect", cause: "合成B"};
const patient = {patient_id: 1, conditions: [], allergies: {items: [side], none: {allergy: {confirmed_on: "2026-01-01"}}}};
const fresh = {patient: {allergies: {items: [side, {kind: "allergy", cause: "合成A"}]}}};
const clinical = () => ctx.clinicalSections(patient, () => true)[1];
const files = () => ctx.filesCard(patient, [], {limit: 5}, () => true);
async function main() {
  for (const result of [fresh, null]) {
    const sheet = clinical(), [area, body] = sheet.children;
    const draft = body.children[1].firstChild;
    draft.dirty = true;
    assert.match(content(body), /確認してなし/);
    ctx.api = async () => result;
    sheet.button.onclick();
    await area.firstChild.saved();
    assert.ok(body.children[1].children.includes(draft));
    assert.doesNotMatch(content(body), /確認してなし/);
    assert.match(content(body.children[0]), result ? /合成A/ : /読み込めません/);
    assert.equal(area.firstChild, undefined);
  }
  for (const make of [clinical, files]) for (const duringRead of [false, true]) {
    const sheet = make(), area = sheet.children.find(node => node.cls === "hc-adder");
    let finish;
    ctx.api = () => new Promise(resolve => {finish = resolve;});
    sheet.button.onclick();
    const saved = area.firstChild.saved;
    const pending = duringRead && saved();
    area.children[1].onclick();
    sheet.button.onclick();
    const next = area.firstChild;
    next.dirty = true;
    const done = pending || saved();
    finish(make === files ? {items: []} : fresh);
    await done;
    assert.equal(area.firstChild, next);
  }
  const sheet = files(), area = sheet.children[1];
  sheet.button.onclick();
  const upload = area.firstChild;
  ctx.api = async () => null;
  await upload.saved();
  assert.equal(area.firstChild, upload);
  ctx.api = async () => ({items: []});
  await upload.saved();
  assert.equal(area.firstChild, undefined);
}
process.exitCode = 1;
main().then(() => {process.exitCode = 0;});
