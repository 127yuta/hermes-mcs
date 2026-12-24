"use strict";
// Ledger documents: the shared paper, the print sheet's lifetime, and the shared document editor. Synthetic kinds only.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle} = require("../runtime");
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
// Names the synthetic kind for as long as the test runs, a promise included, and then restores the page's own names.
function withMeta(test) {
  const before = run("hc.meta");
  const restore = () => {sandbox.savedMeta = before; run("hc.meta = savedMeta");};
  run(`hc.meta = Object.assign({}, hc.meta, {drafters: {"${KIND}": "合成の記録書"}})`);
  let result;
  try {result = test();} catch (error) {restore(); throw error;}
  if (result?.then) return result.finally(restore);
  restore();
  return result;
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
    // Only the patient, the number and the stage repeat on every page; the recipient heads the first page only.
    const head = findAll(confirmed, node => node.tagName === "thead")[0];
    assert.deepEqual(head.querySelectorAll("th").map(cell => cell.textContent), ["合成 花子　文書 12・確定 第2版"]);
    assert.match(content(find(confirmed, node => node.className === "paper-meta")), /宛先　合成 医院（合成 医師・主治医）/);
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
    // An undeclared kind still gets a neutral title, and an item without a label never shows its internal code.
    const bare = run("documentPaper")(synthetic({kind: "nursing.other", form: [{...FORM[1], label: ""}]}));
    assert.equal(bare.querySelector("h1").textContent, "文書");
    assert.match(content(bare), /（表示名のない欄）/);
    assert.doesNotMatch(content(bare), /observed/);
    // A confirmed version read while the document is being corrected is that version, not a draft.
    const version = run("documentPaper")(synthetic({status: "correcting", confirmed_version: 1, version: 4, current: true}));
    assert.equal(version.querySelector("thead").querySelector("th").textContent, "合成 花子　文書 12・確定 第1版");
    assert.equal(version.querySelector("thead").querySelector("th").className, "");
    assert.equal(find(version, node => node.className === "draft-watermark"), null);
    // A form with its own title item names the paper with the confirmed value and does not repeat it as a row.
    const titled = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1, current: true,
      form: [{...FORM[1], item: "title", label: "題", group: ""}, FORM[1]],
      values: {title: "合成の題（確定のとき）", observed: "合成の所見"}}));
    assert.equal(titled.querySelector("h1").textContent, "合成の題（確定のとき）");
    assert.doesNotMatch(content(titled.querySelector("tbody")), /合成の題/);
    // A blank title falls back to the kind's name, and the row stays.
    const untitled = run("documentPaper")(synthetic({form: [{...FORM[1], item: "title", label: "題"}], values: {title: ""}}));
    assert.equal(untitled.querySelector("h1").textContent, "合成の記録書");
    assert.match(content(untitled.querySelector("tbody")), /題/);
  });
}

// The first page's heading, read place by place.
function headingOf(paper) {
  const lines = className => {
    const box = find(paper, node => node.className === className);
    return box ? box.children.map(line => line.textContent) : [];
  };
  return {meta: lines("paper-meta"), office: lines("paper-office"), patient: lines("paper-patient"),
    closing: lines("paper-closing")};
}
const PAPER_HEADER = {
  patient: {name: "合成 花子", birth_date: "1940-01-02", sex: "女性", postal_code: "000-0000", address: "合成市1-1",
    phone: "000-0000-0000"},
  office: {name: "合成 薬局", address: "合成市2-2", phone: "000-1111", fax: "000-2222"},
  recipient: {organization: "合成 医院", contact: "合成 医師", contact_role: "主治医"}};
// Registers a synthetic kind's own heading lines for as long as the test runs.
function withPaperKind(paper, test) {
  const kinds = run("documentKinds"), before = kinds[KIND];
  kinds[KIND] = {paper};
  try {return withMeta(test);} finally {if (before === undefined) delete kinds[KIND]; else kinds[KIND] = before;}
}

