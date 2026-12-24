"use strict";
// Ledger documents: the shared paper, the print sheet's lifetime, and the shared document editor. Synthetic kinds only.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button} = require("../runtime");
const {direct, whenPharmacy} = require("../registry");

const run = code => vm.runInContext(code, sandbox);
const KIND = "nursing.note";
const FORM = [
  {item: "visit_day", label: "訪問日", group: "訪問", type: "date", required: true, choices: [], max_length: 500, method: "rule"},
  {item: "observed", label: "観察", group: "訪問", type: "multiline", required: true, choices: [], max_length: 200, method: "manual"},
  {item: "agreed", label: "同意", group: "合意", type: "boolean", required: false, choices: [], max_length: 500, method: "manual"},
  {item: "count", label: "回数", group: "合意", type: "integer", required: false, choices: [], max_length: 500, method: "manual"},
  {item: "tasks", label: "作業", group: "合意", type: "lines", required: false, choices: [], max_length: 80, method: "manual"},
  {item: "level", label: "程度", group: "合意", type: "choice", required: false, choices: ["軽い", "重い"], max_length: 500, method: "manual"},
  {item: "source", label: "出典", group: "合意", type: "text", required: false, choices: [], max_length: 500, method: "rule"},
];
function synthetic(overrides = {}) {
  return {document_id: 12, patient_id: 3, kind: KIND, schema_version: 1, visit_id: 40, period: null, recipient: null,
    status: "draft", confirmed_version: 0, version: 2, generated: true, items: FORM.map(entry => entry.item), form: FORM,
    values: {visit_day: "2026-06-10", observed: "<b>合成の所見</b>", agreed: false, count: 0, tasks: ["合成の作業1", "合成の作業2"]},
    missing: [], evidence: {visit_day: [["nursing.visit", 40]]}, problems: [],
    header: {patient: {name: "合成 花子"}, recipient: null}, digest: "合成の照合値", confirmed: null, correction_reason: "",
    ...overrides};
}
function withMeta(test) {
  const before = run("hc.meta");
  run(`hc.meta = Object.assign({}, hc.meta, {drafters: {"${KIND}": "合成の記録書"}})`);
  try {return test();} finally {sandbox.savedMeta = before; run("hc.meta = savedMeta");}
}

// One paper per document: the patient, the number and the stage sit in the head rows a printer repeats per page,
// blank items read by who fills them, page text stays text and no control reaches the paper.
function checkDocumentPaper() {
  withMeta(() => {
    const confirmed = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 2,
      header: {patient: {name: "合成 花子"}, recipient: {organization: "合成 医院", contact: "合成 医師", contact_role: "主治医"}}}));
    assert.equal(confirmed.className, "care-paper");
    assert.equal(confirmed.querySelector("h1").textContent, "合成の記録書");
    assert.doesNotMatch(confirmed.querySelector("h1").textContent, /合成 花子/, "the patient stays out of the title a PDF is named after");
    const head = findAll(confirmed, node => node.tagName === "thead")[0];
    assert.deepEqual(head.querySelectorAll("th").map(cell => cell.textContent),
      ["合成 花子　文書 12・確定 第2版", "宛先　合成 医院（合成 医師・主治医）"]);
    const rows = confirmed.querySelectorAll("tr").filter(row => row.parentNode.tagName === "tbody");
    const text = rows.map(row => row.children.map(cell => cell.textContent).join("|"));
    assert.deepEqual(text, ["訪問", "訪問日|2026-06-10", "観察|<b>合成の所見</b>", "合意", "同意|いいえ", "回数|0",
      "作業|合成の作業1\n合成の作業2", "程度|未記入", "出典|記録なし"]);
    assert.equal(rows[0].className, "paper-group");
    assert.equal(find(confirmed, node => node.tagName === "button"), null, "no control on paper");
    assert.equal(find(confirmed, node => node.className === "draft-watermark"), null);

    const draft = run("documentPaper")(synthetic());
    assert.equal(draft.querySelector("thead").querySelector("th").className, "draft-label");
    assert.match(content(draft), /合成 花子　文書 12・下書き/);
    assert.ok(find(draft, node => node.className === "draft-watermark"));
    // An undeclared kind still gets a neutral title, and an item without a label is named by its code.
    const bare = run("documentPaper")(synthetic({kind: "nursing.other", form: [{...FORM[1], label: ""}]}));
    assert.equal(bare.querySelector("h1").textContent, "文書");
    assert.match(content(bare), /observed/);
  });
}