// The heading runs recipient and day, office, patient, then the body and the closing lines. The paper prints the core
// heading for every kind and places a kind's own lines where it asks, without knowing their keys. The patient's items
// read 「未登録」 when blank; any other line without a value is left out. The day is the confirmation day in Japan time.
function checkDocumentPaperHeading() {
  const own = {date: "報告日", lines: header => ({issuer: [["合成の担当", header.own?.staff]],
    patient: [["合成の連絡先", header.own?.contact]], closing: [header.own?.note]})};
  withPaperKind(own, () => {
    // Every line present; confirmed at 16:00 UTC, which is the next day in Japan.
    const full = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1, current: true,
      confirmed_at: 1781107200, header: {...PAPER_HEADER, own: {staff: "合成 一郎", contact: "合成 家族", note: "合成の固定文言"}}}));
    assert.deepEqual(full.children.map(node => node.className || node.tagName), ["h1", "paper-heading", "table", "paper-closing"]);
    assert.deepEqual(headingOf(full), {
      meta: ["宛先　合成 医院（合成 医師・主治医）", "報告日　2026年6月11日"],
      office: ["合成 薬局", "合成市2-2", "電話　000-1111　FAX　000-2222", "合成の担当　合成 一郎"],
      patient: ["患者　合成 花子", "生年月日　1940-01-02", "性別　女性", "住所　〒000-0000 合成市1-1", "電話　000-0000-0000",
        "合成の連絡先　合成 家族"],
      closing: ["合成の固定文言"]});
    assert.deepEqual(findAll(full, node => node.tagName === "thead")[0].querySelectorAll("th").map(cell => cell.textContent),
      ["合成 花子　文書 12・確定 第1版"], "only the patient, number and version repeat on later pages");

    // Unregistered patient items read 「未登録」; a blank office line, a blank own line and the closing are left out.
    const blank = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1, current: true,
      confirmed_at: 1781049600, header: {patient: {name: "合成 花子", birth_date: "", sex: "未登録", postal_code: null,
        address: null, phone: ""}, office: {name: "合成 薬局", address: "", phone: "", fax: ""}, recipient: null,
        own: {staff: "", contact: null, note: "  "}}}));
    assert.deepEqual(headingOf(blank), {meta: ["報告日　2026年6月10日"], office: ["合成 薬局"],
      patient: ["患者　合成 花子", "生年月日　未登録", "性別　未登録", "住所　未登録", "電話　未登録"], closing: []});
    assert.deepEqual(blank.children.map(node => node.className || node.tagName), ["h1", "paper-heading", "table"]);

    // A long address and a long office name are printed whole; the paper wraps them rather than cutting them.
    const longAddress = "合成県合成市合成町" + "一丁目".repeat(30) + "合成マンション101号室";
    const longOffice = "合成 " + "在宅".repeat(40) + "薬局";
    const long = run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1, current: true,
      confirmed_at: 1781049600, header: {...PAPER_HEADER, patient: {...PAPER_HEADER.patient, address: longAddress},
        office: {...PAPER_HEADER.office, name: longOffice}}}));
    assert.ok(headingOf(long).patient.includes(`住所　〒000-0000 ${longAddress}`));
    assert.equal(headingOf(long).office[0], longOffice);

    // No day yet for a draft, for the content about to be confirmed, nor for a document being corrected, whose last
    // confirmation belongs to the previous version.
    const pending = ["報告日　確定した日が入ります"];
    assert.deepEqual(headingOf(run("documentPaper")(synthetic({header: PAPER_HEADER}))).meta.slice(1), pending);
    assert.deepEqual(headingOf(run("documentPaper")(synthetic({header: PAPER_HEADER}), {stage: "確定する内容"})).meta.slice(1),
      pending);
    assert.deepEqual(headingOf(run("documentPaper")(synthetic({status: "correcting", confirmed_version: 1, version: 4,
      header: PAPER_HEADER, confirmed: {confirmed_version: 1, confirmed_at: 1781049600}}))).meta.slice(1), pending);
    // A confirmed document read through api/hc/document carries the day in `confirmed`.
    assert.deepEqual(headingOf(run("documentPaper")(synthetic({status: "confirmed", confirmed_version: 1,
      header: PAPER_HEADER, confirmed: {confirmed_version: 1, confirmed_at: 1781107200}}))).meta.slice(1),
      ["報告日　2026年6月11日"]);
  });
  // A kind that registers no heading of its own still prints the core heading, with a neutral name for the day.
  withMeta(() => {
    const bare = run("documentPaper")(synthetic({kind: "nursing.other", status: "confirmed", confirmed_version: 1,
      current: true, confirmed_at: 1781049600, header: PAPER_HEADER}));
    assert.deepEqual(headingOf(bare).meta, ["宛先　合成 医院（合成 医師・主治医）", "確定日　2026年6月10日"]);
    assert.equal(headingOf(bare).office.length, 3);
    assert.equal(find(bare, node => node.className === "paper-closing"), null);
  });
}

// The visit report adds the pharmacist under the office, the care manager after the patient and the office's fixed
// note after the body, each only when it has a value. An older version without these adds nothing.
function checkVisitReportPaperHeading() {
  const report = drafter => run("documentPaper")(synthetic({kind: "pharmacy.visit_report", status: "confirmed",
    confirmed_version: 1, current: true, confirmed_at: 1781049600, header: {...PAPER_HEADER, ...drafter}}));
  const full = headingOf(report({drafter: {pharmacist: "合成 一郎",
    care_manager: {organization: "合成 居宅", contact: "合成 ケアマネ"}, footer_note: "合成の固定文言"}}));
  assert.equal(full.meta[1], "報告日　2026年6月10日");
  assert.equal(full.office.at(-1), "訪問した薬剤師　合成 一郎");
  assert.equal(full.patient.at(-1), "担当ケアマネジャー　合成 居宅（合成 ケアマネ）");
  assert.deepEqual(full.closing, ["合成の固定文言"]);
  const noManager = headingOf(report({drafter: {pharmacist: "", care_manager: null, footer_note: ""}}));
  assert.deepEqual(noManager.office, ["合成 薬局", "合成市2-2", "電話　000-1111　FAX　000-2222"]);
  assert.equal(noManager.patient.at(-1), "電話　000-0000-0000");
  assert.deepEqual(noManager.closing, []);
  assert.equal(headingOf(report({drafter: {care_manager: {organization: "合成 居宅", contact: ""}}})).patient.at(-1),
    "担当ケアマネジャー　合成 居宅");
  assert.deepEqual(headingOf(report({})).closing, [], "a version without the report's own heading still reads");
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

// ---------- The shared editor ----------
// A harness around documentEditor: the answers come from `answers`, writes are recorded, and every global it replaces
// is put back, because later checks run on the same page.
async function withEditor(test) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
  const before = run("({patient: hc.patient, actor: hc.actor, scope: hc.scope})");
  const h = {reads: 0, posts: [], reviews: [], answers: [], pending: null, review: () => true};
  const next = () => h.answers.length > 1 ? h.answers.shift() : h.answers[0];
  sandbox.api = async (path, params) => {
    if (path === "hc/document-review") return {issues: [], notices: [], digest: "a".repeat(64)};
    assert.equal(path, "hc/document");
    assert.equal(params.id, 12);
    h.reads++;
    if (h.pending) await h.pending;
    return {record: structuredClone(next())};
  };
  sandbox.hcPost = async (op, body, options = {}) => {
    h.posts.push([op, JSON.parse(JSON.stringify(body))]);
    const answer = h.write ? await h.write(op, body) : {record: structuredClone(next())};
    if (options.verify && !options.verify(answer)) throw Object.assign(new Error("確認できません"), {code: "outcome_unknown", fields: []});
    return answer;
  };
  sandbox.reviewAction = async review => {h.reviews.push(review); return h.review(review);};
  sandbox.showNotice = () => {};
  run("hc.patient = 3; hc.actor = 1; hc.scope = 'all'");
  try {
    await withMeta(() => test(h));
  } finally {
    Object.assign(sandbox, saved);
    sandbox.savedState = before;
    run("hc.patient = savedState.patient; hc.actor = savedState.actor; hc.scope = savedState.scope; changedEditors.clear(); syncUnloadGuard()");
  }
}
const open = async h => {
  const box = run("documentEditor")(12, {patientId: 3});
  document.body.append(box);
  await settle();
  return box;
};
const named = (box, name) => find(box, node => node.name === name && ["input", "select", "textarea"].includes(node.tagName));
const type = (box, name, value) => {
  const input = named(box, name);
  input.value = value;
  box.querySelector("form").listeners.input({target: input});
};

// Each item type gets its own control, rule items are read rather than typed, blank and false stay apart, and the
// material of an item opens from the item and returns to it.
async function checkEditorDrawsTheForm() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    const box = await open(h);
    assert.match(content(box), /合成の記録書[\s\S]*下書き[\s\S]*合成 花子（ID 3）/);
    assert.equal(named(box, "visit_day"), null, "a rule item has no input");
    assert.equal(named(box, "source"), null);
    const values = findAll(box, node => node.className === "document-value").map(node => node.textContent);
    assert.deepEqual(values, ["2026-06-10", "記録なし"]);
    assert.equal(named(box, "observed").tagName, "textarea");
    assert.equal(named(box, "observed").value, "<b>合成の所見</b>");
    assert.equal(named(box, "agreed").value, "false", "いいえ is not blank");
    assert.deepEqual(named(box, "agreed").options.map(option => option.textContent), ["未記入", "はい", "いいえ"]);
    assert.equal(named(box, "count").type, "number");
    assert.equal(named(box, "count").value, "0");
    assert.equal(named(box, "tasks").value, "合成の作業1\n合成の作業2");
    assert.deepEqual(named(box, "level").options.map(option => [option.value, option.textContent]),
      [["", "未記入"], ["0", "軽い"], ["1", "重い"]]);
    assert.equal(named(box, "level").value, "");
    // Material: 「元の記録」 sits only on the item with evidence, opens the row, and 「欄へ戻る」 returns to it.
    const sources = findAll(box, node => node.tagName === "button" && node.textContent === "元の記録");
    assert.equal(sources.length, 1);
    const materials = find(box, node => node.className === "document-materials");
    sources[0].onclick();
    assert.equal(materials.open, true);
    assert.equal(document.activeElement.tagName, "li");
    button(materials, "欄へ戻る").onclick();
    assert.equal(document.activeElement, sources[0]);
    assert.equal(button(materials, "欄へ戻る"), null);
    // A draft offers confirming as the main action, making it again and withdrawing; never correcting.
    const actions = find(box, node => node.className === "record-actions");
    assert.deepEqual(actions.children.filter(node => node.tagName === "button").map(node => node.textContent),
      ["確定する", "下書きを作り直す", "取り下げる"]);
    box.remove();
  });
}

// Only changed items are sent, typed as the schema says; a cleared item is sent as null. Unsaved input blocks
// confirming, and the editor reads the saved document again and returns focus to the save button.
async function checkEditorSavesOnlyChanges() {
  await withEditor(async h => {
    h.answers = [synthetic(), synthetic({version: 3, values: {...synthetic().values, observed: "合成の新しい所見", count: null,
      agreed: true, level: "重い"}})];
    const box = await open(h);
    const confirm = button(box, "確定する");
    assert.equal(confirm.disabled, false);
    type(box, "observed", "合成の新しい所見");
    assert.equal(confirm.disabled, true, "unsaved input blocks confirming");
    assert.equal(button(box, "下書きを作り直す").disabled, true);
    type(box, "count", "");
    type(box, "agreed", "true");
    type(box, "level", "1");
    type(box, "tasks", "合成の作業1\n合成の作業2\n");
    await button(box, "変更を保存").onclick();
    await settle();
    assert.deepEqual(h.posts, [["document.save", {id: 12, expected_version: 2,
      values: {observed: "合成の新しい所見", count: null, agreed: true, level: "重い"}}]],
      "a trailing empty line in a list is not a change");
    assert.equal(h.reads, 2);
    assert.equal(named(box, "observed").value, "合成の新しい所見");
    assert.equal(document.activeElement, button(box, "変更を保存"));
    assert.equal(button(box, "確定する").disabled, false);
    box.remove();
  });
}

// A newer version keeps the input. Comparing brings the latest values under it, so someone else's change to another
// item is not overwritten, and the next save carries the latest version and only this operator's item.
async function checkEditorKeepsInputOnConflict() {
  await withEditor(async h => {
    const latest = synthetic({version: 5, values: {...synthetic().values, tasks: ["合成の別の人の作業"]}});
    h.answers = [synthetic()];
    let refuse = true;
    h.write = async () => {
      if (refuse) throw Object.assign(new Error("更新済み"), {code: "version_conflict", fields: []});
      return {record: synthetic({version: 6})};
    };
    const box = await open(h);
    type(box, "observed", "合成の自分の所見");
    await button(box, "変更を保存").onclick();
    await settle();
    assert.equal(named(box, "observed").value, "合成の自分の所見", "the input stays");
    assert.match(content(box), /すでに更新されています/);
    h.answers = [latest];
    await button(box, "最新の記録と比べる").onclick();
    await settle();
    assert.equal(named(box, "observed").value, "合成の自分の所見");
    assert.equal(named(box, "tasks").value, "合成の別の人の作業", "another person's change is kept");
    refuse = false;
    h.answers = [synthetic({version: 6})];
    await button(box, "変更を保存").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.save", {id: 12, expected_version: 5, values: {observed: "合成の自分の所見"}}]);
    box.remove();
  });
}

// An item both sides changed has no default: the comparison shows the saved and the typed value and keeps saving
// stopped until one is chosen. Choosing the saved value leaves nothing unsaved.
async function checkEditorAsksWhenBothChangedAnItem() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    h.write = async () => {throw Object.assign(new Error("更新済み"), {code: "version_conflict", fields: []});};
    const box = await open(h);
    type(box, "observed", "合成の自分の所見");
    await button(box, "変更を保存").onclick();
    await settle();
    h.answers = [synthetic({version: 5, values: {...synthetic().values, observed: "合成の別の人の所見"}})];
    h.review = () => false;
    await button(box, "最新の記録と比べる").onclick();
    await settle();
    const [shown] = h.reviews.at(-1).controls;
    assert.match(content(shown), /観察（選択必須）[\s\S]*保存済み[\s\S]*合成の別の人の所見[\s\S]*この画面の入力[\s\S]*合成の自分の所見/);
    assert.equal(named(box, "observed").value, "合成の自分の所見", "nothing is chosen for the operator");
    assert.ok(button(box, "最新の記録と比べる"), "saving stays stopped");
    assert.equal(button(box, "変更を保存").hidden, true);
    h.review = review => {
      for (const radio of findAll(review.controls[0], node => node.tagName === "input")) {
        radio.validity = {valid: true};
        radio.checked = radio.value === "saved";
      }
      return review.collect();
    };
    const reads = h.reads;
    await button(box, "最新の記録と比べる").onclick();
    await settle();
    assert.ok(h.reads > reads + 1, "nothing left unsaved: the latest document is drawn whole");
    assert.equal(button(box, "最新の記録と比べる"), null);
    assert.equal(named(box, "observed").value, "合成の別の人の所見");
    box.remove();
  });
}