// The care plan and the earlier visit report keep their paper: one status row, the same class and the same rows.
async function checkPharmacyPaperUnchanged() {
  const saved = sandbox.showPrintPreview, shown = [];
  sandbox.showPrintPreview = (title, trigger, paper) => {shown.push([title, paper]); return paper;};
  try {
    run("pharmacyDocument")({title: "合成の計画書", watermark: "下書き", fields: [["管理", "<合成>"]]}, null);
    run("pharmacyDocument")({title: "合成の報告書", watermark: "", fields: [["宛先", "合成"]]}, null);
  } finally {sandbox.showPrintPreview = saved;}
  const [[title, draft], [, final]] = shown;
  assert.equal(title, "合成の計画書");
  assert.equal(draft.className, "pharmacy-document");
  assert.deepEqual(draft.querySelectorAll("th").map(cell => [cell.textContent, cell.className]),
    [["下書き", "draft-label"], ["管理", ""]]);
  assert.equal(draft.querySelector("td").textContent, "<合成>");
  assert.ok(find(draft, node => node.className === "draft-watermark"));
  assert.deepEqual(final.querySelectorAll("th").map(cell => cell.textContent), ["確定済み", "宛先"]);
  assert.equal(find(final, node => node.className === "draft-watermark"), null);
}

// A sheet never outlives the screen beneath it. A screen change shuts it without the "close" event (its opener must
// not redraw over the new screen); 「戻る」 closes it and keeps the screen and address that are still shown.
async function checkPrintSheetLifetime() {
  const savedWindow = sandbox.window, savedHistory = sandbox.history, savedLocation = sandbox.location, savedURL = sandbox.URL;
  const addresses = [];
  sandbox.window = {print() {}, addEventListener() {}, removeEventListener() {}};
  const open = () => {
    const trigger = run('el("button", "合成の印刷")');
    document.body.append(trigger);
    const sheet = run("showPrintPreview")("合成の紙面", trigger, run('el("p", "合成")'));
    const closed = [];
    sheet.addEventListener("close", () => closed.push(true));
    return {sheet, trigger, closed};
  };
  try {
    sandbox.location = {};
    sandbox.history = {replaceState: (base, title, url) => addresses.push(url)};
    run("hc.printSheet = null");
    for (const leave of ["hcScreen()", "invalidatePatient()"]) {
      const {sheet, closed} = open();
      assert.equal(run("hc.printSheet"), sheet);
      assert.equal(document.getElementById("workspace").inert, true);
      run(leave);
      assert.equal(run("hc.printSheet"), null, leave);
      assert.ok(!document.body.children.includes(sheet), leave);
      assert.equal(document.getElementById("workspace").inert, false, `${leave} gives the page back`);
      assert.deepEqual(closed, [], `${leave} does not tell the opener to redraw`);
    }

    const sourceAddress = "http://127.0.0.1:5000/synthetic/#patient=3";
    sandbox.location = new URL(sourceAddress);
    sandbox.URL = URL;
    const {sheet, trigger, closed} = open();
    assert.deepEqual(addresses, ["/"]);
    // A reread leaves the sheet open; only the browser's 「戻る」 closes it.
    await run("restoreScreenFromHash()");
    assert.equal(run("hc.printSheet"), sheet);
    await run("restoreScreenFromHash({sameTab: true})");
    assert.equal(run("hc.printSheet"), null);
    assert.deepEqual(addresses, ["/", sourceAddress], "the address returns to the screen still shown");
    assert.equal(run("printReturn"), null);
    assert.equal(run('hashParams().get("patient")'), "3");
    assert.deepEqual(closed, [true]);
    assert.equal(document.activeElement, trigger);
    trigger.remove();
  } finally {
    run("hc.printSheet?.shut?.({navigating: true})");
    sandbox.window = savedWindow; sandbox.history = savedHistory; sandbox.location = savedLocation; sandbox.URL = savedURL;
  }
}

module.exports = [
  direct(checkDocumentPaper),
  whenPharmacy(direct(checkPharmacyPaperUnchanged)),
  direct(checkPrintSheetLifetime),
];