// A save whose answer was lost and that matches the latest record leaves nothing unsaved: the editor draws the latest
// document, so confirming opens again and sends the latest version.
async function checkEditorRedrawsAfterALostSave() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    h.write = async () => {throw Object.assign(new Error("不明"), {code: "outcome_unknown", fields: []});};
    const box = await open(h);
    type(box, "observed", "合成の自分の所見");
    await button(box, "変更を保存").onclick();
    await settle();
    assert.match(content(box), /保存できたか確認できませんでした/);
    const latest = synthetic({version: 3, digest: "合成の新しい照合値", values: {...synthetic().values, observed: "合成の自分の所見"}});
    h.answers = [latest];
    await button(box, "最新の記録と比べる").onclick();
    await settle();
    assert.equal(button(box, "確定する").disabled, false);
    h.write = async () => ({record: synthetic({status: "confirmed", confirmed_version: 1, version: 4})});
    await button(box, "確定する").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.confirm", {id: 12, expected_version: 3, expected_digest: "合成の新しい照合値"}]);
    box.remove();
  });
}

// From the press of an operation to its end, the form takes no input and the save waits; unsaved input stops
// making the draft again before its review. A save answer that arrives after the patient changed redraws nothing.
async function checkEditorHoldsInputDuringOperations() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    const box = await open(h);
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    const confirming = button(box, "確定する").onclick();
    const form = box.querySelector("form");
    assert.equal(form.inert, true, "no input while the document is read again");
    h.review = () => false;
    release();
    await confirming;
    await settle();
    assert.equal(form.inert, false);
    h.pending = null;

    type(box, "observed", "合成の自分の所見");
    const generate = button(box, "下書きを作り直す");
    generate.disabled = false;  // as if the unsaved mark had not reached the button yet
    const reviews = h.reviews.length;
    await generate.onclick();
    await settle();
    assert.equal(h.reviews.length, reviews, "unsaved input stops it before the review");
    assert.match(content(box), /先に「変更を保存」を押してください/);

    h.pending = new Promise(resolve => {release = resolve;});
    h.write = async () => {await h.pending; return {record: synthetic({version: 3})};};
    const reads = h.reads;
    const saving = button(box, "変更を保存").onclick();
    run("hc.patient = 4");
    release();
    await saving;
    await settle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.reads, reads, "the editor is not read again for another patient");
    assert.equal(named(box, "observed").value, "合成の自分の所見");
    run("hc.patient = 3");
    h.pending = null;
    box.remove();
  });
}

// A missing item filled from its record is marked where it is shown; a change of look alone (a trailing empty line)
// is no change, so nothing stays unsaved.
async function checkEditorMarksRuleItemsAndIgnoresLook() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    const box = await open(h);
    type(box, "tasks", "合成の作業1\n合成の作業2\n");
    assert.equal(button(box, "確定する").disabled, true);
    await button(box, "変更を保存").onclick();
    await settle();
    assert.equal(h.posts.length, 0);
    assert.equal(named(box, "tasks").value, "合成の作業1\n合成の作業2");
    assert.equal(button(box, "確定する").disabled, false);
    assert.match(content(box), /変更はありません。/);

    h.answers = [synthetic({missing: ["visit_day"]})];
    await button(box, "確定する").onclick();
    await settle();
    const output = find(box, node => node.className === "document-value" && node.textContent === "2026-06-10");
    assert.equal(output["aria-invalid"], "true");
    assert.match(content(box), /記録から作る欄です/);
    box.remove();
  });
}

// A cited record opens its own screen when the profession names one.
async function checkEditorOpensTheCitedRecord() {
  await withEditor(async h => {
    const opened = [];
    sandbox.openCited = (row, record) => opened.push([row, record.document_id]);
    run(`documentKinds["${KIND}"] = {evidence: {"nursing.visit": {label: "合成の訪問", open: openCited}}}`);
    try {
      h.answers = [synthetic()];
      const box = await open(h);
      const materials = find(box, node => node.className === "document-materials");
      assert.match(content(materials), /合成の訪問（記録 40）/);
      button(materials, "記録の画面で開く").onclick();
      await settle();
      assert.deepEqual(opened, [[40, 12]]);
      box.remove();
    } finally {
      run(`delete documentKinds["${KIND}"]`);
      delete sandbox.openCited;
    }
  });
}

// An answer that arrives after the patient or the operator changed is dropped; nothing of the document is drawn.
async function checkEditorDropsLateAnswers() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    for (const change of ["hc.patient = 4", "hc.actor = 2"]) {
      let release;
      h.pending = new Promise(resolve => {release = resolve;});
      const box = await open(h);
      run(change);
      release();
      await settle();
      assert.doesNotMatch(content(box), /合成の所見|合成 花子/, change);
      run("hc.patient = 3; hc.actor = 1");
      box.remove();
    }
    h.pending = null;
    // A document of another patient is refused even when the answer is on time.
    h.answers = [synthetic({patient_id: 4})];
    const box = await open(h);
    assert.doesNotMatch(content(box), /合成の所見/);
    assert.ok(button(box, "もう一度読み込む"));
    box.remove();
  });
}

// 確定 reads the document again, shows all of it and sends that version and digest. Missing items stop it before the
// review and are marked; a changed document stops it too. The heading takes focus after confirming.
async function checkEditorConfirms() {
  await withEditor(async h => {
    h.answers = [synthetic()];
    const box = await open(h);
    h.answers = [synthetic({missing: ["observed"]})];
    await button(box, "確定する").onclick();
    await settle();
    assert.equal(h.reviews.length, 0);
    assert.match(content(box), /未記入の必須項目があります/);
    assert.equal(named(box, "observed")["aria-invalid"], "true", "the missing item is marked");
    h.answers = [synthetic({digest: "合成の別の照合値"})];
    await button(box, "確定する").onclick();
    await settle();
    assert.equal(h.reviews.length, 0);
    assert.match(content(box), /表示の後に文書が変わりました/);
    box.remove();

    const header = {patient: {name: "合成 花子"}, recipient: {organization: "合成 医院", contact: "合成 医師", contact_role: "主治医"}};
    h.answers = [synthetic({header}), synthetic({header}), synthetic({status: "confirmed", confirmed_version: 1, version: 3, missing: []})];
    const again = await open(h);
    assert.match(content(again), /合成 医院（合成 医師・主治医）/, "the role shows in the editor too");
    h.write = async () => ({record: synthetic({status: "confirmed", confirmed_version: 1, version: 3})});
    await button(again, "確定する").onclick();
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.deepEqual(Array.from(h.reviews[0].fields, ([label, value]) => `${label}|${value}`),
      ["患者|合成 花子", "文書|合成の記録書", "宛先|合成 医院（合成 医師・主治医）"]);
    // The content to confirm is shown as the paper builds it: group headings and every item, with no draft mark.
    const [paper] = h.reviews[0].controls;
    assert.equal(paper.className, "care-paper");
    assert.match(content(paper), /確定する内容[\s\S]*訪問[\s\S]*訪問日[\s\S]*観察[\s\S]*合意[\s\S]*程度[\s\S]*出典/);
    assert.equal(find(paper, node => node.className === "draft-watermark"), null);
    assert.deepEqual(h.posts.at(-1), ["document.confirm", {id: 12, expected_version: 2, expected_digest: "合成の照合値"}]);
    assert.match(content(again), /確定 第1版/);
    assert.equal(document.activeElement.tagName, "h3");
    assert.deepEqual(find(again, node => node.className === "record-actions").children
      .filter(node => node.tagName === "button").map(node => node.textContent), ["訂正する"]);
    assert.equal(named(again, "observed"), null, "a confirmed document is read, not typed");
    again.remove();
  });
}

// Correcting asks for a reason and sends it; stopping a correction and withdrawing send the version they saw.
// A changed source shows as a document-wide notice that names no item.
async function checkEditorCorrectsAndWithdraws() {
  await withEditor(async h => {
    const confirmed = synthetic({status: "confirmed", confirmed_version: 1, version: 3, problems: ["evidence_corrected"]});
    h.answers = [confirmed];
    h.review = review => review.reason ? "合成の訂正理由" : true;
    const box = await open(h);
    assert.match(content(box), /確定の後に元の記録が変わりました/);
    h.answers = [synthetic({status: "correcting", confirmed_version: 1, version: 4, correction_reason: "合成の訂正理由",
      problems: ["evidence_corrected"]})];
    h.write = async () => ({record: structuredClone(h.answers[0])});
    await button(box, "訂正する").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.correct", {id: 12, expected_version: 3, reason: "合成の訂正理由"}]);
    assert.match(content(box), /訂正中[\s\S]*訂正の理由　合成の訂正理由/);
    assert.match(content(box), /元の記録が変わりました。「下書きを作り直す」/);
    assert.equal(find(box, node => node["aria-invalid"] === "true"), null, "a document-wide problem marks no item");
    h.answers = [confirmed];
    await button(box, "訂正をやめる").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.correct-cancel", {id: 12, expected_version: 4}]);
    box.remove();

    h.answers = [synthetic(), synthetic({status: "discarded", digest: null})];
    const draft = await open(h);
    h.write = async () => ({record: synthetic({status: "discarded", digest: null})});
    await button(draft, "取り下げる").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.discard", {id: 12, expected_version: 2}]);
    assert.match(content(draft), /取り下げ済み/);
    assert.equal(find(draft, node => node.className === "record-actions").children.filter(node => node.tagName === "button").length, 0);
    draft.remove();
  });
}

// ---------- Output and provision ----------
// A harness around the output parts: reads answer by route, writes are recorded and answered by `h.write`, the
// review answers with `h.review`, and the print sheet is captured instead of opened.
async function withDelivery(test) {
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction,
    showPrintPreview: sandbox.showPrintPreview, showNotice: sandbox.showNotice};
  const before = run("({patient: hc.patient, actor: hc.actor})");
  const version = (overrides = {}) => synthetic({status: "confirmed", confirmed_version: 1, version: 3, current: true,
    digest: "合成の確定の照合値", confirmed_by: 1, confirmed_at: 1781049600, reason: "", ...overrides});
  const h = {posts: [], reviews: [], printed: [], version, review: () => true,
    routes: {"hc/document-version": params => ({record: version({document_id: params.id})}),
      "hc/document-review": () => ({issues: [], notices: [], digest: "a".repeat(64)}),
      "hc/document-provisions": () => ({provisions: [], methods: {hand: "手渡し", fax: "FAX"}, note_limit: 200})}};
  sandbox.api = async (path, params) => {
    if (!h.routes[path]) throw new Error(`unexpected read ${path}`);
    return structuredClone(h.routes[path](params));
  };
  sandbox.hcPost = async (op, body, options = {}) => {
    h.posts.push([op, JSON.parse(JSON.stringify(body))]);
    const answer = await h.write(op, body);
    if (options.verify && !options.verify(answer)) throw Object.assign(new Error("確認できません"), {code: "outcome_unknown", fields: []});
    return answer;
  };
  sandbox.reviewAction = async review => {h.reviews.push(review); return h.review(review);};
  sandbox.showPrintPreview = (title, trigger, ...papers) => {h.printed.push([title, papers]); return {};};
  sandbox.showNotice = () => {};
  run("hc.patient = 3; hc.actor = 1");
  try {
    await withMeta(() => test(h));
  } finally {
    Object.assign(sandbox, saved);
    sandbox.savedState = before;
    run("hc.patient = savedState.patient; hc.actor = savedState.actor; changedEditors.clear(); syncUnloadGuard()");
  }
}

// 「印刷内容を確認」 shows the latest confirmed version whole, records its output and opens the paper of exactly the
// version recorded, as a confirmed version even while the document is being corrected. A changed version prints nothing.
async function checkDocumentPrintRecordsThenOpens() {
  await withDelivery(async h => {
    const shown = synthetic({status: "correcting", confirmed_version: 1, version: 4});
    h.routes["hc/document-version"] = () => ({record: h.version({status: "correcting", version: 4})});
    h.write = async (op, body) => ({record: {...h.version({status: "correcting", version: 4}), output_id: 7}});
    const box = run("documentPrint")(shown, {load: () => {}});
    document.body.append(box);
    await button(box, "印刷内容を確認").onclick();
    await settle();
    assert.deepEqual(Array.from(h.reviews[0].fields, ([label, value]) => `${label}|${value}`),
      ["患者|合成 花子", "文書|合成の記録書", "版|確定 第1版"]);
    assert.equal(h.reviews[0].controls[0].className, "care-paper");
    assert.match(h.reviews[0].description, /印刷を取り消しても記録は残ります[\s\S]*PDF に保存/);
    assert.deepEqual(h.posts, [["document.output", {id: 12, confirmed_version: 1, expected_version: 4,
      expected_digest: "合成の確定の照合値"}]]);
    const [[title, [paper]]] = h.printed;
    assert.equal(title, "合成の記録書");
    assert.equal(paper.querySelector("thead").querySelector("th").textContent, "合成 花子　文書 12・確定 第1版");
    assert.equal(find(paper, node => node.className === "draft-watermark"), null);

    // The answer names another version: nothing opens, and the screen asks to read again.
    h.write = async () => ({record: {...h.version({digest: "合成の別の照合値"}), output_id: 8}});
    await button(box, "印刷内容を確認").onclick();
    await settle();
    assert.equal(h.printed.length, 1);
    // A version that is no longer the latest is not offered for printing.
    h.routes["hc/document-version"] = () => ({record: h.version({current: false})});
    const posts = h.posts.length;
    const fresh = run("documentPrint")(shown, {load: () => {}});
    document.body.append(fresh);
    await button(fresh, "印刷内容を確認").onclick();
    await settle();
    assert.equal(h.posts.length, posts);
    assert.match(content(fresh), /表示の後に文書が変わりました/);
    box.remove(); fresh.remove();
  });
}

// Confirmed documents print together: one request carries every version seen, and each gets its own paper.
async function checkDocumentBundlePrint() {
  await withDelivery(async h => {
    const rows = [summary({status: "confirmed", confirmed_version: 1, version: 3}),
      summary({document_id: 13, status: "confirmed", confirmed_version: 2, version: 5})];
    // Each document keeps the heading it was confirmed with; one paper never shows the other's office or address.
    const headerOf = id => id === 13
      ? {...PAPER_HEADER, patient: {...PAPER_HEADER.patient, address: "合成市9-9"}, office: {name: "合成 別の薬局"}}
      : PAPER_HEADER;
    h.routes["hc/document-version"] = params => ({record: h.version({document_id: params.id,
      confirmed_version: params.id === 13 ? 2 : 1, version: params.id === 13 ? 5 : 3, header: headerOf(params.id)})});
    h.write = async (op, body) => ({records: body.documents.map(entry => ({...h.version({document_id: entry.id,
      confirmed_version: entry.confirmed_version, version: entry.expected_version, header: headerOf(entry.id)}),
      output_id: entry.id + 100}))});
    const box = run("documentBundlePrint")(rows, {load: () => {}});
    document.body.append(box);
    await button(box, "確定した2件をまとめて印刷").onclick();
    await settle();
    assert.deepEqual(h.posts, [["document.output-bundle", {documents: [
      {id: 12, confirmed_version: 1, expected_version: 3, expected_digest: "合成の確定の照合値"},
      {id: 13, confirmed_version: 2, expected_version: 5, expected_digest: "合成の確定の照合値"}]}]]);
    const [[, papers]] = h.printed;
    assert.deepEqual(Array.from(papers, paper => paper.querySelector("thead").querySelector("th").textContent),
      ["合成 花子　文書 12・確定 第1版", "合成 花子　文書 13・確定 第2版"]);
    const [first, second] = Array.from(papers, headingOf);
    assert.deepEqual(first.office, ["合成 薬局", "合成市2-2", "電話　000-1111　FAX　000-2222"]);
    assert.deepEqual(second.office, ["合成 別の薬局"]);
    assert.ok(first.patient.includes("住所　〒000-0000 合成市1-1") && !first.patient.includes("住所　〒000-0000 合成市9-9"));
    assert.ok(second.patient.includes("住所　〒000-0000 合成市9-9") && !second.patient.includes("住所　〒000-0000 合成市1-1"));
    box.remove();
  });
}

// Provisions list each record by day, method name and version; a wrong one is reversed. Recording asks for the method
// and a day up to today, and sends the confirmed version shown.
async function checkDocumentProvisions() {
  await withDelivery(async h => {
    const recipient = {organization: "合成 居宅", contact: "合成 担当", contact_role: "ケアマネジャー"};
    // The document is being corrected and its draft names another recipient; the paper handed over is the
    // confirmed version, so the provision is reviewed and recorded with that version's heading.
    const record = synthetic({status: "correcting", confirmed_version: 1, version: 3,
      header: {patient: {name: "合成 花子"}, recipient: {organization: "合成 別の居宅", contact: "", contact_role: ""}}});
    let confirmed = h.version({status: "correcting", header: {patient: {name: "合成 花子"}, recipient}});
    h.routes["hc/document-version"] = () => ({record: confirmed});
    h.routes["hc/document-provisions"] = () => ({methods: {hand: "手渡し", fax: "FAX"}, note_limit: 200, provisions: [
      {provision_id: 1, document_id: 12, confirmed_version: 1, method: "fax", provided_on: "2026-06-11", note: "",
        reverses: null, reversed: true, superseded: false},
      {provision_id: 2, document_id: 12, confirmed_version: 1, method: "fax", provided_on: "2026-06-11", note: "記録 1 の打ち消し",
        reverses: 1, reversed: false, superseded: false},
      {provision_id: 3, document_id: 12, confirmed_version: 1, method: "hand", provided_on: "2026-06-12", note: "合成のメモ",
        reverses: null, reversed: false, superseded: false}]});
    const box = run("documentProvisions")(record);
    document.body.append(box);
    await settle();
    const items = findAll(box, node => node.className === "document-provision");
    assert.equal(items.length, 3);
    assert.match(content(items[0]), /FAX ・ 確定 第1版[\s\S]*打ち消し済み/);
    assert.match(content(items[1]), /打ち消しの記録/);
    assert.equal(button(items[0], "この記録を打ち消す"), null);
    h.write = async () => ({record: {}});
    await button(items[2], "この記録を打ち消す").onclick();
    await settle();
    assert.deepEqual(h.posts.at(-1), ["document.provision-reverse", {id: 3}]);

    const form = find(box, node => node.tagName === "form");
    const method = find(form, node => node.name === "method");
    assert.deepEqual(Array.from(method.children, option => option.textContent), ["方法を選ぶ", "手渡し", "FAX"]);
    const posts = h.posts.length;
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, posts, "a method is required");
    assert.equal(method["aria-invalid"], "true");
    method.value = "fax";
    find(form, node => node.name === "note").value = "  合成の備考  ";
    form.onsubmit({preventDefault() {}});
    await settle();
    const [op, body] = h.posts.at(-1);
    assert.equal(op, "document.provided");
    assert.deepEqual({...body, values: {...body.values, provided_on: "today"}}, {id: 12, confirmed_version: 1,
      expected_version: 3, values: {method: "fax", provided_on: "today", note: "合成の備考"}});
    assert.ok(h.reviews.at(-1).fields.some(([label, value]) => label === "宛先" && value === "合成 居宅（合成 担当・ケアマネジャー）"));
    assert.ok(!content(box).includes("合成 別の居宅"), "the draft's recipient is never the one recorded");

    // Another confirmed version arrived meanwhile: the refusal keeps the input, reading again names the new version,
    // and the next review is for it.
    assert.equal(method.value, "", "a recorded provision empties the form");
    h.write = async () => {throw Object.assign(new Error("版が違います"), {code: "version_conflict", fields: []});};
    method.value = "fax";
    find(form, node => node.name === "note").value = "  合成の備考  ";
    form.onsubmit({preventDefault() {}});
    await settle();
    confirmed = h.version({status: "confirmed", confirmed_version: 2, version: 5, digest: "合成の別の照合値",
      header: {patient: {name: "合成 花子"}, recipient}});
    await button(box, "画面を読み直す").onclick();
    await settle();
    assert.match(content(box), /文書の確定版が変わりました[\s\S]*確定 第2版/);
    assert.equal(find(form, node => node.name === "note").value, "  合成の備考  ", "the input stays");
    h.write = async () => ({record: {}});
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(h.posts.at(-1)[1].confirmed_version, 2);
    assert.equal(h.posts.at(-1)[1].expected_version, 5);
    assert.equal(Object.fromEntries(h.reviews.at(-1).fields)["版"], "確定 第2版");

    // The screen moves to another patient while the review is open: nothing is recorded.
    const sent = h.posts.length;
    h.review = () => {run("hc.patient = 4"); return true;};
    form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, sent);
    run("hc.patient = 3");
    h.review = () => true;
    box.remove();

    // Without a recipient there is nothing to hand over.
    confirmed = h.version();
    const bare = run("documentProvisions")(synthetic({status: "confirmed", confirmed_version: 1, version: 3}));
    document.body.append(bare);
    await settle();
    assert.equal(find(bare, node => node.tagName === "form"), null);
    assert.match(content(bare), /宛先の無い文書は、提供の記録を残せません/);
    bare.remove();
  });
}

// ---------- A patient's documents ----------
function summary(overrides = {}) {
  return {document_id: 12, patient_id: 3, kind: KIND, schema_version: 1, visit_id: 40, period: null, recipient: null,
    status: "draft", confirmed_version: 0, version: 2, created_by: 1, created_at: 1781049600, updated_at: 1781049600,
    generated: true, ...overrides};
}
// A harness around patientDocuments: reads answer by route, the kind is declared while the test runs, and every
// global it replaces is put back.
async function withList(test) {
  const saved = {api: sandbox.api, kind: run(`documentKinds["${KIND}"]`)};
  const before = run("({patient: hc.patient, actor: hc.actor, meta: hc.meta})");
  const h = {rows: [summary(), summary({document_id: 13, visit_id: 41, status: "confirmed", confirmed_version: 1,
    recipient: {organization_id: 5, contact_id: null, relation: "caremanager"}})], reads: [], pending: null};
  sandbox.api = async (path, params) => {
    h.reads.push(path);
    if (h.pending) await h.pending;
    if (path === "hc/documents") {assert.equal(params.patient_id, 3); return {documents: structuredClone(h.rows)};}
    if (path === "hc/organizations") {
      return {items: [{organization_id: 5, name: "合成 居宅"}], relations: {caremanager: "ケアマネジャー"}};
    }
    if (path === "hc/document") return {record: synthetic({document_id: params.id})};
    throw new Error(`unexpected read ${path}`);
  };
  run("hc.patient = 3; hc.actor = 1");
  run(`hc.meta = Object.assign({}, hc.meta, {drafters: {"${KIND}": "合成の記録書"}, documents: {"${KIND}": [1]}})`);
  try {
    await test(h);
  } finally {
    sandbox.api = saved.api;
    sandbox.savedKind = saved.kind;
    run(`if (savedKind) documentKinds["${KIND}"] = savedKind; else delete documentKinds["${KIND}"]`);
    sandbox.savedState = before;
    run("hc.patient = savedState.patient; hc.actor = savedState.actor; hc.meta = savedState.meta; changedEditors.clear(); syncUnloadGuard()");
  }
}
const list = async (options = {}) => {
  const part = run("patientDocuments")(3, options);
  document.body.append(part.node);
  await settle();
  return part.node;
};
const rows = box => findAll(box, node => node.className === "document-row");

// Every document of the patient is listed with its stage and recipient by name; a visit shows only its own, and a
// row opens the shared editor under the list and closes it again. Without an opener nothing offers to make one.
async function checkDocumentListOpensTheEditor() {
  await withList(async h => {
    const box = await list();
    assert.equal(rows(box).length, 2);
    assert.match(content(rows(box)[0]), /合成の記録書[\s\S]*下書き ・ 訪問番号 40/);
    assert.match(content(rows(box)[1]), /確定 第1版 ・ 宛先　合成 居宅（ケアマネジャー） ・ 訪問番号 41/);
    // A visit is named by its day, a period by its first and last day.
    const dated = run("documentRowText")(summary({visit_date: "2026-06-10", period: ["2026-06-01", "2026-06-30"]}), null);
    assert.match(dated, /訪問　.+（訪問番号 40） ・ 対象期間　.+〜.+/);
    assert.doesNotMatch(run("documentRowText")(summary({visit_id: null}), null), /訪問/);
    assert.equal(find(box, node => node.tagName === "button" && node.textContent.startsWith("＋")), null);
    const opener = button(rows(box)[0], "開く");
    opener.onclick();
    await settle();
    assert.equal(opener.getAttribute("aria-expanded"), "true");
    const editor = find(box, node => node.className?.startsWith("document-editor"));
    assert.ok(editor);
    assert.match(content(editor), /合成の所見/);
    opener.onclick();
    await settle();
    assert.equal(find(box, node => node.className?.startsWith("document-editor")), null);
    assert.equal(document.activeElement, opener);
    box.remove();

    const visit = await list({visitId: 41});
    assert.deepEqual(rows(visit).map(row => row.dataset.documentId), ["13"]);
    visit.remove();
    h.rows = [];
    const none = await list({visitId: 41});
    assert.match(content(none), /この訪問の文書はまだありません。/);
    none.remove();
  });
}

// An answer that arrives after the patient changed is dropped, and rows of another patient are never listed.
async function checkDocumentListDropsLateAnswers() {
  await withList(async h => {
    let release;
    h.pending = new Promise(resolve => {release = resolve;});
    const box = await list();
    run("hc.patient = 4");
    release();
    await settle();
    assert.equal(rows(box).length, 0);
    assert.doesNotMatch(content(box), /合成の記録書/);
    run("hc.patient = 3");
    box.remove();
    h.pending = null;
    h.rows = [summary({patient_id: 4})];
    const other = await list();
    assert.equal(rows(other).length, 0);
    assert.ok(button(other, "もう一度読み込む"));
    other.remove();
  });
}

// A kind is offered only while it is enabled and its profession registered an opener; the opener's form makes the
// document, and the list reads again and opens it. The old visit report entry steps aside under the same rule.
async function checkDocumentMakersFollowTheOpener() {
  await withList(async h => {
    const opened = [];
    run(`documentKinds["${KIND}"] = {note: "合成の注意"}`);
    sandbox.openSynthetic = options => {
      opened.push([options.patientId, options.visitId]);
      return run("el")("button", "合成で作る", "", {type: "button", onclick: () => options.done(12)});
    };
    run(`documentKinds["${KIND}"].open = openSynthetic`);
    assert.equal(run(`documentOpener("${KIND}")`), null);
    run(`hc.meta.open_documents = ["${KIND}"]`);
    assert.equal(run(`documentOpener("${KIND}")`), sandbox.openSynthetic);
    assert.equal(run(`documentOpener("nursing.other")`), null);
    const box = await list({visitId: 40});
    assert.match(content(box), /合成の注意/);
    button(box, "＋ 合成の記録書を作る").onclick();
    assert.deepEqual(opened, [[3, 40]]);
    const reads = h.reads.length;
    button(box, "合成で作る").onclick();
    await settle();
    assert.ok(h.reads.length > reads, "the list reads again");
    assert.equal(button(box, "合成で作る"), null, "the form closes once the document exists");
    assert.equal(button(rows(box)[0], "開く").getAttribute("aria-expanded"), "true");
    box.remove();
    // Not enabled: the opener alone offers nothing.
    run(`hc.meta = Object.assign({}, hc.meta, {documents: {}})`);
    assert.equal(run(`documentOpener("${KIND}")`), null);
    delete sandbox.openSynthetic;
  });
}
// A cited visit record or prescription of the visit report opens that very row in the register, as a search hit does.
function checkVisitReportOpensTheCitedRow() {
  const saved = sandbox.setScreen, moves = [];
  sandbox.setScreen = (key, options) => {moves.push([key, {...options, onShown: typeof options.onShown}]);};
  try {
    const evidence = run('documentKinds["pharmacy.visit_report"].evidence');
    evidence["pharmacy.visit_record"].open(7, {patient_id: 3});
    evidence["pharmacy.prescription"].open(9, {patient_id: 3});
    assert.equal(JSON.stringify(moves), JSON.stringify([
      ["patients", {patient: 3, tab: "edit", section: "records", onShown: "function"}],
      ["patients", {patient: 3, tab: "edit", section: "prescriptions", onShown: "function"}]]));
  } finally {sandbox.setScreen = saved;}
}
async function checkOldReportEntryStepsAside() {
  await withList(async () => {
    const shown = async () => {
      const node = run("pharmacyReports")(3, () => true, async () => ({records: []}),
        async () => ({reports: [], methods: {}}));
      document.body.append(node);
      await node.registerReady;
      await settle();
      return node;
    };
    const before = await shown();
    assert.ok(button(before, "＋ 報告を作る"));
    before.remove();
    run(`hc.meta = Object.assign({}, hc.meta, {documents: {"pharmacy.visit_report": [1]}})`);
    const saved = run(`documentKinds["pharmacy.visit_report"].open`);
    run(`documentKinds["pharmacy.visit_report"].open = () => el("p", "合成")`);
    try {
      assert.equal(run('documentOpener("pharmacy.visit_report")'), null);
      run('hc.meta.open_documents = ["pharmacy.visit_report"]');
      const after = await shown();
      assert.equal(button(after, "＋ 報告を作る"), null);
      assert.match(content(after), /「この訪問の文書」から作ります/);
      after.remove();
    } finally {
      sandbox.savedOpen = saved;
      run(`if (savedOpen) documentKinds["pharmacy.visit_report"].open = savedOpen; else delete documentKinds["pharmacy.visit_report"].open`);
    }
  });
}

module.exports = [
  direct(checkDocumentPaper),
  direct(checkDocumentPaperHeading),
  whenPharmacy(direct(checkVisitReportPaperHeading)),
  whenPharmacy(direct(checkPharmacyPaperUnchanged)),
  direct(checkPrintSheetLifetime),
  direct(checkEditorDrawsTheForm),
  direct(checkEditorSavesOnlyChanges),
  direct(checkEditorKeepsInputOnConflict),
  direct(checkEditorDropsLateAnswers),
  direct(checkEditorConfirms),
  direct(checkEditorCorrectsAndWithdraws),
  direct(checkEditorAsksWhenBothChangedAnItem),
  direct(checkEditorRedrawsAfterALostSave),
  direct(checkEditorHoldsInputDuringOperations),
  direct(checkEditorMarksRuleItemsAndIgnoresLook),
  direct(checkEditorOpensTheCitedRecord),
  direct(checkDocumentListOpensTheEditor),
  direct(checkDocumentListDropsLateAnswers),
  direct(checkDocumentMakersFollowTheOpener),
  whenPharmacy(direct(checkOldReportEntryStepsAside)),
  whenPharmacy(direct(checkVisitReportOpensTheCitedRow)),
  direct(checkDocumentPrintRecordsThenOpens),
  direct(checkDocumentBundlePrint),
  direct(checkDocumentProvisions),
];
